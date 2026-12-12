"""后台作业、会话代际和清理。"""

from __future__ import annotations

import asyncio
import json
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest

from core.sdk.message import PluginRequest
from core.sdk.session import Session
from plugins.qingssh import main as qingssh_main
from plugins.qingssh import session_handlers as ssh_session_handlers
from plugins.qingssh import ssh_manager as ssh_manager_module
from plugins.qingssh.config import SessionKeys
from tests.helpers.asyncio_tools import wait_until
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
from tests.helpers.settings_snapshot import settings_context, with_settings_reader


@pytest.mark.parametrize(
    "command",
    [
        "export OPENAI_API_KEY=sk-history-canary",
        "curl -H 'Authorization: Bearer history-canary' https://example.test",
        "deploy --token history-canary",
    ],
)
async def test_sensitive_commands_are_not_retained_in_session_history(command: str, tmp_path):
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
            command, context, session, cast(Any, manager)
        )

        assert session.get(SessionKeys.HISTORY) == []
    finally:
        manager.release.set()
        await ssh_session_handlers.shutdown_tasks()


async def test_existing_sensitive_history_is_scrubbed_before_display_or_replay():
    await ssh_session_handlers.shutdown_tasks()
    manager                  = Mock()
    context                  = with_settings_reader(Mock())
    context.current_user_id  = 10001
    context.current_group_id = 50001
    context.end_session      = AsyncMock()
    session                  = connected_session()
    session.set(SessionKeys.HISTORY, ["export GITHUB_TOKEN=legacy-history-canary", "git status"])

    history_result = await ssh_session_handlers._handle_connected_session(
        "历史", context, session, cast(Any, manager)
    )

    assert "git status" in history_result[0]["data"]["text"]
    assert "legacy-history-canary" not in history_result[0]["data"]["text"]
    assert session.get(SessionKeys.HISTORY) == ["git status"]


async def test_background_waits_for_parent_commit_before_opening_ssh(tmp_path):
    context = await connected_context()
    output  = "BEGIN" + "测" * 12000 + "END"
    manager = CommandGateManager(tmp_path, output=output)

    async def parent(working: Session) -> None:
        await ssh_session_handlers._handle_connected_session(
            "hostname", context, working, cast(Any, manager)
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


@pytest.mark.parametrize("cancel", [False, True])
async def test_uncommitted_session_never_starts_ssh(tmp_path, cancel: bool):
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


async def test_old_job_cannot_overwrite_new_generation_or_unregister_it(tmp_path):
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


async def test_shutdown_cancels_all_jobs_and_restores_owned_session(tmp_path):
    context = await connected_context()
    manager = CommandGateManager(tmp_path)

    await context.run_parent(command_parent("sleep 60", context, manager))
    await asyncio.wait_for(manager.started.wait(), timeout=1)
    await ssh_session_handlers.shutdown_tasks()

    assert (await context.get_session()).get(SessionKeys.STATE) == "connected"
    assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None


async def test_repeated_worker_cancellation_cannot_interrupt_final_session_cas(tmp_path):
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
    key = ssh_session_handlers._session_job_key(context)
    job = ssh_session_handlers._COMMAND_JOBS[key]

    try:
        job.task.cancel()
        await asyncio.wait_for(cleanup_entered.wait(), timeout=1)
        job.task.cancel()
        await asyncio.sleep(0)
        assert not job.task.done()

        allow_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await job.task

        assert (await context.get_session()).get(SessionKeys.STATE) == "connected"
        assert (await context.get_session()).get(SessionKeys.CURRENT_TASK) is None
    finally:
        allow_cleanup.set()
        manager.release.set()
        await ssh_session_handlers.shutdown_tasks()


@pytest.mark.parametrize("termination", ["rollback", "cancel"])
async def test_close_parent_failure_does_not_deadlock_or_leave_executing_session(
    tmp_path, termination: str
):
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

    client.close.side_effect = disconnect
    manager = ssh_manager_module.SSHManager(tmp_path)
    manager.connections[manager.build_connection_key("10001", "50001", "srv1")] = client
    context.state = {"ssh_manager": manager}
    context.data_dir = tmp_path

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
    job = ssh_session_handlers._COMMAND_JOBS[ssh_session_handlers._session_job_key(context)]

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


async def test_stop_reply_does_not_claim_remote_exit_when_only_local_cleanup_succeeded():
    class UnknownStopManager:
        def is_connected(self, *_args):
            return True

        async def stop_command(self, *_args):
            return ssh_manager_module.CommandTerminationResult(
                found=True, local_cleaned=True, remote_confirmed=False, error="missing remote PID"
            )

    context = with_settings_reader(Mock(current_user_id=10001, current_group_id=50001))
    context.end_session = AsyncMock()
    session = ssh_session({SessionKeys.STATE: "executing", SessionKeys.SERVER_NAME: "srv1"})

    job = ssh_session_handlers._CommandJob(
        ssh_session_handlers._session_job_key(context),
        "srv1",
        "job",
        asyncio.create_task(asyncio.Event().wait()),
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
        "other-srv", {}, context, cast(Any, manager)
    )

    manager.disconnect.assert_called_once_with("10001", "50001", "other-srv")
    context.end_session.assert_not_awaited()
    assert "other-srv" in segments[0]["data"]["text"]


async def test_qingssh_interactive_connect_refuses_the_agent_command_runner():
    """交互连接按“用户 + 会话 + 服务器”登记，替 agent 连接会顶掉本人正在用的同名连接。"""

    from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY
    from plugins.qingssh import handlers as handlers_module

    context = with_settings_reader(Mock(current_user_id=10001, current_group_id=50001))
    context.get_session = AsyncMock(return_value=None)
    manager = Mock()

    result = await handlers_module.handle_ssh_main(
        "srv", {COMMAND_RUNNER_EVENT_KEY: "xiaoqing_agent"}, context, manager
    )

    assert "ssh_run" in result[0]["data"]["text"]
    manager.connect.assert_not_called()


_SERVERS = {
    "lab": {
        "host"        : "10.0.0.5",
        "port"        : 22,
        "username"    : "astro",
        "password_ref": "secret-ref-should-not-leak",
    },
    "edge": {"host": "edge.example", "port": 2222, "username": "ops", "proxyjump": "bastion"},
}


class _FakeRemote:
    """把 ``paramiko.SSHClient`` 换成替身，并记录创建出来的客户端、通道和远端收到的命令。"""

    def __init__(
        self, monkeypatch: pytest.MonkeyPatch, *, output: bytes = b"", hang: bool = False
    ) -> None:
        self.output     = output
        self.hang       = hang
        self.on_connect = lambda: None
        self.clients    = []
        self.channels   = []
        self.commands   = []
        monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", self.connect)

    def connect(self):
        client = Mock()
        channel = remote_channel(b"__XQ_PID__4242\n" + self.output, finished=not self.hang)
        client.connect.side_effect = lambda **kwargs: self.on_connect()
        client.get_transport.return_value.open_session.return_value = channel

        def signal(command):
            self.commands.append(command)
            channel.status_event.set()

        client.exec_command.side_effect = signal
        self.clients.append(client)
        self.channels.append(channel)
        return client


async def _ready_manager(tmp_path) -> ssh_manager_module.SSHManager:
    (tmp_path / "servers.json").write_text(json.dumps(_SERVERS), encoding="utf-8")
    manager = ssh_manager_module.SSHManager(tmp_path)
    await manager.initialize()
    return manager


def _command_is_running(manager: ssh_manager_module.SSHManager) -> bool:
    """远端命令已经启动且 PID 标记已被读到（终止时会向远端发 kill）。"""

    return any(
        isinstance(active, dict) and active["remote_pid"]
        for active in manager.active_channels.values()
    )


async def test_service_command_uses_a_private_connection_and_always_disconnects(
    monkeypatch, tmp_path
):
    remote = _FakeRemote(monkeypatch, output=b"line 1\nline 2\n")
    manager = await _ready_manager(tmp_path)
    seen    = {}
    remote.on_connect = lambda: seen.update(keys=set(manager.service_connection_keys))

    result = await manager.run_service_command("lab", "uptime", timeout=12.5)

    assert result == {
        "ok"       : True,
        "exit_code": 0,
        "output"   : "line 1\nline 2\n",
        "truncated": False,
        "timed_out": False,
    }
    (key,) = seen["keys"]
    owner, group_id, name = manager.parse_connection_key(key)
    assert owner.startswith("agent-") and ":" not in owner
    assert (group_id, name) == (None, "lab")
    (client,) = remote.clients
    client.close.assert_called_once()
    assert manager.connections == {}
    assert manager.service_connection_keys == set()


async def test_service_command_truncates_output_and_reports_timeout(monkeypatch, tmp_path):
    remote = _FakeRemote(monkeypatch, output=b"a" * 30 + b"b" * 30, hang=True)
    manager = await _ready_manager(tmp_path)

    result = await manager.run_service_command("lab", "yes", timeout=0.2, max_output_chars=40)

    assert result["output"] == "a" * 30 + "b" * 10
    assert result["truncated"] is True
    assert result["timed_out"] is True
    assert result["ok"] is False
    # 超时后向远端进程组发出终止信号，并关掉本地通道和连接。
    assert any(command.startswith("kill -TERM -- -4242") for command in remote.commands)
    assert remote.channels[0].closed is True
    remote.clients[0].close.assert_called_once()


async def test_service_command_cancellation_still_disconnects(monkeypatch, tmp_path):
    remote = _FakeRemote(monkeypatch, hang=True)
    manager = await _ready_manager(tmp_path)

    running = asyncio.create_task(manager.run_service_command("lab", "sleep 99", timeout=60))
    await wait_until(lambda: _command_is_running(manager))
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running

    assert remote.channels[0].closed is True
    remote.clients[0].close.assert_called_once()
    assert manager.connections == {}
    assert manager.service_connection_keys == set()


async def test_agent_command_service_lists_summaries_and_runs(monkeypatch, tmp_path):
    remote = _FakeRemote(monkeypatch, output=b"up")
    manager = await _ready_manager(tmp_path)
    context = settings_context(state={"ssh_manager": manager}, data_dir=tmp_path)

    servers = await qingssh_main.agent_command_service({"op": "list"}, context)
    assert servers == [
        {"name": "edge", "host": "edge.example", "port": 2222, "username": "ops", "via_jump": True},
        {"name": "lab", "host": "10.0.0.5", "port": 22, "username": "astro", "via_jump": False},
    ]
    assert "secret-ref" not in repr(servers)

    missing = await qingssh_main.agent_command_service(
        {"op": "run", "server": "nope", "command": "ls", "timeout_seconds": 5}, context
    )
    assert missing["ok"] is False and "edge, lab" in missing["output"]
    assert remote.clients == []

    # 执行只在插件通道里启动；返回的 Task 由 Core 在通道外等待，其他 /ssh 请求不被挡住。
    pending = await qingssh_main.agent_command_service(
        {"op": "run", "server": "lab", "command": "uptime", "timeout_seconds": 7}, context
    )
    assert isinstance(pending, asyncio.Task)
    result = await pending
    assert result["ok"] is True
    assert result["output"] == "up"

    # 请求里的超时秒数生效：远端一直不退出时按它超时。
    remote.hang = True
    pending     = await qingssh_main.agent_command_service(
        {"op": "run", "server": "lab", "command": "sleep 99", "timeout_seconds": 0.2}, context
    )
    assert (await pending)["timed_out"] is True

    with pytest.raises(ValueError):
        await qingssh_main.agent_command_service({"op": "drop"}, context)


@pytest.fixture(autouse=True)
async def isolate_command_jobs():
    await ssh_session_handlers.shutdown_tasks()
    yield
    await ssh_session_handlers.shutdown_tasks()
