"""通过 RCON 管理 Minecraft，并把有界日志事件转发到对应 QQ 目标。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from core.app_scheduling import resolve_schedule_targets
from core.delivery import DeliveryReceipt, ScheduledDelivery
from core.interfaces import DeliveryTarget, PluginContextProtocol
from core.lifecycle import to_thread_owned
from core.log import LogEvent
from core.message import PluginRequest, sender_display_name
from core.plugin_base import (
    Segments,
    bounded_external_text,
    run_sync,
    segments,
)
from core.router import resolve_context_subcommand

from .connection import ConnectionManager, McConnection
from .log_monitor import PLAYER_NAME_PATTERN, LogBatch, LogMonitor, PlayerEvent, PlayerEventType
from .rcon import (
    RCON_MAX_OUTBOUND_PAYLOAD_BYTES,
    RconClient,
    is_valid_rcon_host,
    is_valid_rcon_password,
    is_valid_rcon_port,
)

log = logging.getLogger(__name__)

# QQ 投递与日志洪泛边界。
MC_MAX_EVENTS_PER_CONNECTION      = 12
MC_MAX_ACTION_CHARS               = 1800
MC_MAX_ACTION_BYTES               = 6000
MC_MAX_ACTIONS_PER_TICK           = 5
MC_SEND_TIMEOUT_SECONDS           = 3.0
MC_EVENT_BUCKET_CAPACITY          = 24.0
MC_EVENT_BUCKET_REFILL_PER_SECOND = 0.5

# 命令响应和单条日志字段边界。
MC_MAX_RESPONSE_CHARS    = 4000
MC_MAX_RESPONSE_BYTES    = 12 * 1024
MC_MAX_EVENT_FIELD_CHARS = 600
MC_MAX_EVENT_FIELD_BYTES = 2400

# QQ 用户经 /mc say、/mc tell 发进游戏的文字与署名边界。
MC_MAX_CHAT_CHARS   = 256
MC_MAX_CHAT_BYTES   = 1024
MC_MAX_SENDER_CHARS = 24
MC_MAX_SENDER_BYTES = 96

_PROFILE_PATTERN = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
_PLAYER_PATTERN  = re.compile(PLAYER_NAME_PATTERN)


@dataclass(frozen=True, slots=True)
class _ServerConfig:
    host    : str
    port    : int
    password: str
    log_file: str


class _MinecraftConfigError(ValueError):
    """可直接返回给管理员的固定配置错误。"""


@dataclass(slots=True)
class _EventTokenBucket:
    tokens    : float = MC_EVENT_BUCKET_CAPACITY
    updated_at: float = 0.0
    pending   : bool  = False

    def take(self, requested: int, *, now: float) -> int:
        if self.updated_at <= 0:
            self.updated_at = now
        else:
            elapsed     = max(0.0, now - self.updated_at)
            self.tokens = min(
                MC_EVENT_BUCKET_CAPACITY,
                self.tokens + elapsed * MC_EVENT_BUCKET_REFILL_PER_SECOND,
            )
            self.updated_at = now
        granted = min(max(0, requested), int(self.tokens))
        self.tokens -= granted
        return granted

    def refund(self, granted: int) -> None:
        self.tokens = min(MC_EVENT_BUCKET_CAPACITY, self.tokens + max(0, granted))


_manager                                                           = ConnectionManager()
_event_buckets: dict[tuple[str, int, str, int], _EventTokenBucket] = {}
_delivery_cursor                                                   = 0
_schedule_lock                                                     = asyncio.Lock()


async def shutdown(context: PluginContextProtocol) -> None:
    """关闭所有 RCON 连接并清空仅在进程内有效的限流状态。"""

    global _delivery_cursor
    async with _schedule_lock:
        await _manager.cleanup_all()
        _event_buckets.clear()
        _delivery_cursor = 0
    log.info(LogEvent("shutdown.done"))


HELP_TEXT = (
    "🎮 Minecraft RCON 插件\n"
    "\n"
    "所有人：\n"
    "/mc say <消息>  用你的 QQ 名字对游戏里所有人说，例如 /mc say 大家好\n"
    "/mc tell <玩家名> <消息>  悄悄对一名玩家说\n"
    "/mc list  查看在线玩家\n"
    "/mc status  查看本会话的连接和日志监控状态\n"
    "/mc help  显示帮助\n"
    "\n"
    "Bot 管理员：\n"
    "/mc connect <配置名>  为本会话连接本地配置的服务器\n"
    "/mc disconnect  断开本会话的连接\n"
    "/mc run <服务器命令>  原样执行一条服务器命令，例如 /mc run time set day\n"
    "\n"
    "连接属于发起连接的私聊或群。日志监控启用后，"
    "玩家聊天、加入和离开等事件会转发到这个私聊或群。"
)


CONNECT_USAGE = (
    "用法: /mc connect <配置名>\n"
    "示例: /mc connect default\n\n"
    "主机、端口和可选日志路径写在 config/config.json 的 plugins.minecraft.servers.<配置名>；"
    "密码写在 config/secrets.json 的 plugins.minecraft.<配置名> 中。"
)


def _target(request: PluginRequest) -> DeliveryTarget | None:
    if request.group_id is not None:
        return DeliveryTarget("group", request.group_id)
    if request.user_id is not None:
        return DeliveryTarget("private", request.user_id)
    return None


def _validate_server_config(server: Mapping[str, Any], password: object) -> _ServerConfig:
    """校验一个 profile 的公开连接字段和已解析的密钥。"""

    host     = server.get("host")
    port     = server.get("port", 25575)
    log_file = server.get("log_file", "")
    if "password" in server:
        raise _MinecraftConfigError(
            "服务器 password 必须写入 config/secrets.json 的 plugins.minecraft.<配置名>"
        )
    if not is_valid_rcon_host(host):
        raise _MinecraftConfigError("服务器 host 无效")
    if not is_valid_rcon_port(port):
        raise _MinecraftConfigError("服务器 port 必须是 1 至 65535 的整数")
    if not is_valid_rcon_password(password):
        raise _MinecraftConfigError(
            f"服务器 password 为空、含 NUL 或超过 {RCON_MAX_OUTBOUND_PAYLOAD_BYTES} 字节"
        )
    if (
        not isinstance(log_file, str)
        or "\0" in log_file
        or len(log_file) > 4096
        or log_file != log_file.strip()
    ):
        raise _MinecraftConfigError("服务器 log_file 无效")
    # 上面三个判定函数已保证类型：host、password 为 str，port 为 int。
    return _ServerConfig(cast(str, host), cast(int, port), cast(str, password), log_file.strip())


def _load_server_config(context: PluginContextProtocol, profile: str) -> _ServerConfig:
    """读取公开 profile，并从同一份 settings 快照解析其私有 RCON 密钥。"""

    if _PROFILE_PATTERN.fullmatch(profile) is None:
        raise _MinecraftConfigError("配置名必须为 1 至 64 个字母、数字、下划线、点或连字符")
    settings = context.get_settings_snapshot()
    servers  = settings.plugin_config("minecraft").get("servers")
    if servers is None:
        raise _MinecraftConfigError(
            "未找到服务器配置：请在 config/config.json 的 plugins.minecraft.servers 下添加"
        )
    if not isinstance(servers, Mapping):
        raise _MinecraftConfigError("config.json 的 plugins.minecraft.servers 必须是对象")
    server = servers.get(profile)
    if not isinstance(server, Mapping):
        raise _MinecraftConfigError("未找到指定服务器配置")
    if settings.secrets_status != "valid":
        raise _MinecraftConfigError("Minecraft 密钥配置当前不可用，请检查 config/secrets.json")
    password = settings.plugin_secrets("minecraft").get(profile)
    if password is None:
        raise _MinecraftConfigError("未找到 config/secrets.json 中的 Minecraft 服务器密钥")
    return _validate_server_config(server, password)


def _create_log_monitor(
    server: _ServerConfig,
    target: DeliveryTarget,
    context: PluginContextProtocol,
) -> LogMonitor | None:
    if not server.log_file:
        return None
    try:
        configured_path = Path(server.log_file).expanduser()
        log_path        = (
            configured_path
            if configured_path.is_absolute()
            else context.plugin_dir / configured_path
        )
        if not log_path.is_file():
            log.warning(LogEvent("log_monitor.unavailable", reason_code="not_file"))
            return None

        resolved_path = log_path.resolve(strict=True)
        cursor_material = f"{resolved_path}\0{target.kind}\0{target.target_id}".encode(
            "utf-8",
            errors="surrogatepass",
        )
        cursor_name = hashlib.sha256(cursor_material).hexdigest() + ".json"
        monitor     = LogMonitor(
            str(resolved_path),
            state_path=context.data_dir / "log_cursors" / cursor_name,
        )
        return monitor if monitor.initialize() else None
    except Exception as exc:
        log.warning(LogEvent("log_monitor.unavailable", error=exc))
        return None


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    if request.command == "mc":
        return await _dispatch_mc_command(request, context)

    target = _target(request)
    if target is None:
        return segments("❌ 无法识别有效的群或用户目标")
    if request.command == "mcconnect":
        return await _handle_connect(request.args, target, context)
    if request.command == "mcdisconnect":
        if request.args.strip():
            return segments("用法: /mcdisconnect")
        return await _handle_disconnect(target)
    return segments("未知命令")


async def _dispatch_mc_command(
    request: PluginRequest,
    context: PluginContextProtocol,
) -> Segments:
    # 只执行 Core 解析到并按 plugin.json 检查过权限的子命令：connect、disconnect、run 只给 Bot
    # 管理员。引号、``--`` 或多余文字让 Core 停在所有人可用的根命令时，这里按未知用法回复。
    subcommand, rest = resolve_context_subcommand(context, "minecraft.mc", request.args)
    if subcommand == "help" or not request.args.strip():
        return segments(HELP_TEXT)
    target = _target(request)
    if target is None:
        return segments("❌ 无法识别有效的群或用户目标")
    if subcommand == "connect":
        return await _handle_connect(rest, target, context)
    if subcommand == "disconnect":
        return await _handle_disconnect(target)
    if subcommand == "status":
        return _handle_status_command(target)
    if subcommand == "list":
        return await _handle_mc_command("list", target)
    if subcommand == "say":
        return await _handle_say(rest, request, target)
    if subcommand == "tell":
        return await _handle_tell(rest, request, target)
    if subcommand == "run":
        if not rest:
            return segments("用法: /mc run <服务器命令>")
        return await _handle_mc_command(rest, target)
    return segments(
        "❓ 没有这个用法。聊天用 /mc say、/mc tell，服务器命令用 /mc run <命令>；/mc help 查看全部"
    )


def _chat_text(raw: object, *, max_chars: int, max_bytes: int, default: str = "") -> str:
    return bounded_external_text(
        " ".join(str(raw or "").split()),
        max_chars = max_chars,
        max_bytes = max_bytes,
        default   = default,
    )


def _chat_component(request: PluginRequest, message: str, *, whisper: bool = False) -> str:
    """QQ 发言作为 tellraw 文本组件发出：带上 QQ 名字，内容不会被当成命令或目标选择器。"""

    name = _chat_text(
        sender_display_name(request.event.get("sender")) or request.user_id,
        max_chars = MC_MAX_SENDER_CHARS,
        max_bytes = MC_MAX_SENDER_BYTES,
        default   = "QQ 用户",
    )
    body = (
        {"text": f"<{name}> 悄悄对你说: {message}", "color": "gray"}
        if whisper
        else {"text": f"<{name}> {message}"}
    )
    return json.dumps(
        ["", {"text": "[QQ] ", "color": "aqua"}, body],
        ensure_ascii = False,
        separators   = (",", ":"),
    )


async def _handle_say(args: str, request: PluginRequest, target: DeliveryTarget) -> Segments:
    message = _chat_text(
        args,
        max_chars = MC_MAX_CHAT_CHARS,
        max_bytes = MC_MAX_CHAT_BYTES,
    )
    if not message:
        return segments("用法: /mc say <消息>")
    return await _handle_mc_command(
        f"tellraw @a {_chat_component(request, message)}",
        target,
        empty_reply="✅ 已发到游戏",
    )


async def _handle_tell(args: str, request: PluginRequest, target: DeliveryTarget) -> Segments:
    parts = args.split(maxsplit=1)
    player  = parts[0] if parts else ""
    message = _chat_text(
        parts[1] if len(parts) > 1 else "",
        max_chars = MC_MAX_CHAT_CHARS,
        max_bytes = MC_MAX_CHAT_BYTES,
    )
    if not message or _PLAYER_PATTERN.fullmatch(player) is None:
        return segments("用法: /mc tell <玩家名> <消息>（玩家名为 1 至 16 个字母、数字或下划线）")
    return await _handle_mc_command(
        f"tellraw {player} {_chat_component(request, message, whisper=True)}",
        target,
        empty_reply=f"✅ 已悄悄发给 {player}",
    )


async def _handle_connect(
    args: str,
    target: DeliveryTarget,
    context: PluginContextProtocol,
) -> Segments:
    profile = args.strip()
    if not profile:
        return segments(CONNECT_USAGE)
    try:
        server = _load_server_config(context, profile)
    except _MinecraftConfigError as exc:
        return segments(f"❌ {exc}")

    target_payload = "\0".join((server.host, str(server.port), server.log_file))
    log.info(LogEvent("connect", status="started", payload=target_payload))

    client         = RconClient(server.host, server.port, server.password)
    connect_result = await client.connect()
    if not connect_result.success:
        error_kind = connect_result.error_kind
        log.warning(
            LogEvent(
                "connect",
                status     = "failed",
                payload    = target_payload,
                error_kind = error_kind.value if error_kind else "unknown",
            )
        )
        return segments(f"❌ {connect_result.error_message}")

    forward_blocked = target.kind == "group" and not _group_receives_logs(context, target.target_id)
    monitor         = None if forward_blocked else _create_log_monitor(server, target, context)
    await _manager.replace_connection(
        McConnection(
            host        = server.host,
            port        = server.port,
            target      = target,
            rcon_client = client,
            log_monitor = monitor,
        )
    )
    log.info(LogEvent("connect", status="success", payload=target_payload))

    if monitor is not None:
        log_status = "✅ 已启用"
    elif not server.log_file:
        log_status = "未配置"
    elif forward_blocked:
        log_status = "⚠️ 本群不在日志转发的目标群里，游戏消息不会转发到这里"
    else:
        log_status = "⚠️ 配置路径不可用，已仅连接 RCON"
    return segments(f"✅ 已连接到 {server.host}:{server.port}\n📝 日志监控: {log_status}")


def _group_receives_logs(context: PluginContextProtocol, group_id: int) -> bool:
    """连接时按 Core 的定时群配置决定是否建立日志监控。"""
    try:
        groups, _source = resolve_schedule_targets(
            context.get_settings_snapshot().config, "minecraft", "check_log", None
        )
    except (TypeError, ValueError):
        return False
    return group_id in groups


def _schedule_reaches(context: PluginContextProtocol, conn: McConnection) -> bool:
    """连接后目标群配置变了时先不轮询这个群，免得每 5 秒重发一批会被 Core 拒绝的消息。"""

    if conn.target.kind != "group":
        return True
    return conn.target in context.principal.delivery_targets


async def _handle_disconnect(target: DeliveryTarget) -> Segments:
    disconnected = await _manager.disconnect_connection(target)
    if disconnected is None:
        return segments("❌ 当前无连接")
    log.info(LogEvent("disconnect", status="success"))
    return segments("✅ 已断开连接")


async def _handle_mc_command(
    args: str,
    target: DeliveryTarget,
    *,
    empty_reply: str = "✅ 命令执行成功（空响应）",
) -> Segments:
    conn = _manager.get_connection(target)
    if conn is None:
        return segments("❌ 未连接到服务器，请 Bot 管理员先使用 /mc connect 连接")
    if conn.rcon_client is None:
        return segments("❌ RCON 连接已关闭，请重新连接")

    command = args.strip()
    if not command:
        return segments("❌ 请提供要执行的命令")
    try:
        result = await conn.rcon_client.command(command)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.error(LogEvent("command", status="failed", payload=command, error=exc))
        return segments("❌ RCON 命令执行失败，请重新连接后重试")

    if not result.success:
        log.warning(
            LogEvent(
                "command",
                status     = "failed",
                payload    = command,
                error_kind = result.error_kind.value if result.error_kind else "unknown",
            )
        )
        return segments(f"❌ {result.error_message}")

    log.info(LogEvent("command", status="success", payload=command, response=result.response))
    if not result.response:
        return segments(empty_reply)
    truncation_warning = "\n⚠️ 响应可能不完整（续包等待超时）" if result.truncated else ""
    response           = bounded_external_text(
        result.response,
        max_chars = max(1, MC_MAX_RESPONSE_CHARS - len(truncation_warning)),
        max_bytes = max(1, MC_MAX_RESPONSE_BYTES - len(truncation_warning.encode("utf-8"))),
        suffix    = "\n…（响应已截断）",
        strip     = False,
    )
    return segments(f"📤 {response}{truncation_warning}")


def _handle_status_command(target: DeliveryTarget) -> Segments:
    conn = _manager.get_connection(target)
    if conn is None:
        return segments("❌ 未连接到任何服务器")
    log_status = "✅ 正常" if conn.log_monitor is not None else "未启用"
    log.debug(LogEvent("status", status="success"))
    return segments(f"📊 连接状态\n服务器: {conn.host}:{conn.port}\n日志监控: {log_status}")


def _server_bucket_key(conn: McConnection) -> tuple[str, int, str, int]:
    return (
        conn.host.casefold(),
        conn.port,
        conn.target.kind,
        conn.target.target_id,
    )


def _message_fits_budget(message: str) -> bool:
    return (
        len(message) <= MC_MAX_ACTION_CHARS and len(message.encode("utf-8")) <= MC_MAX_ACTION_BYTES
    )


def _format_event_message(event: PlayerEvent) -> str:
    player = bounded_external_text(
        event.player,
        max_chars = 16,
        max_bytes = 64,
        suffix    = "",
        strip     = False,
    )
    message = bounded_external_text(
        event.message or "",
        max_chars = MC_MAX_EVENT_FIELD_CHARS,
        max_bytes = MC_MAX_EVENT_FIELD_BYTES,
        suffix    = "…",
        strip     = False,
    )
    if event.event_type is PlayerEventType.CHAT:
        return f"🎮 [MC] {player}: {message}"
    if event.event_type is PlayerEventType.JOIN:
        return f"🎮 {player} 加入了游戏"
    if event.event_type is PlayerEventType.LEAVE:
        return f"🎮 {player} 离开了游戏"
    if event.event_type is PlayerEventType.DEATH:
        return f"💀 {player} {message}"
    return f"🏆 {player} 获得成就 [{message}]"


def _batch_message(
    conn: McConnection,
    batch: LogBatch,
    bucket: _EventTokenBucket,
    *,
    now: float,
) -> tuple[str, int, int]:
    candidate_count = min(len(batch.events), MC_MAX_EVENTS_PER_CONNECTION)
    granted = bucket.take(candidate_count, now=now)
    event_lines = [_format_event_message(event) for event in batch.events[:granted]]
    dropped     = max(0, batch.dropped_events) + max(0, len(batch.events) - granted)

    def render() -> str:
        lines = list(event_lines) or [f"🎮 [MC] {conn.host}:{conn.port} 日志摘要"]
        if dropped:
            lines.append(f"⚠️ 另有 {dropped} 条 MC 事件被折叠/丢弃")
        if batch.skipped_bytes:
            line_text = "行数未知" if batch.skipped_lines is None else f"{batch.skipped_lines} 行"
            lines.append(
                f"⚠️ 日志积压跳过 {batch.skipped_bytes} 字节（{line_text}），仅处理有界 tail"
            )
        return "\n".join(lines)

    message = render()
    while event_lines and not _message_fits_budget(message):
        event_lines.pop()
        dropped += 1
        message = render()
    return message, max(batch.matched_total, len(batch.events)), granted


def _commit_log_batch(conn: McConnection, batch: LogBatch) -> bool:
    if conn.log_monitor is None or batch.cursor_before is None:
        return False
    try:
        committed = conn.log_monitor.commit(batch)
    except Exception as exc:
        log.error(LogEvent("log_cursor.commit_failed", error=exc))
        return False
    if not committed:
        log.error(LogEvent("log_cursor.commit_rejected", reason_code="stale_batch"))
    return bool(committed)


async def _poll_connection(conn: McConnection) -> LogBatch | None:
    if conn.log_monitor is None:
        return None
    try:
        batch = await run_sync(conn.log_monitor.check_updates)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log.error(LogEvent("poll.failed", error=exc))
        return None
    if batch.events or batch.dropped_events or batch.skipped_bytes:
        return batch
    # 需要落盘的提交在线程里完成，等待范围覆盖真实写入，事件循环不被原子替换阻塞。
    await to_thread_owned(_commit_log_batch, conn, batch)
    return None


def _log_delivery(
    conn: McConnection, batch: LogBatch, bucket: _EventTokenBucket
) -> ScheduledDelivery:
    message, event_total, granted = _batch_message(conn, batch, bucket, now=time.monotonic())
    log.info(LogEvent("log_delivery.start", target_type=conn.target.kind, event_count=event_total))

    def rollback() -> None:
        bucket.refund(granted)
        bucket.pending = False

    async def commit_cursor() -> None:
        try:
            if not await to_thread_owned(_commit_log_batch, conn, batch):
                bucket.refund(granted)
                raise RuntimeError("Minecraft log cursor commit failed")
        finally:
            bucket.pending = False

    # 结果未知时消息可能已经送达。推进该日志游标，下一轮从后面的事件开始。
    receipt = DeliveryReceipt(
        expected_actions=1, commit=commit_cursor, rollback=rollback, unknown=commit_cursor
    )
    delivery = ScheduledDelivery(
        conn.target, tuple(segments(message)), receipt, timeout_seconds=MC_SEND_TIMEOUT_SECONDS
    )
    bucket.pending = True
    return delivery


async def scheduled(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """并发轮询可达日志，最多交给 Core 五份消息。每个游标等待自己的回执后继续轮询。"""

    global _delivery_cursor
    if _schedule_lock.locked():
        log.warning(LogEvent("log_schedule.skipped", reason_code="previous_tick_running"))
        return []
    async with _schedule_lock:
        connections = [
            conn for conn in _manager.all_connections() if _schedule_reaches(context, conn)
        ]
        active_keys = {_server_bucket_key(conn) for conn in connections}
        for key, bucket in tuple(_event_buckets.items()):
            if key not in active_keys and not bucket.pending:
                del _event_buckets[key]
        if not connections:
            return []

        start            = _delivery_cursor % len(connections)
        ordered          = connections[start:] + connections[:start]
        _delivery_cursor = (start + MC_MAX_ACTIONS_PER_TICK) % len(connections)
        available        = []
        for conn in ordered:
            bucket = _event_buckets.setdefault(_server_bucket_key(conn), _EventTokenBucket())
            if not bucket.pending:
                available.append((conn, bucket))
        polled     = await asyncio.gather(*(_poll_connection(conn) for conn, _bucket in available))
        deliveries = []
        for (conn, bucket), batch in zip(available, polled, strict=True):
            if batch is not None:
                deliveries.append(_log_delivery(conn, batch, bucket))
                if len(deliveries) == MC_MAX_ACTIONS_PER_TICK:
                    break
        return deliveries


__all__ = ["handle", "scheduled", "shutdown"]
