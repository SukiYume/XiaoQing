"""CHIME/FRB 重复暴目录查询与定时增量通知。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import aiohttp

from core.sdk.args import parse
from core.sdk.delivery import Fanout, ScheduledDelivery, create_pending, default_group_targets
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, load_json, segments, write_json
from core.sdk.public_errors import log_public_error
from core.sdk.router import CommandCatalogNode, get_context_command_root
from core.shared.bounded_http import (
    JSON_MIME_POLICY,
    BodyLimits,
    BoundedHttpError,
    HttpStatusError,
    JsonLimits,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.lifecycle import to_thread_owned
from core.shared.log import LogEvent
from core.shared.text import bounded_external_text

log = logging.getLogger(__name__)

# 官方公共目录重建期间，这个旧 JSON 端点可能暂时不可用；目前没有等价的实时归档接口。
CHIME_API_URL    = "https://catalog.chime-frb.ca/repeaters"
MAX_DISPLAY_FRBS = 5

_PULSE_DATE_RE = re.compile(r"\d{6}", re.ASCII)
_FRB_NAME_RE   = re.compile(r"FRB[A-Z0-9.+-]{1,60}", re.IGNORECASE | re.ASCII)
_TIMESTAMP_RE  = re.compile(
    r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}"
    r"(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})?",
    re.ASCII,
)
_INVALID_VALUES     = frozenset({"", "n/a", "na", "none", "null", "unknown", "-"})
_MAX_ARGUMENT_CHARS = 128
_MAX_FIELD_CHARS    = 128
_MAX_FRB_RECORDS    = 5_000
_HISTORY_FILENAME   = "chime_history.json"
_FANOUT_FILENAME    = "chime_delivery.json"

_CHIME_BODY_LIMITS = BodyLimits(max_wire_bytes=4 * 1024 * 1024, max_decoded_bytes=8 * 1024 * 1024)
_CHIME_JSON_LIMITS = JsonLimits(
    max_bytes        = _CHIME_BODY_LIMITS.max_decoded_bytes,
    max_depth        = 64,
    max_nodes        = 100_000,
    max_string_chars = 6 * 1024 * 1024,
)
_CHIME_CACHE_KEY         = "chime_catalog_cache"
_CHIME_CACHE_TTL_SECONDS = 5 * 60
_CATALOG_FETCH_LOCK      = asyncio.Lock()

HELP_TEXT = """
📡 CHIME FRB 重复暴监测

用法
/chime
  预览上次成功通知后的更新
/chime list
  列出最近更新的 5 个 FRB
/chime <FRB名称>
  查询指定 FRB
/chime help
  显示本帮助

定时任务每天 9:00 和 21:00 检查；全部目标群都有结论（确认送达，或已提交但回执未知）后才推进本地历史记录。结果未知按不重复公告处理，可能漏收；明确失败的群下一轮重试。
""".strip()


class ChimeHistoryError(ValueError):
    """本地 CHIME 历史记录不可信。"""


def _parse_timestamp(value: str) -> datetime | None:
    """把目录时间转成 UTC 排序值；无时区值按目录惯例视为 UTC。"""
    if not _TIMESTAMP_RE.fullmatch(value):
        return None
    normalized = f"{value[:-1]}+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _parse_pulse_date(value: str) -> datetime | None:
    """解析 YYMMDD 脉冲键，同时校验格式和实际日历日期。"""
    if not _PULSE_DATE_RE.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%y%m%d")
    except ValueError:
        return None


def _extract_scalar(data: dict[str, Any], key: str) -> str | None:
    """只接收适合进入消息的有界标量，拒绝容器、控制字符和非有限数。"""
    value = data.get(key)
    if isinstance(value, dict):
        value = value.get("value")
    text_value = bounded_external_text(value, max_chars=_MAX_FIELD_CHARS, suffix="", truncate=False)
    if not text_value or not text_value.isprintable() or text_value.casefold() in _INVALID_VALUES:
        return None
    return text_value


@dataclass(frozen=True, slots=True)
class FRBData:
    """一个已规范化的重复暴条目。"""

    name       : str
    timestamp  : str
    observed_at: datetime
    dm         : str | None
    snr        : str | None
    ra         : str | None
    dec        : str | None

    def format_info(self) -> str:
        """生成有界、可直接发送的 FRB 摘要。"""
        return "\n".join(
            (
                f"FRB: {self.name}",
                f"Time: {self.timestamp or 'N/A'}",
                f"DM: {self.dm or 'N/A'}",
                f"RA: {self.ra or 'N/A'}",
                f"DEC: {self.dec or 'N/A'}",
                f"SNR: {self.snr or 'N/A'}",
            )
        )


def _parse_frb(name: str, info: object) -> FRBData | None:
    """名称、最新脉冲和观测时间都可信时才生成条目，否则返回 ``None``。"""

    name = name.strip().upper()
    if not _FRB_NAME_RE.fullmatch(name) or not isinstance(info, dict):
        return None
    # 先解析实际日期再取最新，避免跨世纪时按字符串把 99 年误排在 00 年之后。
    pulses = [(date, key) for key in info if (date := _parse_pulse_date(key)) is not None]
    if not pulses:
        return None
    pulse       = info[max(pulses)[1]]
    pulse       = pulse if isinstance(pulse, dict) else {}
    timestamp   = _extract_scalar(pulse, "timestamp")
    observed_at = _parse_timestamp(timestamp) if timestamp else None
    if timestamp is None or observed_at is None:
        return None
    return FRBData(
        name        = name,
        timestamp   = timestamp,
        observed_at = observed_at,
        dm          = _extract_scalar(pulse, "dm"),
        snr         = _extract_scalar(pulse, "snr"),
        ra          = _extract_scalar(info, "ra"),
        dec         = _extract_scalar(info, "dec"),
    )


def _cached_catalog(context: PluginContextProtocol) -> dict[str, Any] | None:
    """内存里还没过期的目录；没有或已过期时返回 ``None``。"""

    cached = context.state.get(_CHIME_CACHE_KEY)
    if cached is None or cached["expires_at"] <= asyncio.get_running_loop().time():
        return None
    data: dict[str, Any] = cached["data"]
    return data


async def fetch_chime_repeaters(
    context: PluginContextProtocol, *, force_refresh: bool = False
) -> dict[str, Any] | None:
    """通过旧版官方 JSON 端点读取目录，并合并并发的冷缓存请求。"""

    loop = asyncio.get_running_loop()
    if not force_refresh and (data := _cached_catalog(context)) is not None:
        return data
    async with _CATALOG_FETCH_LOCK:
        if not force_refresh and (data := _cached_catalog(context)) is not None:
            return data
        try:
            log.debug(LogEvent("catalog.fetch.start"))
            response = await aiohttp_request_bounded(
                context.http_session,
                "POST",
                CHIME_API_URL,
                limits         = _CHIME_BODY_LIMITS,
                mime_policy    = JSON_MIME_POLICY,
                request_kwargs = {"json": {}, "timeout": 30},
            )
            data = parse_bounded_json(response, limits=_CHIME_JSON_LIMITS)
            if not isinstance(data, dict):
                log.warning(LogEvent("catalog.invalid", reason_code="not_object"))
                return None
            context.state[_CHIME_CACHE_KEY] = {
                "data"      : data,
                "expires_at": loop.time() + _CHIME_CACHE_TTL_SECONDS,
            }
            log.info(LogEvent("catalog.fetched", entry_count=len(data)))
            return data
        except HttpStatusError as exc:
            log.warning(LogEvent("catalog.http_error", status=exc.status))
        except TimeoutError:
            log.warning(LogEvent("catalog.timeout"))
        except (aiohttp.ClientError, BoundedHttpError) as exc:
            log.warning(LogEvent("catalog.fetch_failed", error=exc))
        except Exception as exc:
            log_public_error(context, exc, component="chime.fetch")
        return None


def parse_frb_data(data: dict[str, Any]) -> list[FRBData]:
    """一次性解析整个响应；规范化名称冲突时拒绝整批数据。"""
    if len(data) > _MAX_FRB_RECORDS:
        log.warning(
            LogEvent(
                "catalog.rejected",
                reason_code = "too_many_entries",
                entry_count = len(data),
                limit       = _MAX_FRB_RECORDS,
            )
        )
        return []

    parsed    : list[FRBData] = []
    seen_names: set[str]      = set()
    invalid_count             = 0
    for name, info in data.items():
        frb = _parse_frb(name, info)
        if frb is None:
            invalid_count += 1
            continue
        if frb.name in seen_names:
            log.warning(LogEvent("catalog.rejected", reason_code="duplicate_name"))
            return []
        seen_names.add(frb.name)
        parsed.append(frb)

    if invalid_count:
        log.debug(LogEvent("catalog.entries_invalid", invalid_count=invalid_count))
    return parsed


def _history_path(context: PluginContextProtocol) -> Path:
    return Path(context.data_dir) / _HISTORY_FILENAME


def load_history(context: PluginContextProtocol) -> dict[str, str]:
    """已确认通知的最新时间（FRB 名称 → 时间）；文件缺失表示尚无基线，读不懂时报错。"""
    history: dict[str, str] = load_json(_history_path(context), {})
    return history


def _commit_notification(context: PluginContextProtocol, commit: dict[str, Any]) -> None:
    write_json(_history_path(context), commit["history"])
    log.debug(LogEvent("history.saved", entry_count=len(commit["history"])))


def find_updates(
    frb_list: list[FRBData], old_mapping: dict[str, str]
) -> tuple[list[FRBData], list[FRBData]]:
    """只把新增源或严格晚于基线的观测视为更新。"""
    new_repeaters: list[FRBData] = []
    new_pulses   : list[FRBData] = []
    regressed                    = 0
    for frb in frb_list:
        old_timestamp = old_mapping.get(frb.name)
        if old_timestamp is None:
            new_repeaters.append(frb)
            continue
        old_observed_at = _parse_timestamp(old_timestamp)
        if old_observed_at is None:
            raise ChimeHistoryError("CHIME history comparison timestamp is invalid")
        if frb.observed_at > old_observed_at:
            new_pulses.append(frb)
        elif frb.observed_at < old_observed_at:
            regressed += 1

    if new_repeaters or new_pulses:
        log.info(
            LogEvent("updates.found", new_repeaters=len(new_repeaters), new_pulses=len(new_pulses))
        )
    if regressed:
        log.warning(LogEvent("timestamps.regressed", regressed_count=regressed))
    return new_repeaters, new_pulses


def merge_history(old_mapping: dict[str, str], frb_list: list[FRBData]) -> dict[str, str]:
    """保留响应中暂时缺失的源，并且绝不把基线回退到更早时间。"""
    merged = dict(old_mapping)
    for frb in frb_list:
        previous      = merged.get(frb.name)
        previous_time = _parse_timestamp(previous) if previous else None
        if previous_time is None or frb.observed_at > previous_time:
            merged[frb.name] = frb.timestamp
    return merged


def format_update_message(
    new_repeaters: list[FRBData], new_pulses: list[FRBData], *, is_scheduled: bool = False
) -> str:
    """把增量结果压缩为最多各五条的通知文本。"""
    lines = ["🔔 CHIME FRB 更新通知", ""] if is_scheduled else []

    for title, updates in (("🆕 新发现的重复暴", new_repeaters), ("📡 检测到新脉冲", new_pulses)):
        if not updates:
            continue
        lines.append(title)
        for frb in updates[:MAX_DISPLAY_FRBS]:
            lines.extend((frb.format_info(), ""))
        if len(updates) > MAX_DISPLAY_FRBS:
            lines.extend((f"... 还有 {len(updates) - MAX_DISPLAY_FRBS} 个", ""))

    return "\n".join(lines).rstrip()


def _sorted_frbs_by_latest_timestamp(frb_list: list[FRBData]) -> list[FRBData]:
    return sorted(frb_list, key=lambda item: item.observed_at, reverse=True)


def _parse_request(args: str, root: CommandCatalogNode | None) -> tuple[str, str] | None:
    """把有界命令参数分类为 help、list、frb 或默认更新预览；help、list 按 ``root`` 下的子命令和别名认。"""
    if len(args) > _MAX_ARGUMENT_CHARS:
        return None
    parsed = parse(args)
    if parsed.options or len(parsed.tokens) > 1:
        return None

    query = parsed.first.strip()
    node  = root.resolve_child(query) if root is not None else None
    if node is not None:
        return node.name, ""
    normalized_query = query.upper()
    if query and _FRB_NAME_RE.fullmatch(normalized_query):
        return "frb", normalized_query
    return ("updates", "") if not query else ("unknown", "")


def _render_direct_query(
    mode: str, normalized_query: str, frb_list: list[FRBData]
) -> Segments | None:
    """渲染不依赖通知历史的列表或单源查询；更新预览返回 None。"""
    if mode == "list":
        latest = _sorted_frbs_by_latest_timestamp(frb_list)[:MAX_DISPLAY_FRBS]
        lines  = ["📡 最近更新的 FRB："]
        lines.extend(f"• {frb.name} - {frb.timestamp}" for frb in latest)
        if len(frb_list) > MAX_DISPLAY_FRBS:
            lines.append(f"\n... 共 {len(frb_list)} 个")
        return segments("\n".join(lines))
    if mode != "frb":
        return None

    frb = next((item for item in frb_list if item.name == normalized_query), None)
    if frb is None:
        return segments(f"❌ 未找到 FRB「{normalized_query}」")
    return segments(frb.format_info())


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理列表、单源查询和增量预览；入口形参遵循统一插件契约。"""
    query = _parse_request(request.args, get_context_command_root(context, "chime.chime"))
    if query is None:
        return segments(f"参数格式错误\n{HELP_TEXT}")
    mode, normalized_query = query
    if mode == "help":
        return segments(HELP_TEXT)
    if mode == "unknown":
        return segments(f"未知命令\n{HELP_TEXT}")

    data = await fetch_chime_repeaters(context)
    if not data:
        return segments("❌ 无法获取 CHIME FRB 数据，请稍后重试")
    frb_list = parse_frb_data(data)
    if not frb_list:
        return segments("❌ 未能解析到有效的 FRB 数据")

    direct_response = _render_direct_query(mode, normalized_query, frb_list)
    if direct_response is not None:
        return direct_response

    old_mapping = await to_thread_owned(load_history, context)
    new_repeaters, new_pulses = find_updates(frb_list, old_mapping)
    if new_repeaters or new_pulses:
        return segments(format_update_message(new_repeaters, new_pulses))

    latest_frb = _sorted_frbs_by_latest_timestamp(frb_list)[0]
    return segments(
        "\n".join(
            (
                "📊 没有新的重复暴观测，目前最新的是:",
                latest_frb.format_info(),
                "",
                f"当前共追踪 {len(frb_list)} 个重复暴",
            )
        )
    )


_notifications   = Fanout(_FANOUT_FILENAME, _commit_notification)
forget           = _notifications.forget
confirm_delivery = _notifications.confirm_delivery
settle_delivery  = _notifications.settle_delivery


async def scheduled_check(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """串行执行定时检查，避免并发任务重复创建同一通知。"""
    async with _notifications.lock:
        try:
            return await _scheduled_check_locked(context)
        except Exception as exc:
            log_public_error(context, exc, component="chime.scheduled")
            return []


async def _scheduled_check_locked(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    log.debug(LogEvent("scheduled.start"))

    # 有未完成 outbox 时只重试投递，不重新请求目录或生成另一份通知。
    existing = await _notifications.prepare(context)
    if existing is not None:
        return existing

    data = await fetch_chime_repeaters(context, force_refresh=True)
    if not data:
        # 请求失败的原因已在 fetch_chime_repeaters 记过；空目录是上游可预期的状态。
        log.info(LogEvent("scheduled.no_data"))
        return []
    frb_list = parse_frb_data(data)
    if not frb_list:
        log.warning(LogEvent("scheduled.no_valid_data"))
        return []
    # 手动查询不与定时投递共用发送锁；目录读取是只读的，最多观察到已提交历史
    # 之前的快照，不会改变 outbox 的提交顺序。
    old_mapping = await to_thread_owned(load_history, context)

    new_repeaters, new_pulses = find_updates(frb_list, old_mapping)
    if not new_repeaters and not new_pulses:
        log.info(LogEvent("scheduled.no_updates"))
        return []

    targets = default_group_targets(context)
    if not targets:
        log.warning(LogEvent("scheduled.no_targets", history_kept=True))
        return []

    message = format_update_message(new_repeaters, new_pulses, is_scheduled=True)
    new_mapping = merge_history(old_mapping, frb_list)
    event_id    = (
        "chime:" + hashlib.sha256(json.dumps(new_mapping, sort_keys=True).encode()).hexdigest()
    )
    pending = await to_thread_owned(
        create_pending,
        _notifications.path(context),
        event_id = event_id,
        payload  = list(segments(message)),
        targets  = targets,
        commit   = {"history": new_mapping},
    )
    return pending.deliveries()
