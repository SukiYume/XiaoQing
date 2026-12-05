"""Codex 清单、队列、取消和结果投递。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import tests.helpers.codex_test_support as _fixture_support
from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from core.router import command_access
from plugins.codex import main as codex_main
from plugins.codex.runner import ProcessTreeTerminationResult
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.codex_test_support import (
    FakeRunner,
    codex_context,
    install_fake_manager,
    wait_manager_idle,
)
from tests.helpers.command_catalog_test_support import shipped_commands

reset_codex_manager = _fixture_support.reset_codex_manager


def test_codex_manifest_restricts_every_command_to_admins() -> None:
    member = PluginPrincipal(kind="user", user_id=1, is_private=True)
    commands = shipped_commands("codex", codex_main.handle)
    assert commands and all(
        command_access(spec.catalog, member) == "bot_admin" for spec in commands
    )


@pytest.mark.asyncio
async def test_create_session_rejects_cwd_outside_allowed_roots(tmp_path: Path):
    context = codex_context(tmp_path)
    runner  = FakeRunner()
    install_fake_manager(context, runner)
    outside = tmp_path.parent / "outside-codex-test"
    outside.mkdir(exist_ok=True)

    result = await codex_main.handle(
        PluginRequest(
            command="codex", args=f"create aaa cwd:{outside.as_posix()}", event={"user_id": 1}
        ),
        context,
    )

    assert "不在允许范围" in str(result)


@pytest.mark.asyncio
async def test_enqueue_history_failure_rolls_back_without_orphan_job(tmp_path: Path) -> None:
    context = codex_context(tmp_path)
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    await manager.create_session("aaa", None, user_id=1, group_id=None)
    # 会话历史文件的位置被一个目录占住：追加写入时真实地失败。
    history_path = context.data_dir / "session" / "aaa" / "conversation.jsonl"
    saved_path   = history_path.with_name("conversation.saved")
    history_path.rename(saved_path)
    history_path.mkdir()
    response = await manager.enqueue(
        "aaa",
        "must not run",
        user_id  = 1,
        group_id = None,
        context  = context,
    )

    assert "未加入执行队列" in response
    assert manager.sessions["aaa"].total_jobs == 0
    assert not manager.queues.get("aaa")
    assert manager.running == {}
    assert manager.workers == {}

    history_path.rmdir()
    saved_path.rename(history_path)
    await manager.enqueue("aaa", "second", user_id=1, group_id=None, context=context)
    await wait_manager_idle(manager)

    assert [prompt for _, prompt, _ in runner.calls] == ["second"]
    assert manager.sessions["aaa"].total_jobs == 1


@pytest.mark.asyncio
async def test_private_job_result_stays_private_when_session_created_in_group(tmp_path: Path):
    context = codex_context(tmp_path)
    runner = FakeRunner(result_text="private reply")
    manager = install_fake_manager(context, runner)

    await codex_main.handle(
        PluginRequest(command="codex", args="create aaa", event={"user_id": 1, "group_id": 2}),
        context,
    )
    await codex_main.handle(
        PluginRequest(
            command="codex", args="aaa hello", event={"message_type": "private", "user_id": 1}
        ),
        context,
    )
    await wait_manager_idle(manager)

    assert context.send_action.await_count == 1
    action = context.send_action.await_args.args[0]
    assert action["action"] == "send_private_msg"
    assert action["params"]["user_id"] == 1
    assert "group_id" not in action["params"]
    assert "private reply" in str(action["params"]["message"])


@pytest.mark.asyncio
async def test_labels_execute_in_parallel_and_respect_each_queue_limit(tmp_path: Path):
    context = codex_context(tmp_path, per_session_queue_limit=1)
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    for label in ("aaa", "bbb"):
        await manager.create_session(label, None, user_id=1, group_id=2)
        await manager.enqueue(label, "block first", user_id=1, group_id=2, context=context)
    await wait_until(lambda: len(runner.calls) == 2)
    assert {label for label, _, _ in runner.calls} == {"aaa", "bbb"}
    await manager.enqueue("aaa", "second", user_id=1, group_id=2, context=context)
    refused = await manager.enqueue("aaa", "overflow", user_id=1, group_id=2, context=context)
    assert "队列上限" in refused and len(runner.calls) == 2
    runner.release.set()
    await wait_manager_idle(manager)
    assert [prompt for label, prompt, _ in runner.calls if label == "aaa"] == [
        "block first",
        "second",
    ]
    assert context.send_action.await_count == 3


@pytest.mark.asyncio
async def test_delivery_failure_does_not_stop_same_label_queue(tmp_path: Path) -> None:
    context = codex_context(tmp_path)
    context.send_action = AsyncMock(side_effect=[OSError("private delivery detail"), None])
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    await manager.create_session("aaa", None, user_id=1, group_id=None)

    await manager.enqueue("aaa", "first", user_id=1, group_id=None, context=context)
    await manager.enqueue("aaa", "second", user_id=1, group_id=None, context=context)
    await wait_manager_idle(manager)

    assert [prompt for _, prompt, _ in runner.calls] == ["first", "second"]
    assert context.send_action.await_count == 2


@pytest.mark.asyncio
async def test_cancel_while_waiting_for_global_slot_never_spawns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    context = codex_context(tmp_path)
    (tmp_path / "default-cwd").mkdir(parents=True)
    manager = install_fake_manager(context)
    await manager.create_session("race", None, user_id=1, group_id=2)
    for _ in range(manager.config.max_parallel_jobs):
        await manager.global_sem.acquire()
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    try:
        await manager.enqueue(
            "race",
            "must not spawn",
            user_id  = 1,
            group_id = 2,
            context  = context,
        )
        await wait_until(lambda: "race" in manager.running)
        job = manager.running["race"]

        response = await asyncio.wait_for(manager.cancel("race", job.job_id), timeout=2)
        await wait_manager_idle(manager)
    finally:
        for _ in range(manager.config.max_parallel_jobs):
            manager.global_sem.release()

    assert "已取消" in response
    spawn.assert_not_awaited()
    assert job.status == "cancelled"
    assert job.finished_event.is_set()
    assert manager.running == {}


@pytest.mark.asyncio
async def test_cancel_during_spawn_never_sends_prompt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    context = codex_context(tmp_path)
    (tmp_path / "default-cwd").mkdir(parents=True)
    manager = install_fake_manager(context)
    await manager.create_session("race", None, user_id=1, group_id=2)
    process = SimpleNamespace(
        pid=43210, returncode=None, stdin=Mock(), wait=AsyncMock(return_value=-15)
    )
    spawn_started = asyncio.Event()
    allow_spawn   = asyncio.Event()

    async def delayed_spawn(*_args, **_kwargs):
        spawn_started.set()
        await asyncio.wait_for(allow_spawn.wait(), timeout=10)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)

    async def reap(child):
        child.returncode = -15
        return ProcessTreeTerminationResult(tree_confirmed=True, parent_reaped=True, forced=False)

    terminate = AsyncMock(side_effect=reap)
    monkeypatch.setattr("plugins.codex.runner.terminate_process_tree", terminate)

    await manager.enqueue("race", "side effect", user_id=1, group_id=2, context=context)
    await asyncio.wait_for(spawn_started.wait(), timeout=10)
    job         = manager.running["race"]
    cancel_task = asyncio.create_task(manager.cancel("race", job.job_id))
    await asyncio.sleep(0)
    assert cancel_task.done() is False

    allow_spawn.set()
    response = await asyncio.wait_for(cancel_task, timeout=2)
    await wait_manager_idle(manager)

    assert "已取消" in response
    process.stdin.write.assert_not_called()
    assert job.status == "cancelled"
    assert job.result is not None and job.result.cancelled is True
    assert job.finished_event.is_set()
    assert terminate.await_count >= 1
    history = [
        json.loads(line)
        for line in (context.data_dir / "session" / "race" / "conversation.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assistant_events = [
        event
        for event in history
        if event.get("role") == "assistant" and event.get("job_id") == job.job_id
    ]
    assert len(assistant_events) == 1
    assert assistant_events[0]["status"] == "cancelled"
    assert assistant_events[0]["cancelled"] is True


@pytest.mark.asyncio
async def test_command_and_agent_return_images_to_their_own_callers(tmp_path):
    context = codex_context(tmp_path)
    runner = FakeRunner(result_text="成图", artifact_name="chart.png")
    manager = install_fake_manager(context, runner)
    group   = {"user_id": 1, "group_id": 2}
    for args in ("create aaa", "aaa draw"):
        await codex_main.handle(PluginRequest(command="codex", args=args, event=group), context)
    await wait_manager_idle(manager)
    (sent,) = context.send_action.await_args_list
    action = sent.args[0]
    assert action["params"]["group_id"] == 2
    assert any(segment["type"] == "image" for segment in action["params"]["message"])

    request = {"session": "agent-u1", "prompt": "画图"}
    pending = await codex_main.agent_task_service(request, context)
    assert isinstance(pending, asyncio.Task)
    reply = await pending
    assert reply["status"] == "done" and "成图" in reply["final_text"]
    (image,) = reply["images"]
    assert Path(image).is_file()
    context.send_action.assert_awaited_once_with(action)

    await manager.delete_session("agent-u1")
    again = await codex_main.agent_task_service(request, context)
    assert (await again)["status"] == "done"
    manager.output_dir.mkdir(exist_ok=True)
    (manager.output_dir / "codex-agent-u1-job-0002-x.txt").write_text("归档", encoding="utf-8")
    await codex_main.forget("u1", context)
    await codex_main.forget("u1", context)
    for path in context.data_dir.rglob("*"):
        assert "agent-u1" not in path.name
        if path.is_file():
            assert b"agent-u1" not in path.read_bytes()
    assert (context.data_dir / "session" / "aaa" / "images" / "job-0001-01.png").is_file()


@pytest.mark.asyncio
@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_agent_interruption_releases_the_session(tmp_path, stop):
    context = codex_context(tmp_path)
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    request = {
        "session"        : "agent-u1",
        "prompt"         : "block",
        "timeout_seconds": 0.2 if stop == "timeout" else 30,
    }
    waiter = await codex_main.agent_task_service(request, context)
    if stop == "timeout":
        result = await waiter
        assert result["timed_out"] and result["status"] == "timeout"
    else:
        await wait_until(lambda: bool(runner.calls))
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
    await wait_manager_idle(manager)
    resumed = await codex_main.agent_task_service({**request, "prompt": "继续"}, context)
    assert (await resumed)["status"] == "done"
    context.send_action.assert_not_awaited()


@pytest.mark.asyncio
async def test_queue_controls_and_restart_recover_only_valid_sessions(tmp_path):
    from tests.helpers.assertions import text_segments_text

    context = codex_context(tmp_path)
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)

    async def command(args):
        request = PluginRequest(command="codex", args=args, event={"user_id": 1})
        return text_segments_text(await codex_main.handle(request, context))

    assert "还没有" in await command("list")
    await command("create desk")
    for prompt in ("block first", "second", "third"):
        await command("desk " + prompt)
    await wait_until(lambda: bool(runner.calls))
    assert "排队 2" in await command("list")
    assert "运行中: #1" in await command("status desk")
    assert "已移除排队任务" in await command("cancel desk 2")
    assert "1 个" in await command("clear desk")
    assert "没有找到任务" in await command("cancel desk 2")
    assert "有任务运行中" in await command("delete desk")
    runner.release.set()
    await wait_manager_idle(manager)
    assert [prompt for _, prompt, _ in runner.calls] == ["block first"]
    assert "已有上下文" in await command("list")
    await manager.shutdown()

    # 模拟旧版备份和断电截断的主文件，重启后用有效记录续接原来的上下文。
    state = json.loads(manager.sessions_path.read_text(encoding="utf-8"))
    state.pop("schema_version")
    state["sessions"]["foreign"] = {"label": "foreign", "cwd": str(tmp_path.parent)}
    manager.sessions_path.with_suffix(".json.bak").write_text(json.dumps(state), encoding="utf-8")
    manager.sessions_path.write_bytes(b"{")
    restored = install_fake_manager(context, runner)
    assert "foreign" not in await command("list")
    assert "已创建" in await command("status desk")
    await command("desk continue")
    await wait_manager_idle(restored)
    assert runner.calls[-1] == ("desk", "continue", "thread-desk")
    assert len(list((context.data_dir / "quarantine").glob("*.json"))) == 2
    assert "历史已归档" in await command("delete desk")
    assert "还没有" in await command("status")


@pytest.mark.asyncio
async def test_retention_reclaims_finished_files_and_preserves_active_work(tmp_path):
    import os

    context = codex_context(
        tmp_path, artifact_retention_days=1, session_ttl_days=1, protected_sessions=["saved"]
    )
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    for label in ("saved", "working", "expired"):
        await manager.create_session(label, None, user_id=1, group_id=None)
    await manager.enqueue("working", "block", user_id=1, group_id=None, context=context)
    await wait_until(lambda: bool(runner.calls))
    for session in manager.sessions.values():
        session.updated_at = 1
    root    = context.data_dir / "session" / "working"
    current = root / "jobs" / "job-0001"
    stale   = root / "jobs" / "job-0042"
    image   = root / "images" / "old.png"
    for directory in (current, stale, image.parent, manager.output_dir):
        directory.mkdir(exist_ok=True, parents=True)
    image.write_bytes(b"old")
    output = manager.output_dir / "earlier.txt"
    output.write_bytes(b"old")
    for path in (current, stale, output, image):
        os.utime(path, (1, 1))
    await manager.maintenance()
    assert set(manager.sessions) == {"saved", "working"}
    assert current.is_dir() and output.is_file()
    assert not image.exists() and not stale.exists()
    runner.release.set()
    await wait_manager_idle(manager)
    await manager.maintenance()
    assert not output.exists()
    assert (await manager.status("working")).startswith("working cwd=")
