"""为看板、日程页和 Widget 提供统一的日程展示时间轴。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo
from typing import Any

from ...models.item import EventItem
from ...utils.formatters import collection_node_title
from ...utils.time_utils import TimezoneHelper
from ...utils.validators import EVENT_COLLECTION_KINDS

JsonObject = dict[str, Any]


def ensure_datetime(value: str | None, timezone_info: tzinfo) -> datetime | None:
    """存储的 UTC 时间换成用户时区 ``timezone_info`` 里的时刻；空值得到 ``None``。"""

    return TimezoneHelper.parse(value, timezone_info) if value else None


def daterange(start_day: date, end_day: date) -> list[str]:
    """生成闭区间内的 ISO 自然日；反向区间返回空列表。"""

    return [
        (start_day + timedelta(days=offset)).isoformat()
        for offset in range((end_day - start_day).days + 1)
    ]


def event_kind(event: EventItem) -> str:
    """把持久化集合类型收敛为三个公开展示类型。"""

    collection_kind = str(event.event_collection_kind or "")
    if collection_kind in EVENT_COLLECTION_KINDS:
        return collection_kind
    return "single"


def event_display_fields(event: EventItem, collection: JsonObject | None) -> JsonObject:
    """日程在日历和小组件里的标题、地点和分类；自己没填的地点、分类取所属集合的。"""

    header = collection or {}
    title  = event.title or "无标题"
    if header.get("kind") == "multi_node":
        title = collection_node_title(header["title"], title)
    return {
        "title"   : title,
        "location": event.location or header.get("location") or "",
        "category": event.category or header.get("category") or "",
    }


def build_event_schedule(
    event: EventItem, range_start_day: date, range_end_day: date, timezone_info: tzinfo
) -> JsonObject:
    """把单个日程展开为范围内每天可直接渲染的时间轴条目；起止时间是用户时区带偏移的 ISO 文本。"""

    kind     = event_kind(event)
    start_dt = ensure_datetime(event.start_time, timezone_info)
    end_dt   = ensure_datetime(event.end_time, timezone_info)
    if start_dt is None:
        return {"kind": kind, "display_days": [], "day_entries": {}}

    display_start = max(start_dt.date(), range_start_day)
    display_end   = min((end_dt or start_dt).date(), range_end_day)
    display_days  = daterange(display_start, display_end)
    start_time = start_dt.isoformat(timespec="seconds")
    end_time = end_dt.isoformat(timespec="seconds") if end_dt else ""
    start_day    = start_dt.date().isoformat()
    end_day      = end_dt.date().isoformat() if end_dt else start_day
    time_summary = start_dt.strftime("%H:%M")
    if end_dt is not None:
        time_summary = f"{time_summary} - {end_dt.strftime('%H:%M')}"

    day_entries: dict[str, list[JsonObject]] = {}
    for day in display_days:
        if day == start_day:
            row_time   = start_time
            time_label = start_dt.strftime("%H:%M")
        elif end_dt is not None and day == end_day:
            row_time   = f"{day}T00:00:00"
            time_label = f"至 {end_dt.strftime('%H:%M')}"
        else:
            row_time   = f"{day}T00:00:00"
            time_label = "跨天"
        day_entries[day] = [
            {
                "day"       : day,
                "kind"      : kind,
                "title"     : event.title or "无标题",
                "subtitle"  : time_summary,
                "time"      : row_time,
                "time_label": time_label,
                "start_time": start_time,
                "end_time"  : end_time,
                "location"  : event.location,
            }
        ]

    return {"kind": kind, "display_days": display_days, "day_entries": day_entries}
