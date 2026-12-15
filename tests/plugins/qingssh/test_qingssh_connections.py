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

from core.runtime.context import PluginContext
from core.sdk.plugin_base import file_uri_to_path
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
    text_segments_text,
)
from tests.helpers.qingssh_test_support import (
    CommandGateManager,
    RemoteFiles,
    command_parent,
    connected_context,
    sent_actions,
    session_reply,
    sftp_client,
    ssh_session,
    wait_for_idle,
)
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.settings_snapshot import plugin_test_context

# 用 SSH Agent 认证的已保存服务器
SERVER = {"host": "srv.internal", "port": 22, "username": "root", "auth_type": "agent"}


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
    manager.servers["srv"] = {**SERVER, **proxy}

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
    manager.servers["srv"] = {**SERVER, "port": 2222}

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

    context = plugin_test_context(
        tmp_path, "qingssh", config={"plugins": {"qingssh": {"max_connections": 1}}}
    )
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers.update(
        {
            "first" : {**SERVER, "host": "first.internal"},
            "second": {**SERVER, "host": "second.internal"},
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
    context = plugin_test_context(tmp_path, "qingssh")
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["srv"] = dict(SERVER)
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
    manager = ssh_manager_module.SSHManager(tmp_path, plugin_test_context(tmp_path, "qingssh"))
    manager.servers["srv"] = dict(SERVER)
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


ADDING_SERVER = {
    "name"    : "srv",
    "host"    : "example.com",
    "port"    : 22,
    "username": "root",
}


async def _adding_context(tmp_path: Path, group_id: int | None, step: str) -> PluginContext:
    """用户 10001 的 QingSSH 上下文：/ssh add 的会话停在 ``step`` 这一步，管理器读 ``tmp_path``。"""

    context = plugin_test_context(
        tmp_path, "qingssh", current_user_id=10001, current_group_id=group_id
    )
    context.state["ssh_manager"] = ssh_manager_module.SSHManager(tmp_path, context=context)
    await context.create_session(
        {
            SessionKeys.STATE        : "adding",
            SessionKeys.STEP         : step,
            SessionKeys.SERVER_CONFIG: dict(ADDING_SERVER),
        }
    )
    return context


async def _answer(context: PluginContext, text: str) -> None:
    """像 Core 一样在会话事务里交给插件处理一条输入。"""

    await context.update_session(lambda session: session_reply(context, text, session))


@pytest.mark.parametrize(
    ("group_id", "next_step"), [(20001, "auth_type"), (None, "password")], ids=["group", "private"]
)
async def test_password_auth_can_only_be_chosen_in_private_chat(tmp_path, group_id, next_step):
    """选密码认证：私聊里接着问密码；群里不在群里收密码，停在选认证方式这一步，会话保留。"""

    context = await _adding_context(tmp_path, group_id, "auth_type")

    await _answer(context, "password")

    session = await context.get_session()
    assert session is not None and session.get(SessionKeys.STEP) == next_step
    context.secret_writer.assert_not_called()


async def test_private_password_setup_keeps_plaintext_out_of_session_state(tmp_path):
    context = await _adding_context(tmp_path, None, "password")

    await _answer(context, " top-secret ")

    # 密码只进密钥存储，服务器配置里只有它的引用；添加完成，会话结束。
    ((ref, password),) = [call.args for call in context.secret_writer.call_args_list]
    assert password == " top-secret "
    servers = json.loads((tmp_path / "servers.json").read_text(encoding="utf-8"))
    assert "password" not in servers["srv"] and servers["srv"]["password_ref"] == ref
    assert await context.get_session() is None


def showimg_context(tmp_path: Path, send_action) -> PluginContext:
    """已连接 ``srv`` 的会话上下文：远端文件在 ``tmp_path / "server"``，下载的图片落在 ``tmp_path / "data"``。"""
    context = plugin_test_context(
        tmp_path,
        "qingssh",
        current_user_id  = 10001,
        current_group_id = 20001,
        send_action      = send_action,
    )
    manager = SSHManager(tmp_path / "data", context=context)
    key                          = manager.build_connection_key(10001, 20001, "srv")
    manager.connections[key]     = sftp_client(RemoteFiles(tmp_path / "server"))
    context.state["ssh_manager"] = manager
    return context


async def test_showimg_path_wildcard_sends_requested_page_with_global_positions(tmp_path):
    plots = tmp_path / "server" / "remote" / "plots"
    plots.mkdir(parents=True)
    plot_names = [f"plot-{index:02}.png" for index in range(1, 13)]
    for name in ["notes.txt", "plot-notes.txt", "other.png", *plot_names]:
        (plots / name).write_bytes(name.encode())
    sent: list[tuple[str, bytes]] = []

    async def send(action):
        # 图片发完就被删除，在投递时读出内容
        text_part, image_part = message_parts(action)
        assert image_part["type"] == "image"
        picture = file_uri_to_path(image_part["data"]["file"])
        sent.append((text_part["data"]["text"], picture.read_bytes()))

    context = showimg_context(tmp_path, send)
    session = ssh_session({SessionKeys.SERVER_NAME: "srv", SessionKeys.CWD: "/remote"})

    result = await session_reply(context, "showimg ./plots/plot-* --page 2", session)

    assert sent == [
        (f"📷 {index}/12\n{name}\n", name.encode())
        for index, name in enumerate(plot_names[5:10], 6)
    ]
    response_text = result[0]["data"]["text"]
    assert "第 2/3 页已按文件名顺序发送 5 张图片" in response_text
    assert "上一页：showimg ./plots/plot-* --page 1" in response_text
    assert "下一页：showimg ./plots/plot-* --page 3" in response_text
    assert list((tmp_path / "data" / "images").iterdir()) == []


async def test_showimg_send_failure_still_removes_downloaded_temp_file(tmp_path):
    remote = tmp_path / "server" / "remote"
    remote.mkdir(parents=True)
    (remote / "plot.png").write_bytes(b"png")
    context = showimg_context(tmp_path, AsyncMock(side_effect=RuntimeError("send failed")))
    session = ssh_session({SessionKeys.SERVER_NAME: "srv", SessionKeys.CWD: "/remote"})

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


async def test_qingssh_cancel_owns_opening_channel(tmp_path):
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
    manager = SSHManager(tmp_path, plugin_test_context(tmp_path, "qingssh"))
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
    manager.servers["srv"] = {**SERVER, **proxy}
    ok, _ = await manager.connect(private_scope(1), group_scope(1), "srv")
    assert not ok and not manager.connections
    client.connect.assert_not_called()


async def test_qingssh_command_and_response_stay_admin_visible_but_not_in_logs(tmp_path, caplog):
    manager = CommandGateManager(tmp_path, output=OUTPUT_CANARY)
    context = await connected_context(manager)
    await context.update_session(lambda current: current.set(SessionKeys.SERVER_NAME, HOST_CANARY))
    manager.release.set()

    with caplog.at_level(logging.INFO):
        await context.update_session(command_parent(COMMAND_CANARY, context))
        await wait_for_idle(context)

    assert manager.calls == [build_command(COMMAND_CANARY, "/initial", {})]
    assert OUTPUT_CANARY in "".join(
        text_segments_text(message_parts(action)) for action in sent_actions(context)
    )
    for secret in (COMMAND_CANARY, OUTPUT_CANARY, HOST_CANARY):
        assert secret not in caplog.text
    statuses = [event.fields["status"] for event in logged_events(caplog, "command.run")]
    assert statuses == ["started", "completed"]
    assert all(record.exc_info is None for record in caplog.records)
