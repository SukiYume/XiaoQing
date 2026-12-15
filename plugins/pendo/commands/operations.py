"""处理提醒确认、延后和最近一次写操作撤销。"""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Any, Final, cast

from core.sdk.args import parse, parse_int
from core.sdk.plugin_base import run_sync

from ..config import PendoConfig
from ..core.types import CommandMessage
from ..models.item import EventItem, Item, TaskItem
from ..services.db import Database
from ..utils.db_ops import DbOpsMixin
from ..utils.error_handlers import error_result, success_result
from ..utils.formatters import ItemFormatter
from ..utils.identifiers import public_id
from ..utils.time_utils import TimezoneHelper, now_in_timezone, parse_delay_time

_CONFIRM_ICONS    : Final = {"event": "🗓️", "task": "📝"}
_EDIT_ACTION_NAMES: Final = {
    "edit_event" : "日程",
    "edit_task"  : "待办",
    "edit_note"  : "笔记",
    "edit_diary" : "日记",
    "edit_ledger": "账目",
}


def _confirmed_item_message(item: EventItem | TaskItem, now: datetime) -> str:
    """构造确认成功消息，并统计同一条目后续仍有效的提醒。"""

    icon          = _CONFIRM_ICONS[item.type.value]
    future_count  = sum(datetime.fromisoformat(time) > now for time in item.remind_times)
    reminder_note = f"后续还有 {future_count} 个提醒" if future_count else "没有更多提醒了"
    return (
        f"✅ 已确认{icon} {item.title or '无标题'}\n\n"
        f"{public_id(item.id)}\n\n💡 此次提醒已确认，{reminder_note}"
    )


async def handle_confirm(user_id: str, args: str, db: Database) -> CommandMessage:
    """确认当前用户指定条目的最近一条已发送提醒。"""

    parsed = parse(args)
    if len(parsed) != 1 or parsed.options:
        return error_result("❌ 请指定一个要确认的条目ID\n\n例如: /pendo confirm 3f2a91c4")
    item_id = parsed.first
    item    = await run_sync(db.get_item, item_id, user_id)
    if item is None:
        return error_result(f"❌ 未找到条目: {item_id}")

    target_remind_time = await run_sync(db.get_last_unconfirmed_remind_time, item.id)
    if target_remind_time is None:
        return error_result("未找到待确认的已发送提醒")
    await run_sync(db.confirm_reminder, item.id, "confirmed", user_id, target_remind_time)
    now = await run_sync(now_in_timezone, user_id, db)
    # 只有日程和待办有提醒，别的类型在上面已经找不到待确认的提醒
    return success_result(_confirmed_item_message(cast(EventItem | TaskItem, item), now))


async def _apply_snooze(
    db: Database,
    user_id: str,
    item: EventItem | TaskItem,
    new_remind_time: str,
    user_now: datetime,
    zone: tzinfo,
) -> CommandMessage:
    """写入新的提醒集合，并只确认被延后的具体提醒点；``zone`` 是用户时区，用来显示新的提醒时刻。"""

    snoozed_remind_time = await run_sync(db.get_last_unconfirmed_remind_time, item.id)
    if snoozed_remind_time is not None and snoozed_remind_time in item.remind_times:
        other_times = [value for value in item.remind_times if value != snoozed_remind_time]
    else:
        other_times = [
            time for time in item.remind_times if datetime.fromisoformat(time) > user_now
        ]
    new_remind_times = sorted({*other_times, new_remind_time}, key=datetime.fromisoformat)

    updated = await run_sync(
        db.update_item,
        item.id,
        {"remind_times": new_remind_times},
        user_id,
        expected_version=item.version,
    )
    if not updated:
        return error_result("条目已变化或不存在，请刷新后重试")

    # 没有已发送日志时不能传 None，否则数据库会确认该条目的全部未确认提醒。
    if snoozed_remind_time:
        await run_sync(db.confirm_reminder, item.id, "delayed", user_id, snoozed_remind_time)
    shown = ItemFormatter.format_datetime(new_remind_time, "%m月%d日 %H:%M", tz=zone)
    return success_result(f"已将提醒延后到: {shown}")


async def handle_snooze(user_id: str, args: str, db: Database) -> CommandMessage:
    """把当前提醒延后，同时保留同一条目的其他有效提醒。"""

    parsed = parse(args)
    if not parsed:
        return error_result(
            "请指定要延后的条目ID和时间，例如: /pendo snooze 3f2a91c4 10m 或 /pendo snooze 3f2a91c4 19:00"
        )
    if len(parsed) != 2 or parsed.options:
        return error_result("请指定一个条目ID和延后时间，例如: 3f2a91c4 10m")
    item_id  = parsed.first
    time_arg = parsed.second

    item = await run_sync(db.get_item, item_id, user_id)
    if item is None:
        return error_result(f"未找到条目: {item_id}")
    if not isinstance(item, (EventItem, TaskItem)) or not item.remind_times:
        return error_result("该条目没有可延后的提醒")

    zone     = await run_sync(TimezoneHelper.get_user_timezone, user_id, db)
    user_now = TimezoneHelper.now(zone)
    new_remind_time = parse_delay_time(time_arg, now=user_now)
    if new_remind_time is None:
        return error_result("无法解析延后时间，请使用 10m、30分钟、1h、1d 或 19:00 等格式")
    return await _apply_snooze(db, user_id, item, new_remind_time, user_now, zone)


async def _undo_delete(user_id: str, minutes: int, db: Database) -> CommandMessage:
    """撤销最近删除，并把恢复条目格式化为用户消息。"""

    result = await run_sync(db.undo_delete, user_id, minutes)
    if result["status"] != "success":
        return error_result(result["message"])
    item = result["item"]
    if item is None:
        return success_result(result["message"])
    type_name = DbOpsMixin._item_type_label(item.type.value)
    return success_result(f"✅ 已恢复{type_name}: {item.title or '无标题'} ({item.display_id})")


async def _undo_edit(user_id: str, minutes: int, db: Database) -> CommandMessage:
    """撤销最近编辑，并报告单条或批量恢复结果。"""

    result = await run_sync(db.undo_edit, user_id, minutes)
    if result["status"] != "success":
        return error_result(result["message"])
    # 撤销刚恢复了这个集合或条目，它一定还在
    if result["action"] == "edit_event_collection":
        collection = await run_sync(db.get_event_collection, result["item_id"], user_id)
        message    = f"✅ 已撤销日程集合编辑: {cast(dict[str, Any], collection)['title']}"
    else:
        item    = cast(Item, await run_sync(db.get_item, result["item_id"], user_id))
        message = f"✅ 已撤销{_EDIT_ACTION_NAMES[result['action']]}编辑: {item.title}"
    if result.get("instance_count", 1) > 1:
        message += f"\n📊 共恢复 {result['affected']} 个实例"
    return success_result(message)


async def handle_undo(user_id: str, args: str, db: Database) -> CommandMessage:
    """撤销指定分钟范围内最近一次删除或编辑。"""

    parsed = parse(args)
    if parsed.options or len(parsed) > 1:
        return error_result("正确用法: /pendo undo [分钟]")
    minutes = PendoConfig.UNDO_WINDOW_MINUTES
    if parsed:
        parsed_minutes = parse_int(parsed.first, minimum=1, maximum=PendoConfig.UNDO_WINDOW_MINUTES)
        if parsed_minutes is None:
            return error_result(f"分钟数必须是 1～{PendoConfig.UNDO_WINDOW_MINUTES} 的整数")
        minutes = parsed_minutes

    latest         = await run_sync(db.get_latest_undoable_operation, user_id, minutes)
    operation_type = latest.get("type")
    if operation_type == "delete":
        return await _undo_delete(user_id, minutes, db)
    if operation_type == "edit":
        return await _undo_edit(user_id, minutes, db)
    return error_result(f"未找到{minutes}分钟内可撤销的操作（删除或编辑）")
