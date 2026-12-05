"""QingSSH 给 xiaoqing_agent 的一次性命令入口：独立连接、执行完即断开、不被孤儿清理误杀。"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from plugins.qingssh import main as qingssh_main
from plugins.qingssh import ssh_manager as ssh_manager_module
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.qingssh_test_support import remote_channel
from tests.helpers.settings_snapshot import with_settings_reader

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
        self,
        monkeypatch: pytest.MonkeyPatch,
        *,
        output: bytes = b"",
        hang: bool    = False,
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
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


@pytest.mark.asyncio
async def test_agent_command_service_lists_summaries_and_runs(monkeypatch, tmp_path):
    remote = _FakeRemote(monkeypatch, output=b"up")
    manager = await _ready_manager(tmp_path)
    context = with_settings_reader(
        SimpleNamespace(state={"ssh_manager": manager}, data_dir=tmp_path)
    )

    servers = await qingssh_main.agent_command_service({"op": "list"}, context)
    assert servers == [
        {"name": "edge", "host": "edge.example", "port": 2222, "username": "ops", "via_jump": True},
        {"name": "lab", "host": "10.0.0.5", "port": 22, "username": "astro", "via_jump": False},
    ]
    assert "secret-ref" not in repr(servers)

    missing = await qingssh_main.agent_command_service(
        {"op": "run", "server": "nope", "command": "ls", "timeout_seconds": 5},
        context,
    )
    assert missing["ok"] is False and "edge, lab" in missing["output"]
    assert remote.clients == []

    # 执行只在插件通道里启动；返回的 Task 由 Core 在通道外等待，其他 /ssh 请求不被挡住。
    pending = await qingssh_main.agent_command_service(
        {"op": "run", "server": "lab", "command": "uptime", "timeout_seconds": 7},
        context,
    )
    assert isinstance(pending, asyncio.Task)
    result = await pending
    assert result["ok"] is True
    assert result["output"] == "up"

    # 请求里的超时秒数生效：远端一直不退出时按它超时。
    remote.hang = True
    pending     = await qingssh_main.agent_command_service(
        {"op": "run", "server": "lab", "command": "sleep 99", "timeout_seconds": 0.2},
        context,
    )
    assert (await pending)["timed_out"] is True

    with pytest.raises(ValueError):
        await qingssh_main.agent_command_service({"op": "drop"}, context)
