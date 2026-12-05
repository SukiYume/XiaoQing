"""Minecraft 插件的命令、配置、连接和日志游标契约。"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock

import pytest

from core.interfaces import DeliveryTarget, PluginContextProtocol, PluginPrincipal
from core.message import PluginRequest
from core.router import command_access, resolve_catalog_invocation
from plugins.minecraft import main as mc_main
from plugins.minecraft import main as minecraft
from plugins.minecraft.connection import ConnectionManager, McConnection
from plugins.minecraft.log_monitor import LogBatch, LogMonitor, PlayerEventType
from plugins.minecraft.rcon import (
    RconCommandResult,
    RconConnectResult,
    RconErrorKind,
)
from tests.helpers.app_test_support import run_targeted_schedule
from tests.helpers.assertions import logged_events, redacted_field
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.settings_snapshot import settings_snapshot

PRIVATE_TARGET = DeliveryTarget("private", 10001)
GROUP_TARGET   = DeliveryTarget("group", 20001)
_SERVERS_FILE  = "deployment-servers.json"
# 和生产一样从 plugin.json 发布的 /mc 命令目录；插件只执行 Core 按它解析并检查过权限的子命令。
_MC_COMMANDS = {spec.name: spec.catalog for spec in shipped_commands("minecraft", mc_main.handle)}
MC_ROOT      = _MC_COMMANDS["mc"]


class _Context:
    def __init__(
        self,
        plugin_dir: Path,
        *,
        password: Any = "secret-pass",
        profile: str  = "default",
    ) -> None:
        self.plugin_dir = plugin_dir
        self.data_dir   = plugin_dir / "runtime-data"
        self.request_id = "mc-test-request"
        self.send_action = AsyncMock(return_value=True)
        self.secrets                = {"plugins": {"minecraft": {profile: password}}}
        self.config: dict[str, Any] = {"default_group_ids": [GROUP_TARGET.target_id]}
        servers                     = plugin_dir / _SERVERS_FILE
        if servers.is_file():
            self.config["plugins"] = {
                "minecraft": {"servers": json.loads(servers.read_text(encoding="utf-8"))}
            }

    def get_settings_snapshot(self):
        return settings_snapshot(config=self.config, secrets=self.secrets)

    def get_command_catalog(self):
        return (MC_ROOT,)


class _SettingsFailureContext(_Context):
    """读取设置快照就抛出带敏感字样的内部异常。"""

    def get_settings_snapshot(self):
        raise RuntimeError("TOP-SECRET-INTERNAL")


class _FakeRconClient:
    instances: ClassVar[list[_FakeRconClient]] = []
    next_connect_result = RconConnectResult(success=True)

    def __init__(self, host: str, port: int, password: str) -> None:
        self.host                = host
        self.port                = port
        self.password            = password
        self.connected           = False
        self.disconnected        = False
        self.commands: list[str] = []
        self.command_result = RconCommandResult(success=True, response="ok")
        type(self).instances.append(self)

    async def connect(self) -> RconConnectResult:
        result         = type(self).next_connect_result
        self.connected = result.success
        return result

    async def command(self, command: str) -> RconCommandResult:
        self.commands.append(command)
        return self.command_result

    async def disconnect(self) -> None:
        self.connected    = False
        self.disconnected = True


class _FailingCleanupClient:
    async def disconnect(self) -> None:
        raise RuntimeError("close failed")


@pytest.fixture(autouse=True)
def reset_minecraft_runtime(monkeypatch: pytest.MonkeyPatch) -> ConnectionManager:
    manager = ConnectionManager()
    monkeypatch.setattr(mc_main, "_manager", manager)
    monkeypatch.setattr(mc_main, "_schedule_lock", asyncio.Lock())
    mc_main._event_buckets.clear()  # noqa: SLF001 - 隔离进程内限流状态。
    mc_main._delivery_cursor = 0  # noqa: SLF001
    _FakeRconClient.instances.clear()
    _FakeRconClient.next_connect_result = RconConnectResult(success=True)
    yield manager
    mc_main._event_buckets.clear()  # noqa: SLF001


def _context(
    tmp_path: Path,
    *,
    password: Any = "secret-pass",
    profile: str  = "default",
) -> PluginContextProtocol:
    return cast(
        PluginContextProtocol,
        cast(object, _Context(tmp_path, password=password, profile=profile)),
    )


def _write_config(tmp_path: Path, server: dict[str, Any], *, profile: str = "default") -> None:
    """登记这次测试的部署配置 ``plugins.minecraft.servers``；之后建的 ``_Context`` 会带上它。"""

    (tmp_path / _SERVERS_FILE).write_text(json.dumps({profile: server}), encoding="utf-8")


def _server_config(**overrides: Any) -> dict[str, Any]:
    server: dict[str, Any] = {
        "host"    : "127.0.0.1",
        "port"    : 25575,
        "log_file": "",
    }
    server.update(overrides)
    return server


def _connection(
    target: DeliveryTarget,
    *,
    client: Any  = None,
    monitor: Any = None,
    host: str    = "127.0.0.1",
    port: int    = 25575,
) -> McConnection:
    return McConnection(
        host        = host,
        port        = port,
        target      = target,
        rcon_client = cast(Any, client),
        log_monitor = cast(Any, monitor),
    )


@pytest.mark.parametrize(
    "command,args,required",
    [
        ("mc", "say", None),
        ("mc", "tell", None),
        ("mc", "list", None),
        ("mc", "status", None),
        ("mc", "help", None),
        ("mc", "connect", "bot_admin"),
        ("mc", "disconnect", "bot_admin"),
        ("mc", "run", "bot_admin"),
        ("mcconnect", "", "bot_admin"),
        ("mcdisconnect", "", "bot_admin"),
    ],
)
def test_members_can_chat_and_admins_can_control_the_server(command, args, required) -> None:
    member = PluginPrincipal(kind="user", user_id=42, group_id=200)
    node = resolve_catalog_invocation(_MC_COMMANDS[command], args).node
    assert command_access(node, member) == required
    assert command_access(node, member, is_bot_admin=True) is None


class TestMinecraftConfiguration:
    @pytest.mark.asyncio
    async def test_connect_reads_local_profile_without_exposing_password(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        _write_config(tmp_path, _server_config())
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)

        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))

        text = result[0]["data"]["text"]
        conn = reset_minecraft_runtime.get_connection(PRIVATE_TARGET)
        assert "已连接到 127.0.0.1:25575" in text
        assert "secret-pass" not in text
        assert conn is not None
        assert not hasattr(conn, "password")
        assert _FakeRconClient.instances[0].password == "secret-pass"

    @pytest.mark.asyncio
    async def test_missing_config_returns_fixed_error(self, tmp_path: Path) -> None:
        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))
        assert "plugins.minecraft.servers" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_connect_without_profile_returns_usage(self, tmp_path: Path) -> None:
        result = await mc_main._handle_connect("", PRIVATE_TARGET, _context(tmp_path))
        assert "用法: /mc connect <配置名>" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("profile", ["default C:/sensitive.log", "服务器"])
    async def test_invalid_profile_name_is_rejected(
        self,
        tmp_path: Path,
        profile: str,
    ) -> None:
        _write_config(tmp_path, _server_config())
        result = await mc_main._handle_connect(
            profile,
            PRIVATE_TARGET,
            _context(tmp_path),
        )
        assert "配置名必须" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "server, expected",
        [
            (_server_config(host=" bad"), "host 无效"),
            (_server_config(port=True), "port 必须"),
            (_server_config(port=0), "port 必须"),
            (_server_config(port=65536), "port 必须"),
            (_server_config(log_file=7), "log_file 无效"),
            (_server_config(log_file=" bad.log"), "log_file 无效"),
            (_server_config(log_file="bad\0.log"), "log_file 无效"),
        ],
    )
    async def test_invalid_profile_fields_are_rejected(
        self,
        tmp_path: Path,
        server: dict[str, Any],
        expected: str,
    ) -> None:
        _write_config(tmp_path, server)
        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))
        assert expected in result[0]["data"]["text"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "password",
        ["", "bad\0secret", pytest.param("x" * 4097, id="too-long"), 7],
    )
    async def test_invalid_secret_values_are_rejected(
        self,
        tmp_path: Path,
        password: Any,
    ) -> None:
        _write_config(tmp_path, _server_config())
        result = await mc_main._handle_connect(
            "default",
            PRIVATE_TARGET,
            _context(tmp_path, password=password),
        )
        assert "password 为空" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_public_profile_cannot_contain_password(self, tmp_path: Path) -> None:
        _write_config(tmp_path, _server_config(password="legacy-password"))
        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))
        assert "必须写入 config/secrets.json" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_missing_secret_is_rejected(self, tmp_path: Path) -> None:
        _write_config(tmp_path, _server_config())
        result = await mc_main._handle_connect(
            "default",
            PRIVATE_TARGET,
            _context(tmp_path, password=None),
        )
        assert "未找到 config/secrets.json" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_non_object_servers_and_missing_profile_are_rejected(
        self, tmp_path: Path
    ) -> None:
        (tmp_path / _SERVERS_FILE).write_text("[]", encoding="utf-8")
        non_object = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))
        (tmp_path / _SERVERS_FILE).write_text("{}", encoding="utf-8")
        missing = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))
        assert "plugins.minecraft.servers 必须是对象" in non_object[0]["data"]["text"]
        assert "未找到指定服务器配置" in missing[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_invalid_optional_log_path_does_not_block_rcon(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        _write_config(tmp_path, _server_config(log_file="missing.log"))
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)

        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))

        conn = reset_minecraft_runtime.get_connection(PRIVATE_TARGET)
        assert "仅连接 RCON" in result[0]["data"]["text"]
        assert conn is not None and conn.log_monitor is None
        assert _FakeRconClient.instances[0].connected is True

    @pytest.mark.asyncio
    async def test_relative_log_path_is_resolved_from_plugin_directory(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_text("old history\n", encoding="utf-8")
        _write_config(tmp_path, _server_config(log_file="latest.log"))
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)

        result = await mc_main._handle_connect("default", GROUP_TARGET, _context(tmp_path))

        conn = reset_minecraft_runtime.get_connection(GROUP_TARGET)
        assert "已启用" in result[0]["data"]["text"]
        assert conn is not None and conn.log_monitor is not None
        assert conn.log_monitor.log_path == log_path.resolve()
        assert conn.log_monitor._last_position == log_path.stat().st_size  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_typed_connect_failure_is_returned_without_publishing(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        _write_config(tmp_path, _server_config())
        _FakeRconClient.next_connect_result = RconConnectResult(
            False,
            error_kind    = RconErrorKind.AUTH,
            error_message = "RCON 认证失败，请检查密码",
        )
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)

        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))

        assert "认证失败" in result[0]["data"]["text"]
        assert reset_minecraft_runtime.get_connection(PRIVATE_TARGET) is None

    @pytest.mark.asyncio
    async def test_failed_constructor_leaves_target_disconnected(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        _write_config(tmp_path, _server_config())

        def explode(*_args: Any) -> Any:
            raise RuntimeError("SECRET-CONSTRUCTOR-DETAIL")

        monkeypatch.setattr(mc_main, "RconClient", explode)
        with pytest.raises(RuntimeError, match="SECRET-CONSTRUCTOR-DETAIL"):
            await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))
        assert reset_minecraft_runtime.get_connection(PRIVATE_TARGET) is None

    @pytest.mark.asyncio
    async def test_log_monitor_setup_error_falls_back_to_rcon_only(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        (tmp_path / "latest.log").write_bytes(b"")
        _write_config(tmp_path, _server_config(log_file="latest.log"))
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)
        real_resolve = Path.resolve

        def resolve(self: Path, *args: Any, **kwargs: Any) -> Path:
            if self.name == "latest.log":
                raise OSError("cannot resolve log path")
            return real_resolve(self, *args, **kwargs)

        # 日志文件存在，但解析真实路径时系统报错：只丢掉日志监控，RCON 照常连接。
        monkeypatch.setattr(Path, "resolve", resolve)
        result = await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))

        conn = reset_minecraft_runtime.get_connection(PRIVATE_TARGET)
        assert "仅连接 RCON" in result[0]["data"]["text"]
        assert conn is not None and conn.log_monitor is None
        assert _FakeRconClient.instances[0].connected is True


class TestMinecraftCommands:
    @pytest.mark.asyncio
    async def test_help_does_not_require_event_identity(self, tmp_path: Path) -> None:
        result = await mc_main.handle(
            PluginRequest(command="mc", args="help", event={}), _context(tmp_path)
        )
        help_text = result[0]["data"]["text"]
        assert "Minecraft RCON" in help_text
        assert all(f"/mc {command}" in help_text for command in ("connect", "say", "tell", "list"))

    @pytest.mark.asyncio
    async def test_mcconnect_and_mcdisconnect_commands_route_to_same_target(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        _write_config(tmp_path, _server_config())
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)
        context = _context(tmp_path)

        connected = await mc_main.handle(
            PluginRequest(command="mcconnect", args="default", event={"user_id": 9}), context
        )
        status = await mc_main.handle(
            PluginRequest(command="mc", args="status", event={"user_id": 9}), context
        )
        disconnected = await mc_main.handle(
            PluginRequest(command="mcdisconnect", args="", event={"user_id": 9}), context
        )

        assert "已连接" in connected[0]["data"]["text"]
        assert "连接状态" in status[0]["data"]["text"]
        assert "已断开" in disconnected[0]["data"]["text"]
        assert reset_minecraft_runtime.all_connections() == []

    @pytest.mark.asyncio
    async def test_primary_mc_entry_routes_connect_command_and_disconnect(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _write_config(tmp_path, _server_config())
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)
        context = _context(tmp_path)

        connected = await mc_main.handle(
            PluginRequest(command="mc", args="connect default", event={"user_id": 10}), context
        )
        client = _FakeRconClient.instances[0]
        client.command_result = RconCommandResult(True, response="players: 1")
        command = await mc_main.handle(
            PluginRequest(command="mc", args="list", event={"user_id": 10}), context
        )
        disconnected = await mc_main.handle(
            PluginRequest(command="mc", args="disconnect", event={"user_id": 10}), context
        )

        assert "已连接" in connected[0]["data"]["text"]
        assert "players: 1" in command[0]["data"]["text"]
        assert "已断开" in disconnected[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_connect_cancellation_propagates(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _write_config(tmp_path, _server_config())

        class CancelConnect(_FakeRconClient):
            async def connect(self) -> RconConnectResult:
                raise asyncio.CancelledError

        monkeypatch.setattr(mc_main, "RconClient", CancelConnect)
        with pytest.raises(asyncio.CancelledError):
            await mc_main._handle_connect("default", PRIVATE_TARGET, _context(tmp_path))

    @pytest.mark.asyncio
    async def test_unknown_command(self, tmp_path: Path) -> None:
        context = _context(tmp_path)
        unknown = await mc_main.handle(
            PluginRequest(command="other", args="", event={"user_id": 9}), context
        )
        assert unknown[0]["data"]["text"] == "未知命令"

    @pytest.mark.asyncio
    async def test_chat_goes_in_as_text_and_server_commands_need_the_run_node(
        self,
        reset_minecraft_runtime: ConnectionManager,
        tmp_path: Path,
    ) -> None:
        client = _FakeRconClient("group", 25575, "p")
        client.command_result = RconCommandResult(True, response="")
        await reset_minecraft_runtime.replace_connection(_connection(GROUP_TARGET, client=client))
        member = _context(tmp_path)
        event  = {
            "user_id" : 30001,
            "group_id": GROUP_TARGET.target_id,
            "sender"  : {"card": "阿青", "nickname": "qing"},
        }

        said = await mc_main.handle(
            PluginRequest(command="mc", args='say 大家好 @e\n/op me "引号"', event=event), member
        )
        told = await mc_main.handle(
            PluginRequest(command="mc", args="tell Steve 来挖矿", event=event), member
        )
        bad = await mc_main.handle(
            PluginRequest(command="mc", args="tell @a 你好", event=event), member
        )
        bare = await mc_main.handle(
            PluginRequest(command="mc", args="op Steve", event=event), member
        )

        assert said[0]["data"]["text"] == "✅ 已发到游戏"
        assert told[0]["data"]["text"] == "✅ 已悄悄发给 Steve"
        assert bad[0]["data"]["text"].startswith("用法: /mc tell")
        # 未知内容不当服务器命令：要执行就走 /mc run，它在 plugin.json 里只给 Bot 管理员。
        assert "/mc run" in bare[0]["data"]["text"]
        say_command, tell_command = client.commands
        _, target, component = say_command.split(" ", 2)
        assert target == "@a"
        # 发言整体是一个文本组件：@e、换行后的“命令”和引号都只是文字。
        assert json.loads(component) == [
            "",
            {"text": "[QQ] ", "color": "aqua"},
            {"text": '<阿青> 大家好 @e /op me "引号"'},
        ]
        assert tell_command.startswith("tellraw Steve ")
        assert "<阿青> 悄悄对你说: 来挖矿" in tell_command

        client.command_result = RconCommandResult(True, response="There are 1 of 20: Steve")
        listed = await mc_main.handle(PluginRequest(command="mc", args="list", event=event), member)
        ran = await mc_main.handle(
            PluginRequest(command="mc", args="run time set day", event=event), member
        )
        usage = await mc_main.handle(PluginRequest(command="mc", args="run", event=event), member)
        assert "There are 1 of 20" in listed[0]["data"]["text"]
        assert "There are 1 of 20" in ran[0]["data"]["text"]
        assert usage[0]["data"]["text"] == "用法: /mc run <服务器命令>"
        assert client.commands[2:] == ["list", "time set day"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "bypass",
        [
            '"run" stop',
            "-- run stop",
            "'执行' stop",
            '"disconnect"',
            "-- disconnect",
            '"connect" x',
        ],
    )
    async def test_admin_subcommands_run_only_on_the_node_core_checked(
        self,
        bypass: str,
        reset_minecraft_runtime: ConnectionManager,
        tmp_path: Path,
    ) -> None:
        client = _FakeRconClient("group", 25575, "p")
        await reset_minecraft_runtime.replace_connection(_connection(GROUP_TARGET, client=client))
        member = PluginPrincipal(
            kind       = "user",
            user_id    = 30001,
            group_id   = GROUP_TARGET.target_id,
            group_role = "member",
        )
        event = {"user_id": 30001, "group_id": GROUP_TARGET.target_id}

        # 引号或 -- 让 Core 停在所有人可用的根命令上：普通成员能进到插件，插件不把它当成管理命令。
        assert command_access(resolve_catalog_invocation(MC_ROOT, bypass).node, member) is None
        refused = await mc_main.handle(
            PluginRequest(command="mc", args=bypass, event=event), _context(tmp_path)
        )
        assert refused[0]["data"]["text"].startswith("❓ 没有这个用法")
        assert client.commands == []
        assert reset_minecraft_runtime.get_connection(GROUP_TARGET) is not None

        # 正常写法和别名由 Core 解析到 run：普通成员在 Core 就被拒绝，Bot 管理员照常执行。
        normal = resolve_catalog_invocation(MC_ROOT, "执行 stop").node
        assert command_access(normal, member) == "bot_admin"
        await mc_main.handle(
            PluginRequest(command="mc", args="执行 stop", event=event), _context(tmp_path)
        )
        assert client.commands == ["stop"]

    @pytest.mark.asyncio
    async def test_group_connection_forwards_logs_only_to_push_target_groups(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        (tmp_path / "latest.log").write_text("old history\n", encoding="utf-8")
        _write_config(tmp_path, _server_config(log_file="latest.log"))
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)
        other = DeliveryTarget("group", 20002)

        result = await mc_main._handle_connect("default", other, _context(tmp_path))

        conn = reset_minecraft_runtime.get_connection(other)
        assert "不在日志转发的目标群" in result[0]["data"]["text"]
        assert conn is not None and conn.log_monitor is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("group_ids", "enabled"),
        [([20002], True), (["20002"], True), ([], False), (None, False), ([20002, False], False)],
    )
    async def test_schedule_targets_in_the_deployment_config_decide_log_forwarding(
        self,
        monkeypatch,
        tmp_path,
        reset_minecraft_runtime,
        group_ids,
        enabled,
    ) -> None:
        (tmp_path / "latest.log").write_text("old history\n", encoding="utf-8")
        _write_config(tmp_path, _server_config(log_file="latest.log"))
        monkeypatch.setattr(mc_main, "RconClient", _FakeRconClient)
        target                                              = DeliveryTarget("group", 20002)
        context                                             = _Context(tmp_path)
        context.config["plugins"]["minecraft"]["schedules"] = {
            "check_log": {"group_ids": group_ids}
        }
        result = await mc_main._handle_connect(
            "default", target, cast(PluginContextProtocol, cast(object, context))
        )
        conn = reset_minecraft_runtime.get_connection(target)
        assert conn is not None
        assert (conn.log_monitor is not None) == enabled
        assert ("日志监控: ✅ 已启用" in result[0]["data"]["text"]) == enabled

    @pytest.mark.asyncio
    async def test_command_success_empty_failure_and_target_isolation(
        self,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        private_client = _FakeRconClient("private", 25575, "p")
        group_client   = _FakeRconClient("group", 25576, "p")
        private_client.command_result = RconCommandResult(True, response="players: 3")
        group_client.command_result = RconCommandResult(True, response="")
        await reset_minecraft_runtime.replace_connection(
            _connection(PRIVATE_TARGET, client=private_client)
        )
        await reset_minecraft_runtime.replace_connection(
            _connection(GROUP_TARGET, client=group_client)
        )

        private                       = await mc_main._handle_mc_command("list", PRIVATE_TARGET)
        empty                         = await mc_main._handle_mc_command("save-all", GROUP_TARGET)
        private_client.command_result = RconCommandResult(
            False,
            error_kind    = RconErrorKind.TIMEOUT,
            error_message = "RCON 操作超时，未收到完整响应",
        )
        failed = await mc_main._handle_mc_command("list", PRIVATE_TARGET)

        assert "players: 3" in private[0]["data"]["text"]
        assert "空响应" in empty[0]["data"]["text"]
        assert "操作超时" in failed[0]["data"]["text"]
        assert private_client.commands == ["list", "list"]
        assert group_client.commands == ["save-all"]

    @pytest.mark.asyncio
    async def test_command_requires_connection_client_and_nonempty_input(
        self,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        missing = await mc_main._handle_mc_command("list", PRIVATE_TARGET)
        await reset_minecraft_runtime.replace_connection(_connection(PRIVATE_TARGET))
        closed = await mc_main._handle_mc_command("list", PRIVATE_TARGET)
        client = _FakeRconClient("private", 25575, "p")
        await reset_minecraft_runtime.replace_connection(_connection(PRIVATE_TARGET, client=client))
        empty = await mc_main._handle_mc_command("   ", PRIVATE_TARGET)
        assert "未连接" in missing[0]["data"]["text"]
        assert "已关闭" in closed[0]["data"]["text"]
        assert "请提供" in empty[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_missing_disconnect_and_status_are_explicit(self) -> None:
        disconnected = await mc_main._handle_disconnect(PRIVATE_TARGET)
        status       = mc_main._handle_status_command(PRIVATE_TARGET)
        assert "当前无连接" in disconnected[0]["data"]["text"]
        assert "未连接到任何服务器" in status[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_command_exception_is_fixed_and_cancellation_propagates(
        self,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        class ExplodingClient:
            async def command(self, _command: str) -> RconCommandResult:
                raise RuntimeError("SECRET-COMMAND-DETAIL")

        await reset_minecraft_runtime.replace_connection(
            _connection(PRIVATE_TARGET, client=cast(Any, ExplodingClient()))
        )
        failed = await mc_main._handle_mc_command("list", PRIVATE_TARGET)
        assert failed[0]["data"]["text"] == "❌ RCON 命令执行失败，请重新连接后重试"

        class CancelledClient:
            async def command(self, _command: str) -> RconCommandResult:
                raise asyncio.CancelledError

        await reset_minecraft_runtime.replace_connection(
            _connection(PRIVATE_TARGET, client=cast(Any, CancelledClient()))
        )
        with pytest.raises(asyncio.CancelledError):
            await mc_main._handle_mc_command("list", PRIVATE_TARGET)

    @pytest.mark.asyncio
    async def test_response_strips_controls_and_obeys_dual_budget(
        self,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        client                = _FakeRconClient("private", 25575, "p")
        client.command_result = RconCommandResult(
            True,
            response="\x1b[31mSECRET\x1b[0m\x00" + "🧱" * 5000,
        )
        await reset_minecraft_runtime.replace_connection(_connection(PRIVATE_TARGET, client=client))

        result = await mc_main._handle_mc_command("list", PRIVATE_TARGET)
        text   = result[0]["data"]["text"]

        assert "\x1b" not in text and "\x00" not in text
        assert "响应已截断" in text
        assert len(text) <= mc_main.MC_MAX_RESPONSE_CHARS + 2
        assert len(text.encode("utf-8")) <= mc_main.MC_MAX_RESPONSE_BYTES + len("📤 ".encode())

    @pytest.mark.asyncio
    async def test_truncated_rcon_response_is_labeled(
        self,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        client                = _FakeRconClient("private", 25575, "p")
        client.command_result = RconCommandResult(
            True,
            response  = "partial response",
            truncated = True,
        )
        await reset_minecraft_runtime.replace_connection(_connection(PRIVATE_TARGET, client=client))

        result = await mc_main._handle_mc_command("list", PRIVATE_TARGET)

        assert "响应可能不完整" in result[0]["data"]["text"]

    @pytest.mark.asyncio
    async def test_handle_cancellation_propagates(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        _write_config(tmp_path, _server_config())

        class CancelConnect(_FakeRconClient):
            async def connect(self) -> RconConnectResult:
                raise asyncio.CancelledError

        monkeypatch.setattr(mc_main, "RconClient", CancelConnect)
        with pytest.raises(asyncio.CancelledError):
            await mc_main.handle(
                PluginRequest(command="mc", args="connect default", event={"user_id": 1}),
                _context(tmp_path),
            )


class TestConnectionManager:
    @pytest.mark.asyncio
    async def test_replace_is_atomic_and_closes_old_client(self) -> None:
        manager    = ConnectionManager()
        old_client = _FakeRconClient("old", 25575, "p")
        new_client = _FakeRconClient("new", 25575, "p")
        old = _connection(PRIVATE_TARGET, client=old_client, host="old")
        new = _connection(PRIVATE_TARGET, client=new_client, host="new")
        await manager.replace_connection(old)

        replaced = await manager.replace_connection(new)

        assert replaced is old
        assert old_client.disconnected is True
        assert old.rcon_client is None
        assert manager.get_connection(PRIVATE_TARGET) is new

    @pytest.mark.asyncio
    async def test_disconnect_missing_and_snapshot_are_safe(self) -> None:
        manager = ConnectionManager()
        conn    = _connection(PRIVATE_TARGET)
        await manager.replace_connection(conn)
        snapshot = manager.all_connections()
        snapshot.clear()
        assert manager.get_connection(PRIVATE_TARGET) is conn
        assert await manager.disconnect_connection(GROUP_TARGET) is None
        assert await manager.disconnect_connection(PRIVATE_TARGET) is conn

    @pytest.mark.asyncio
    async def test_cleanup_all_continues_after_one_client_fails(self) -> None:
        manager = ConnectionManager()
        healthy = _FakeRconClient("healthy", 25575, "p")
        await manager.replace_connection(
            _connection(PRIVATE_TARGET, client=cast(Any, _FailingCleanupClient()))
        )
        await manager.replace_connection(_connection(GROUP_TARGET, client=healthy))

        await manager.cleanup_all()

        assert healthy.disconnected is True
        assert manager.all_connections() == []

    @pytest.mark.asyncio
    async def test_cleanup_cancellation_propagates_after_registry_is_cleared(self) -> None:
        class CancelCleanupClient:
            async def disconnect(self) -> None:
                raise asyncio.CancelledError

        manager = ConnectionManager()
        await manager.replace_connection(
            _connection(PRIVATE_TARGET, client=cast(Any, CancelCleanupClient()))
        )
        with pytest.raises(asyncio.CancelledError):
            await manager.cleanup_all()
        assert manager.all_connections() == []

    @pytest.mark.asyncio
    async def test_shutdown_clears_connections_and_rate_state(
        self,
        reset_minecraft_runtime: ConnectionManager,
    ) -> None:
        manager = reset_minecraft_runtime
        client  = _FakeRconClient("host", 25575, "p")
        await manager.replace_connection(_connection(PRIVATE_TARGET, client=client))
        mc_main._event_buckets[("host", 25575, "private", 10001)] = mc_main._EventTokenBucket()
        mc_main._delivery_cursor                                  = 4

        await mc_main.shutdown(None)

        assert client.disconnected is True
        assert manager.all_connections() == []
        assert mc_main._event_buckets == {}
        assert mc_main._delivery_cursor == 0


class TestLogMonitor:
    def test_parse_supported_events_and_keep_full_death_message(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize() is True
        lines = [
            "[12:00:00] [Server thread/INFO]: <Steve> hello\n",
            "[12:00:01] [Server thread/INFO]: Alex joined the game\n",
            "[12:00:02] [Server thread/INFO]: Alex left the game\n",
            "[12:00:03] [Server thread/INFO]: Steve was slain by Zombie\n",
            "[12:00:04] [Server thread/INFO]: Steve has made the advancement [Stone Age]\n",
            "[12:00:05] [Server thread/INFO]: server tick complete\n",
            "[12:00:05] [Server thread/WARN]: ignored\n",
        ]
        with log_path.open("a", encoding="utf-8") as file:
            file.writelines(lines)

        batch = monitor.check_updates()

        assert [event.event_type for event in batch.events] == [
            PlayerEventType.CHAT,
            PlayerEventType.JOIN,
            PlayerEventType.LEAVE,
            PlayerEventType.DEATH,
            PlayerEventType.ADVANCEMENT,
        ]
        assert batch.events[3].message == "was slain by Zombie"
        assert not hasattr(batch.events[0], "raw_line")

    def test_unterminated_line_is_delivered_only_after_newline(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        with log_path.open("ab") as file:
            file.write(b"[12:00:00] [Server thread/INFO]: <Steve> partial")

        incomplete = monitor.check_updates()
        assert incomplete.events == []
        assert monitor.commit(incomplete) is True
        with log_path.open("ab") as file:
            file.write(b" message\n")
        complete = monitor.check_updates()
        assert [event.message for event in complete.events] == ["partial message"]

    def test_bounded_tail_reports_exact_skip_and_retains_latest_events(
        self, tmp_path: Path
    ) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        # 积压的日志超过一次读取的上限（1 MiB）。
        payload = (b"ignored line\n" * 90_000) + (
            b"[12:00:00] [Server thread/INFO]: <Steve> bounded\n"
        )
        log_path.write_bytes(payload)
        assert len(payload) > monitor.MAX_READ_BYTES
        read_start  = len(payload) - monitor.MAX_READ_BYTES
        partial     = read_start > 0 and payload[read_start - 1 : read_start] != b"\n"
        partial_end = payload.find(b"\n", read_start) + 1 if partial else read_start

        batch = monitor.check_updates()

        assert batch.skipped_bytes == partial_end
        assert batch.skipped_lines == payload[:read_start].count(b"\n") + int(partial)
        assert [event.message for event in batch.events] == ["bounded"]
        assert monitor._last_position == 0  # noqa: SLF001
        assert monitor.commit(batch) is True
        assert monitor._last_position == log_path.stat().st_size  # noqa: SLF001

    def test_event_retention_is_bounded_and_counts_all_matches(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        lines    = "".join(
            f"[12:00:00] [Server thread/INFO]: <Player{index % 100}> message-{index}\n"
            for index in range(1500)
        )
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        log_path.write_text(lines, encoding="utf-8")
        assert log_path.stat().st_size < monitor.MAX_READ_BYTES

        batch = monitor.check_updates()

        assert batch.matched_total == 1500
        assert batch.dropped_events == 500
        assert len(batch.events) == 1000
        assert batch.events[0].message == "message-500"
        assert batch.events[-1].message == "message-1499"

    def test_truncation_with_same_identity_restarts_from_zero(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        log_path.write_text(
            "[12:00:00] [Server thread/INFO]: <Steve> a very long first message\n",
            encoding="utf-8",
        )
        first = monitor.check_updates()
        assert monitor.commit(first)
        log_path.write_text(
            "[1:00:00] [Server thread/INFO]: A joined the game\n",
            encoding="utf-8",
        )

        rotated = monitor.check_updates()

        assert [event.player for event in rotated.events] == ["A"]
        assert rotated.cursor_after == log_path.stat().st_size

    def test_persisted_cursor_survives_restart(self, tmp_path: Path) -> None:
        log_path   = tmp_path / "latest.log"
        state_path = tmp_path / "state" / "cursor.json"
        log_path.write_bytes(b"")
        first_monitor = LogMonitor(str(log_path), state_path=state_path)
        assert first_monitor.initialize()
        with log_path.open("a", encoding="utf-8") as file:
            file.write("[12:00:00] [Server thread/INFO]: A joined the game\n")
        first_batch = first_monitor.check_updates()
        assert first_monitor.commit(first_batch)

        second_monitor = LogMonitor(str(log_path), state_path=state_path)
        assert second_monitor.initialize()
        with log_path.open("a", encoding="utf-8") as file:
            file.write("[12:00:01] [Server thread/INFO]: B joined the game\n")
        second_batch = second_monitor.check_updates()

        assert [event.player for event in second_batch.events] == ["B"]

    def test_corrupt_cursor_starts_at_current_end(self, tmp_path: Path) -> None:
        log_path   = tmp_path / "latest.log"
        state_path = tmp_path / "cursor.json"
        log_path.write_text(
            "[12:00:00] [Server thread/INFO]: Old joined the game\n",
            encoding="utf-8",
        )
        state_path.write_text('{"version": 2, "position": 0}', encoding="utf-8")
        monitor = LogMonitor(str(log_path), state_path=state_path)
        assert monitor.initialize()
        with log_path.open("a", encoding="utf-8") as file:
            file.write("[12:00:01] [Server thread/INFO]: New joined the game\n")

        batch = monitor.check_updates()

        assert [event.player for event in batch.events] == ["New"]

    def test_cursor_identity_mismatch_or_position_past_eof_replays_from_zero(
        self,
        tmp_path: Path,
    ) -> None:
        log_path   = tmp_path / "latest.log"
        state_path = tmp_path / "cursor.json"
        log_path.write_text(
            "[12:00:00] [Server thread/INFO]: Old joined the game\n",
            encoding="utf-8",
        )
        identity = LogMonitor._identity(log_path.stat())  # noqa: SLF001
        state_path.write_text(
            json.dumps({"version": 1, "position": 9999, "file_identity": identity}),
            encoding="utf-8",
        )
        past_eof = LogMonitor(str(log_path), state_path=state_path)
        assert past_eof.initialize()
        assert past_eof._last_position == 0  # noqa: SLF001

        state_path.write_text(
            json.dumps({"version": 1, "position": 1, "file_identity": "other"}),
            encoding="utf-8",
        )
        mismatch = LogMonitor(str(log_path), state_path=state_path)
        assert mismatch.initialize()
        assert mismatch._last_position == 0  # noqa: SLF001

    def test_invalid_cursor_position_and_directory_path_fail_closed(self, tmp_path: Path) -> None:
        log_path   = tmp_path / "latest.log"
        state_path = tmp_path / "cursor.json"
        log_path.write_text("history\n", encoding="utf-8")
        state_path.write_text(
            json.dumps({"version": 1, "position": True, "file_identity": "x"}),
            encoding="utf-8",
        )
        monitor = LogMonitor(str(log_path), state_path=state_path)
        assert monitor.initialize()
        assert monitor._last_position == log_path.stat().st_size  # noqa: SLF001
        assert LogMonitor(str(tmp_path)).initialize() is False

    def test_empty_file_and_skip_scan_extremes(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        empty = monitor.check_updates()
        assert empty.events == []
        assert empty.cursor_before == empty.cursor_after == 0
        assert monitor.commit(empty)
        with log_path.open("rb") as file:
            assert monitor._count_skipped_lines(file, 0, 0) == 0  # noqa: SLF001
            too_far = monitor.MAX_SKIPPED_LINE_SCAN_BYTES + 1
            assert monitor._count_skipped_lines(file, 0, too_far) is None  # noqa: SLF001
        assert LogMonitor._keep_complete_lines(b"", content_start=7) == (b"", 7)  # noqa: SLF001

    def test_large_unscanned_prefix_keeps_unknown_line_count(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        event = b"[12:00:00] [Server thread/INFO]: <Steve> bounded\n"
        # 被跳过的前缀超过行数扫描的上限（4 MiB），只能报告字节数。
        prefix = b"x" * (monitor.MAX_SKIPPED_LINE_SCAN_BYTES + monitor.MAX_READ_BYTES) + b"\n"
        log_path.write_bytes(prefix + event)

        batch = monitor.check_updates()

        assert batch.skipped_lines is None
        assert [item.message for item in batch.events] == ["bounded"]

    def test_stale_and_uncommittable_batches_are_rejected(self, tmp_path: Path) -> None:
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        assert monitor.commit(LogBatch(events=[])) is False
        stale = LogBatch(
            events        = [],
            cursor_before = 99,
            cursor_after  = 100,
            file_identity = "1:2",
        )
        assert monitor.commit(stale) is False

    def test_missing_file_and_poll_error_return_uncommittable_batch(self, tmp_path: Path) -> None:
        missing = LogMonitor(str(tmp_path / "missing.log"))
        assert missing.initialize() is False
        assert missing.check_updates().cursor_before is None

        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()

        # 初始化之后日志文件消失：读取窗口失败，批次不可提交。
        log_path.unlink()
        batch = monitor.check_updates()
        assert batch.events == []
        assert batch.cursor_before is None
        assert monitor._initialized is False  # noqa: SLF001


@pytest.mark.asyncio
async def test_minecraft_failed_send_replays_same_uncommitted_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log_path = tmp_path / "latest.log"
    log_path.touch()
    state_path = tmp_path / "cursor.json"
    monitor = LogMonitor(str(log_path), state_path=state_path)
    assert monitor.initialize()
    log_path.write_text("[12:00:00] [Server thread/INFO]: <Player1> once\n", encoding="utf-8")
    manager = minecraft.ConnectionManager()
    await manager.replace_connection(
        minecraft.McConnection(
            host        = "mc.example",
            port        = 25575,
            target      = DeliveryTarget("private", 505),
            log_monitor = monitor,
        )
    )
    monkeypatch.setattr(minecraft, "_manager", manager)
    minecraft._event_buckets.clear()
    context = SimpleNamespace(
        data_dir=tmp_path, default_groups=lambda: [], send_action=AsyncMock(return_value=False)
    )

    await run_targeted_schedule(minecraft, minecraft.scheduled, context)
    assert monitor.check_updates().cursor_before == 0
    first_message = context.send_action.await_args.args[0]["params"]["message"]

    context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(minecraft, minecraft.scheduled, context)

    assert context.send_action.await_args.args[0]["params"]["message"] == first_message
    resumed = LogMonitor(str(log_path), state_path=state_path)
    assert resumed.initialize()
    assert resumed.check_updates().events == []


COMMAND_CANARY = "printf COMMAND_SECRET && token=TOKEN_SECRET"


OUTPUT_CANARY = "REMOTE_RESPONSE_SECRET"


HOST_CANARY = "private-host.internal"


PATH_CANARY = "C:/private/PATH_SECRET/latest.log"


@pytest.mark.asyncio
async def test_minecraft_command_response_and_host_stay_out_of_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class _Rcon:
        def __init__(self) -> None:
            self.commands: list[str] = []

        async def command(self, command: str) -> RconCommandResult:
            self.commands.append(command)
            return RconCommandResult(success=True, response=OUTPUT_CANARY)

    rcon    = _Rcon()
    manager = minecraft.ConnectionManager()
    target  = DeliveryTarget("private", 7)
    await manager.replace_connection(
        minecraft.McConnection(
            host        = HOST_CANARY,
            port        = 25575,
            target      = target,
            rcon_client = rcon,
        )
    )
    monkeypatch.setattr(minecraft, "_manager", manager)

    with caplog.at_level(logging.INFO):
        response = await minecraft._handle_mc_command(COMMAND_CANARY, target)

    assert rcon.commands == [COMMAND_CANARY]
    assert OUTPUT_CANARY in str(response)
    for secret in (COMMAND_CANARY, OUTPUT_CANARY, HOST_CANARY, PATH_CANARY, "RCON_PASSWORD_SECRET"):
        assert secret not in caplog.text
    [done] = logged_events(caplog, "command")
    assert done.fields["status"] == "success"
    assert done.fields["payload"] == redacted_field(COMMAND_CANARY)
    assert done.fields["response"] == redacted_field(OUTPUT_CANARY)
    assert all(record.exc_info is None for record in caplog.records)


def test_minecraft_log_path_is_fingerprinted_not_logged(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    missing_path = tmp_path / "PATH_SECRET" / "latest.log"

    with caplog.at_level(logging.WARNING):
        assert LogMonitor(str(missing_path)).initialize() is False

    logs = caplog.text
    assert str(missing_path) not in logs
    assert "PATH_SECRET" not in logs
    [missing] = logged_events(caplog, "log_monitor")
    assert missing.fields["status"] == "missing"
    assert missing.fields["payload"] == redacted_field(str(missing_path))
    assert all(record.exc_info is None for record in caplog.records)
