"""Codex 清单、队列、取消和结果投递。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import tests.helpers.codex_test_support as _fixture_support
from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.router import command_access
from plugins.codex import main as codex_main
from plugins.codex.config import load_plugin_config
from plugins.codex.runner import ProcessTreeTerminationResult
from tests.helpers import private_scope
from tests.helpers.assertions import message_parts
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.codex_test_support import (
    FakeRunner,
    codex_context,
    install_fake_manager,
    wait_manager_idle,
)
from tests.helpers.codex_test_support import fake_codex_context as fake_codex_context
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context

reset_codex_manager = _fixture_support.reset_codex_manager


def test_codex_manifest_restricts_every_command_to_admins():
    member = PluginPrincipal(kind="user", user_id=1, is_private=True)
    commands = shipped_commands("codex", codex_main.handle)
    assert commands and all(
        command_access(spec.catalog, member) == "bot_admin" for spec in commands
    )


async def test_create_session_rejects_cwd_outside_allowed_roots(context, tmp_path):
    runner = FakeRunner()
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


async def test_enqueue_history_failure_rolls_back_without_orphan_job(context):
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    await manager.create_session("aaa", None, user_id=1, group_id=None)
    # 会话历史文件的位置被一个目录占住：追加写入时真实地失败。
    history_path = context.data_dir / "session" / "aaa" / "conversation.jsonl"
    saved_path   = history_path.with_name("conversation.saved")
    history_path.rename(saved_path)
    history_path.mkdir()
    response = await manager.enqueue(
        "aaa", "must not run", user_id=1, group_id=None, context=context
    )

    assert response.state == "error"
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


async def test_private_job_result_stays_private_when_session_created_in_group(context):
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
    assert (action.kind, action.target.kind) == ("send_message", "private")
    assert action.target.user_id == "1"
    assert action.target.group_id is None
    assert "private reply" in str(message_parts(action))


async def test_labels_execute_in_parallel_and_respect_each_queue_limit(tmp_path):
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
    assert refused.state == "error" and len(runner.calls) == 2
    runner.release.set()
    await wait_manager_idle(manager)
    assert [prompt for label, prompt, _ in runner.calls if label == "aaa"] == [
        "block first",
        "second",
    ]
    assert context.send_action.await_count == 3


async def test_delivery_failure_does_not_stop_same_label_queue(context):
    context.send_action = AsyncMock(side_effect=[OSError("private delivery detail"), None])
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    await manager.create_session("aaa", None, user_id=1, group_id=None)

    await manager.enqueue("aaa", "first", user_id=1, group_id=None, context=context)
    await manager.enqueue("aaa", "second", user_id=1, group_id=None, context=context)
    await wait_manager_idle(manager)

    assert [prompt for _, prompt, _ in runner.calls] == ["first", "second"]
    assert context.send_action.await_count == 2


async def test_cancel_while_waiting_for_global_slot_never_spawns(context, tmp_path, monkeypatch):
    (tmp_path / "default-cwd").mkdir(parents=True)
    manager = install_fake_manager(context)
    await manager.create_session("race", None, user_id=1, group_id=2)
    for _ in range(manager.config.max_parallel_jobs):
        await manager.global_sem.acquire()
    spawn = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    try:
        await manager.enqueue("race", "must not spawn", user_id=1, group_id=2, context=context)
        await wait_until(lambda: "race" in manager.running)
        job = manager.running["race"]

        response = await asyncio.wait_for(manager.cancel("race", job.job_id), timeout=2)
        await wait_manager_idle(manager)
    finally:
        for _ in range(manager.config.max_parallel_jobs):
            manager.global_sem.release()

    assert response.state == "completed"
    spawn.assert_not_awaited()
    assert job.status == "cancelled"
    assert job.finished_event.is_set()
    assert manager.running == {}


async def test_cancel_during_spawn_never_sends_prompt(context, tmp_path, monkeypatch):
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

    assert response.state == "completed"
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


async def test_command_and_agent_return_images_to_their_own_callers(context):
    runner = FakeRunner(result_text="成图", artifact_name="chart.png")
    manager = install_fake_manager(context, runner)
    group   = {"user_id": 1, "group_id": 2}
    for args in ("create aaa", "aaa draw"):
        await codex_main.handle(PluginRequest(command="codex", args=args, event=group), context)
    await wait_manager_idle(manager)
    (sent,) = context.send_action.await_args_list
    action = sent.args[0]
    assert action.target.group_id == "2"
    assert any(segment["type"] == "image" for segment in message_parts(action))

    context.principal = PluginPrincipal(kind="user", user_id=1, is_private=True)
    label   = codex_main.agent_session_label(context.principal.scope)
    request = {"prompt": "画图", "timeout_seconds": 60}
    pending = await codex_main.agent_task_service(request, context)
    assert isinstance(pending, asyncio.Task)
    reply = await pending
    assert reply["status"] == "done" and "成图" in reply["final_text"]
    (image,) = reply["images"]
    assert Path(image).is_file()
    context.send_action.assert_awaited_once_with(action)

    await manager.delete_session(label)
    again = await codex_main.agent_task_service(request, context)
    assert (await again)["status"] == "done"
    manager.output_dir.mkdir(exist_ok=True)
    (manager.output_dir / f"codex-{label}-job-0002-x.txt").write_text("归档", encoding="utf-8")
    await codex_main.forget(private_scope(1), context)
    await codex_main.forget(private_scope(1), context)
    for path in context.data_dir.rglob("*"):
        assert label not in path.name
        if path.is_file():
            assert label.encode() not in path.read_bytes()
    assert (context.data_dir / "session" / "aaa" / "images" / "job-0001-01.png").is_file()


@pytest.mark.parametrize("primary_has_session", [False, True])
async def test_linked_account_hands_over_its_agent_session(context, tmp_path, primary_has_session):
    from functools import partial

    from core.runtime.identity import IdentityRegistry
    from core.sdk.address import owner_scope

    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    alias, primary = (
        codex_main.agent_session_label(owner_scope(owner)) for owner in ("tg:2", "qq:1")
    )
    for label in (alias, primary) if primary_has_session else (alias,):
        await manager.create_session(label, None, user_id=1, group_id=None)
        await manager.enqueue(label, f"任务 {label}", user_id=1, group_id=None, context=context)
        await wait_manager_idle(manager)
    links = IdentityRegistry(tmp_path / "plugin-data" / "identity.sqlite3", {})
    hooks = {"codex": partial(codex_main.migrate_owner, context=context)}
    link = partial(asyncio.to_thread, links.command)
    loop = asyncio.get_running_loop()
    _, code = await link("qq:1", "link", "", hooks, loop)
    with pytest.raises(ValueError, match="codex 1 条"):
        await link("tg:2", "link", code, hooks, loop)
    assert alias in manager.sessions
    await link("tg:2", "link", code + " --merge", hooks, loop)
    assert list(manager.sessions) == [primary]
    thread = primary if primary_has_session else alias
    assert manager.sessions[primary].thread_id == f"thread-{thread}"
    await codex_main.forget(private_scope(1), context)
    left = [path.name for path in context.data_dir.rglob("*") if "agent-" in path.name]
    assert left == [] and manager.sessions == {}


@pytest.mark.parametrize("stop", ["timeout", "cancel"])
async def test_agent_interruption_releases_the_session(context, stop):
    runner  = FakeRunner()
    manager = install_fake_manager(context, runner)
    context.principal = PluginPrincipal(kind="user", user_id=1, is_private=True)
    request = {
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


async def test_queue_controls_and_restart_recover_sessions(tmp_path):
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

    # 模拟有效备份和断电截断的主文件，重启后用有效记录续接原来的上下文。
    state = json.loads(manager.sessions_path.read_text(encoding="utf-8"))
    state["sessions"]["outside"] = {
        **state["sessions"]["desk"],
        "label": "outside",
        "cwd"  : str(tmp_path.parent),
    }
    manager.sessions_path.with_suffix(".json.bak").write_text(json.dumps(state), encoding="utf-8")
    manager.sessions_path.write_bytes(b"{")
    restored = install_fake_manager(context, runner)
    # 工作目录不在允许范围里的会话照样保留，执行时才拒绝。
    assert "outside" in await command("list")
    await command("outside continue")
    await wait_manager_idle(restored)
    assert "工作目录不可用" in str(context.send_action.await_args)
    await command("desk continue")
    await wait_manager_idle(restored)
    assert runner.calls[-1] == ("desk", "continue", "thread-desk")
    assert "历史已归档" in await command("delete desk")
    await command("delete outside")
    assert "还没有" in await command("status")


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


@pytest.mark.parametrize(
    "mistake",
    [{"approval_policy": "nevr"}, {"max_parallel_jobs": "2"}, {"allowed_cwd_roots": "C:/work"}],
)
async def test_mistyped_settings_stop_the_plugin(tmp_path, mistake):
    with pytest.raises(ValueError, match=next(iter(mistake))):
        await codex_main.init(codex_context(tmp_path, **mistake))


def test_secrets_override_public_settings(tmp_path):
    public  = {"approval_policy": "never", "max_parallel_jobs": 1}
    context = plugin_test_context(
        tmp_path,
        "codex",
        config  = {"plugins": {"codex": public}},
        secrets = {"plugins": {"codex": {"approval_policy": "on-request"}}},
    )
    config = load_plugin_config(context.get_settings_snapshot(), data_dir=tmp_path)
    assert (config.approval_policy, config.max_parallel_jobs) == ("on-request", 1)
