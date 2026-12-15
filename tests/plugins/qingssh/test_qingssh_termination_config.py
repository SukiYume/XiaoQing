"""远程终止、配置事务和文件清理。"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core.sdk.public_errors import PUBLIC_ERROR_PREFIX
from plugins.qingssh import ssh_manager as ssh_manager_module
from tests.helpers import group_scope, private_scope
from tests.helpers.filesystem_faults import fail_replace_onto
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.qingssh_test_support import remote_channel
from tests.helpers.settings_snapshot import settings_context, with_settings_reader


async def test_remote_stop_uses_control_channel_and_process_group(tmp_path):
    manager = ssh_manager_module.SSHManager(tmp_path, settings_context())
    key     = manager.build_connection_key("1", "2", "srv")
    channel = remote_channel(finished=True)
    client                       = Mock()
    manager.connections[key]     = cast(Any, client)
    manager.active_channels[key] = {"channel": channel, "remote_pid": 321}

    termination = await manager.stop_command("1", "2", "srv")

    assert termination.remote_confirmed is True
    assert termination.local_cleaned is True
    client.exec_command.assert_called_once_with("kill -TERM -- -321 2>/dev/null || kill -TERM 321")
    assert channel.closed is True
    assert key not in manager.active_channels


async def test_remote_stop_without_client_reports_unknown_but_cleans_local_state(tmp_path):
    manager                      = ssh_manager_module.SSHManager(tmp_path, settings_context())
    key                          = manager.build_connection_key("1", "2", "srv")
    channel                      = remote_channel()
    manager.active_channels[key] = {"channel": channel, "remote_pid": 321}

    termination = await manager.stop_command("1", "2", "srv")

    assert termination.local_cleaned is True
    assert termination.remote_unknown is True
    assert channel.closed is True
    assert key not in manager.active_channels


async def test_concurrent_stops_wait_for_one_termination(tmp_path):
    """后到的停止要等先到的做完才返回；调用方随后断开连接，不能抢在终止信号前面。"""

    manager = ssh_manager_module.SSHManager(tmp_path, settings_context())
    key = manager.build_connection_key("1", "2", "srv")
    channel = Mock()
    channel.exit_status_ready.return_value = True
    started, release = threading.Event(), threading.Event()

    def signal(_command):
        started.set()
        assert release.wait(10)

    client                          = Mock()
    client.exec_command.side_effect = signal
    manager.connections[key]        = client
    manager.active_channels[key]    = {"channel": channel, "remote_pid": 321}
    first                           = asyncio.create_task(manager.stop_command("1", "2", "srv"))
    assert await asyncio.to_thread(started.wait, 10)
    second = asyncio.create_task(manager.stop_command("1", "2", "srv"))
    await asyncio.wait({second}, timeout=0.05)
    assert not second.done()
    release.set()
    results = await asyncio.gather(first, second)
    assert [result.found for result in results] == [True, False]
    assert results[0].remote_confirmed
    channel.close.assert_called_once()
    client.exec_command.assert_called_once()


async def test_cancelled_command_closes_its_channel(tmp_path):
    manager = ssh_manager_module.SSHManager(tmp_path, settings_context())
    key = manager.build_connection_key("1", "2", "srv")
    channel = remote_channel()
    client = Mock()
    client.get_transport.return_value.open_session.return_value = channel
    manager.connections[key] = client
    task = asyncio.create_task(
        manager.execute_command_stream("1", "2", "srv", "sleep 1", AsyncMock())
    )
    async with asyncio.timeout(10):
        while key not in manager.active_channels:
            await asyncio.sleep(0.01)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert channel.closed is True
    assert key not in manager.active_channels


async def test_remove_server_disconnects_every_actor_and_deletes_secret(monkeypatch, tmp_path):
    deleted = []
    context = with_settings_reader(Mock(config={}))
    context.delete_secret = lambda ref: deleted.append(ref) or True
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["srv"] = {
        "host"        : "srv.internal",
        "port"        : 22,
        "username"    : "root",
        "auth_type"   : "password",
        "proxyjump"   : "jump-host",
        "password_ref": "passwords.ref",
    }
    clients = [Mock(spec=ssh_manager_module.paramiko.SSHClient) for _ in range(4)]
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", Mock(side_effect=clients))
    for actor in ("1", "2"):
        ok, _ = await manager.connect(private_scope(actor), group_scope(actor), "srv")
        assert ok

    assert await manager.remove_server("srv") is True

    for client in clients:
        client.close.assert_called_once()
    assert deleted == ["passwords.ref"]
    assert manager.connections == {}


async def test_add_server_rolls_back_secret_when_config_write_fails(monkeypatch, tmp_path):
    """配置未落盘时不能留下不可达的孤立密码。"""

    stored : dict[str, str] = {}
    deleted: list[str]      = []
    context                 = Mock()
    context.set_secret      = lambda key, value: stored.__setitem__(key, value)

    def delete_secret(key):
        deleted.append(key)
        stored.pop(key, None)
        return True

    context.delete_secret = delete_secret
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    fail_replace_onto(monkeypatch, "servers.json", "disk full")

    with pytest.raises(OSError, match="disk full"):
        await manager.add_server(
            "srv", "example.com", 22, "root", "password", password="top-secret"
        )

    assert manager.servers == {}
    assert stored == {}
    assert len(deleted) == 1


async def test_download_file_removes_partial_temporary_file_on_failure(tmp_path):
    """SFTP 中途失败时不能在目标目录残留半文件。"""

    class SFTP:
        closed = False

        def stat(self, _path):
            return Mock(st_size=5)

        def get(self, _remote, local):
            Path(local).write_bytes(b"part")
            raise OSError(r"DOWNLOAD_PRIVATE_CANARY C:\private\download.part")

        def get_channel(self):
            return Mock()

        def close(self):
            self.closed = True

    class Transport:
        def is_active(self):
            return True

    class Client:
        def __init__(self, sftp):
            self.sftp = sftp

        def get_transport(self):
            return Transport()

        def open_sftp(self):
            return self.sftp

    context            = MagicMock()
    context.request_id = "req-qingssh-download"
    context.secrets    = {"private_exception_canary": "DOWNLOAD_PRIVATE_CANARY"}
    manager = ssh_manager_module.SSHManager(tmp_path / "data", context=context)
    sftp                     = SFTP()
    key                      = manager.build_connection_key("1", "2", "srv")
    manager.connections[key] = cast(Any, Client(sftp))
    target                   = tmp_path / "image.png"

    success, message = await manager.download_file(
        "1", "2", "srv", "/remote/image.png", str(target), max_bytes=10
    )

    assert success is False
    assert PUBLIC_ERROR_PREFIX in message
    assert "req-qingssh-download" in message
    assert "DOWNLOAD_PRIVATE_CANARY" not in message
    assert "download.part" not in message
    assert target.exists() is False
    assert list(tmp_path.glob("*.part")) == []
    assert sftp.closed is True


async def test_cancelled_config_write_publishes_the_committed_snapshot(monkeypatch, tmp_path):
    """原子写入已经开始后，取消只能延迟交付，不能制造磁盘与内存分叉。"""

    started      = threading.Event()
    release      = threading.Event()
    real_replace = os.replace

    def delayed_replace(source, destination):
        # 临时文件已写好、尚未替换到目标：写入正在进行中。
        if Path(destination).name == "servers.json":
            started.set()
            assert release.wait(timeout=2)
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", delayed_replace)
    manager = ssh_manager_module.SSHManager(tmp_path, settings_context())
    task    = asyncio.create_task(manager.add_server("srv", "example.com", 22, "root", "agent"))
    assert await asyncio.to_thread(started.wait, 2)

    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    payload = json.loads((tmp_path / "servers.json").read_text(encoding="utf-8"))
    assert payload == manager.servers
    assert payload["srv"]["host"] == "example.com"
