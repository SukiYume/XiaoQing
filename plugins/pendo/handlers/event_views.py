"""把日程集合、叶节点、兄弟节点和提醒摘要转换为聊天详情。"""

from __future__ import annotations

from typing import Any, Final

from ..core.types import CommandMessage
from ..models.item import EventItem
from ..utils.formatters import ItemFormatter
from ..utils.identifiers import public_id
from .event_support import MONTH_DAY_TIME, event_display_timezone

_REMINDER_PREVIEW_LIMIT: Final = 5


def format_collection_detail(
    collection: dict[str, Any], children: list[EventItem]
) -> CommandMessage:
    """格式化日程集合及其节点摘要。"""
    kind_label = "多时间节点事件" if collection["kind"] == "multi_node" else "重复日程"
    lines      = [
        f"📋 {collection['title']}",
        "",
        f"🗺️ {kind_label} ({len(children)}个节点)",
    ]
    if collection["start_time"]:
        lines.append(
            f"⏰ {_format_full_time_range(collection['start_time'], collection['end_time'], collection)}"
        )
    _append_event_metadata(lines, collection)

    lines.append("")
    for child in children:
        child_time = _format_full_time_range(child.start_time, child.end_time, child)
        lines.append(f"  📌 {child_time} {child.title or '无标题'} {child.display_id}")
    collection_display_id = public_id(collection["id"])
    lines.extend(
        [
            "",
            f"{collection_display_id}",
            f"💡 /pendo event edit {collection_display_id} <内容> 编辑标题/元信息",
        ]
    )
    return {"status": "success", "message": "\n".join(lines)}


def format_leaf_detail(
    event: EventItem, collection: dict[str, Any] | None, children: list[EventItem]
) -> CommandMessage:
    """格式化单次日程或集合中的一个节点。"""
    lines = [f"📋 {event.title or '无标题'}", ""]

    if collection:
        lines.append(f"🗓️ 所属: {collection['title']} {public_id(collection['id'])}")
        lines.append("📌 节点日程" if collection["kind"] == "multi_node" else "🔄 重复实例")
    else:
        lines.append("📆 单次事件")
    lines.append(f"⏰ {_format_full_time_range(event.start_time, event.end_time, event)}")

    _append_event_metadata(lines, event)
    _append_reminder_preview(lines, event)
    _append_sibling_summary(lines, event, children)

    lines.append(f"\n{event.display_id}")
    lines.append(
        f"💡 /pendo event reminders {event.display_id} | "
        f"/pendo event edit {event.display_id} <内容>"
    )
    return {"status": "success", "message": "\n".join(lines)}


def _append_event_metadata(lines: list[str], source: EventItem | dict[str, Any]) -> None:
    """追加分类、内容、地点、备注和标签；日程条目和日程集合字典共用。"""

    def field(name: str) -> Any:
        return source.get(name) if isinstance(source, dict) else getattr(source, name)

    for name, label in (
        ("category", "📂 分类: "),
        ("content", "📄 内容: "),
        ("location", "📍 地点: "),
        ("notes", "📝 "),
        ("tags", "🏷️ "),
    ):
        value = field(name)
        if value:
            lines.append(label + (", ".join(value) if name == "tags" else str(value)))


def _format_full_time_range(
    start_time: str | None, end_time: str | None, timezone_source: EventItem | dict[str, Any]
) -> str:
    """格式化详情页时间，始终保留年份和完整日期。"""
    if not start_time:
        return "未设置时间"
    display_timezone = event_display_timezone(timezone_source)
    start = ItemFormatter.format_datetime(start_time, tz=display_timezone)
    if not end_time:
        return start
    end = ItemFormatter.format_datetime(end_time, tz=display_timezone)
    return f"{start} - {end}"


def _append_reminder_preview(lines: list[str], event: EventItem) -> None:
    """追加最多五条提醒预览，避免详情消息无限增长。"""
    remind_times = event.remind_times
    lines.append("")
    if not remind_times:
        lines.append("🔔 未设置提醒")
        return

    lines.append(f"🔔 提醒 ({len(remind_times)}个):")
    display_timezone = event_display_timezone(event)
    for remind_time in remind_times[:_REMINDER_PREVIEW_LIMIT]:
        formatted = ItemFormatter.format_datetime(remind_time, MONTH_DAY_TIME, tz=display_timezone)
        lines.append(f"  ⏰ {formatted}")
    if len(remind_times) > _REMINDER_PREVIEW_LIMIT:
        lines.append(f"  … 共{len(remind_times)}个提醒")


def _append_sibling_summary(lines: list[str], event: EventItem, children: list[EventItem]) -> None:
    """追加同集合其他节点的简要索引。"""
    siblings = [child for child in children if child.id != event.id]
    if not siblings:
        return

    lines.extend(["", "同组其他节点:"])
    for sibling in siblings:
        sibling_time = _format_full_time_range(sibling.start_time, sibling.end_time, sibling)
        lines.append(f"  • {sibling_time} {sibling.title or '无标题'} {sibling.display_id}")
