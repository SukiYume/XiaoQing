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

from core.public_errors import PUBLIC_ERROR_PREFIX
from plugins.qingssh import ssh_manager as ssh_manager_module
from tests.helpers.filesystem_faults import fail_replace_onto
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.qingssh_test_support import remote_channel


@pytest.mark.asyncio
async def test_remote_stop_uses_control_channel_and_process_group(tmp_path):
    manager = ssh_manager_module.SSHManager(tmp_path)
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


@pytest.mark.asyncio
async def test_remote_stop_without_client_reports_unknown_but_cleans_local_state(tmp_path):
    manager                      = ssh_manager_module.SSHManager(tmp_path)
    key                          = manager.build_connection_key("1", "2", "srv")
    channel                      = remote_channel()
    manager.active_channels[key] = {"channel": channel, "remote_pid": 321}

    termination = await manager.stop_command("1", "2", "srv")

    assert termination.local_cleaned is True
    assert termination.remote_unknown is True
    assert "SSH client" in str(termination.error)
    assert channel.closed is True
    assert key not in manager.active_channels


@pytest.mark.asyncio
async def test_old_termination_cannot_remove_replacement_command_record(tmp_path):
    manager = ssh_manager_module.SSHManager(tmp_path)
    key     = manager.build_connection_key("1", "2", "srv")
    old_channel = remote_channel(finished=True)
    new_channel = remote_channel(finished=True)
    old_record = {"channel": old_channel, "remote_pid": 321}
    new_record = {"channel": new_channel, "remote_pid": 654}

    class Client:
        def exec_command(self, _command):
            manager.active_channels[key] = new_record
            return None, None, None

    manager.connections[key]     = cast(Any, Client())
    manager.active_channels[key] = old_record

    termination = await manager.stop_command("1", "2", "srv")

    assert termination.remote_confirmed is True
    assert old_channel.closed is True
    assert new_channel.closed is False
    assert manager.active_channels[key] is new_record


@pytest.mark.asyncio
async def test_concurrent_stops_close_the_channel_once(tmp_path):
    manager                                = ssh_manager_module.SSHManager(tmp_path)
    key                                    = manager.build_connection_key("1", "2", "srv")
    channel                                = Mock()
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
    await asyncio.sleep(0)
    release.set()
    results = await asyncio.gather(first, second)
    assert [result.found for result in results] == [True, False]
    assert results[0].remote_confirmed
    channel.close.assert_called_once()
    client.exec_command.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("replaced", [False, True])
async def test_stream_cancellation_closes_only_its_own_channel(tmp_path, replaced):
    manager = ssh_manager_module.SSHManager(tmp_path)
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
    assert manager.active_channels[key]["remote_pid"] is None

    replacement = {"channel": remote_channel(), "remote_pid": None}
    if replaced:
        manager.active_channels[key] = replacement

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert channel.closed is True
    if replaced:
        assert manager.active_channels[key] is replacement and not replacement["channel"].closed
    else:
        assert key not in manager.active_channels


@pytest.mark.asyncio
async def test_remove_server_disconnects_every_actor_and_deletes_secret(tmp_path):
    deleted               = []
    context               = Mock()
    context.delete_secret = lambda ref: deleted.append(ref) or True
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["srv"]          = {"password_ref": "passwords.ref"}
    first                           = Mock()
    second                          = Mock()
    manager.connections["1:10:srv"] = first
    manager.connections["2:20:srv"] = second

    assert await manager.remove_server("srv") is True

    for client in (first, second):
        client.close.assert_called_once()
        client._jump_client.close.assert_called_once()
    assert deleted == ["passwords.ref"]
    assert manager.connections == {}


@pytest.mark.asyncio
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
        await manager.add_server("srv", "example.com", password="top-secret")

    assert manager.servers == {}
    assert stored == {}
    assert len(deleted) == 1


@pytest.mark.asyncio
async def test_legacy_password_migration_rolls_back_secret_on_save_failure(
    monkeypatch,
    tmp_path,
):
    """旧明文迁移必须以配置写盘成功为提交点。"""

    (tmp_path / "servers.json").write_text(
        json.dumps(
            {
                "srv": {
                    "host"     : "example.com",
                    "port"     : 22,
                    "username" : "root",
                    "auth_type": "password",
                    "password" : "dummy-secret",
                }
            }
        ),
        encoding="utf-8",
    )
    stored: dict[str, str] = {}
    context                = Mock()
    context.set_secret     = lambda key, value: stored.__setitem__(key, value)
    context.delete_secret  = lambda key: stored.pop(key, None) is not None
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    fail_replace_onto(monkeypatch, "servers.json", "disk full")

    await manager.initialize()

    assert manager.servers == {}
    assert stored == {}


@pytest.mark.asyncio
async def test_download_file_removes_partial_temporary_file_on_failure(tmp_path):
    """SFTP 中途失败时不能在目标目录残留半文件。"""

    class SFTP:
        closed = False

        def stat(self, _path):
            return Mock(st_size=5)

        def get(self, _remote, local):
            Path(local).write_bytes(b"part")
            raise OSError(r"DOWNLOAD_PRIVATE_CANARY C:\private\download.part")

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
        "1",
        "2",
        "srv",
        "/remote/image.png",
        str(target),
    )

    assert success is False
    assert PUBLIC_ERROR_PREFIX in message
    assert "req-qingssh-download" in message
    assert "DOWNLOAD_PRIVATE_CANARY" not in message
    assert "download.part" not in message
    assert target.exists() is False
    assert list(tmp_path.glob("*.part")) == []
    assert sftp.closed is True


@pytest.mark.asyncio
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
    manager = ssh_manager_module.SSHManager(tmp_path)
    task = asyncio.create_task(manager.add_server("srv", "example.com", auth_type="agent"))
    assert await asyncio.to_thread(started.wait, 2)

    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    payload = json.loads((tmp_path / "servers.json").read_text(encoding="utf-8"))
    assert payload == manager.servers
    assert payload["srv"]["host"] == "example.com"
