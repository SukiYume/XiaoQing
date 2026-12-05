"""后台作业、会话代际和清理。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest

from core.message import PluginRequest
from core.session import Session
from plugins.qingssh import main as qingssh_main
from plugins.qingssh import session_handlers as ssh_session_handlers
from plugins.qingssh import ssh_manager as ssh_manager_module
from plugins.qingssh.config import SessionKeys
from tests.helpers.asyncio_tools import wait_until as wait_for
from tests.helpers.qingssh_test_support import (
    CommandGateManager,
    command_parent,
    connected_context,
    connected_session,
    remote_channel,
    ssh_session,
)
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.settings_snapshot import with_settings_reader


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command",
    [
        "export OPENAI_API_KEY=sk-history-canary",
        "curl -H 'Authorization: Bearer history-canary' https://example.test",
        "deploy --token history-canary",
    ],
)
async def test_sensitive_commands_are_not_retained_in_session_history(
    command: str,
    tmp_path,
) -> None:
    await ssh_session_handlers.shutdown_tasks()
    manager                  = CommandGateManager(tmp_path)
    context                  = with_settings_reader(Mock())
    context.current_user_id  = 10001
    context.current_group_id = 50001
    context.send_action      = AsyncMock()
    context.end_session      = AsyncMock()
    context.config           = {}
    context.request_id       = "sensitive-history-test"
    session                  = connected_session()

    async def update_session(callback):
        return callback(session)

    context.update_session = update_session
    try:
        await ssh_session_handlers._handle_connected_session(
            command,
            context,
            session,
            cast(Any, manager),
        )

        assert session.get(SessionKeys.HISTORY) == []
    finally:
        manager.release.set()
        await ssh_session_handlers.shutdown_tasks()


@pytest.mark.asyncio
async def test_existing_sensitive_history_is_scrubbed_before_display_or_replay() -> None:
    await ssh_session_handlers.shutdown_tasks()
    manager                  = Mock()
    context                  = with_settings_reader(Mock())
    context.current_user_id  = 10001
    context.current_group_id = 50001
    context.end_session      = AsyncMock()
    session                  = connected_session()
    session.set(
        SessionKeys.HISTORY,
        [
            "export GITHUB_TOKEN=legacy-history-canary",
            "git status",
        ],
    )

    history_result = await ssh_session_handlers._handle_connected_session(
        "历史",
        context,
        session,
        cast(Any, manager),
    )

    assert "git status" in history_result[0]["data"]["text"]
    assert "legacy-history-canary" not in history_result[0]["data"]["text"]
    assert session.get(SessionKeys.HISTORY) == ["git status"]


@pytest.mark.asyncio
async def test_background_waits_for_parent_commit_before_opening_ssh(tmp_path: Path) -> None:
    await ssh_session_handlers.shutdown_tasks()
    context = await connected_context()
    output  = "BEGIN" + "测" * 12000 + "END"
    manager = CommandGateManager(tmp_path, output=output)

    async def parent(working: Session) -> None:
        await ssh_session_handlers._handle_connected_session(
            "hostname",
            context,
            working,
            cast(Any, manager),
        )
        await asyncio.sleep(0)
        assert manager.calls == []

    try:
        await context.run_parent(parent)
        await asyncio.wait_for(manager.started.wait(), timeout=1)
        assert len(manager.calls) == 1
        (job,) = ssh_session_handlers._COMMAND_JOBS.values()
        manager.release.set()
        await asyncio.wait_for(job.task, timeout=10)
        assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None
        # 一个已提交作业的长输出在聊天中有界，合成原文保存在隔离的临时目录。
        archives = list(tmp_path.rglob("ssh-output-*.txt"))
        assert len(archives) == 1
        assert archives[0].read_text(encoding="utf-8").strip() == output
        messages = str(context.actions)
        assert archives[0].name in messages
        assert output not in messages
    finally:
        manager.release.set()
        await ssh_session_handlers.shutdown_tasks()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [False, True])
async def test_uncommitted_session_never_starts_ssh(tmp_path: Path, cancel: bool) -> None:
    context = await connected_context()
    manager = CommandGateManager(tmp_path)
    entered = asyncio.Event()

    async def parent(working: Session) -> None:
        await command_parent("hostname", context, manager)(working)
        entered.set()
        if cancel:
            await asyncio.Event().wait()
        raise RuntimeError("rollback")

    transaction = asyncio.create_task(context.run_parent(parent))
    await asyncio.wait_for(entered.wait(), timeout=1)
    if cancel:
        transaction.cancel()
    with pytest.raises(asyncio.CancelledError if cancel else RuntimeError):
        await transaction
    await wait_for(lambda: not ssh_session_handlers._COMMAND_JOBS)
    assert not manager.calls and not context.actions
    assert (await context.get_session()).get(SessionKeys.STATE) == "connected"
    assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None


@pytest.mark.asyncio
async def test_old_job_cannot_overwrite_new_generation_or_unregister_it(tmp_path: Path) -> None:
    await ssh_session_handlers.shutdown_tasks()
    context = await connected_context()
    manager = CommandGateManager(tmp_path, output="__XQ_CWD__/old/cwd\n")

    await context.run_parent(command_parent("cd /old/cwd", context, manager))
    await asyncio.wait_for(manager.started.wait(), timeout=1)
    old_job_id = (await context.get_session()).get(SessionKeys.CURRENT_TASK)
    assert isinstance(old_job_id, str)

    new_job_id = "f" * 32

    def install_new_generation(current: Session) -> None:
        current.set(SessionKeys.CURRENT_TASK, new_job_id)
        current.set(SessionKeys.CWD, "/new/cwd")
        current.set(SessionKeys.STATE, "executing")

    await context.update_session(install_new_generation)
    await qingssh_main.close_session(
        PluginRequest(active_session=await context.get_session()), context
    )
    assert not manager.close_operations
    manager.release.set()
    await wait_for(lambda: not ssh_session_handlers._COMMAND_JOBS)
    assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) == new_job_id
    assert (await context.get_session()).get(SessionKeys.STATE) == "executing"
    assert (await context.get_session()).get(SessionKeys.CWD) == "/new/cwd"
    assert not context.actions
    await qingssh_main.close_session(
        PluginRequest(active_session=await context.get_session()), context
    )
    assert not manager.close_operations


@pytest.mark.asyncio
async def test_shutdown_cancels_all_jobs_and_restores_owned_session(tmp_path: Path) -> None:
    await ssh_session_handlers.shutdown_tasks()
    context = await connected_context()
    manager = CommandGateManager(tmp_path)

    await context.run_parent(command_parent("sleep 60", context, manager))
    await asyncio.wait_for(manager.started.wait(), timeout=1)
    await ssh_session_handlers.shutdown_tasks()

    assert (await context.get_session()).get(SessionKeys.STATE) == "connected"
    assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None
    assert ssh_session_handlers._COMMAND_JOBS == {}


@pytest.mark.asyncio
async def test_repeated_worker_cancellation_cannot_interrupt_final_session_cas(
    tmp_path: Path,
) -> None:
    await ssh_session_handlers.shutdown_tasks()
    context         = await connected_context()
    manager         = CommandGateManager(tmp_path)
    real_update     = context.update_session
    cleanup_entered = asyncio.Event()
    allow_cleanup   = asyncio.Event()
    update_calls    = 0

    async def gated_update(callback: Any) -> Any:
        nonlocal update_calls
        update_calls += 1
        if update_calls == 2:
            cleanup_entered.set()
            await allow_cleanup.wait()
        return await real_update(callback)

    context.update_session = gated_update

    await context.run_parent(command_parent("sleep 60", context, manager))
    await asyncio.wait_for(manager.started.wait(), timeout=1)
    key = (context.current_user_id, context.current_group_id)
    job = ssh_session_handlers._COMMAND_JOBS[key]

    try:
        job.task.cancel()
        await asyncio.wait_for(cleanup_entered.wait(), timeout=1)
        job.task.cancel()
        await asyncio.sleep(0)
        assert not job.task.done()
        assert ssh_session_handlers._COMMAND_JOBS.get(key) is job

        allow_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await job.task

        assert (await context.get_session()).get(SessionKeys.STATE) == "connected"
        assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None
        assert key not in ssh_session_handlers._COMMAND_JOBS
    finally:
        allow_cleanup.set()
        manager.release.set()
        await ssh_session_handlers.shutdown_tasks()


@pytest.mark.parametrize("termination", ["rollback", "cancel"])
@pytest.mark.asyncio
async def test_close_parent_failure_does_not_deadlock_or_leave_executing_session(
    tmp_path: Path,
    termination: str,
) -> None:
    await ssh_session_handlers.shutdown_tasks()
    context = await connected_context()
    events = []
    channel = remote_channel(b"__XQ_PID__4242\n")
    client = Mock()
    client.get_transport.return_value.open_session.return_value = channel
    channel.close = Mock(wraps=channel.close)

    def signal(command):
        assert command.startswith("kill")
        events.append("kill")
        channel.status_event.set()

    client.exec_command.side_effect = signal

    def disconnect():
        assert channel.closed
        events.append("client.close")

    client.close.side_effect                = disconnect
    manager                                 = ssh_manager_module.SSHManager(tmp_path)
    manager.connections["10001:50001:srv1"] = client
    context.state                           = {"ssh_manager": manager}
    context.data_dir                        = tmp_path

    await context.run_parent(command_parent("sleep 60", context, manager))
    for _ in range(500):
        if any(
            isinstance(active, dict) and active["remote_pid"]
            for active in manager.active_channels.values()
        ):
            break
        await asyncio.sleep(0.01)
    else:
        raise AssertionError("remote command did not start")
    close_returned = asyncio.Event()
    job = ssh_session_handlers._COMMAND_JOBS[(context.current_user_id, context.current_group_id)]

    async def close_then_fail(working: Session) -> None:
        await qingssh_main.close_session(PluginRequest(active_session=working), context)
        close_returned.set()
        if termination == "rollback":
            raise RuntimeError("rollback close")
        await asyncio.Event().wait()

    transaction = asyncio.create_task(context.run_parent(close_then_fail))
    try:
        await asyncio.wait_for(close_returned.wait(), timeout=1)
        if termination == "cancel":
            transaction.cancel()
            with pytest.raises(asyncio.CancelledError):
                await transaction
        else:
            with pytest.raises(RuntimeError, match="rollback close"):
                await transaction

        await asyncio.wait_for(asyncio.gather(job.task, return_exceptions=True), timeout=1)
        assert (await context.get_session()).get(SessionKeys.STATE) == "connected"
        assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None
        assert not ssh_session_handlers._COMMAND_JOBS
        # 先终止远端命令并关掉通道，再断开这个会话的连接。
        assert manager.connections == {}
        assert events[0] == "kill"
        channel.close.assert_called_once()
        assert events.count("client.close") == 1
    finally:
        if not transaction.done():
            transaction.cancel()
            await asyncio.gather(transaction, return_exceptions=True)
        await ssh_session_handlers.shutdown_tasks()


@pytest.mark.asyncio
async def test_stop_reply_does_not_claim_remote_exit_when_only_local_cleanup_succeeded():
    class UnknownStopManager:
        def is_connected(self, *_args):
            return True

        async def stop_command(self, *_args):
            return ssh_manager_module.CommandTerminationResult(
                found            = True,
                local_cleaned    = True,
                remote_confirmed = False,
                error            = "missing remote PID",
            )

    context = with_settings_reader(Mock(current_user_id=10001, current_group_id=50001))
    context.end_session = AsyncMock()
    session             = ssh_session(
        {
            SessionKeys.STATE      : "executing",
            SessionKeys.SERVER_NAME: "srv1",
        }
    )

    job = ssh_session_handlers._CommandJob(
        (10001, 50001), "srv1", "job", asyncio.create_task(asyncio.Event().wait())
    )
    ssh_session_handlers._register_job(job)
    try:
        refused = await ssh_session_handlers._handle_connected_session(
            "停止", context, session, cast(Any, UnknownStopManager())
        )
        assert "当前会话" in refused[0]["data"]["text"]
        session.set(SessionKeys.CURRENT_TASK, job.job_id)
        result = await ssh_session_handlers._handle_connected_session(
            "停止", context, session, cast(Any, UnknownStopManager())
        )
    finally:
        await ssh_session_handlers.shutdown_tasks()

    text = result[0]["data"]["text"]
    assert "远端进程状态未知" in text
    assert "已确认停止" not in text


@pytest.mark.asyncio
async def test_qingssh_disconnect_respects_explicit_target_without_ending_current_session():
    manager                         = Mock()
    manager.stop_command            = AsyncMock()
    manager.disconnect.return_value = True
    context                         = with_settings_reader(Mock())
    context.current_user_id         = 10001
    context.current_group_id        = 50001
    context.end_session             = AsyncMock()
    context.get_session             = AsyncMock(
        return_value=ssh_session({SessionKeys.SERVER_NAME: "current-srv"})
    )

    from plugins.qingssh import handlers as handlers_module

    segments = await handlers_module.handle_ssh_disconnect(
        "other-srv",
        {},
        context,
        cast(Any, manager),
    )

    manager.disconnect.assert_called_once_with("10001", "50001", "other-srv")
    context.end_session.assert_not_awaited()
    assert "other-srv" in segments[0]["data"]["text"]


@pytest.mark.asyncio
async def test_qingssh_interactive_connect_refuses_the_agent_command_runner():
    """交互连接按“用户 + 会话 + 服务器”登记，替 agent 连接会顶掉本人正在用的同名连接。"""

    from core.interfaces import COMMAND_RUNNER_EVENT_KEY
    from plugins.qingssh import handlers as handlers_module

    context = with_settings_reader(Mock(current_user_id=10001, current_group_id=50001))
    context.get_session = AsyncMock(return_value=None)
    manager = Mock()

    result = await handlers_module.handle_ssh_main(
        "srv", {COMMAND_RUNNER_EVENT_KEY: "xiaoqing_agent"}, context, manager
    )

    assert "ssh_run" in result[0]["data"]["text"]
    manager.connect.assert_not_called()
