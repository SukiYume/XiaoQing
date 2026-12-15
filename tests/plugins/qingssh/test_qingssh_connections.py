"""SSH 连接、凭据和命令执行。"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core.sdk.public_errors import PUBLIC_ERROR_PREFIX
from plugins.qingssh import ssh_manager as ssh_manager_module
from plugins.qingssh.config import SessionKeys
from plugins.qingssh.path_resolver import build_command
from plugins.qingssh.ssh_manager import SSHManager
from tests.helpers import group_scope, private_scope
from tests.helpers.assertions import (
    COMMAND_CANARY,
    HOST_CANARY,
    OUTPUT_CANARY,
    logged_events,
    message_parts,
    redacted_field,
    text_segments_text,
)
from tests.helpers.qingssh_test_support import (
    CommandGateManager,
    command_parent,
    connected_context,
    session_reply,
    ssh_session,
    wait_for_idle,
)
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.settings_snapshot import settings_context, with_settings_reader


@pytest.mark.parametrize("failure", ["target", "channel"])
async def test_failed_jump_dial_releases_all_acquired_resources(monkeypatch, tmp_path, failure):
    target, jump = (Mock(spec=ssh_manager_module.paramiko.SSHClient) for _ in range(2))
    open_channel = jump.get_transport.return_value.open_channel
    socket       = open_channel.return_value
    canary       = "SSH_PRIVATE_CANARY"
    if failure == "target":
        target.connect.side_effect = ssh_manager_module.paramiko.SSHException(canary)
        proxy                      = {"proxyjump": "jumpuser@jump-host:2222"}
    else:
        open_channel.side_effect = OSError(canary)
        proxy                    = {"proxycommand": "ssh -W %h:%p -p 2222 -l jumpuser jump-host"}
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", Mock(side_effect=[target, jump]))
    context = MagicMock(request_id="req-qingssh-connect", secrets={})
    manager = SSHManager(tmp_path, context=context)
    manager.servers["srv"] = {"host": "srv.internal", "port": 22, "username": "root", **proxy}

    ok, message = await manager.connect(private_scope(1), group_scope(1), "srv")

    assert not ok and PUBLIC_ERROR_PREFIX in message and context.request_id in message
    assert canary not in message
    dial = jump.connect.call_args.kwargs
    assert (dial["hostname"], dial["port"], dial["username"]) == ("jump-host", 2222, "jumpuser")
    jump.close.assert_called_once()
    target.close.assert_called_once()
    assert socket.close.call_count == (failure == "target")
    assert not manager.connections


async def test_host_missing_from_known_hosts_is_named_in_the_reply(monkeypatch, tmp_path):
    client = Mock(spec=ssh_manager_module.paramiko.SSHClient)

    def dial(**_kwargs):
        (policy,) = client.set_missing_host_key_policy.call_args.args
        policy.missing_host_key(client, "[srv.internal]:2222", Mock())

    client.connect.side_effect = dial
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", Mock(return_value=client))
    manager = SSHManager(tmp_path, context=MagicMock(secrets={}))
    manager.servers["srv"] = {"host": "srv.internal", "port": 2222, "username": "root"}

    ok, message = await manager.connect(private_scope(1), None, "srv")

    assert not ok and not manager.connections
    assert "[srv.internal]:2222" in message and "known_hosts" in message


async def test_manager_request_context_is_task_local(tmp_path):
    state = {}
    first = SimpleNamespace(state=state, data_dir=tmp_path, plugin_dir=tmp_path)
    second = SimpleNamespace(state=state, data_dir=tmp_path, plugin_dir=tmp_path)

    manager = await ssh_manager_module.get_manager(first)

    async def resolve(context):
        resolved = await ssh_manager_module.get_manager(context)
        await asyncio.sleep(0)
        return resolved.context

    first_context, second_context = await asyncio.gather(
        asyncio.create_task(resolve(first)), asyncio.create_task(resolve(second))
    )

    assert first_context is first
    assert second_context is second
    assert manager.context is first


async def test_connect_reserves_capacity_across_concurrent_dials(monkeypatch, tmp_path):
    dial_started = threading.Event()
    release_dial = threading.Event()

    client = Mock(spec=ssh_manager_module.paramiko.SSHClient)

    def dial(**_kwargs):
        dial_started.set()
        assert release_dial.wait(timeout=10)

    client.connect.side_effect = dial
    factory = Mock(return_value=client)

    context = with_settings_reader(Mock(config={"plugins": {"qingssh": {"max_connections": 1}}}))
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers.update(
        {
            "first" : {"host": "first.internal", "port": 22, "username": "root"},
            "second": {"host": "second.internal", "port": 22, "username": "root"},
        }
    )
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", factory)

    first_task = asyncio.create_task(manager.connect(private_scope(1), group_scope(1), "first"))
    assert await asyncio.to_thread(dial_started.wait, 10)
    second_result = await manager.connect(private_scope(2), group_scope(1), "second")
    release_dial.set()
    first_result = await first_task

    assert first_result[0] is True
    assert second_result == (False, "❌ SSH 活跃连接已达到配置上限 (1)")
    factory.assert_called_once_with()
    manager.close_all()


@pytest.mark.parametrize("unreadable", [False, True])
async def test_connect_trusts_the_local_known_hosts_and_survives_an_unreadable_file(
    monkeypatch, tmp_path, caplog, unreadable
):
    known_hosts = tmp_path / "home" / ".ssh" / "known_hosts"
    known_hosts.parent.mkdir(parents=True)
    known_hosts.write_text("srv.internal ssh-ed25519 AAAA\n", encoding="utf-8")
    canary = "KNOWN_HOSTS_PRIVATE_CANARY"
    client = Mock(spec=ssh_manager_module.paramiko.SSHClient)
    if unreadable:
        client.load_host_keys.side_effect = ssh_manager_module.paramiko.SSHException(
            f"{canary} {known_hosts}"
        )
    context = with_settings_reader(Mock(config={}))
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["srv"] = {"host": "srv.internal", "port": 22, "username": "root"}
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: client)

    with caplog.at_level(logging.WARNING):
        result = await manager.connect(private_scope(1), group_scope(1), "srv")

    # 本机 known_hosts 交给第三方库校验主机指纹；读不了只记警告，连接照常建立，日志里没有路径。
    assert result[0] is True
    client.load_host_keys.assert_called_once_with(str(known_hosts))
    assert bool(logged_events(caplog, "known_hosts.load_failed")) is unreadable
    assert canary not in caplog.text and str(known_hosts) not in caplog.text
    manager.close_all()


async def test_cancelled_connect_closes_client_and_releases_reservation(monkeypatch, tmp_path):
    dial_started = threading.Event()
    release_dial = threading.Event()

    client = Mock(spec=ssh_manager_module.paramiko.SSHClient)

    def dial(**_kwargs):
        dial_started.set()
        assert release_dial.wait(timeout=10)

    client.connect.side_effect = dial
    manager                    = ssh_manager_module.SSHManager(tmp_path, settings_context())
    manager.servers["srv"]     = {"host": "srv.internal", "port": 22, "username": "root"}
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: client)

    task = asyncio.create_task(manager.connect(private_scope(1), group_scope(1), "srv"))
    assert await asyncio.to_thread(dial_started.wait, 10)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release_dial.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    client.close.assert_called_once()
    assert manager.connections == {}


async def test_password_setup_is_rejected_in_group_chat():
    context = Mock(current_user_id=10001, current_group_id=20001)
    context.end_session = AsyncMock()
    session             = ssh_session(
        {
            SessionKeys.STATE        : "adding",
            SessionKeys.STEP         : "auth_type",
            SessionKeys.SERVER_CONFIG: {
                "name"    : "srv",
                "host"    : "example.com",
                "port"    : 22,
                "username": "root",
            },
        }
    )

    context.state = {"ssh_manager": MagicMock(initialize=AsyncMock())}

    result = await session_reply(context, "password", session)

    assert "私聊" in result[0]["data"]["text"]
    assert session.get(SessionKeys.STEP) == "auth_type"
    context.end_session.assert_not_awaited()


async def test_private_password_setup_keeps_plaintext_out_of_session_state(tmp_path):
    stored = {}
    context = Mock(current_user_id=10001, current_group_id=None)
    context.end_session = AsyncMock()
    context.set_secret  = lambda key, value: stored.__setitem__(key, value)
    context.state = {"ssh_manager": ssh_manager_module.SSHManager(tmp_path, context=context)}
    session = ssh_session(
        {
            SessionKeys.STATE        : "adding",
            SessionKeys.STEP         : "password",
            SessionKeys.SERVER_CONFIG: {
                "name"    : "srv",
                "host"    : "example.com",
                "port"    : 22,
                "username": "root",
            },
        }
    )

    await session_reply(context, " top-secret ", session)

    assert list(stored.values()) == [" top-secret "]
    assert "password" not in session.get(SessionKeys.SERVER_CONFIG)
    context.end_session.assert_awaited_once()


async def test_showimg_path_wildcard_sends_requested_page_with_global_positions(tmp_path):
    context = Mock(current_user_id=10001, current_group_id=20001)
    context.end_session = AsyncMock()
    context.send_action = AsyncMock()
    session             = ssh_session({SessionKeys.SERVER_NAME: "srv", SessionKeys.CWD: "/remote"})
    manager = MagicMock(initialize=AsyncMock())
    manager.data_dir                  = tmp_path / "data"
    manager.is_connected.return_value = True
    context.state                     = {"ssh_manager": manager}
    manager.list_files                = AsyncMock(
        return_value=["notes.txt", *[f"plot-{index:02}.png" for index in range(1, 13)]]
    )

    downloaded_remote_paths: list[str] = []

    async def download(_user, _group, _server, remote, local, **_kwargs):
        downloaded_remote_paths.append(remote)
        Path(local).write_bytes(b"image")
        return True, "ok"

    manager.download_file = AsyncMock(side_effect=download)

    result = await session_reply(context, "showimg ./plots/plot-* --page 2", session)

    expected_filenames = ["plot-06.png", "plot-07.png", "plot-08.png", "plot-09.png", "plot-10.png"]
    manager.list_files.assert_awaited_once_with(10001, 20001, "srv", "/remote/plots", "plot-*")
    assert downloaded_remote_paths == [f"/remote/plots/{name}" for name in expected_filenames]
    assert context.send_action.await_count == len(expected_filenames)

    for global_index, (expected_filename, action_call) in enumerate(
        zip(expected_filenames, context.send_action.await_args_list, strict=True), 6
    ):
        action  = action_call.args[0]
        message = message_parts(action)
        assert [segment["type"] for segment in message] == ["text", "image"]
        assert message[0]["data"]["text"] == f"📷 {global_index}/12\n{expected_filename}\n"

    response_text = result[0]["data"]["text"]
    assert "第 2/3 页已按文件名顺序发送 5 张图片" in response_text
    assert "上一页：showimg ./plots/plot-* --page 1" in response_text
    assert "下一页：showimg ./plots/plot-* --page 3" in response_text
    assert list((tmp_path / "data" / "images").iterdir()) == []


async def test_showimg_send_failure_still_removes_downloaded_temp_file(tmp_path):
    context = Mock(current_user_id=10001, current_group_id=20001)
    context.end_session = AsyncMock()
    context.send_action = AsyncMock(side_effect=RuntimeError("send failed"))
    session = ssh_session({SessionKeys.SERVER_NAME: "srv", SessionKeys.CWD: "/remote"})
    manager = MagicMock(initialize=AsyncMock())
    manager.data_dir                  = tmp_path / "data"
    manager.is_connected.return_value = True
    context.state                     = {"ssh_manager": manager}
    manager.list_files = AsyncMock(return_value=["plot.png"])

    async def download(_user, _group, _server, _remote, local, **_kwargs):
        Path(local).write_bytes(b"png")
        return True, "ok"

    manager.download_file = AsyncMock(side_effect=download)

    with pytest.raises(RuntimeError, match="send failed"):
        await session_reply(context, "showimg plot.png", session)

    assert list((tmp_path / "data" / "images").iterdir()) == []


async def test_server_config_never_persists_plaintext_password(tmp_path):
    stored             = {}
    context            = Mock()
    context.set_secret = lambda key, value: stored.__setitem__(key, value)
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)

    await manager.add_server("srv", "example.com", 22, "root", "password", password="top-secret")

    payload = json.loads((tmp_path / "servers.json").read_text(encoding="utf-8"))
    assert "password" not in payload["srv"]
    assert payload["srv"]["password_ref"] in stored


async def test_qingssh_cancel_owns_opening_channel(tmp_path, monkeypatch):
    from plugins.qingssh.ssh_manager import SSHManager

    started, release = (threading.Event(), threading.Event())
    channel = SimpleNamespace(closed=False, executed=False)
    channel.close              = lambda: setattr(channel, "closed", True)
    channel.set_combine_stderr = lambda value: None
    channel.exec_command       = lambda command: setattr(channel, "executed", True)

    def open_session():
        started.set()
        assert release.wait(3)
        return channel

    transport = SimpleNamespace(is_active=lambda: True, open_session=open_session)
    manager = SSHManager(tmp_path, settings_context())
    manager.connections[manager.build_connection_key("1", None, "example")] = SimpleNamespace(
        get_transport=lambda: transport
    )
    task = asyncio.create_task(
        manager.execute_command_stream("1", None, "example", "review-only", AsyncMock())
    )
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert channel.closed and (not channel.executed)
        assert not manager.active_channels
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize(
    "proxy",
    [
        {"proxycommand": "bash -lc 'nc %h %p'"},
        {"proxyjump": "first,second"},
        {"proxyjump": "jump:70000"},
    ],
)
async def test_unsupported_jump_is_rejected_before_dial(monkeypatch, tmp_path, proxy):
    client = Mock(spec=ssh_manager_module.paramiko.SSHClient)
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: client)
    manager = SSHManager(tmp_path, context=MagicMock(secrets={}))
    manager.servers["srv"] = {"host": "srv.internal", "port": 22, "username": "root", **proxy}
    ok, _ = await manager.connect(private_scope(1), group_scope(1), "srv")
    assert not ok and not manager.connections
    client.connect.assert_not_called()


async def test_qingssh_command_and_response_stay_admin_visible_but_not_in_logs(tmp_path, caplog):
    manager = CommandGateManager(tmp_path, output=OUTPUT_CANARY)
    context = await connected_context(manager)
    await context.update_session(lambda current: current.set(SessionKeys.SERVER_NAME, HOST_CANARY))
    manager.release.set()

    with caplog.at_level(logging.INFO):
        await context.run_parent(command_parent(COMMAND_CANARY, context))
        await wait_for_idle(context)

    assert manager.calls == [build_command(COMMAND_CANARY, "/initial", {})]
    assert OUTPUT_CANARY in "".join(
        text_segments_text(message_parts(action)) for action in context.actions
    )
    for secret in (COMMAND_CANARY, OUTPUT_CANARY, HOST_CANARY):
        assert secret not in caplog.text
    [completed] = [
        e for e in logged_events(caplog, "command.run") if e.fields["status"] == "completed"
    ]
    assert completed.fields["payload"] == redacted_field(manager.calls[0])
    assert all(record.exc_info is None for record in caplog.records)
