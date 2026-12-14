"""Pendo 的时区、日期范围和提醒时间解析工具。"""

from __future__ import annotations

import json
import logging
import re
from calendar import monthrange
from collections.abc import Iterator
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any, Final, Protocol, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.sdk.plugin_base import run_sync
from core.shared.log import LogEvent

from ..config import PendoConfig

log = logging.getLogger(__name__)

CN_WEEKDAYS: Final[tuple[str, ...]] = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_COMMON_STORAGE_DATETIME_FIELDS: Final = ("created_at", "updated_at", "deleted_at")
_ITEM_STORAGE_DATETIME_FIELDS  : Final = {
    "event" : ("start_time", "end_time"),
    "task"  : ("deadline_at", "completed_at", "cancelled_at"),
    "note"  : ("last_viewed",),
    "diary" : ("entry_time",),
    "ledger": (),
}
_ALL_STORAGE_DATETIME_FIELDS: Final = frozenset(
    (
        *_COMMON_STORAGE_DATETIME_FIELDS,
        *(field_name for fields in _ITEM_STORAGE_DATETIME_FIELDS.values() for field_name in fields),
    )
)


class UserTimezoneSettingsReader(Protocol):
    """时区解析只依赖用户设置读取能力，不耦合完整数据库实现。"""

    def get_user_settings(self, user_id: str) -> dict[str, Any]: ...


class TimezoneHelper:
    """集中处理 Pendo 持久化和展示使用的时区规则。"""

    DEFAULT_TZ = ZoneInfo(PendoConfig.DEFAULT_TIMEZONE)

    @staticmethod
    def get_user_timezone(
        user_id: str | None, db: UserTimezoneSettingsReader | None = None
    ) -> ZoneInfo:
        """获取用户时区；没有用户或数据库时用默认时区。"""
        if user_id and db:
            try:
                settings = db.get_user_settings(user_id)
                tz_str   = settings.get("timezone", PendoConfig.DEFAULT_TIMEZONE)
                return ZoneInfo(tz_str)
            except Exception as exc:
                log.warning(LogEvent("timezone.load_failed", error=exc))
        return TimezoneHelper.DEFAULT_TZ

    @staticmethod
    def now(tz: tzinfo | None = None) -> datetime:
        """获取带时区的当前时间"""
        return datetime.now(tz or TimezoneHelper.DEFAULT_TZ)

    @staticmethod
    def parse(dt_str: str, tz: tzinfo | None = None) -> datetime:
        """解析日期时间字符串并附加时区"""
        if not dt_str:
            raise ValueError("Empty datetime string")

        # 解析后检查 tzinfo；字符串分隔符数量不能可靠表示时区信息。
        dt = datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            return dt.astimezone(tz) if tz else dt
        return dt.replace(tzinfo=tz or TimezoneHelper.DEFAULT_TZ)

    @staticmethod
    def try_parse(dt_str: str, tz: tzinfo | None = None) -> datetime | None:
        """同 :meth:`parse`；空值或格式损坏的旧数据返回 ``None``，由调用方决定忽略还是排到最后。"""
        try:
            return TimezoneHelper.parse(dt_str, tz)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def format_for_storage(dt: datetime) -> str:
        """把带时区的时间换成 UTC 用于存储。"""
        if dt.tzinfo is None:
            raise ValueError(
                "naive datetime is not accepted for storage; supply an explicit timezone"
            )
        return dt.astimezone(UTC).isoformat()


def is_valid_timezone(name: object) -> bool:
    """``name`` 是不是系统时区库里存在的 IANA 时区名；不抛异常。"""
    try:
        ZoneInfo(cast(str, name))
    except (TypeError, ValueError, ZoneInfoNotFoundError):
        return False
    return True


def parse_strict_day(value: object) -> date | None:
    """严格的 ``YYYY-MM-DD``；别的写法一律是 ``None``。

    ``date.fromisoformat`` 还接受 ``20260102`` 和 ``2026-W01-1``，这里先卡住形状，
    这些写法不会混进 SQL 的日期边界。不去首尾空白，调用方自己决定要不要去。
    """

    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _typed_day(text: str, now: datetime) -> datetime | None:
    """用户输入的某一天：``YYYY-MM-DD``，或按今年算的 ``MM-DD``；都不是时为 ``None``。"""

    for candidate in (text, f"{now.year}-{text}"):
        try:
            return datetime.strptime(candidate, "%Y-%m-%d")
        except ValueError:
            continue
    return None


def iso_week_key(day: date) -> str:
    """一周的统一键 ``YYYY-Www``（ISO 周：周一起算，跨年的那一周不拆成两段）。"""

    iso = day.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def now_in_timezone(
    user_id: str | None = None, db: UserTimezoneSettingsReader | None = None
) -> datetime:
    """获取用户时区的当前时间"""
    return TimezoneHelper.now(TimezoneHelper.get_user_timezone(user_id, db))


def resolve_source_wall_time(parsed: datetime, field_name: str, source_zone: ZoneInfo) -> datetime:
    """仅当墙钟时间对应唯一的真实时刻时才附上源时区。

    夏令时缺口里的时间没有对应时刻，回拨重叠里的时间有两个；静默选一个会写入无法回退的
    错误时刻，所以两种都拒绝。
    """

    if parsed.tzinfo is not None:
        raise ValueError(f"{field_name} must be a naive source wall time")
    candidates: dict[tuple[timedelta | None, timedelta | None], datetime] = {}
    for fold in (0, 1):
        aware = parsed.replace(tzinfo=source_zone, fold=fold)
        try:
            roundtrip = aware.astimezone(UTC).astimezone(source_zone).replace(tzinfo=None)
        except (OverflowError, ValueError) as exc:
            raise ValueError(f"Invalid {field_name}, outside supported datetime range") from exc
        if roundtrip == parsed:
            candidates[(aware.utcoffset(), aware.dst())] = aware
    if not candidates:
        raise ValueError(f"Nonexistent local time for {field_name} in source timezone")
    if len(candidates) > 1:
        raise ValueError(f"Ambiguous local time for {field_name} in source timezone")
    return next(iter(candidates.values()))


def next_day_midnight(text: str) -> str:
    """把 ``24:00`` 写成次日零点，其他写法原样返回。"""

    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2})[T\s]24:00(?::00(?:\.0{1,6})?)?(Z|[+-]\d{2}:\d{2})?", text
    )
    if not match:
        return text
    day = datetime.strptime(match[1], "%Y-%m-%d") + timedelta(days=1)
    return f"{day:%Y-%m-%d}T00:00:00{(match[2] or '').replace('Z', '+00:00')}"


def normalize_datetime_for_storage(value: object, field_name: str, source_zone: ZoneInfo) -> str:
    """把 ISO 时间或明确的墙钟时间换成带 UTC 偏移的 ISO 值。"""

    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            raise ValueError(f"{field_name} is required")
        try:
            parsed = datetime.fromisoformat(next_day_midnight(text).replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"Invalid {field_name}, expected ISO datetime") from exc
    if parsed.utcoffset() is None:
        parsed = resolve_source_wall_time(parsed, field_name, source_zone)
    try:
        return parsed.astimezone(UTC).isoformat(timespec="seconds")
    except OverflowError as exc:
        raise ValueError(f"Invalid {field_name}, outside supported datetime range") from exc


def utc_now_iso() -> str:
    """返回用于存储的当前 UTC 时间戳。"""

    return datetime.now(UTC).isoformat(timespec="seconds")


def require_canonical_utc_timestamp(value: object, field_name: str) -> None:
    """存储只接受一种时间戳写法：秒精度、偏移为 ``+00:00`` 的 ISO 字符串。"""

    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a canonical UTC ISO string")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a canonical UTC ISO string") from exc
    if parsed.tzinfo is None or parsed.utcoffset() != timedelta(0):
        raise ValueError(f"{field_name} must use UTC +00:00")
    canonical = parsed.astimezone(UTC).isoformat(timespec="seconds")
    if value != canonical:
        raise ValueError(f"{field_name} must use canonical second-precision UTC ISO")


def require_canonical_utc_storage(payload: dict[str, Any]) -> None:
    """拒绝任何没有按 UTC 约定写法到达 SQL 的时间戳。"""

    for field_name in _ALL_STORAGE_DATETIME_FIELDS:
        value = payload.get(field_name)
        if value not in (None, ""):
            require_canonical_utc_timestamp(value, field_name)

    if "remind_times" not in payload:
        return
    remind_times = payload["remind_times"]
    if not isinstance(remind_times, list):
        raise ValueError("remind_times must be a list before SQL serialization")
    for index, remind_time in enumerate(remind_times):
        require_canonical_utc_timestamp(remind_time, f"remind_times[{index}]")


def normalize_item_datetimes_for_storage(
    payload: dict[str, Any], user_timezone: ZoneInfo
) -> dict[str, Any]:
    """把条目里的全部时间字段规范成 UTC 文本。

    不带时区的时间是用户的墙钟时间（日程有 ``timezone`` 时是该时区的墙钟时间），带时区的
    保持原时刻；只有日期的业务字段不动。
    """

    normalized  = dict(payload)
    item_type   = str(normalized.get("type") or "").strip()
    source_zone = user_timezone
    if item_type == "event":
        timezone_name = str(normalized.get("timezone") or user_timezone.key).strip()
        try:
            source_zone = ZoneInfo(timezone_name)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid event timezone") from exc

    for field_name in _COMMON_STORAGE_DATETIME_FIELDS:
        value = normalized.get(field_name)
        if value not in (None, ""):
            normalized[field_name] = normalize_datetime_for_storage(
                value, field_name, user_timezone
            )

    for field_name in _ITEM_STORAGE_DATETIME_FIELDS.get(item_type, ()):
        value = normalized.get(field_name)
        if value not in (None, ""):
            normalized[field_name] = normalize_datetime_for_storage(value, field_name, source_zone)

    if "remind_times" in normalized:
        values = normalized.get("remind_times")
        if not isinstance(values, list):
            raise ValueError("remind_times must be a list")
        normalized["remind_times"] = [
            normalize_datetime_for_storage(value, "remind_times", source_zone)
            for value in values
            if value not in (None, "")
        ]
    return normalized


def normalize_event_collection_datetimes_for_storage(
    payload: dict[str, Any], user_timezone: ZoneInfo
) -> dict[str, Any]:
    """对日程集合头应用同一套时间戳约定。"""

    had_type   = "type" in payload
    normalized = normalize_item_datetimes_for_storage({**payload, "type": "event"}, user_timezone)
    if not had_type:
        normalized.pop("type", None)
    return normalized


async def get_user_local_wall_time(user_id: str, db: UserTimezoneSettingsReader) -> datetime:
    """在线程池读取用户时区，并返回供日期规则使用的朴素墙钟时间。"""

    current = cast(datetime, await run_sync(now_in_timezone, user_id, db))
    return current.replace(tzinfo=None)


def get_user_now_from_settings(settings: dict[str, Any], current_utc: datetime) -> datetime:
    """按已保存的设置得到用户当地的当前时间。"""
    tz_name = settings.get("timezone", PendoConfig.DEFAULT_TIMEZONE)
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, TypeError, ValueError):
        tz = ZoneInfo(PendoConfig.DEFAULT_TIMEZONE)
    return current_utc.astimezone(tz)


def parse_and_localize(
    dt_str: str, user_id: str | None = None, db: UserTimezoneSettingsReader | None = None
) -> datetime:
    """解析时间字符串并本地化"""
    return TimezoneHelper.parse(dt_str, TimezoneHelper.get_user_timezone(user_id, db))


def parse_date_optional(date_str: str, now: datetime | None = None) -> str | None:
    """解析日期字符串为 YYYY-MM-DD，失败返回 None"""
    text = date_str.strip()
    if not text:
        return None

    now     = now or datetime.now()
    lowered = text.lower()

    # 相对日期
    relative = {
        "今天"       : 0,
        "today"    : 0,
        "昨天"       : -1,
        "yesterday": -1,
        "明天"       : 1,
        "tomorrow" : 1,
        "后天"       : 2,
        "前天"       : -2,
    }
    if lowered in relative:
        return (now + timedelta(days=relative[lowered])).strftime("%Y-%m-%d")

    day = _typed_day(text, now)
    return day.strftime("%Y-%m-%d") if day is not None else None


def month_bounds(day: date) -> tuple[date, date]:
    """给定日期所在自然月的首日和末日。"""
    return day.replace(day=1), day.replace(day=monthrange(day.year, day.month)[1])


def months_in_range(start: date, end: date) -> Iterator[date]:
    """逐月给出闭区间内的月初，支持截至 9999 年 12 月的区间。"""
    for month_number in range(start.year * 12 + start.month - 1, end.year * 12 + end.month):
        year, month_index = divmod(month_number, 12)
        yield date(year, month_index + 1, 1)


def _parse_ym_range(ym_str: str) -> tuple[datetime, datetime]:
    """解析 YYYY-MM 字符串为该月第一天 00:00:00 和最后一天 23:59:59 的 datetime"""
    first, last = month_bounds(datetime.strptime(ym_str, "%Y-%m").date())
    return datetime.combine(first, time.min), datetime.combine(last, time(23, 59, 59))


def _day_range(day: datetime) -> tuple[datetime, datetime]:
    """返回指定日期从 00:00:00 到 23:59:59 的闭区间。"""
    start = day.replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start.replace(hour=23, minute=59, second=59)


def _calendar_keyword_ranges(now: datetime) -> dict[str, tuple[datetime, datetime]]:
    """构造相对当前时间的日、周、月、年关键字范围。"""
    day_start, day_end = _day_range(now)
    week_start = day_start - timedelta(days=now.weekday())
    week_end = week_start + timedelta(days=6, hours=23, minutes=59, seconds=59)
    month_start, month_end = _parse_ym_range(now.strftime("%Y-%m"))
    year_start = now.replace(month=1, day=1, hour=0, minute=0, second=0, microsecond=0)
    year_end = now.replace(month=12, day=31, hour=23, minute=59, second=59, microsecond=0)
    tomorrow_start = day_start + timedelta(days=1)
    tomorrow_end = day_end + timedelta(days=1)
    return {
        "today"   : (day_start, day_end),
        "今天"      : (day_start, day_end),
        "tomorrow": (tomorrow_start, tomorrow_end),
        "明天"      : (tomorrow_start, tomorrow_end),
        "week"    : (week_start, week_end),
        "本周"      : (week_start, week_end),
        "month"   : (month_start, month_end),
        "本月"      : (month_start, month_end),
        "year"    : (year_start, year_end),
        "今年"      : (year_start, year_end),
    }


# 日历关键字（今天、本周……）的全部写法；只需判断“像不像时间范围”的调用方（如导出命令）共用它，
# 不再各自抄一份。
CALENDAR_RANGE_KEYWORDS: Final = frozenset(_calendar_keyword_ranges(datetime(2000, 1, 1)))


def _parse_range_boundary(text: str, *, end: bool) -> datetime:
    """解析日期或月份边界；结束边界扩展到对应周期末尾。"""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        parsed = datetime.strptime(text, "%Y-%m-%d")
        return parsed.replace(hour=23, minute=59, second=59) if end else parsed
    month_start, month_end = _parse_ym_range(text)
    return month_end if end else month_start


def _parse_structured_time_range(text: str) -> tuple[datetime, datetime] | None:
    """解析年份、月份、日期或显式的起止范围。"""
    try:
        if re.fullmatch(r"\d{4}", text):
            year = int(text)
            return datetime(year, 1, 1), datetime(year, 12, 31, 23, 59, 59)
        if re.fullmatch(r"\d{4}-\d{2}", text):
            return _parse_ym_range(text)
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            return _day_range(datetime.strptime(text, "%Y-%m-%d"))
        if ".." in text:
            start_text, end_text = (part.strip() for part in text.split("..", 1))
            return (
                _parse_range_boundary(start_text, end=False),
                _parse_range_boundary(end_text, end=True),
            )
    except ValueError:
        return None
    return None


def _parse_time_range_core(
    time_range: str, now: datetime | None = None, strict: bool = False
) -> tuple[datetime, datetime]:
    """核心时间范围解析，返回 (start_dt, end_dt)；空输入按“今天”处理。

    支持: today, tomorrow, week, month, year, 今天, 本周, 本月, 今年,
          lastNd, YYYY, YYYY-MM, YYYY-MM-DD..YYYY-MM-DD
    """
    now   = now or datetime.now()
    tr    = (time_range or "today").strip().lower()
    tr    = re.sub(r"\.{3,}", "..", tr)
    today = _day_range(now)

    match = re.fullmatch(r"last(\d+)d", tr)
    if match:
        try:
            return now - timedelta(days=int(match.group(1))), now
        except OverflowError as exc:
            raise ValueError(f"时间范围过大: {time_range}") from exc

    # MM-DD 按今年的这一天
    if re.fullmatch(r"\d{2}-\d{2}", tr):
        day = _typed_day(tr, now)
        if day is not None:
            return _day_range(day)
        if strict:
            raise ValueError(f"无法解析时间范围: {time_range}")
        return today

    keyword_range = _calendar_keyword_ranges(now).get(tr)
    if keyword_range:
        return keyword_range

    structured_range = _parse_structured_time_range(tr)
    if structured_range:
        return structured_range

    if strict:
        raise ValueError(f"无法解析时间范围: {time_range}")
    return today


def parse_event_time_range(time_range: str, now: datetime | None = None) -> tuple[str, str]:
    """解析事件时间范围，返回 ISO start/end；无法识别时抛出 ``ValueError``。"""
    start, end = _parse_time_range_core(time_range, now, strict=True)
    return start.isoformat(), end.isoformat()


def parse_search_date_range(
    range_str: str, now: datetime | None = None, strict: bool = False
) -> tuple[str | None, str | None]:
    """解析搜索日期范围，返回 ISO start/end 或 (None, None)"""
    if not range_str or not range_str.strip():
        return None, None
    try:
        start, end = _parse_time_range_core(range_str, now, strict=strict)
        return start.isoformat(), end.isoformat()
    except ValueError:
        if strict:
            raise
        return None, None


def parse_diary_range(range_str: str, now: datetime | None = None) -> tuple[str, str]:
    """解析日记范围，返回 YYYY-MM-DD start/end；空范围表示今天，无法识别时抛出 ``ValueError``。"""
    start, end = _parse_time_range_core(range_str, now, strict=True)
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")


_DELAY_UNITS: Final = {
    "m"      : "minutes",
    "min"    : "minutes",
    "mins"   : "minutes",
    "minute" : "minutes",
    "minutes": "minutes",
    "分"      : "minutes",
    "分钟"     : "minutes",
    "h"      : "hours",
    "hr"     : "hours",
    "hrs"    : "hours",
    "hour"   : "hours",
    "hours"  : "hours",
    "小时"     : "hours",
    "d"      : "days",
    "day"    : "days",
    "days"   : "days",
    "天"      : "days",
}
_MAX_DELAY: Final = timedelta(days=366)
_DELAY_RE : Final = re.compile(
    r"(\d{1,6})\s*(" + "|".join(sorted(_DELAY_UNITS, key=len, reverse=True)) + r")"
)


def parse_delay_time(delay_str: str, now: datetime | None = None) -> str | None:
    """解析延后时间（相对当前时刻的时长，或当天的 HH:MM），返回 ISO 时间字符串"""
    now  = now or TimezoneHelper.now()
    text = delay_str.strip().lower()

    # 相对时间: 1h, 30m, 2d，以及 10min、2小时、3天 这类常见写法
    match = _DELAY_RE.fullmatch(text)
    if match:
        delta = timedelta(**{_DELAY_UNITS[match.group(2)]: int(match.group(1))})
        # 延后是“过一会儿再提醒”，超过一年的写法按输入有误处理。
        if delta > _MAX_DELAY:
            return None
        return (now + delta).isoformat(timespec="seconds")

    # 绝对时间: HH:MM
    if ":" in text:
        try:
            hour, minute = map(int, text.split(":"))
            candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        except ValueError:
            return None
        if candidate < now:
            candidate += timedelta(days=1)
        return candidate.isoformat(timespec="seconds")

    return None


def parse_hhmm_to_minutes(time_str: str) -> int | None:
    """解析 HH:MM 到分钟数"""
    try:
        hour, minute = map(int, str(time_str).strip().split(":"))
    except ValueError:
        return None
    return hour * 60 + minute if 0 <= hour < 24 and 0 <= minute < 60 else None


def parse_remind_times(raw: Any) -> list[str]:
    """把列表或 JSON 列表规范成非空字符串列表。"""
    parsed = raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return []
    if not isinstance(parsed, list):
        return []
    return [value for value in parsed if isinstance(value, str) and value]
