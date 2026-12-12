"""负责事件和待办的提醒领取、静默时段判断及重复投递。"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any, TypeAlias, cast

from core.shared.log import LogEvent

from ..config import PendoConfig
from ..models.item import EventItem, TaskItem, TaskStatus
from ..utils.formatters import ItemFormatter
from ..utils.time_utils import (
    TimezoneHelper,
    now_in_timezone,
    parse_and_localize,
    parse_hhmm_to_minutes,
)

if TYPE_CHECKING:
    from .db import Database

log = logging.getLogger(__name__)

ReminderItem: TypeAlias = EventItem | TaskItem


def _target_time(item: ReminderItem) -> str | None:
    """提醒对象的目标时刻：日程开始或待办截止。"""
    return item.start_time if isinstance(item, EventItem) else item.deadline_at


class ReminderService:
    """生成带持久化租约的提醒投递消息。"""

    def __init__(self, db: Database) -> None:
        self.db                                   = db
        self._last_history_prune_day: date | None = None

    def check_and_send_reminders(self) -> dict[str, Any]:
        """领取所有到期提醒，并生成首次及未确认重复投递消息。

        这里只领取租约并生成待投递消息，真正发送和回执由调度层完成；``sent`` 是本次生成的
        消息条数，不代表已经送达。
        """
        self._prune_reminder_history()
        messages = self._collect_initial_reminders()
        messages.extend(self._check_unconfirmed_repeats())
        pending_count = len(messages)
        return {
            "status"  : "success",
            "sent"    : pending_count,
            "messages": messages,
            "message" : f"领取了{pending_count}条待投递提醒",
        }

    def _collect_initial_reminders(self) -> list[dict[str, Any]]:
        """逐条目收集首次投递；一个坏条目不能中断其他用户的提醒。"""
        messages: list[dict[str, Any]] = []
        for item in self.db.get_due_reminder_items(now=datetime.now(UTC)):
            try:
                messages.extend(self._collect_item_reminders(cast(ReminderItem, item)))
            except Exception as exc:
                log.warning(LogEvent("reminder.item_failed", error=exc))
        return messages

    def _prune_reminder_history(self) -> None:
        """每个 UTC 自然日最多清理一次过期的已确认提醒历史。"""

        current = datetime.now(UTC)
        if self._last_history_prune_day == current.date():
            return
        try:
            self.db.prune_reminder_logs(
                before=current - timedelta(days=PendoConfig.REMINDER_LOG_RETENTION_DAYS)
            )
        except Exception as exc:
            log.error(LogEvent("reminder.history_prune_failed", error=exc))
            return
        self._last_history_prune_day = current.date()

    def _collect_item_reminders(self, item: ReminderItem) -> list[dict[str, Any]]:
        """检查所有者的提醒开关，并逐个领取已到期的提醒点。"""
        settings = self.db.get_user_settings(item.owner_id)
        if not settings["settings_json"]["reminder_enabled"]:
            return []

        current_time = now_in_timezone(item.owner_id, self.db)
        log_map = {str(row["remind_time"]): row for row in self.db.get_reminder_logs(item.id)}
        messages: list[dict[str, Any]] = []
        for remind_time in item.remind_times:
            try:
                delivery = self._claim_initial_delivery(
                    item, remind_time, current_time, log_map.get(remind_time), settings
                )
            except Exception as exc:
                log.warning(LogEvent("reminder.point_failed", error=exc))
                continue
            if delivery is not None:
                messages.append(delivery)
        return messages

    def _claim_initial_delivery(
        self,
        item: ReminderItem,
        remind_time: str,
        current_time: datetime,
        reminder_log: dict[str, Any] | None,
        settings: dict[str, Any],
    ) -> dict[str, Any] | None:
        """原子领取一个首次提醒，并在静默时段延迟或生成投递消息。"""
        # 数据库已按上次检查时刻把过期的提醒标成 confirmed；已送达的行没有新的首次投递。
        if reminder_log is None or reminder_log["confirmed_at"]:
            return None
        overdue_seconds = (
            current_time - parse_and_localize(remind_time, item.owner_id, self.db)
        ).total_seconds()
        # 已领取的提醒在进程中断后仍进入恢复窗口，租约负责阻止并发投递。
        is_delivery_retry = reminder_log["failure_count"] > 0 or reminder_log["state"] == "claimed"
        allowed_overdue_seconds = (
            PendoConfig.REMINDER_STALE_AFTER_SECONDS
            if is_delivery_retry
            else PendoConfig.REMINDER_CATCH_UP_SECONDS
        )
        if not 0 <= overdue_seconds <= allowed_overdue_seconds:
            return None
        late_seconds = (
            int(overdue_seconds)
            if not is_delivery_retry and overdue_seconds > PendoConfig.REMINDER_CHECK_WINDOW_SECONDS
            else 0
        )

        claim_token = self.db.claim_reminder(
            item.id,
            remind_time,
            now           = current_time,
            lease_seconds = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
        )
        if not claim_token:
            return None
        try:
            if self._should_suppress(item, current_time, settings):
                self.db.release_reminder_claim(
                    item.id,
                    remind_time,
                    claim_token,
                    retry_at=self._next_quiet_hours_end(current_time, settings),
                )
                return None
            message = self._build_reminder_message(item, remind_time, late_seconds=late_seconds)
            delivery = self._make_msg(
                item,
                message,
                remind_time,
                claim_token,
            )
        except Exception:
            self.db.release_reminder_claim(item.id, remind_time, claim_token)
            raise
        # 首次提醒同时把这件事交给小青主动开口；素材组不出来不影响提醒本身
        try:
            delivery["material"] = self._material(item, remind_time)
        except Exception as exc:
            log.warning(LogEvent("reminder.material_failed", error=exc))
        return delivery

    def _check_unconfirmed_repeats(
        self, current_time: datetime | None = None
    ) -> list[dict[str, Any]]:
        """检查未确认的提醒，按间隔重复发送

        每个 (item_id, remind_time) 在 DB 中只有一行，直接读取 repeat_count 和 last_sent_at。
        """
        messages: list[dict[str, Any]] = []
        try:
            logs = self.db.get_unconfirmed_sent_reminders()
        except Exception as exc:
            log.warning(LogEvent("reminder.unconfirmed_read_failed", error=exc))
            return []

        for reminder_log in logs:
            try:
                delivery = self._build_repeat_delivery(reminder_log, current_time)
            except Exception as exc:
                log.warning(LogEvent("reminder.repeat_failed", error=exc))
                continue
            if delivery is not None:
                messages.append(delivery)
        return messages

    def _build_repeat_delivery(
        self, reminder_log: dict[str, Any], current_time: datetime | None
    ) -> dict[str, Any] | None:
        """检查一个未确认提醒，必要时领取下一次重复投递。"""
        item_id      = reminder_log["item_id"]
        remind_time  = reminder_log["remind_time"]
        repeat_count = reminder_log["repeat_count"]
        item         = cast(ReminderItem | None, self.db.get_item(item_id))
        # 列出候选之后条目可能刚被删除或完成。
        if item is None or (isinstance(item, TaskItem) and item.status is not TaskStatus.OPEN):
            return None

        settings = self.db.get_user_settings(item.owner_id)
        if not settings["settings_json"]["reminder_enabled"]:
            return None
        user_now = current_time or now_in_timezone(item.owner_id, self.db)
        if not self._repeat_is_due(reminder_log, item, user_now, settings):
            return None

        claim_token = self.db.claim_reminder_repeat(
            item_id,
            remind_time,
            repeat_count,
            now           = user_now,
            lease_seconds = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
        )
        if not claim_token:
            return None
        try:
            message = self._build_reminder_message(item, remind_time, repeat_count=repeat_count)
            return self._make_msg(
                item,
                message,
                remind_time,
                claim_token,
                claim_kind   = "repeat",
                repeat_count = repeat_count,
            )
        except Exception:
            self.db.release_reminder_repeat(item_id, remind_time, claim_token, repeat_count)
            raise

    def _repeat_is_due(
        self,
        reminder_log: dict[str, Any],
        item: ReminderItem,
        user_now: datetime,
        settings: dict[str, Any],
    ) -> bool:
        """判断重复间隔、最大次数和静默时段是否允许本次投递。"""
        last_sent_at = datetime.fromisoformat(reminder_log["last_sent_at"])
        # 持续时间在 UTC 时间轴上计算：同一 ZoneInfo 的 datetime 相减按钟面差，
        # 夏令时回拨或跳时会得到负值或错误间隔。本地时间只用于静默时段判断。
        seconds_since_last = user_now.timestamp() - last_sent_at.timestamp()
        sent_all           = reminder_log["repeat_count"] > PendoConfig.REMINDER_MAX_REPEATS
        # 服务长期离线后，不应把数月或数年前的“未确认”提醒重新复活：一天内保持原有的重复节奏，
        # 发满次数或超过保鲜期后自动结束。
        finish_after = (
            PendoConfig.REMINDER_AUTO_CONFIRM_AFTER_FINAL_SEND_SECONDS
            if sent_all
            else PendoConfig.REMINDER_STALE_AFTER_SECONDS
        )
        if seconds_since_last >= finish_after:
            self.db.confirm_reminder(
                item.id, user_action="auto_confirmed", remind_time=reminder_log["remind_time"]
            )
            return False
        if sent_all or seconds_since_last < PendoConfig.REMINDER_REPEAT_INTERVAL_SECONDS:
            return False
        return not self._should_suppress(item, user_now, settings)

    def _should_suppress(
        self, item: ReminderItem, check_time: datetime, settings: dict[str, Any]
    ) -> bool:
        """静默时段抑制普通提醒，但保留重要条目和静默时段内发生的日程。"""
        if not self._is_in_quiet_hours(check_time, settings) or self._is_important_item(item):
            return False
        # 例如 06:00 的日程本身就在静默时段，不能因为静默规则错过事件。
        if isinstance(item, EventItem) and item.start_time:
            event_time = parse_and_localize(item.start_time, item.owner_id, self.db)
            return not self._is_in_quiet_hours(event_time, settings)
        return True

    def _material(self, item: ReminderItem, remind_time: str) -> dict[str, Any]:
        """首次提醒时递给主动开口的素材（范围由调度层按所有者填）。

        种类是条目类型；到期时刻是日程开始或待办截止，没有具体时刻的待办按提醒点，过了到期时刻
        ``COMPANION_ITEM_KEEP_SECONDS`` 就不再说。原文是提醒里的事实行，日程和别的日程时间重叠时
        另写一行。去重键是条目加到期时刻：同一件事的几个提醒点只递一次，改了时间的再递一次。
        """

        target = _target_time(item) or remind_time
        due_at = datetime.fromisoformat(target).timestamp()
        facts  = self._reminder_facts(item, remind_time)
        if isinstance(item, EventItem) and item.start_time:
            overlap = self.detect_conflicts(item.owner_id, [(item.start_time, item.end_time)])
            facts += [
                f"⚠️ 和「{other['title']}」时间重叠" for other in overlap if other["id"] != item.id
            ]
        return {
            "kind"      : item.type.value,
            "title"     : item.title or "无标题",
            "dedupe_key": f"{item.id}@{target}",
            "detail"    : "\n".join(facts),
            "due_at"    : due_at,
            "expires_at": due_at + PendoConfig.COMPANION_ITEM_KEEP_SECONDS,
        }

    @staticmethod
    def _make_msg(
        item: ReminderItem,
        message: str,
        remind_time_str: str,
        claim_token: str,
        *,
        claim_kind: str   = "initial",
        repeat_count: int = 0,
    ) -> dict[str, Any]:
        """构建调度器和发送层共享的稳定投递载荷。"""
        attempt  = repeat_count + 1
        identity = f"{item.id}\0{remind_time_str}\0{attempt}".encode()
        return {
            "user_id"           : item.owner_id,
            "group_id"          : item.context.get("group_id"),
            "message"           : message,
            "item_id"           : item.id,
            "remind_time"       : remind_time_str,
            "claim_token"       : claim_token,
            "claim_kind"        : claim_kind,
            "claim_repeat_count": repeat_count,
            "delivery_key"      : f"pendo-reminder-{hashlib.sha256(identity).hexdigest()}",
        }

    def detect_conflicts(
        self, user_id: str, windows: Sequence[tuple[str, str | None]]
    ) -> list[dict[str, Any]]:
        """依次检查各时间段，返回第一个有冲突的时间段撞上的日程；都不冲突时为空。

        时间段是半开区间，按绝对时间比较；不带时区的是用户墙钟。
        没写结束时间的时间段和已有日程都按一小时算。候选日程只按全部时间段的首尾范围
        读取一次：重复日程一次展开几百个实例，不能每个实例都把用户的全部日程读一遍。
        """
        default_duration = timedelta(hours=1)
        spans: list[tuple[datetime, datetime]] = []
        for start_time, end_time in windows:
            start_dt = parse_and_localize(start_time, user_id, self.db)
            end_dt   = (
                parse_and_localize(end_time, user_id, self.db)
                if end_time
                else start_dt + default_duration
            )
            if end_dt <= start_dt:
                raise ValueError("日程结束时间必须晚于开始时间")
            spans.append((start_dt, end_dt))
        if not spans:
            return []

        # 范围向前多取一小时：没写结束时间的已有日程从更早开始也可能压到第一个时间段。
        events = self.db.get_events_for_range(
            user_id,
            (min(start for start, _end in spans) - default_duration).isoformat(),
            max(end for _start, end in spans).isoformat(),
        )
        candidates: list[tuple[datetime, datetime, EventItem]] = []
        for item in events:
            item_start = datetime.fromisoformat(item.start_time or "")
            item_end   = (
                datetime.fromisoformat(item.end_time)
                if item.end_time
                else item_start + default_duration
            )
            candidates.append((item_start, item_end, item))

        for start_dt, end_dt in spans:
            # 区间重叠：已有日程与 [start_dt, end_dt) 有交叉
            conflicts = [
                {
                    "id"        : item.id,
                    "title"     : item.title,
                    "start_time": item.start_time,
                    "end_time"  : item.end_time,
                }
                for item_start, item_end, item in candidates
                if not (end_dt <= item_start or start_dt >= item_end)
            ]
            if conflicts:
                return conflicts
        return []

    def _build_reminder_message(
        self,
        item: ReminderItem,
        remind_time: str,
        repeat_count: int | None = None,
        *,
        late_seconds: int = 0,
    ) -> str:
        """构建日程或待办提醒：事实各占一行，末尾是确认和稍后再提醒的命令。"""
        facts = self._reminder_facts(item, remind_time, repeat_count, late_seconds=late_seconds)
        commands = [
            f"\n/pendo confirm {item.display_id}",
            f"/pendo snooze {item.display_id} 10m",
        ]
        return "\n".join([*facts, *commands])

    def _reminder_facts(
        self,
        item: ReminderItem,
        remind_time: str,
        repeat_count: int | None = None,
        *,
        late_seconds: int = 0,
    ) -> list[str]:
        """提醒里的事实行：标题（集合条目同时有集合标题和节点标题）、时间、提醒点、地点和备注。"""
        title = item.title or "无标题"
        if repeat_count is not None:
            max_repeats = PendoConfig.REMINDER_MAX_REPEATS
            lines       = [f"⏰ 提醒 (第{repeat_count + 1}次，共{max_repeats + 1}次)"]
        else:
            lines = ["⏰ 提醒"]

        event      = item if isinstance(item, EventItem) else None
        collection = self._event_collection(event) if event else None
        if collection:
            lines.append(f"🗓️ {collection['title']}")
            # 重复日程的实例与集合同名，不再重复一行。
            if title != collection["title"]:
                lines.append(f"📌 {title}")
        else:
            lines.append(f"🗓️ {title}" if event else f"✅ {title}")

        display_timezone = TimezoneHelper.get_user_timezone(item.owner_id, self.db)
        target_time      = _target_time(item)
        if target_time:
            if collection and collection["kind"] == "multi_node":
                label = "节点时间"
            else:
                label = "事件时间" if event else "截止时间"
            formatted = ItemFormatter.format_datetime(
                target_time, "%m月%d日 %H:%M", tz=display_timezone
            )
            lines.append(f"🎯 {label}: {formatted}")
        elif isinstance(item, TaskItem) and item.plan_date:
            lines.append(f"📅 计划日期: {item.plan_date}")

        slot = self._format_reminder_slot(remind_time, target_time, display_timezone)
        lines.append(f"🔔 对应提醒点: {slot}")
        if late_seconds > 0:
            lines.append(f"⚠️ 服务中断期间到点，晚了{self._format_duration(late_seconds)}送达")

        if event and event.location:
            lines.append(f"📍 {event.location}")
        if event and event.notes:
            lines.append(f"📝 {event.notes}")
        if event and repeat_count is None and event.event_collection_kind == "recurring":
            lines.append("🔄 重复日程")
        return lines

    def _event_collection(self, event: EventItem) -> dict[str, Any] | None:
        if not event.event_collection_id:
            return None
        try:
            return self.db.get_event_collection(event.event_collection_id, event.owner_id)
        except Exception as exc:
            log.warning(LogEvent("event_collection.read_failed", error=exc))
            return None

    def _format_reminder_slot(
        self, remind_time: str, target_time: str | None, display_timezone: tzinfo
    ) -> str:
        """格式化提醒点，展示相对目标时间的偏移和原始提醒时间。"""
        slot = ItemFormatter.format_datetime(remind_time, "%m月%d日 %H:%M", tz=display_timezone)
        if not target_time:
            return slot

        remind_dt    = datetime.fromisoformat(remind_time)
        target_dt    = datetime.fromisoformat(target_time)
        diff_seconds = int(round((target_dt - remind_dt).total_seconds()))
        if diff_seconds > 0:
            relation = f"提前{self._format_duration(abs(diff_seconds))}"
        elif diff_seconds < 0:
            relation = f"晚于目标{self._format_duration(abs(diff_seconds))}"
        else:
            relation = "准时"

        return f"{relation}（{slot}）"

    @staticmethod
    def _format_duration(total_seconds: int) -> str:
        """格式化秒数为中文时长。"""
        total_seconds = max(0, int(total_seconds))
        days, remainder = divmod(total_seconds, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)

        parts: list[str] = []
        if days:
            parts.append(f"{days}天")
        if hours:
            parts.append(f"{hours}小时")
        if minutes:
            parts.append(f"{minutes}分钟")
        if not parts:
            parts.append(f"{seconds}秒" if seconds else "0分钟")
        return "".join(parts)

    @staticmethod
    def _is_in_quiet_hours(local_time: datetime, settings: dict[str, Any]) -> bool:
        """按用户本地时钟判断时刻是否落在静默时段。"""
        start = parse_hhmm_to_minutes(settings["quiet_hours_start"])
        end   = parse_hhmm_to_minutes(settings["quiet_hours_end"])
        if start is None or end is None:
            return False
        current = local_time.hour * 60 + local_time.minute
        if start > end:
            return current >= start or current < end
        return start <= current < end

    @staticmethod
    def _next_quiet_hours_end(current_time: datetime, settings: dict[str, Any]) -> datetime:
        """静默时段内的 ``current_time`` 之后，时段结束、可以投递的时刻。"""
        hour, minute = divmod(parse_hhmm_to_minutes(settings["quiet_hours_end"]) or 0, 60)
        candidate = current_time.replace(hour=hour, minute=minute, second=0, microsecond=0)
        return candidate if candidate > current_time else candidate + timedelta(days=1)

    @staticmethod
    def _is_important_item(item: ReminderItem) -> bool:
        """按显式优先级、标签和标题识别可穿透静默规则的重要条目。"""
        if isinstance(item, TaskItem) and item.priority <= 2:
            return True
        if any(tag.casefold() in {"重要", "紧急", "important", "urgent"} for tag in item.tags):
            return True
        title = item.title.casefold()
        return any(keyword in title for keyword in ("重要", "紧急", "会议", "deadline", "截止"))
