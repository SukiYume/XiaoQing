"""SSH 连接、凭据和命令执行。"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core.public_errors import PUBLIC_ERROR_PREFIX
from plugins.qingssh import path_resolver
from plugins.qingssh import session_handlers as qingssh_session_handlers
from plugins.qingssh.output_relay import SSHOutputPolicy
from plugins.qingssh.ssh_manager import SSHManager
from tests.helpers.assertions import (
    logged_events,
    public_error_reply,
    redacted_field,
    text_segments_text,
)
from tests.helpers.qingssh_test_support import (
    EXIT_CODE_TIMEOUT,
    FakeChannel,
    FakeClient,
    SessionKeys,
    SessionStub,
    connected_session,
    ssh_manager_module,
    ssh_session_handlers,
    validate_command,
    validate_hostname,
    validate_port,
    validate_server_name,
    validate_username,
)
from tests.helpers.qingssh_test_support import isolated_home as isolated_home
from tests.helpers.settings_snapshot import with_settings_reader


def test_disconnect_closes_active_channel_and_jump_connection(tmp_path):
    manager = ssh_manager_module.SSHManager(tmp_path)
    key     = manager.build_connection_key("10001", "20001", "srv")
    channel = FakeChannel()
    client  = FakeClient()

    manager.active_channels[key] = channel
    manager.connections[key]     = client

    assert manager.disconnect("10001", "20001", "srv") is True
    assert channel.closed is True
    assert channel.sent == ["\x03"]
    assert client.closed is True
    assert client._jump_client.closed is True
    assert key not in manager.active_channels
    assert key not in manager.connections


@pytest.mark.asyncio
async def test_connect_closes_jump_host_when_target_connection_fails(monkeypatch, tmp_path):
    class _FakeProxySock:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    class _FakeTransport:
        def __init__(self, sock):
            self.sock = sock

        def open_channel(self, *_args):
            return self.sock

    class _FakeJumpClient:
        instances: ClassVar[list[object]] = []

        def __init__(self):
            self.closed    = False
            self.sock      = _FakeProxySock()
            self.connected = False
            _FakeJumpClient.instances.append(self)

        def set_missing_host_key_policy(self, _policy):
            return None

        def load_system_host_keys(self):
            return None

        def get_transport(self):
            return _FakeTransport(self.sock)

        def close(self):
            self.closed = True

        def connect(self, **_kwargs):
            self.connected = True

    class _FakeTargetClient:
        def __init__(self):
            self.closed = False

        def set_missing_host_key_policy(self, _policy):
            return None

        def load_system_host_keys(self):
            return None

        def close(self):
            self.closed = True

        def connect(self, **_kwargs):
            raise ssh_manager_module.paramiko.SSHException(
                r"SSH_PRIVATE_CANARY C:\private\id_ed25519 target failed"
            )

    clients = [_FakeTargetClient(), _FakeJumpClient()]

    def _client_factory():
        return clients.pop(0)

    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", _client_factory)

    context            = MagicMock()
    context.request_id = "req-qingssh-connect"
    context.secrets    = {"private_exception_canary": "SSH_PRIVATE_CANARY"}
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager._ssh_config                    = MagicMock()
    manager._ssh_config.lookup.side_effect = lambda host: {
        "hostname"    : host,
        "port"        : "22",
        "user"        : "root",
        "identityfile": [],
        "proxyjump"   : "jump-host" if host == "srv" else None,
    }
    manager.servers["srv"] = {
        "host"     : "srv.internal",
        "port"     : 22,
        "username" : "root",
        "proxyjump": "jump-host",
    }

    ok, message = await manager.connect("10001", "20001", "srv")

    assert ok is False
    assert PUBLIC_ERROR_PREFIX in message
    assert "req-qingssh-connect" in message
    assert "SSH_PRIVATE_CANARY" not in message
    assert "id_ed25519" not in message
    jump_client = _FakeJumpClient.instances[0]
    assert jump_client.closed is True
    assert jump_client.sock.closed is True


@pytest.mark.asyncio
async def test_manager_request_context_is_task_local(tmp_path):
    state = {}
    first = SimpleNamespace(
        state      = state,
        data_dir   = tmp_path,
        plugin_dir = tmp_path,
    )
    second = SimpleNamespace(
        state      = state,
        data_dir   = tmp_path,
        plugin_dir = tmp_path,
    )

    manager = await ssh_manager_module.get_manager(first)

    async def resolve(context):
        resolved = await ssh_manager_module.get_manager(context)
        await asyncio.sleep(0)
        return resolved.context

    first_context, second_context = await asyncio.gather(
        asyncio.create_task(resolve(first)),
        asyncio.create_task(resolve(second)),
    )

    assert first_context is first
    assert second_context is second
    assert manager._base_context is first


def test_authentication_failure_never_exposes_private_key_path(tmp_path):
    manager     = ssh_manager_module.SSHManager(tmp_path)
    private_key = r"C:\private\keys\production-id_ed25519"

    message = manager._authentication_failure_message(
        {
            "host"    : "example.com",
            "port"    : 22,
            "username": "root",
            "key_path": private_key,
        }
    )

    assert private_key not in message
    assert "production-id_ed25519" not in message
    assert "私钥配置" in message


@pytest.mark.asyncio
async def test_stream_failure_uses_correlated_public_error(tmp_path):
    canary             = "STREAM_PRIVATE_CANARY"
    context            = MagicMock()
    context.request_id = "req-qingssh-stream"
    context.secrets    = {"private_exception_canary": canary}
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    key = manager.build_connection_key("1", "2", "srv")

    def open_session():
        raise RuntimeError(rf"{canary} C:\private\stream.sock")

    transport = SimpleNamespace(is_active=lambda: True, open_session=open_session)
    manager.connections[key] = cast(Any, SimpleNamespace(get_transport=lambda: transport))
    output: list[str] = []

    async def collect(text: str) -> None:
        output.append(text)

    exit_code = await manager.execute_command_stream(
        "1",
        "2",
        "srv",
        "echo ok",
        collect,
    )

    public_text = "".join(output)
    assert exit_code == ssh_manager_module.EXIT_CODE_ERROR
    assert PUBLIC_ERROR_PREFIX in public_text
    assert "req-qingssh-stream" in public_text
    assert canary not in public_text
    assert "stream.sock" not in public_text


@pytest.mark.asyncio
async def test_connect_reserves_capacity_across_concurrent_dials(monkeypatch, tmp_path):
    dial_started = threading.Event()
    release_dial = threading.Event()

    class _Client:
        def __init__(self):
            self.closed    = False
            self.connected = False

        def set_missing_host_key_policy(self, _policy):
            return None

        def load_system_host_keys(self):
            return None

        def load_host_keys(self, _path):
            return None

        def connect(self, **_kwargs):
            # 拨号卡在第三方 connect 里：首个连接已占用容量，还没发布。
            dial_started.set()
            assert release_dial.wait(timeout=10)
            self.connected = True

        def close(self):
            self.closed = True

    clients: list[_Client] = []

    def client_factory():
        client = _Client()
        clients.append(client)
        return client

    context = with_settings_reader(Mock(config={"plugins": {"qingssh": {"max_connections": 1}}}))
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers.update(
        {
            "first" : {"host": "first.internal", "port": 22, "username": "root"},
            "second": {"host": "second.internal", "port": 22, "username": "root"},
        }
    )
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", client_factory)

    first_task = asyncio.create_task(manager.connect("u1", "g1", "first"))
    assert await asyncio.to_thread(dial_started.wait, 10)
    second_result = await manager.connect("u2", "g1", "second")
    release_dial.set()
    first_result = await first_task

    assert first_result[0] is True
    assert second_result == (False, "❌ SSH 活跃连接已达到配置上限 (1)")
    assert len(clients) == 1
    assert manager._pending_connection_keys == set()
    manager.close_all()


@pytest.mark.asyncio
async def test_connect_prunes_stale_clients_before_enforcing_capacity(monkeypatch, tmp_path):
    class _StaleClient:
        def __init__(self):
            self.closed = False

        def get_transport(self):
            return None

        def close(self):
            self.closed = True

    class _NewClient:
        def __init__(self):
            self.closed = False

        def set_missing_host_key_policy(self, _policy):
            return None

        def load_system_host_keys(self):
            return None

        def load_host_keys(self, _path):
            return None

        def connect(self, **_kwargs):
            return None

        def close(self):
            self.closed = True

    context = with_settings_reader(Mock(config={"plugins": {"qingssh": {"max_connections": 1}}}))
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["new"] = {
        "host"    : "new.internal",
        "port"    : 22,
        "username": "root",
    }
    stale                          = _StaleClient()
    stale_key                      = manager.build_connection_key("old-user", "g1", "old")
    manager.connections[stale_key] = cast(Any, stale)
    new_client                     = _NewClient()
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: new_client)

    result = await manager.connect("new-user", "g1", "new")

    assert result[0] is True
    assert stale.closed is True
    assert stale_key not in manager.connections
    manager.close_all()


class _DialClient:
    """第三方 SSHClient 的替身：记录加载过的 known_hosts，拨号直接成功。"""

    def __init__(self, load_error: Exception | None = None):
        self.load_error              = load_error
        self.loaded_paths: list[str] = []

    def set_missing_host_key_policy(self, _policy):
        return None

    def load_system_host_keys(self):
        return None

    def load_host_keys(self, path):
        self.loaded_paths.append(path)
        if self.load_error is not None:
            raise self.load_error

    def connect(self, **_kwargs):
        return None

    def get_transport(self):
        return SimpleNamespace(is_active=lambda: True)

    def close(self):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", [False, True])
async def test_connect_trusts_the_local_known_hosts_and_survives_an_unreadable_file(
    monkeypatch, tmp_path, caplog, unreadable
):
    known_hosts = tmp_path / "home" / ".ssh" / "known_hosts"
    known_hosts.parent.mkdir(parents=True)
    known_hosts.write_text("srv.internal ssh-ed25519 AAAA\n", encoding="utf-8")
    canary = "KNOWN_HOSTS_PRIVATE_CANARY"
    client = _DialClient(
        ssh_manager_module.paramiko.SSHException(f"{canary} {known_hosts}") if unreadable else None
    )
    context = with_settings_reader(Mock(config={}))
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["srv"] = {"host": "srv.internal", "port": 22, "username": "root"}
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: client)

    with caplog.at_level(logging.WARNING):
        result = await manager.connect("u1", "g1", "srv")

    # 本机 known_hosts 交给第三方库校验主机指纹；读不了只记警告，连接照常建立，日志里没有路径。
    assert result[0] is True
    assert client.loaded_paths == [str(known_hosts)]
    assert bool(logged_events(caplog, "known_hosts.load_failed")) is unreadable
    assert canary not in caplog.text and str(known_hosts) not in caplog.text
    manager.close_all()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("configured", "second_connects"),
    [("many", True), (None, True), (0, False)],
    ids=["not-a-number", "null", "zero-is-raised-to-one"],
)
async def test_connection_limit_falls_back_to_the_default_when_the_setting_is_unusable(
    monkeypatch, tmp_path, configured, second_connects
):
    context = with_settings_reader(
        Mock(config={"plugins": {"qingssh": {"max_connections": configured}}})
    )
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers.update(
        {
            "first" : {"host": "first.internal", "port": 22, "username": "root"},
            "second": {"host": "second.internal", "port": 22, "username": "root"},
        }
    )
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", _DialClient)

    first  = await manager.connect("u1", "g1", "first")
    second = await manager.connect("u2", "g1", "second")

    assert first[0] is True
    assert second[0] is second_connects
    if not second_connects:
        assert "(1)" in second[1]
    manager.close_all()


@pytest.mark.asyncio
async def test_connect_closes_jump_client_when_channel_open_fails(monkeypatch, tmp_path):
    class _TargetClient:
        def __init__(self):
            self.closed = False

        def set_missing_host_key_policy(self, _policy):
            return None

        def load_system_host_keys(self):
            return None

        def load_host_keys(self, _path):
            return None

        def close(self):
            self.closed = True

    class _BrokenTransport:
        def open_channel(self, *_args):
            raise OSError("jump channel failed")

    class _JumpClient(_TargetClient):
        def connect(self, **_kwargs):
            return None

        def get_transport(self):
            return _BrokenTransport()

    target_client      = _TargetClient()
    jump_client        = _JumpClient()
    clients            = [target_client, jump_client]
    context            = MagicMock()
    context.request_id = "req-qingssh-jump"
    context.secrets    = {}
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)
    manager.servers["srv"] = {
        "host"        : "srv.internal",
        "port"        : 22,
        "username"    : "root",
        "proxycommand": "ssh -W %h:%p jump-host",
    }
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: clients.pop(0))

    ok, message = await manager.connect("u1", "g1", "srv")

    assert ok is False
    assert PUBLIC_ERROR_PREFIX in message
    assert "req-qingssh-jump" in message
    assert "jump channel failed" not in message
    assert target_client.closed is True
    assert jump_client.closed is True
    assert manager._pending_connection_keys == set()


@pytest.mark.asyncio
async def test_cancelled_connect_closes_client_and_releases_reservation(monkeypatch, tmp_path):
    dial_started = threading.Event()
    release_dial = threading.Event()

    class _Client:
        def __init__(self):
            self.closed = False

        def set_missing_host_key_policy(self, _policy):
            return None

        def load_system_host_keys(self):
            return None

        def load_host_keys(self, _path):
            return None

        def connect(self, **_kwargs):
            # 拨号卡在第三方 connect 里时取消连接。
            dial_started.set()
            assert release_dial.wait(timeout=10)

        def close(self):
            self.closed = True

    client                 = _Client()
    manager                = ssh_manager_module.SSHManager(tmp_path)
    manager.servers["srv"] = {"host": "srv.internal", "port": 22, "username": "root"}
    monkeypatch.setattr(ssh_manager_module.paramiko, "SSHClient", lambda: client)

    task = asyncio.create_task(manager.connect("u1", "g1", "srv"))
    assert await asyncio.to_thread(dial_started.wait, 10)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release_dial.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert client.closed is True
    assert manager.connections == {}
    assert manager._pending_connection_keys == set()


@pytest.mark.asyncio
async def test_execute_command_stream_applies_timeout(monkeypatch, tmp_path):
    class _HangingChannel:
        """远端命令一直不退出，也没有打印 PID 标记。"""

        def __init__(self):
            self.closed = False

        def set_combine_stderr(self, _flag):
            return None

        def exec_command(self, _command):
            return None

        def exit_status_ready(self):
            return False

        def recv_ready(self):
            return False

        def send_ready(self):
            return False

        def close(self):
            self.closed = True

    manager = ssh_manager_module.SSHManager(tmp_path)
    channel = _HangingChannel()
    transport = SimpleNamespace(is_active=lambda: True, open_session=lambda: channel)
    manager.connections["10001:20001:srv"] = cast(
        Any, SimpleNamespace(get_transport=lambda: transport)
    )
    output = AsyncMock()
    monkeypatch.setattr(ssh_manager_module, "COMMAND_TIMEOUT", 0.3)

    result = await manager.execute_command_stream("10001", "20001", "srv", "sleep 1", output)

    assert result == EXIT_CODE_TIMEOUT
    assert channel.closed is True
    assert manager.active_channels == {}
    assert "状态未知" in output.await_args.args[0]


@pytest.mark.asyncio
async def test_password_setup_is_rejected_in_group_chat():
    context = Mock(current_user_id=10001, current_group_id=20001)
    context.end_session = AsyncMock()
    session             = SessionStub(
        {
            SessionKeys.STEP         : "auth_type",
            SessionKeys.SERVER_CONFIG: {
                "name"    : "srv",
                "host"    : "example.com",
                "port"    : 22,
                "username": "root",
            },
        }
    )

    result = await ssh_session_handlers._handle_adding_session(
        "password",
        context,
        session,
        MagicMock(),
    )

    assert "私聊" in result[0]["data"]["text"]
    assert session.get(SessionKeys.STEP) == "auth_type"
    context.end_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_private_password_setup_keeps_plaintext_out_of_session_state():
    context = Mock(current_user_id=10001, current_group_id=None)
    context.end_session = AsyncMock()
    manager             = MagicMock()
    manager.add_server = AsyncMock(return_value=True)
    session = SessionStub(
        {
            SessionKeys.STEP         : "password",
            SessionKeys.SERVER_CONFIG: {
                "name"     : "srv",
                "host"     : "example.com",
                "port"     : 22,
                "username" : "root",
                "auth_type": "password",
            },
        }
    )

    await ssh_session_handlers._handle_adding_session(" top-secret ", context, session, manager)

    kwargs = manager.add_server.await_args.kwargs
    assert kwargs["password"] == " top-secret "
    assert "password" not in session.get(SessionKeys.SERVER_CONFIG)
    context.end_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_corrupt_add_session_is_ended_instead_of_raising():
    context = Mock(current_user_id=10001, current_group_id=None)
    context.end_session = AsyncMock()
    session             = SessionStub(
        {
            SessionKeys.STEP         : "password",
            SessionKeys.SERVER_CONFIG: {},
        }
    )

    result = await ssh_session_handlers._handle_adding_session(
        "secret",
        context,
        session,
        MagicMock(),
    )

    assert "状态无效" in result[0]["data"]["text"]
    context.end_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_agent_add_failure_does_not_report_success_or_end_session():
    context = Mock(current_user_id=10001, current_group_id=None)
    context.end_session = AsyncMock()
    manager             = MagicMock()
    manager.add_server = AsyncMock(return_value=False)
    session = SessionStub(
        {
            SessionKeys.STEP         : "auth_type",
            SessionKeys.SERVER_CONFIG: {
                "name"    : "srv",
                "host"    : "example.com",
                "port"    : 22,
                "username": "root",
            },
        }
    )

    result = await ssh_session_handlers._handle_adding_session("agent", context, session, manager)

    assert "保存失败" in result[0]["data"]["text"]
    context.end_session.assert_not_awaited()


def test_session_without_plugin_identity_cannot_own_qingssh_job():
    class AnonymousSession:
        def get(self, key, default=None):
            values = {
                SessionKeys.SERVER_NAME : "srv",
                SessionKeys.STATE       : "executing",
                SessionKeys.CURRENT_TASK: "job",
            }
            return values.get(key, default)

    assert not ssh_session_handlers._session_owns_job(
        cast(Any, AnonymousSession()),
        server_name = "srv",
        job_id      = "job",
    )


@pytest.mark.asyncio
async def test_connected_session_rejects_overlong_command_before_starting_job():
    context = Mock(current_user_id=10001, current_group_id=20001, config={})
    context.end_session = AsyncMock()
    session             = SessionStub(
        {
            SessionKeys.SERVER_NAME  : "srv",
            SessionKeys.STATE        : "connected",
            SessionKeys.COMMAND_COUNT: 0,
        }
    )
    manager                           = MagicMock()
    manager.is_connected.return_value = True

    result = await ssh_session_handlers._handle_connected_session(
        "x" * 10_001,
        context,
        session,
        manager,
    )

    assert "命令过长" in result[0]["data"]["text"]
    assert session.get(SessionKeys.STATE) == "connected"
    assert not ssh_session_handlers._COMMAND_JOBS


@pytest.mark.asyncio
@pytest.mark.parametrize("alias", ["help", "/help", "ssh帮助", "插件帮助", "帮助"])
async def test_connected_session_help_aliases_do_not_start_remote_commands(alias: str):
    context = Mock(current_user_id=10001, current_group_id=20001)
    context.end_session               = AsyncMock()
    session                           = connected_session()
    manager                           = MagicMock()
    manager.is_connected.return_value = True

    result = await ssh_session_handlers._handle_connected_session(
        alias,
        context,
        session,
        manager,
    )

    assert "SSH 会话帮助" in result[0]["data"]["text"]
    assert "showimg <路径或通配符> [--page N]" in result[0]["data"]["text"]
    assert "*、?、[]" in result[0]["data"]["text"]
    assert "每页 5 张" in result[0]["data"]["text"]
    assert session.get(SessionKeys.STATE) == "connected"
    assert not ssh_session_handlers._COMMAND_JOBS


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["showimg", "SHOWIMG", "showimg\t"])
async def test_showimg_without_pattern_returns_usage_instead_of_running_remote_command(
    command: str,
):
    context = Mock(current_user_id=10001, current_group_id=20001)
    context.end_session               = AsyncMock()
    session                           = connected_session()
    manager                           = MagicMock()
    manager.is_connected.return_value = True
    manager.list_files                = AsyncMock()

    result = await ssh_session_handlers._handle_connected_session(
        command,
        context,
        session,
        manager,
    )

    assert "用法: showimg <路径或通配符> [--page N]" in result[0]["data"]["text"]
    manager.list_files.assert_not_awaited()
    assert session.get(SessionKeys.STATE) == "connected"
    assert not ssh_session_handlers._COMMAND_JOBS


@pytest.mark.parametrize(
    ("command", "expected_pattern", "expected_page"),
    [
        ("showimg ./*", "./*", 1),
        ("showimg ./* --page 2", "./*", 2),
        ("showimg ./plots with spaces/*.png --page=3", "./plots with spaces/*.png", 3),
    ],
)
def test_showimg_request_parser_supports_paths_and_explicit_pages(
    command: str,
    expected_pattern: str,
    expected_page: int,
):
    request = ssh_session_handlers._parse_showimg_request(command)

    assert request.pattern == expected_pattern
    assert request.page == expected_page


@pytest.mark.parametrize(
    ("pattern", "cwd", "expected"),
    [
        ("./*", "/remote", ("/remote", "*")),
        ("./plots/*.png", "/remote", ("/remote/plots", "*.png")),
        ("../charts/plot-?.jpg", "/remote/work", ("/remote/charts", "plot-?.jpg")),
        ("/srv/charts/*.webp", "/remote", ("/srv/charts", "*.webp")),
    ],
)
def test_showimg_listing_resolves_explicit_relative_and_absolute_directories(
    pattern: str,
    cwd: str | None,
    expected: tuple[str, str],
):
    assert ssh_session_handlers._resolve_showimg_listing(pattern, cwd) == expected


@pytest.mark.parametrize(
    "command",
    [
        "showimg ./* --page 0",
        "showimg ./* --page nope",
        "showimg ./* --page",
        "showimg --page 2 ./*",
    ],
)
def test_showimg_request_parser_rejects_invalid_page_options(command: str):
    with pytest.raises(ssh_session_handlers._ShowImageInputError):
        ssh_session_handlers._parse_showimg_request(command)


def test_showimg_listing_rejects_wildcards_in_directory_component():
    with pytest.raises(
        ssh_session_handlers._ShowImageInputError,
        match="目录部分需要明确路径",
    ):
        ssh_session_handlers._resolve_showimg_listing("./run-*/plot.png", "/remote")


@pytest.mark.asyncio
async def test_list_files_applies_wildcard_and_returns_stable_filename_order(tmp_path: Path):
    class SFTP:
        def __init__(self):
            self.closed = False

        @staticmethod
        def listdir(_remote_dir):
            return ["plot-2.png", "notes.txt", "PLOT-0.png", "plot-10.png", "plot-1.png"]

        def close(self):
            self.closed = True

    class Client:
        def __init__(self, sftp):
            self.sftp = sftp

        def open_sftp(self):
            return self.sftp

        @staticmethod
        def get_transport():
            return SimpleNamespace(is_active=lambda: True)

    manager                  = ssh_manager_module.SSHManager(tmp_path)
    sftp                     = SFTP()
    key                      = manager.build_connection_key("10001", "20001", "srv")
    manager.connections[key] = cast(Any, Client(sftp))

    success, files = await manager.list_files(
        "10001",
        "20001",
        "srv",
        "/remote",
        "plot-*.png",
    )

    assert success is True
    assert files == ["plot-1.png", "plot-10.png", "plot-2.png"]
    assert sftp.closed is True


@pytest.mark.asyncio
async def test_list_files_returns_every_match_beyond_the_first_hundred(tmp_path: Path):
    filenames = [f"plot-{index:03}.png" for index in range(125, 0, -1)]

    class SFTP:
        @staticmethod
        def listdir(_remote_dir):
            return filenames

        @staticmethod
        def close():
            return None

    class Client:
        @staticmethod
        def open_sftp():
            return SFTP()

        @staticmethod
        def get_transport():
            return SimpleNamespace(is_active=lambda: True)

    manager                  = ssh_manager_module.SSHManager(tmp_path)
    key                      = manager.build_connection_key("10001", "20001", "srv")
    manager.connections[key] = cast(Any, Client())

    success, files = await manager.list_files(
        "10001",
        "20001",
        "srv",
        "/remote",
        "plot-*.png",
    )

    assert success is True
    assert len(files) == 125
    assert files[0] == "plot-001.png"
    assert files[-1] == "plot-125.png"


@pytest.mark.asyncio
async def test_showimg_path_wildcard_sends_requested_page_with_global_positions(tmp_path: Path):
    context = Mock(
        current_user_id  = 10001,
        current_group_id = 20001,
    )
    context.end_session = AsyncMock()
    context.send_action = AsyncMock()
    session             = SessionStub(
        {
            SessionKeys.SERVER_NAME: "srv",
            SessionKeys.CWD        : "/remote",
        }
    )
    manager                           = MagicMock()
    manager.data_dir                  = tmp_path / "data"
    manager.is_connected.return_value = True
    manager.list_files                = AsyncMock(
        return_value=(
            True,
            [
                "notes.txt",
                *[f"plot-{index:02}.png" for index in range(12, 0, -1)],
            ],
        )
    )

    downloaded_remote_paths: list[str] = []

    async def download(_user, _group, _server, remote, local, **_kwargs):
        downloaded_remote_paths.append(remote)
        Path(local).write_bytes(b"image")
        return True, "ok"

    manager.download_file = AsyncMock(side_effect=download)

    result = await ssh_session_handlers._handle_showimg_command(
        "showimg ./plots/plot-* --page 2",
        context,
        session,
        manager,
        "srv",
    )

    expected_filenames = [
        "plot-06.png",
        "plot-07.png",
        "plot-08.png",
        "plot-09.png",
        "plot-10.png",
    ]
    manager.list_files.assert_awaited_once_with(
        "10001",
        "20001",
        "srv",
        "/remote/plots",
        "plot-*",
    )
    assert downloaded_remote_paths == [f"/remote/plots/{name}" for name in expected_filenames]
    assert context.send_action.await_count == len(expected_filenames)

    for global_index, (expected_filename, action_call) in enumerate(
        zip(expected_filenames, context.send_action.await_args_list, strict=True),
        6,
    ):
        action  = action_call.args[0]
        message = action["params"]["message"]
        assert [segment["type"] for segment in message] == ["text", "image"]
        assert message[0]["data"]["text"] == f"📷 {global_index}/12\n{expected_filename}\n"

    response_text = result[0]["data"]["text"]
    assert "第 2/3 页已按文件名顺序发送 5 张图片" in response_text
    assert "上一页：showimg ./plots/plot-* --page 1" in response_text
    assert "下一页：showimg ./plots/plot-* --page 3" in response_text
    assert list((tmp_path / "data" / "images").iterdir()) == []


@pytest.mark.asyncio
async def test_showimg_rejects_page_beyond_matching_images_before_download(tmp_path: Path):
    context = Mock(
        current_user_id  = 10001,
        current_group_id = 20001,
    )
    context.end_session = AsyncMock()
    context.send_action = AsyncMock()
    session             = SessionStub(
        {
            SessionKeys.SERVER_NAME: "srv",
            SessionKeys.CWD        : "/remote",
        }
    )
    manager                           = MagicMock()
    manager.data_dir                  = tmp_path / "data"
    manager.is_connected.return_value = True
    manager.list_files                = AsyncMock(
        return_value=(True, [f"plot-{index}.png" for index in range(1, 7)])
    )
    manager.download_file = AsyncMock()

    result = await ssh_session_handlers._handle_showimg_command(
        "showimg ./*.png --page 3",
        context,
        session,
        manager,
        "srv",
    )

    assert "页码超出范围：共 2 页、6 张图片" in result[0]["data"]["text"]
    manager.download_file.assert_not_awaited()
    context.send_action.assert_not_awaited()


@pytest.mark.asyncio
async def test_showimg_send_failure_still_removes_downloaded_temp_file(tmp_path: Path):
    context = Mock(
        current_user_id  = 10001,
        current_group_id = 20001,
    )
    context.end_session = AsyncMock()
    context.send_action = AsyncMock(side_effect=RuntimeError("send failed"))
    session = SessionStub(
        {
            SessionKeys.SERVER_NAME: "srv",
            SessionKeys.CWD        : "/remote",
        }
    )
    manager                           = MagicMock()
    manager.data_dir                  = tmp_path / "data"
    manager.is_connected.return_value = True
    manager.list_files = AsyncMock(return_value=(True, ["plot.png"]))

    async def download(_user, _group, _server, _remote, local, **_kwargs):
        Path(local).write_bytes(b"png")
        return True, "ok"

    manager.download_file = AsyncMock(side_effect=download)

    with pytest.raises(RuntimeError, match="send failed"):
        await ssh_session_handlers._handle_showimg_command(
            "showimg plot.png",
            context,
            session,
            manager,
            "srv",
        )

    assert list((tmp_path / "data" / "images").iterdir()) == []


@pytest.mark.asyncio
async def test_server_config_never_persists_plaintext_password(tmp_path):
    stored             = {}
    context            = Mock()
    context.set_secret = lambda key, value: stored.__setitem__(key, value)
    manager = ssh_manager_module.SSHManager(tmp_path, context=context)

    await manager.add_server("srv", "example.com", password="top-secret")

    payload = json.loads((tmp_path / "servers.json").read_text(encoding="utf-8"))
    assert "password" not in payload["srv"]
    assert payload["srv"]["password_ref"] in stored


@pytest.mark.asyncio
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
    manager = SSHManager(tmp_path)
    manager.connections["1:None:example"] = SimpleNamespace(get_transport=lambda: transport)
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


@pytest.mark.asyncio
async def test_qingssh_failed_image_delivery_is_reported(tmp_path):
    from plugins.qingssh.session_handlers import _handle_showimg_command

    async def download(*args, **kwargs):
        Path(args[4]).write_bytes(b"test")
        return (True, "ok")

    manager = SimpleNamespace(
        data_dir     = tmp_path,
        is_connected = lambda *args: True,
        list_files=AsyncMock(return_value=(True, ["one.png"])),
        download_file=download,
    )
    context = SimpleNamespace(
        current_user_id  = 1,
        current_group_id = None,
        send_action=AsyncMock(return_value=False),
    )
    result = await _handle_showimg_command(
        "showimg *.png", context, {"server_name": "test", "cwd": "/tmp"}, manager, "test"
    )
    output = "".join(part.get("data", {}).get("text", "") for part in result)
    assert "发送 0 张" in output and "投递失败" in output


@pytest.mark.parametrize("name", ["server", "server_01", "jump-host"])
def test_server_name_validator_accepts_only_complete_ascii_names(name: str) -> None:
    assert validate_server_name(name) == (True, "")


@pytest.mark.parametrize(
    "name",
    ["", "safe\n", "safe name", "服务器", "x" * 51, "server/other"],
)
def test_server_name_validator_rejects_ambiguous_or_non_ascii_names(name: str) -> None:
    assert validate_server_name(name)[0] is False


@pytest.mark.parametrize("text, expected", [("1", 1), ("22", 22), ("65535", 65535)])
def test_port_validator_accepts_only_bounded_ascii_decimal(text: str, expected: int) -> None:
    assert validate_port(text) == (True, expected, "")


@pytest.mark.parametrize(
    "text",
    ["", "0", "65536", " 22", "22 ", "+22", "22\n", "２２", "22.0"],
)
def test_port_validator_rejects_coercion_and_whitespace(text: str) -> None:
    valid, port, _error = validate_port(text)
    assert valid is False
    assert port == 0


@pytest.mark.parametrize(
    "hostname",
    ["localhost", "example.com", "sub-domain.example", "127.0.0.1", "2001:db8::1"],
)
def test_hostname_validator_accepts_valid_dns_and_ip_values(hostname: str) -> None:
    assert validate_hostname(hostname) == (True, "")


@pytest.mark.parametrize(
    "hostname",
    [
        "",
        "safe\n",
        " evil.example",
        "evil:$(touch x)",
        "2001:db8::zz",
        "256.1.1.1",
        "192.168.001.1",
        "example..com",
        "-example.com",
        "example.com-",
        "example_com",
        "example.com.",
        f"{'x' * 64}.example",
    ],
)
def test_hostname_validator_rejects_malformed_and_injection_values(hostname: str) -> None:
    assert validate_hostname(hostname)[0] is False


def test_command_validator_rejects_empty_or_whitespace_only_commands() -> None:
    assert validate_command("")[0] is False
    assert validate_command(" \t\r\n")[0] is False
    assert validate_command("  pwd  ") == (True, "")


@pytest.mark.parametrize("username", ["root", "user.name", "svc_account", "build-bot"])
def test_username_validator_accepts_safe_ssh_names(username: str) -> None:
    assert validate_username(username) == (True, "")


@pytest.mark.parametrize("username", ["", "bad user", "user@host", "$(id)", "x" * 65])
def test_username_validator_rejects_ambiguous_values(username: str) -> None:
    assert validate_username(username)[0] is False


def test_proxyjump_parser_rejects_local_shells():
    assert ssh_manager_module._parse_proxyjump_command(
        "ssh -W %h:%p -p 2222 -l jumpuser jump-host"
    ) == {
        "jump_host": "jump-host",
        "jump_port": 2222,
        "jump_user": "jumpuser",
    }
    assert ssh_manager_module._parse_proxyjump_command("bash -lc 'nc %h %p'") is None
    assert ssh_manager_module._parse_proxyjump_spec("jumpuser@jump-host:2222") == {
        "jump_host": "jump-host",
        "jump_port": 2222,
        "jump_user": "jumpuser",
    }
    assert ssh_manager_module._parse_proxyjump_spec("first,second") is None
    assert ssh_manager_module._parse_proxyjump_spec("jump:70000") is None


def test_is_cd_command():
    """测试 cd 命令检测"""
    assert path_resolver.is_cd_command("cd") is True
    assert path_resolver.is_cd_command("cd /tmp") is True
    assert path_resolver.is_cd_command("cd\t/tmp") is True
    assert path_resolver.is_cd_command("cd FRB121102") is True
    assert path_resolver.is_cd_command("  cd ..  ") is True
    assert path_resolver.is_cd_command("cd /tmp && find / -name x") is False
    assert path_resolver.is_cd_command("cd /tmp\npwd") is False
    assert path_resolver.is_cd_command("ls") is False
    assert path_resolver.is_cd_command("echo cd") is False
    assert path_resolver.is_cd_command("cdf") is False


def test_build_command_with_cwd():
    """测试有 CWD 时的命令构建"""
    result = path_resolver.build_command("ls", "/home/user/data")
    assert result == "cd /home/user/data || exit\nls"
    # 目录失效时整段脚本都不执行，分号后的命令也不会落到默认目录。
    assert path_resolver.build_command("printf FIRST; printf SECOND", "/missing") == (
        "cd /missing || exit\nprintf FIRST; printf SECOND"
    )
    assert path_resolver.is_cd_command('cd "/tmp/a;b"') is True
    assert path_resolver.is_cd_command("cd /tmp/a\\&b") is True
    assert path_resolver.is_cd_command("cd a;b") is False


def test_build_command_with_env_vars():
    """测试带环境变量的命令构建"""
    import shlex

    cwd    = "/home/user"
    result = path_resolver.build_command("echo $FOO", cwd, {"FOO": "bar"})
    assert f"cd {shlex.quote(cwd)}" in result
    assert "export FOO=" in result
    assert "echo $FOO" in result


def test_extract_cwd_from_output():
    """测试从输出中提取 CWD"""
    # 只接受内部唯一标记后的绝对路径
    assert path_resolver.extract_cwd_from_output("__XQ_CWD__/home/user/data\n") == "/home/user/data"

    # 普通输出中的路径不能伪造 CWD
    assert path_resolver.extract_cwd_from_output("some output\n/home/user/data\n") is None
    assert (
        path_resolver.extract_cwd_from_output("some output\n__XQ_CWD__/home/user/data\n")
        == "/home/user/data"
    )
    assert path_resolver.extract_cwd_from_output("__XQ_CWD__not-absolute\n") is None

    # 无有效路径
    assert path_resolver.extract_cwd_from_output("error message\n") is None
    assert path_resolver.extract_cwd_from_output("") is None
    assert path_resolver.extract_cwd_from_output(None) is None


def test_strip_cwd_markers():

    assert path_resolver.strip_cwd_markers("before\n__XQ_CWD__/tmp\nafter\n") == "before\nafter\n"


def test_resolve_remote_path():
    """测试远程路径解析"""
    # 绝对路径直接返回
    assert path_resolver.resolve_remote_path("/tmp/file.png") == "/tmp/file.png"

    # 相对路径拼接 CWD
    assert (
        path_resolver.resolve_remote_path("image.png", "/home/user/data")
        == "/home/user/data/image.png"
    )

    # 无 CWD 时直接返回文件名
    assert path_resolver.resolve_remote_path("image.png") == "image.png"

    # CWD 末尾有斜杠
    assert (
        path_resolver.resolve_remote_path("image.png", "/home/user/data/")
        == "/home/user/data/image.png"
    )


COMMAND_CANARY = "printf COMMAND_SECRET && token=TOKEN_SECRET"


OUTPUT_CANARY = "REMOTE_RESPONSE_SECRET"


HOST_CANARY = "private-host.internal"


PATH_CANARY = "C:/private/PATH_SECRET/latest.log"


ERROR_CANARY = "EXCEPTION_SECRET"


class _Session:
    def __init__(self) -> None:
        self.values = {
            SessionKeys.STATE: "executing",
        }
        self.plugin_name = "qingssh"

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)

    def set(self, key: str, value: Any) -> None:
        self.values[key] = value


@pytest.mark.asyncio
async def test_qingssh_command_and_response_stay_admin_visible_but_not_in_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    actions     : list[dict[str, Any]] = []
    command_seen: list[str]            = []

    class _Manager:
        data_dir = tmp_path

        async def execute_command_stream(
            self,
            _user_id: str,
            _group_id: str,
            _server: str,
            command: str,
            callback: Any,
            *,
            timeout: float,
        ) -> int:
            command_seen.append(command)
            assert timeout == 0
            await callback(OUTPUT_CANARY)
            return 0

    async def _send_action(action: dict[str, Any]) -> bool:
        actions.append(action)
        return True

    policy = SSHOutputPolicy(
        command_timeout_seconds  = 0,
        qq_send_interval_seconds = 0,
        qq_send_timeout_seconds  = 1,
    )
    session = _Session()
    job_key = (1, None)
    job_id  = uuid.uuid4().hex
    session.set(SessionKeys.SERVER_NAME, HOST_CANARY)
    session.set(SessionKeys.CURRENT_TASK, job_id)

    async def update_session(callback: Any) -> Any:
        return callback(session)

    with caplog.at_level(logging.INFO):
        task = asyncio.create_task(
            qingssh_session_handlers._run_background_command(
                update_session,
                _send_action,
                _Manager(),
                HOST_CANARY,
                COMMAND_CANARY,
                "1",
                "None",
                1,
                None,
                policy,
                job_key = job_key,
                job_id  = job_id,
            )
        )
        qingssh_session_handlers._register_job(
            qingssh_session_handlers._CommandJob(
                key         = job_key,
                server_name = HOST_CANARY,
                job_id      = job_id,
                task        = task,
            )
        )
        await task

    assert command_seen == [COMMAND_CANARY]
    assert OUTPUT_CANARY in "".join(
        text_segments_text(action["params"]["message"]) for action in actions
    )
    for secret in (COMMAND_CANARY, OUTPUT_CANARY, HOST_CANARY):
        assert secret not in caplog.text
    [completed] = logged_events(caplog, "command")
    assert completed.fields["status"] == "completed"
    assert completed.fields["payload"] == redacted_field(COMMAND_CANARY)
    assert all(record.exc_info is None for record in caplog.records)


@pytest.mark.asyncio
async def test_qingssh_path_and_exception_are_fingerprinted_not_logged(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    context = SimpleNamespace(
        request_id = "req-ssh-path",
        secrets    = {"plugins": {"qingssh": {"password": ERROR_CANARY}}},
    )
    manager = SSHManager(tmp_path, context=context)
    key = manager.build_connection_key("1", "None", "server")

    class _Client:
        def get_transport(self):
            return SimpleNamespace(is_active=lambda: True)

        def open_sftp(self):
            raise RuntimeError(ERROR_CANARY)

    manager.connections[key] = _Client()
    local_path               = str(tmp_path / "LOCAL_PATH_SECRET.png")

    with caplog.at_level(logging.ERROR):
        success, admin_message = await manager.download_file(
            "1",
            "None",
            "server",
            PATH_CANARY,
            local_path,
        )

    assert success is False
    assert ERROR_CANARY not in admin_message
    assert public_error_reply(admin_message)["request_id"] == "req-ssh-path"
    logs = "\n".join(record.getMessage() for record in caplog.records)
    assert ERROR_CANARY not in logs
    assert PATH_CANARY not in logs
    assert local_path not in logs
    [failed] = logged_events(caplog, "download")
    assert failed.fields["payload"] == redacted_field("\0".join((PATH_CANARY, local_path)))
    assert failed.fields["error"] == "RuntimeError"
