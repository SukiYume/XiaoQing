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

from core.sdk.address import channel_context
from core.sdk.interfaces import DeliveryTarget, PluginContextProtocol, PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.router import command_access, resolve_catalog_invocation
from plugins.minecraft import main as minecraft
from plugins.minecraft.connection import ConnectionManager, McConnection
from plugins.minecraft.log_monitor import LogBatch, LogMonitor
from plugins.minecraft.rcon import RconCommandResult, RconConnectResult, RconErrorKind
from tests.helpers.app_test_support import run_targeted_schedule
from tests.helpers.assertions import (
    logged_events,
    message_parts,
    redacted_field,
    text_segments_text,
)
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import settings_snapshot

PRIVATE_TARGET = DeliveryTarget("private", 10001, "qq")
GROUP_TARGET   = DeliveryTarget("group", 20001, "qq")
_SERVERS_FILE  = "deployment-servers.json"
# 和生产一样从 plugin.json 发布的 /mc 命令目录；插件只执行 Core 按它解析并检查过权限的子命令。
_MC_COMMANDS = {spec.name: spec.catalog for spec in shipped_commands("minecraft", minecraft.handle)}
MC_ROOT      = _MC_COMMANDS["mc"]


class _Context:
    def __init__(
        self, plugin_dir: Path, *, password: Any = "secret-pass", profile: str = "default"
    ) -> None:
        self.plugin_dir = plugin_dir
        self.data_dir   = plugin_dir / "runtime-data"
        self.request_id = "mc-test-request"
        self.send_action = AsyncMock(return_value=True)
        self.secrets                = {"plugins": {"minecraft": {profile: password}}}
        self.config: dict[str, Any] = {}
        servers                     = plugin_dir / _SERVERS_FILE
        if servers.is_file():
            self.config["plugins"] = {
                "minecraft": {"servers": json.loads(servers.read_text(encoding="utf-8"))}
            }

    def default_groups(self):
        return [GROUP_TARGET.target_id]

    def get_settings_snapshot(self):
        return settings_snapshot(config=self.config, secrets=self.secrets)

    def get_command_catalog(self):
        return (MC_ROOT,)


@pytest.mark.parametrize(
    "schedule,expected",
    [
        ({}, True),
        ({"group_ids": []}, False),
        ({"group_ids": ["qq:20001"]}, False),
        ({"group_ids": ["other:20001"]}, True),
    ],
)
async def test_log_monitor_respects_the_channel_and_schedule_override(
    schedule, expected, tmp_path, monkeypatch, reset_minecraft_runtime
):
    (tmp_path / "latest.log").touch()
    _write_config(tmp_path, _server_config(log_file="latest.log"))
    monkeypatch.setattr(minecraft, "RconClient", _FakeRconClient)
    context                                             = _context(tmp_path)
    context.config["plugins"]["minecraft"]["schedules"] = {"check_log": schedule}
    target                                              = DeliveryTarget("group", 20001, "other")
    await _mc("connect default", target, context)
    connection = reset_minecraft_runtime.get_connection(target)
    assert connection is not None and (connection.log_monitor is not None) is expected


async def _mc(args: str, target: DeliveryTarget, context: PluginContextProtocol | None = None):
    """在 ``target`` 这个会话里发一条 ``/mc`` 命令。"""

    event = {"user_id": target.user_id or 30001}
    if target.group_id is not None:
        event["group_id"] = target.group_id
    with channel_context(target.channel_id):
        return await minecraft.handle(
            PluginRequest(command="mc", args=args, event=event), context or _context(Path())
        )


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


@pytest.fixture(autouse=True)
def reset_minecraft_runtime(monkeypatch: pytest.MonkeyPatch) -> ConnectionManager:
    manager = ConnectionManager()
    monkeypatch.setattr(minecraft, "_manager", manager)
    monkeypatch.setattr(minecraft, "_schedule_lock", asyncio.Lock())
    minecraft._event_buckets.clear()  # noqa: SLF001 - 隔离进程内限流状态。
    minecraft._delivery_cursor = 0  # noqa: SLF001
    _FakeRconClient.instances.clear()
    _FakeRconClient.next_connect_result = RconConnectResult(success=True)
    yield manager
    minecraft._event_buckets.clear()  # noqa: SLF001


def _context(
    tmp_path: Path, *, password: Any = "secret-pass", profile: str = "default"
) -> PluginContextProtocol:
    return cast(
        PluginContextProtocol, cast(object, _Context(tmp_path, password=password, profile=profile))
    )


def _write_config(tmp_path: Path, server: dict[str, Any], *, profile: str = "default") -> None:
    """登记这次测试的部署配置 ``plugins.minecraft.servers``；之后建的 ``_Context`` 会带上它。"""

    (tmp_path / _SERVERS_FILE).write_text(json.dumps({profile: server}), encoding="utf-8")


def _server_config(**overrides: Any) -> dict[str, Any]:
    server: dict[str, Any] = {"host": "127.0.0.1", "port": 25575, "log_file": ""}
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
def test_members_can_chat_and_admins_can_control_the_server(command, args, required):
    member = PluginPrincipal(kind="user", user_id=42, group_id=200)
    node = resolve_catalog_invocation(_MC_COMMANDS[command], args).node
    assert command_access(node, member) == required
    assert command_access(node, member, is_bot_admin=True) is None


class TestMinecraftConfiguration:
    async def test_connect_reads_local_profile_without_exposing_password(
        self, monkeypatch, tmp_path, reset_minecraft_runtime: ConnectionManager
    ):
        _write_config(tmp_path, _server_config())
        monkeypatch.setattr(minecraft, "RconClient", _FakeRconClient)

        result = await _mc("connect default", PRIVATE_TARGET, _context(tmp_path))

        text = result[0]["data"]["text"]
        conn = reset_minecraft_runtime.get_connection(PRIVATE_TARGET)
        assert "已连接到 127.0.0.1:25575" in text
        assert "secret-pass" not in text
        assert conn is not None
        assert not hasattr(conn, "password")
        assert _FakeRconClient.instances[0].password == "secret-pass"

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
        self, tmp_path, server: dict[str, Any], expected: str
    ):
        _write_config(tmp_path, server)
        result = await _mc("connect default", PRIVATE_TARGET, _context(tmp_path))
        assert expected in result[0]["data"]["text"]

    async def test_public_profile_cannot_contain_password(self, tmp_path):
        _write_config(tmp_path, _server_config(password="legacy-password"))
        result = await _mc("connect default", PRIVATE_TARGET, _context(tmp_path))
        assert "必须写入 config/secrets.json" in result[0]["data"]["text"]


class TestMinecraftCommands:
    async def test_primary_mc_entry_routes_connect_command_and_disconnect(
        self, monkeypatch, tmp_path
    ):
        _write_config(tmp_path, _server_config())
        monkeypatch.setattr(minecraft, "RconClient", _FakeRconClient)
        context = _context(tmp_path)

        connected = await minecraft.handle(
            PluginRequest(command="mc", args="connect default", event={"user_id": 10}), context
        )
        client = _FakeRconClient.instances[0]
        client.command_result = RconCommandResult(True, response="players: 1")
        command = await minecraft.handle(
            PluginRequest(command="mc", args="list", event={"user_id": 10}), context
        )
        disconnected = await minecraft.handle(
            PluginRequest(command="mc", args="disconnect", event={"user_id": 10}), context
        )

        assert "已连接" in connected[0]["data"]["text"]
        assert "players: 1" in command[0]["data"]["text"]
        assert "已断开" in disconnected[0]["data"]["text"]

    async def test_chat_goes_in_as_text_and_server_commands_need_the_run_node(
        self, reset_minecraft_runtime: ConnectionManager, tmp_path
    ):
        client = _FakeRconClient("group", 25575, "p")
        client.command_result = RconCommandResult(True, response="")
        await reset_minecraft_runtime.replace_connection(_connection(GROUP_TARGET, client=client))
        member = _context(tmp_path)
        event  = {"user_id": 30001, "group_id": GROUP_TARGET.target_id, "sender": {"name": "阿青"}}

        async def send(args):
            result = await minecraft.handle(
                PluginRequest(command="mc", args=args, event=event), member
            )
            return result[0]["data"]["text"]

        assert await send('say 大家好 @e\n/op me "引号"') == "✅ 已发到游戏"
        assert await send("tell Steve \x00来挖矿" + "🧱" * 500) == "✅ 已悄悄发给 Steve"
        for player in ("@a", "A" * 17):
            assert (await send(f"tell {player} 你好")).startswith("用法: /mc tell")
        assert "/mc run" in await send("op Steve")
        say, tell = client.commands
        assert say.startswith("tellraw @a ") and tell.startswith("tellraw Steve ")
        assert json.loads(say.split(" ", 2)[2])[-1]["text"] == '<阿青> 大家好 @e /op me "引号"'
        whisper = json.loads(tell.split(" ", 2)[2])[-1]["text"].removeprefix("<阿青> 悄悄对你说: ")
        assert whisper.startswith("来挖矿") and whisper.endswith("…") and "\x00" not in whisper
        assert len(whisper) <= 256 and len(whisper.encode("utf-8")) <= 1024

        client.command_result = RconCommandResult(True, response="There are 1 of 20: Steve")
        assert "There are 1 of 20" in await send("list")
        assert "There are 1 of 20" in await send("run time set day")
        assert await send("run") == "用法: /mc run <服务器命令>"
        assert client.commands[2:] == ["list", "time set day"]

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
        self, bypass: str, reset_minecraft_runtime: ConnectionManager, tmp_path
    ):
        client = _FakeRconClient("group", 25575, "p")
        await reset_minecraft_runtime.replace_connection(_connection(GROUP_TARGET, client=client))
        member = PluginPrincipal(
            kind="user", user_id=30001, group_id=GROUP_TARGET.target_id, group_role="member"
        )
        event = {"user_id": 30001, "group_id": GROUP_TARGET.target_id}

        # 引号或 -- 让 Core 停在所有人可用的根命令上：普通成员能进到插件，插件不把它当成管理命令。
        assert command_access(resolve_catalog_invocation(MC_ROOT, bypass).node, member) is None
        refused = await minecraft.handle(
            PluginRequest(command="mc", args=bypass, event=event), _context(tmp_path)
        )
        assert refused[0]["data"]["text"].startswith("❓ 没有这个用法")
        assert client.commands == []
        assert reset_minecraft_runtime.get_connection(GROUP_TARGET) is not None

        # 正常写法和别名由 Core 解析到 run：普通成员在 Core 就被拒绝，Bot 管理员照常执行。
        normal = resolve_catalog_invocation(MC_ROOT, "执行 stop").node
        assert command_access(normal, member) == "bot_admin"
        await minecraft.handle(
            PluginRequest(command="mc", args="执行 stop", event=event), _context(tmp_path)
        )
        assert client.commands == ["stop"]

    async def test_group_connection_forwards_logs_only_to_push_target_groups(
        self, monkeypatch, tmp_path, reset_minecraft_runtime: ConnectionManager
    ):
        (tmp_path / "latest.log").write_text("old history\n", encoding="utf-8")
        _write_config(tmp_path, _server_config(log_file="latest.log"))
        monkeypatch.setattr(minecraft, "RconClient", _FakeRconClient)
        other = DeliveryTarget("group", 20002, "qq")

        result = await _mc("connect default", other, _context(tmp_path))

        conn = reset_minecraft_runtime.get_connection(other)
        assert "不在日志转发的目标群" in result[0]["data"]["text"]
        assert conn is not None and conn.log_monitor is None

        # 同一服务器上两个通道的同号群各有自己的日志游标。
        cursors = set()
        for target in (GROUP_TARGET, DeliveryTarget("group", 20001, "other")):
            await _mc("connect default", target, _context(tmp_path))
            conn = reset_minecraft_runtime.get_connection(target)
            assert conn is not None and conn.log_monitor is not None
            cursors.add(conn.log_monitor.state_path)
        assert len(cursors) == 2

    async def test_command_success_empty_failure_and_target_isolation(
        self, reset_minecraft_runtime: ConnectionManager
    ):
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

        private                       = await _mc("list", PRIVATE_TARGET)
        empty                         = await _mc("run save-all", GROUP_TARGET)
        private_client.command_result = RconCommandResult(
            False, error_kind=RconErrorKind.TIMEOUT, error_message="RCON 操作超时，未收到完整响应"
        )
        failed = await _mc("list", PRIVATE_TARGET)

        assert "players: 3" in private[0]["data"]["text"]
        assert "空响应" in empty[0]["data"]["text"]
        assert "操作超时" in failed[0]["data"]["text"]
        assert private_client.commands == ["list", "list"]
        assert group_client.commands == ["save-all"]


class TestConnectionManager:
    async def test_replace_is_atomic_and_closes_old_client(self):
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

    async def test_shutdown_clears_connections_and_rate_state(
        self, reset_minecraft_runtime: ConnectionManager
    ):
        manager = reset_minecraft_runtime
        client  = _FakeRconClient("host", 25575, "p")
        await manager.replace_connection(_connection(PRIVATE_TARGET, client=client))
        minecraft._event_buckets[("host", 25575, PRIVATE_TARGET)] = minecraft._EventTokenBucket()
        minecraft._delivery_cursor                                = 4

        await minecraft.shutdown(None)

        assert client.disconnected is True
        assert manager.all_connections() == []


class TestLogMonitor:
    def test_unterminated_line_is_delivered_only_after_newline(self, tmp_path):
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

    def test_bounded_tail_reports_exact_skip_and_retains_latest_events(self, tmp_path):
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
        assert monitor.check_updates().events == batch.events  # noqa: SLF001
        assert monitor.commit(batch) is True
        assert not monitor.check_updates().events  # noqa: SLF001

    def test_truncation_with_same_identity_restarts_from_zero(self, tmp_path):
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        log_path.write_text(
            "[12:00:00] [Server thread/INFO]: <Steve> a very long first message\n", encoding="utf-8"
        )
        first = monitor.check_updates()
        assert monitor.commit(first)
        log_path.write_text("[1:00:00] [Server thread/INFO]: A joined the game\n", encoding="utf-8")

        rotated = monitor.check_updates()

        assert [event.player for event in rotated.events] == ["A"]
        assert rotated.cursor_after == log_path.stat().st_size

    def test_persisted_cursor_survives_restart(self, tmp_path):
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

    def test_stale_and_uncommittable_batches_are_rejected(self, tmp_path):
        log_path = tmp_path / "latest.log"
        log_path.write_bytes(b"")
        monitor = LogMonitor(str(log_path))
        assert monitor.initialize()
        assert monitor.commit(LogBatch(events=[])) is False
        stale = LogBatch(events=[], cursor_before=99, cursor_after=100, file_identity="1:2")
        assert monitor.commit(stale) is False


async def test_minecraft_failed_send_replays_same_uncommitted_batch(tmp_path, monkeypatch):
    log_path = tmp_path / "latest.log"
    log_path.touch()
    state_path = tmp_path / "cursor.json"
    monitor = LogMonitor(str(log_path), state_path=state_path)
    assert monitor.initialize()
    # 130 条多字节事件触发折叠；失败重试仍从磁盘上的同一个游标读取。
    log_path.write_text(
        "".join(f"[12:00:00] [Server thread/INFO]: <Player> {i} {'汉' * 30}\n" for i in range(130)),
        encoding="utf-8",
    )
    manager = minecraft.ConnectionManager()
    await manager.replace_connection(
        minecraft.McConnection(
            host        = "mc.example",
            port        = 25575,
            target      = DeliveryTarget("private", 505, "qq"),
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
    first_message = message_parts(context.send_action.await_args.args[0])

    rendered = text_segments_text(first_message)
    assert "另有" in rendered
    assert len(rendered) <= minecraft.MC_MAX_ACTION_CHARS
    assert len(rendered.encode("utf-8")) <= minecraft.MC_MAX_ACTION_BYTES
    context.send_action = AsyncMock(return_value=True)
    await run_targeted_schedule(minecraft, minecraft.scheduled, context)

    assert message_parts(context.send_action.await_args.args[0]) == first_message
    resumed = LogMonitor(str(log_path), state_path=state_path)
    assert resumed.initialize()
    assert resumed.check_updates().events == []


COMMAND_CANARY = "printf COMMAND_SECRET && token=TOKEN_SECRET"


OUTPUT_CANARY = "REMOTE_RESPONSE_SECRET"


HOST_CANARY = "private-host.internal"


PATH_CANARY = "C:/private/PATH_SECRET/latest.log"


async def test_minecraft_command_response_and_host_stay_out_of_logs(monkeypatch, caplog):
    class _Rcon:
        def __init__(self) -> None:
            self.commands: list[str] = []

        async def command(self, command: str) -> RconCommandResult:
            self.commands.append(command)
            return RconCommandResult(success=True, response=OUTPUT_CANARY)

    rcon    = _Rcon()
    manager = minecraft.ConnectionManager()
    target  = DeliveryTarget("private", 7, "qq")
    await manager.replace_connection(
        minecraft.McConnection(host=HOST_CANARY, port=25575, target=target, rcon_client=rcon)
    )
    monkeypatch.setattr(minecraft, "_manager", manager)

    with caplog.at_level(logging.INFO):
        response = await _mc(f"run {COMMAND_CANARY}", target)

    assert rcon.commands == [COMMAND_CANARY]
    assert OUTPUT_CANARY in str(response)
    for secret in (COMMAND_CANARY, OUTPUT_CANARY, HOST_CANARY, PATH_CANARY, "RCON_PASSWORD_SECRET"):
        assert secret not in caplog.text
    [done] = logged_events(caplog, "command")
    assert done.fields["status"] == "success"
    assert done.fields["payload"] == redacted_field(COMMAND_CANARY)
    assert done.fields["response"] == redacted_field(OUTPUT_CANARY)
    assert all(record.exc_info is None for record in caplog.records)
