"""Codex 清单、队列、取消和结果投递。"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.router import command_access
from plugins.codex import main as codex_main
from plugins.codex.config import load_plugin_config
from plugins.codex.manager import get_manager
from tests.helpers import private_scope
from tests.helpers.assertions import message_parts, text_segments_text
from tests.helpers.asyncio_tools import run_with_subprocess_loop, wait_until
from tests.helpers.codex_test_support import codex_context, wait_manager_idle
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context


async def _command(context, args: str) -> str:
    """以用户 1 的身份发一条 ``/codex`` 命令，交回回复文字。"""

    request = PluginRequest(command="codex", args=args, event={"user_id": 1})
    return text_segments_text(await codex_main.handle(request, context))


def test_codex_manifest_restricts_every_command_to_admins():
    member = PluginPrincipal(kind="user", user_id=1, is_private=True)
    commands = shipped_commands("codex", codex_main.handle)
    assert commands and all(
        command_access(spec.catalog, member) == "bot_admin" for spec in commands
    )


async def test_create_session_rejects_cwd_outside_allowed_roots(context, tmp_path):
    outside = tmp_path.parent / "outside-codex-test"
    outside.mkdir(exist_ok=True)

    result = await codex_main.handle(
        PluginRequest(
            command="codex", args=f"create aaa cwd:{outside.as_posix()}", event={"user_id": 1}
        ),
        context,
    )

    assert "不在允许范围" in str(result)


def test_enqueue_history_failure_leaves_no_orphan_job(context, fake_codex):
    async def exercise():
        manager = await get_manager(context)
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
        assert not manager.queues.get("aaa")
        assert manager.running == {}
        assert manager.workers == {}

        history_path.rmdir()
        saved_path.rename(history_path)
        await manager.enqueue("aaa", "second", user_id=1, group_id=None, context=context)
        await wait_manager_idle(manager)

    run_with_subprocess_loop(exercise)
    assert [call.task for call in fake_codex.calls()] == ["second"]


def test_private_job_result_stays_private_when_session_created_in_group(context, fake_codex):
    fake_codex.reply("private reply")

    async def exercise():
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
        await wait_manager_idle(await get_manager(context))

    run_with_subprocess_loop(exercise)
    assert context.send_action.await_count == 1
    action = context.send_action.await_args.args[0]
    assert (action.kind, action.target.kind) == ("send_message", "private")
    assert action.target.user_id == "1"
    assert action.target.group_id is None
    assert "private reply" in str(message_parts(action))


def test_labels_execute_in_parallel_and_respect_each_queue_limit(tmp_path, fake_codex):
    context = codex_context(tmp_path, per_session_queue_limit=1)

    async def exercise():
        manager = await get_manager(context)
        for label in ("aaa", "bbb"):
            await manager.create_session(label, None, user_id=1, group_id=2)
            await manager.enqueue(label, f"block {label}", user_id=1, group_id=2, context=context)
        await wait_until(lambda: len(fake_codex.calls()) == 2, timeout=15)
        await manager.enqueue("aaa", "second", user_id=1, group_id=2, context=context)
        refused = await manager.enqueue("aaa", "overflow", user_id=1, group_id=2, context=context)
        assert refused.state == "error" and len(fake_codex.calls()) == 2
        fake_codex.release()
        await wait_manager_idle(manager)

    run_with_subprocess_loop(exercise)
    tasks = [call.task for call in fake_codex.calls()]
    assert sorted(tasks[:2]) == ["block aaa", "block bbb"] and tasks[2:] == ["second"]
    assert context.send_action.await_count == 3


def test_delivery_failure_does_not_stop_same_label_queue(context, fake_codex):
    context.send_action = AsyncMock(side_effect=[OSError("private delivery detail"), None])

    async def exercise():
        manager = await get_manager(context)
        await manager.create_session("aaa", None, user_id=1, group_id=None)
        await manager.enqueue("aaa", "first", user_id=1, group_id=None, context=context)
        await manager.enqueue("aaa", "second", user_id=1, group_id=None, context=context)
        await wait_manager_idle(manager)

    run_with_subprocess_loop(exercise)
    assert [call.task for call in fake_codex.calls()] == ["first", "second"]
    assert context.send_action.await_count == 2


async def test_cancel_while_waiting_for_global_slot_never_spawns(context, monkeypatch):
    manager = await get_manager(context)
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


def test_cancel_during_spawn_never_sends_prompt(context, tmp_path, monkeypatch):
    marker = tmp_path / "prompt-seen"
    script = (
        "import sys, time\n"
        f"open({str(marker)!r}, 'wb').write(sys.stdin.buffer.read())\n"
        "time.sleep(30)\n"
    )
    real_spawn    = asyncio.create_subprocess_exec
    spawn_started = asyncio.Event()
    allow_spawn   = asyncio.Event()

    async def delayed_spawn(*_args, **kwargs):
        spawn_started.set()
        await asyncio.wait_for(allow_spawn.wait(), timeout=10)
        return await real_spawn(sys.executable, "-c", script, **kwargs)

    async def exercise():
        manager = await get_manager(context)
        await manager.create_session("race", None, user_id=1, group_id=2)
        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)

        await manager.enqueue("race", "side effect", user_id=1, group_id=2, context=context)
        await asyncio.wait_for(spawn_started.wait(), timeout=10)
        job         = manager.running["race"]
        cancel_task = asyncio.create_task(manager.cancel("race", job.job_id))
        await asyncio.sleep(0)
        assert cancel_task.done() is False

        allow_spawn.set()
        response = await asyncio.wait_for(cancel_task, timeout=10)
        await wait_manager_idle(manager)

        assert response.state == "completed"
        assert not marker.exists()
        assert job.status == "cancelled"
        assert job.result is not None and job.result.cancelled is True
        assert job.finished_event.is_set()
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

    run_with_subprocess_loop(exercise)


def test_command_and_agent_return_images_to_their_own_callers(context, fake_codex):
    fake_codex.reply("成图", image="chart.png")

    async def exercise():
        manager = await get_manager(context)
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

    run_with_subprocess_loop(exercise)


@pytest.mark.parametrize("primary_has_session", [False, True])
def test_linked_account_hands_over_its_agent_session(
    context, tmp_path, fake_codex, primary_has_session
):
    from functools import partial

    from core.runtime.identity import IdentityRegistry
    from core.sdk.address import owner_scope

    async def exercise():
        manager = await get_manager(context)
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
        threads = {call.task: call.thread for call in fake_codex.calls()}
        kept    = primary if primary_has_session else alias
        assert manager.sessions[primary].thread_id == threads[f"任务 {kept}"]
        await codex_main.forget(private_scope(1), context)
        left = [path.name for path in context.data_dir.rglob("*") if "agent-" in path.name]
        assert left == [] and manager.sessions == {}

    run_with_subprocess_loop(exercise)


@pytest.mark.parametrize("stop", ["timeout", "cancel"])
def test_agent_interruption_releases_the_session(context, fake_codex, stop):
    context.principal = PluginPrincipal(kind="user", user_id=1, is_private=True)
    request = {
        "prompt"         : "block",
        "timeout_seconds": 0.2 if stop == "timeout" else 30,
    }

    # 打断要结束进程树并让会话空出来；等到运行超时（30 秒）才结束就算失败
    async def exercise():
        manager = await get_manager(context)
        waiter  = await codex_main.agent_task_service(request, context)
        if stop == "timeout":
            result = await asyncio.wait_for(waiter, 15)
            assert result["timed_out"] and result["status"] == "timeout"
        else:
            await wait_until(lambda: bool(fake_codex.calls()), timeout=15)
            waiter.cancel()
            await asyncio.wait({waiter}, timeout=15)
            assert waiter.cancelled()
        await wait_manager_idle(manager)
        assert all(process.returncode is not None for process in fake_codex.launched)
        resumed = await codex_main.agent_task_service(
            {"prompt": "继续", "timeout_seconds": 30}, context
        )
        assert (await resumed)["status"] == "done"

    run_with_subprocess_loop(exercise)
    context.send_action.assert_not_awaited()


@pytest.mark.parametrize("sandbox", ["workspace-write", "danger-full-access"])
def test_agent_task_starts_only_where_codex_can_work(tmp_path, fake_codex, sandbox):
    context = codex_context(tmp_path, sandbox=sandbox)
    context.principal = PluginPrincipal(kind="user", user_id=1, is_private=True)
    project, other = tmp_path / "project", tmp_path / "other"
    (project / "src").mkdir(parents=True)
    other.mkdir()

    async def run(cwd: Path) -> dict:
        request = {"prompt": "修", "cwd": str(cwd), "timeout_seconds": 30}
        return await (await codex_main.agent_task_service(request, context))

    async def exercise():
        # 会话的工作目录在第一次任务时定下，之后指到它里面的目录照常执行
        assert (await run(project))["status"] == "done"
        assert (await run(project / "src"))["status"] == "done"
        # 允许范围之外的目录不启动 Codex
        assert (await run(tmp_path.parent))["status"] == "error"
        assert len(fake_codex.calls()) == 2
        # 沙盒只让写会话工作目录时，指到别处的任务不启动，回报里有会话的工作目录；不限制写入时照常执行
        elsewhere = await run(other)
        if sandbox == "workspace-write":
            assert elsewhere["status"] == "error" and str(project) in elsewhere["error"]
        else:
            assert elsewhere["status"] == "done"
        await wait_manager_idle(await get_manager(context))

    run_with_subprocess_loop(exercise)
    started_in = [call.args[call.args.index("-C") + 1] for call in fake_codex.calls()]
    assert started_in == [str(project)] * (2 if sandbox == "workspace-write" else 3)


def test_queue_controls_and_restart_recover_sessions(tmp_path, fake_codex):
    context = codex_context(tmp_path)

    async def exercise():
        manager = await get_manager(context)
        assert "还没有" in await _command(context, "list")
        await _command(context, "create desk")
        for prompt in ("block first", "second", "third"):
            await _command(context, "desk " + prompt)
        await wait_until(lambda: bool(fake_codex.calls()), timeout=15)
        assert "排队 2" in await _command(context, "list")
        assert "运行中: #1" in await _command(context, "status desk")
        assert "已移除排队任务" in await _command(context, "cancel desk 2")
        assert "1 个" in await _command(context, "clear desk")
        assert "没有找到任务" in await _command(context, "cancel desk 2")
        assert "有任务运行中" in await _command(context, "delete desk")
        fake_codex.release()
        await wait_manager_idle(manager)
        assert [call.task for call in fake_codex.calls()] == ["block first"]
        assert "已有上下文" in await _command(context, "list")
        await codex_main.shutdown(context)

        # 重启后用存下来的记录续接原来的上下文。
        state = json.loads(manager.sessions_path.read_text(encoding="utf-8"))
        state["sessions"]["outside"] = {
            **state["sessions"]["desk"],
            "label": "outside",
            "cwd"  : str(tmp_path.parent),
        }
        manager.sessions_path.write_text(json.dumps(state), encoding="utf-8")
        restored = await get_manager(context)
        # 工作目录不在允许范围里的会话照样保留，执行时才拒绝。
        assert "outside" in await _command(context, "list")
        await _command(context, "outside continue")
        await wait_manager_idle(restored)
        assert "工作目录不可用" in str(context.send_action.await_args)
        await _command(context, "desk continue")
        await wait_manager_idle(restored)
        first, last = fake_codex.calls()
        assert (last.task, last.resumed) == ("continue", first.thread)
        assert "历史已归档" in await _command(context, "delete desk")
        await _command(context, "delete outside")
        assert "还没有" in await _command(context, "status")

    run_with_subprocess_loop(exercise)


def test_retention_reclaims_finished_files_and_preserves_active_work(tmp_path, fake_codex):
    import os

    context = codex_context(
        tmp_path, artifact_retention_days=1, session_ttl_days=1, protected_sessions=["saved"]
    )

    async def exercise():
        manager = await get_manager(context)
        for label in ("saved", "working", "expired"):
            await manager.create_session(label, None, user_id=1, group_id=None)
        await manager.enqueue("working", "block", user_id=1, group_id=None, context=context)
        await wait_until(lambda: bool(fake_codex.calls()), timeout=15)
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
        fake_codex.release()
        await wait_manager_idle(manager)
        await manager.maintenance()
        assert not output.exists()
        assert (await manager.status("working")).startswith("working cwd=")

    run_with_subprocess_loop(exercise)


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
