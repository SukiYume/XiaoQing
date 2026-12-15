"""日程提醒计算与消息格式化的共用函数。"""

from __future__ import annotations

from datetime import tzinfo
from typing import Any, Final
from zoneinfo import ZoneInfo

from ..models.item import EventItem
from ..utils.formatters import ItemFormatter
from ..utils.identifiers import public_id
from ..utils.time_utils import CN_WEEKDAYS, TimezoneHelper

# 日程与提醒时间在消息里的两种写法：带中文月日的完整写法，和紧凑的列表写法。
MONTH_DAY_TIME         : Final                 = "%m月%d日 %H:%M"
SHORT_MONTH_DAY_TIME   : Final                 = "%m-%d %H:%M"
_REMINDER_STATUS_LABELS: Final[dict[str, str]] = {
    "✅": "✅ 已确认",
    "⌛": "⌛ 已过期（未发送）",
    "📩": "📩 已发送未确认",
    "⏳": "⏳ 待发送",
}


def format_event_edit_datetime(value: str | None, zone: tzinfo) -> str:
    if not value:
        return "未设置"
    parsed  = TimezoneHelper.parse(value, zone)
    weekday = CN_WEEKDAYS[parsed.weekday()]
    return f"{parsed.strftime('%Y年%m月%d日')} {weekday} {parsed.strftime('%H:%M')}"


def _format_event_edit_value(value: Any, *, tags: bool = False) -> str:
    if value in (None, "", []):
        return "未设置"
    if tags and isinstance(value, list):
        return " ".join(f"#{tag}" for tag in value) or "未设置"
    compact = " ".join(str(value).split())
    return ItemFormatter.truncate_content(compact, 60)


def format_event_updated(before: EventItem, after: EventItem, zone: ZoneInfo) -> str:
    """展示数据库最终状态中的日程编辑差异，时间按用户时区 ``zone`` 显示。"""
    lines = [f"✅ 已更新日程: {_format_event_edit_value(after.title)}", ""]

    fields = (
        ("title", "🗓️ 标题"),
        ("location", "📍 地点"),
        ("category", "📁 分类"),
        ("tags", "🏷️ 标签"),
        ("content", "📄 内容"),
        ("notes", "📝 备注"),
        ("start_time", "⏰ 开始"),
        ("end_time", "🏁 结束"),
    )
    time_changed = False
    for name, label in fields:
        old_value, new_value = getattr(before, name), getattr(after, name)
        if old_value == new_value:
            continue
        if name in ("start_time", "end_time"):
            time_changed = True
            old          = format_event_edit_datetime(old_value, zone)
            new          = format_event_edit_datetime(new_value, zone)
        else:
            old = _format_event_edit_value(old_value, tags=name == "tags")
            new = _format_event_edit_value(new_value, tags=name == "tags")
        lines.append(f"{label}: {old} → {new}")
    if time_changed:
        lines.append(f"🌐 时区: {zone.key}")

    old_count, new_count = len(before.remind_times), len(after.remind_times)
    if before.remind_times != after.remind_times:
        if not new_count:
            lines.append("🔔 提醒: 已清空")
        elif old_count == new_count:
            lines.append(f"🔔 提醒: 已同步调整 {new_count} 个")
        else:
            lines.append(f"🔔 提醒: {old_count} 个 → {new_count} 个")

    lines.extend(
        ["", f"💡 /pendo event reminders {after.display_id} 查看提醒 | /pendo undo 撤销编辑"]
    )
    return "\n".join(lines)


def format_recurring_event_created(
    title: str, instance_count: int, remind_count: int, collection_id: str
) -> str:
    display_id = public_id(collection_id)
    lines      = ["✅ 已创建日程", "", f"🗓️ {title}", f"🔄 共 {instance_count} 个实例"]
    if remind_count:
        lines.append(f"⏰ 每项已设置 {remind_count} 个提醒（含默认准点提醒）")
    lines.append(f"\n{display_id}")
    lines.append(f"\n💡 用 /pendo event reminders {display_id} 查看所有实例提醒")
    return "\n".join(lines)


def format_milestone_event_created(event: dict[str, Any], zone: tzinfo) -> str:
    milestones   = event["milestones"]
    remind_count = len(event["remind_times"])

    lines = [
        "✅ 已创建日程",
        "",
        f"🗓️ {event.get('title', '无标题')}",
        f"🗺️ 多时间节点事件 ({len(milestones)}个节点)",
    ]
    for milestone, node_id in zip(milestones, event["node_ids"], strict=True):
        milestone_time = ItemFormatter.format_datetime(
            milestone["time"], SHORT_MONTH_DAY_TIME, tz=zone
        )
        lines.append(f"📌 {milestone.get('name', '')}  {milestone_time}  {public_id(node_id)}")

    if event.get("location"):
        lines.append(f"📍 {event['location']}")
    if event.get("notes"):
        lines.append(f"📝 {event['notes']}")
    if remind_count:
        lines.append(f"🔔 已设置 {remind_count} 个提醒（各节点含默认准点提醒）")

    display_id = public_id(event["id"])
    lines.append(f"\n{display_id}")
    lines.append(f"\n💡 用 /pendo event reminders {display_id} 查看提醒")
    return "\n".join(lines)


def format_event_created(event: dict[str, Any], zone: tzinfo) -> str:
    start_time = ItemFormatter.format_datetime(event["start_time"], tz=zone)
    remind_count = len(event.get("remind_times", []))

    lines = [
        "✅ 已创建日程",
        "",
        f"🗓️ {event.get('title', '无标题')}",
        "📆 单次事件",
        f"⏰ {start_time}",
    ]
    if event.get("location"):
        lines.append(f"📍 {event['location']}")
    if event.get("notes"):
        lines.append(f"📝 {event['notes']}")
    if remind_count:
        lines.append(f"🔔 已设置 {remind_count} 个提醒")
        for remind_time in event["remind_times"]:
            time_str = ItemFormatter.format_datetime(remind_time, tz=zone)
            label = "（准点，默认）" if remind_time == event["start_time"] else ""
            lines.append(f"  ⏰ {time_str}{label}")
    display_id = public_id(event["id"])
    lines.append(f"\n{display_id}")
    lines.append(f"\n💡 用 /pendo event reminders {display_id} 查看提醒")
    return "\n".join(lines)


def format_conflicts(conflicts: list[dict[str, Any]], event: dict[str, Any], zone: tzinfo) -> str:
    lines: list[str] = []
    lines.append(f"⚠️ 日程 {event.get('title', '无标题')} 与以下日程冲突:")
    lines.append("")
    for conflict in conflicts[:3]:
        start_str = ItemFormatter.format_datetime(
            conflict.get("start_time", ""), SHORT_MONTH_DAY_TIME, tz=zone
        )
        lines.append(f"• {conflict.get('title', '无标题')} ({start_str})")
    lines.append("")
    lines.append("输入 yes 确认创建，no 取消")
    return "\n".join(lines)


def get_remind_status(log: dict[str, Any] | None) -> str:
    # 创建或导入时就已过期、或停机超过补发期限的提醒从未发出；库里同样是 confirmed，
    # 要和用户确认过的区分开。
    if log and log.get("user_action") == "expired" and not log.get("sent_at"):
        return "⌛"
    if log and log.get("confirmed_at"):
        return "✅"
    if log and log.get("sent_at"):
        return "📩"
    return "⏳"


def get_remind_status_label(log: dict[str, Any] | None) -> str:
    """返回适合详情页展示的完整提醒状态。"""
    return _REMINDER_STATUS_LABELS[get_remind_status(log)]


def format_event_reminders(
    event: EventItem,
    log_map: dict[str, dict[str, Any]],
    zone: tzinfo,
    collection: dict[str, Any] | None,
) -> dict[str, Any]:
    """一个日程的提醒列表和各自的状态；集合里的节点在标题上写出所属集合。"""
    title = event.title or "无标题"

    if not event.remind_times:
        heading = f"{collection['title']} · {title}" if collection else title
        return {"status": "info", "message": f"🔔 日程: {heading}\n\n未设置提醒"}

    event_time_str = ItemFormatter.format_datetime(event.start_time or "", MONTH_DAY_TIME, tz=zone)
    if collection:
        lines = [f"🔔 {collection['title']}", f"📌 {title}", f"🗓️ 节点时间: {event_time_str}"]
        lines.append("─" * 30)
    else:
        lines = [f"🔔 {title} 的提醒列表", f"🗓️ 日程时间: {event_time_str}"]
        if event.notes:
            lines.append(f"📝 {event.notes}")
        lines.extend(("─" * 30, ""))

    for index, remind_time in enumerate(event.remind_times, 1):
        time_str = ItemFormatter.format_datetime(remind_time, MONTH_DAY_TIME, tz=zone)
        status = get_remind_status_label(log_map.get(remind_time))
        lines.append(f"⏰ 提醒 {index}: {time_str}  {status}")

    return {"status": "success", "message": "\n".join(lines)}
