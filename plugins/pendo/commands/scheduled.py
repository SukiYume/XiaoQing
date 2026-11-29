"""执行 Pendo 的提醒投递、周期摘要、迁移和数据保留任务。"""

from __future__ import annotations

import calendar
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any, Final, Literal, Protocol, cast, runtime_checkable

from core.delivery import DeliveryReceipt, send_with_receipt
from core.log import LogEvent
from core.plugin_base import build_action, has_companion, offer_material, run_sync, segments
from core.public_errors import log_public_error

from ..config import PendoConfig
from ..models.item import EventItem, Item, ItemType, LedgerItem, TaskItem
from ..services.db import Database
from ..services.reminder import ReminderService
from ..utils.currency import currency_label, group_by_currency
from ..utils.db_ops import get_user_settings_bundle_map
from ..utils.formatters import collection_node_title, ledger_amount_yuan
from ..utils.settings_utils import save_user_setting
from ..utils.time_utils import (
    CN_WEEKDAYS,
    TimezoneHelper,
    get_user_now_from_settings,
    iso_week_key,
    now_in_timezone,
    parse_hhmm_to_minutes,
)

log = logging.getLogger(__name__)

JsonObject        = dict[str, Any]
ActionList        = list[JsonObject]
SettingsBundle    = dict[str, JsonObject]
ReminderClaimKind = Literal["initial", "repeat"]
FinancePeriodKind = Literal["weekly", "monthly"]


@runtime_checkable
class _ActionSender(Protocol):
    """定时任务需要的最小 OneBot 发送接口。"""

    async def send_action(self, action: JsonObject) -> bool | None: ...


@dataclass(frozen=True, slots=True)
class _ReminderDelivery:
    """通过校验的单条提醒投递。"""

    user_id           : str
    message           : str
    item_id           : str | None
    remind_time       : str | None
    claim_token       : str | None
    claim_kind        : ReminderClaimKind
    claim_repeat_count: int
    delivery_key      : str | None
    material          : JsonObject | None = None  # 首次提醒同时递给主动开口的素材，重复提醒没有


@dataclass(slots=True)
class _ScheduleRun:
    """一次周期任务共享的数据库、发送上下文、时钟和返回动作。"""

    context    : object
    db         : Database
    current_utc: datetime
    messages   : ActionList = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _PeriodicClaim:
    """数据库周期投递租约的最小必需字段。"""

    task_name   : str
    owner_id    : str
    period_key  : str
    claim_token : str
    delivery_key: str


@dataclass(frozen=True, slots=True)
class _FinancePeriod:
    """一次财务总结的查询范围和展示信息。"""

    key       : str
    start_date: str
    end_date  : str
    label     : str
    title     : str


@dataclass(frozen=True, slots=True)
class _FinanceSchedule:
    """周报/月报之间唯一不同的调度常量。"""

    kind       : FinancePeriodKind
    task_name  : str
    marker_name: str
    component  : str
    title      : str


@dataclass(slots=True)
class _FinanceMetrics:
    """单次遍历账目后得到的财务总结指标。"""

    currency           : str = "CNY"
    by_currency        : dict[str, _FinanceMetrics] = field(default_factory=dict)
    item_count         : int   = 0
    total_income       : float = 0.0
    total_expense      : float = 0.0
    total_transfer     : float = 0.0
    transfer_count     : int   = 0
    expense_by_category: dict[str, float] = field(default_factory=dict)
    income_by_category : dict[str, float] = field(default_factory=dict)
    account_flow       : dict[str, dict[str, float]] = field(default_factory=dict)
    transfer_flow      : dict[str, float] = field(default_factory=dict)
    top_expense        : LedgerItem | None = None
    top_expense_amount : float             = 0.0


@dataclass(frozen=True, slots=True)
class _BriefingEvent:
    """每日简报中已经完成时区归一化的日程。"""

    sort_time: datetime
    end_time : datetime  # 结束时刻；没写结束时间的按开始后 ``_EVENT_DEFAULT_DURATION`` 算
    time_text: str
    title    : str
    location : str


_WEEKLY_FINANCE: Final = _FinanceSchedule(
    "weekly",
    "weekly_finance_summary",
    "last_weekly_finance_summary_date",
    "weekly_finance",
    "📆 本周财务总结",
)
_MONTHLY_FINANCE: Final = _FinanceSchedule(
    "monthly",
    "month_end_finance_summary",
    "last_month_end_finance_summary_date",
    "monthly_finance",
    "🧾 月底财务总结",
)

# 每日简报里日程、待办各最多列几条，逾期待办最多列几条；超出的只写“还有 N 项”。
_BRIEFING_LIST_LIMIT   : Final = 5
_BRIEFING_OVERDUE_LIMIT: Final = 3
# 没写结束时间的日程按多长算（和冲突检测相同）；下一场日程在多久之内开始就算此刻忙。
_EVENT_DEFAULT_DURATION: Final = timedelta(hours=1)
_BUSY_LEAD             : Final = timedelta(minutes=30)


def _next_reminder_retry_at() -> datetime:
    """返回一次投递失败后的最早重试时刻。"""

    return datetime.now(UTC) + timedelta(seconds=PendoConfig.REMINDER_REPEAT_INTERVAL_SECONDS)


def purge_expired_demo_users(db: Database, now: datetime | None = None) -> int:
    """延迟导入 Web 清理器，普通命令不因此依赖 PyJWT。"""
    from ..web.services.demo_space import purge_expired_demo_users as _purge_expired_demo_users

    return cast(int, _purge_expired_demo_users(db, now=now))


def _parse_reminder_delivery(raw: object) -> _ReminderDelivery | None:
    """把提醒服务的动态结果收敛为可安全投递的内部结构。"""

    if not isinstance(raw, Mapping):
        return None
    user_value = raw.get("user_id")
    message    = raw.get("message")
    if user_value in (None, "") or not isinstance(message, str):
        return None
    claim_kind: ReminderClaimKind = "repeat" if raw.get("claim_kind") == "repeat" else "initial"
    repeat_count                  = raw.get("claim_repeat_count", 0)
    material                      = raw.get("material")
    return _ReminderDelivery(
        user_id            = str(user_value),
        message            = message,
        item_id            = str(raw["item_id"]) if raw.get("item_id") else None,
        remind_time        = str(raw["remind_time"]) if raw.get("remind_time") else None,
        claim_token        = str(raw["claim_token"]) if raw.get("claim_token") else None,
        claim_kind         = claim_kind,
        claim_repeat_count = repeat_count if isinstance(repeat_count, int) else 0,
        delivery_key       = str(raw["delivery_key"]) if raw.get("delivery_key") else None,
        material           = dict(material) if isinstance(material, Mapping) else None,
    )


async def _settle_reminder_delivery(
    db: Database,
    delivery: _ReminderDelivery,
    *,
    delivered: bool,
) -> None:
    """按 OneBot 确认结果完成或释放提醒租约。"""

    if delivery.item_id is None or delivery.remind_time is None:
        return
    if delivery.claim_token is None:
        if delivered:
            await run_sync(db.log_reminder, delivery.item_id, delivery.remind_time, sent=True)
        return
    if delivery.claim_kind == "repeat":
        if delivered:
            await run_sync(
                db.complete_reminder_repeat,
                delivery.item_id,
                delivery.remind_time,
                delivery.claim_token,
                delivery.claim_repeat_count,
            )
        else:
            await run_sync(
                db.release_reminder_repeat,
                delivery.item_id,
                delivery.remind_time,
                delivery.claim_token,
                delivery.claim_repeat_count,
                retry_at=_next_reminder_retry_at(),
            )
        return
    if delivered:
        await run_sync(
            db.complete_reminder_claim,
            delivery.item_id,
            delivery.remind_time,
            delivery.claim_token,
        )
        return

    # OneBot 暂时离线时不能每分钟重新领取同一批历史提醒，否则每条消息的
    # 网络超时会串成持续刷屏。复用“未确认提醒”的配置间隔，把失败租约延后
    # 到下一次允许尝试的时间；提醒本身仍保持 pending，不会被误记为已送达。
    await run_sync(
        db.release_reminder_claim,
        delivery.item_id,
        delivery.remind_time,
        delivery.claim_token,
        retry_at=_next_reminder_retry_at(),
    )


async def _deliver_reminder(
    context: object,
    messages: ActionList,
    db: Database,
    delivery: _ReminderDelivery,
) -> None:
    """发送一条提醒；无直接发送器时只返回动作，不伪造送达确认。"""

    action = _build_private_action(
        delivery.user_id,
        delivery.message,
        delivery_key=delivery.delivery_key,
    )
    if action is None:
        await _settle_reminder_delivery(db, delivery, delivered=False)
        return
    if not isinstance(context, _ActionSender):
        messages.append(action)
        return

    async def confirm() -> None:
        await _settle_reminder_delivery(db, delivery, delivered=True)

    async def reject() -> None:
        await _settle_reminder_delivery(db, delivery, delivered=False)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = confirm,
        rollback         = reject,
        # 未知结果保持租约占用，等待租约自然过期，避免五分钟后立即重复提醒。
        unknown=lambda: None,
    )
    try:
        await send_with_receipt(context.send_action, action, receipt)
    except Exception as exc:
        await receipt.record(False)
        log_public_error(
            context,
            exc,
            component="pendo.scheduled.reminder_delivery",
        )
        return
    if receipt.callback_error is not None:
        log_public_error(
            context,
            receipt.callback_error,
            component="pendo.scheduled.reminder_settlement",
        )
        return
    if receipt.outcome is False:
        log.warning(LogEvent("reminder.not_acknowledged", item_id=delivery.item_id))
    elif receipt.outcome is None:
        log.warning(LogEvent("reminder.outcome_unknown", item_id=delivery.item_id))


async def check_reminders(
    context: object,
    db: Database,
    reminder_service: ReminderService,
) -> ActionList:
    """领取到期提醒，并按 OneBot 的明确确认结果结算租约。"""

    messages: ActionList = []
    result = cast(JsonObject, await run_sync(reminder_service.check_and_send_reminders))
    raw_messages = result.get("messages")
    if not isinstance(raw_messages, list):
        return messages
    for raw in raw_messages:
        delivery = _parse_reminder_delivery(raw)
        if delivery is None:
            continue
        await _deliver_reminder(context, messages, db, delivery)
        if delivery.material is not None:
            await _offer(context, delivery.user_id, {**delivery.material, "tags": ["schedule"]})

    return messages


async def _periods_to_deliver(
    run: _ScheduleRun,
    task_name: str,
    user_id: str,
    new_period: str | None,
) -> list[str]:
    """首次发送按本地时刻入队，已入队周期按持久化租约恢复。"""
    periods = cast(
        list[str],
        await run_sync(
            run.db.get_due_scheduled_delivery_periods,
            task_name,
            user_id,
            now=run.current_utc,
        ),
    )
    if new_period is not None and new_period not in periods:
        periods.append(new_period)
    return periods


async def _send_daily_briefing_for_user(
    run: _ScheduleRun,
    user_id: str,
    bundle: SettingsBundle,
) -> None:
    """在单用户边界内领取、投递并标记每日简报。"""

    custom_settings = bundle["custom_settings"]
    user_settings   = bundle["settings"]
    user_now        = cast(datetime, get_user_now_from_settings(user_settings, run.current_utc))
    current_date    = user_now.date().isoformat()
    if not custom_settings.get("daily_briefing_enabled", True):
        return
    report_time = str(user_settings.get("daily_report_time") or "08:00")
    first_due   = custom_settings.get(
        "last_daily_briefing_date"
    ) != current_date and _is_within_schedule_window(user_now, report_time)
    periods = await _periods_to_deliver(
        run,
        "daily_briefing",
        user_id,
        current_date if first_due else None,
    )
    for period_key in periods:
        await _deliver_daily_briefing(run, user_id, period_key, user_now, report_time)


async def _hand_over_briefing(
    run: _ScheduleRun,
    user_id: str,
    period_key: str,
    report_at: datetime,
    briefing: str,
) -> str | None:
    """每日简报二选一：账本开着时交给小青说，Pendo 不再补发模板；账本关着或不可用时发模板。"""

    if not (user_id.isdigit() and has_companion(run.context)):
        return briefing
    deadline = report_at + timedelta(minutes=PendoConfig.COMPANION_BRIEFING_WAIT_MINUTES)
    material = {
        "kind"      : "briefing",
        "title"     : f"{period_key} 的每日简报",
        "dedupe_key": f"daily_briefing:{period_key}",
        "detail"    : briefing,
        "tags"      : ["briefing"],
        "due_at"    : report_at.timestamp(),
        "expires_at": deadline.timestamp(),
    }
    answer = await _offer(run.context, user_id, material)
    if answer and (answer.get("accepted") or answer.get("reason") == "duplicate"):
        return None
    return briefing


async def _deliver_daily_briefing(
    run: _ScheduleRun,
    user_id: str,
    period_key: str,
    user_now: datetime,
    report_time: str,
) -> None:
    """使用原始简报日期恢复投递，并保留当前租约时钟；账本开着时交给小青说，否则发模板简报。

    ``report_time`` 是设定的 ``HH:MM``，写错时没有简报时刻可交，直接发模板简报。
    """

    async def compose() -> str | None:
        briefing = await _generate_briefing_content(user_id, run.db, period_date=period_key)
        if period_key != user_now.date().isoformat():
            briefing = f"📬 补发 {period_key} 每日简报\n{briefing}"
        minutes = parse_hhmm_to_minutes(report_time)
        if minutes is None:
            return briefing
        day       = date.fromisoformat(period_key)
        report_at = datetime.combine(day, time(minutes // 60, minutes % 60), user_now.tzinfo)
        return await _hand_over_briefing(run, user_id, period_key, report_at, briefing)

    delivered = await _deliver_periodic(
        run, "daily_briefing", user_id, period_key, "last_daily_briefing_date", period_key, compose
    )
    if delivered is True:
        log.info(LogEvent("briefing.sent", user_id=user_id))
    elif delivered is False:
        log.warning(LogEvent("briefing.not_confirmed", user_id=user_id))


async def _active_user_bundles(db: Database) -> tuple[list[str], dict[str, SettingsBundle]]:
    """读取活跃用户及其设置；定时任务据此判断每个用户的本地触发时刻。"""

    user_ids = await _get_active_user_ids(db)
    return user_ids, cast(
        dict[str, SettingsBundle], await get_user_settings_bundle_map(user_ids, db)
    )


async def _run_for_active_users(
    context: object,
    db: Database,
    component: str,
    deliver: Callable[[_ScheduleRun, str, SettingsBundle], Awaitable[None]],
    *,
    load_settings: bool = True,
) -> ActionList:
    """对每个活跃用户执行一次定时投递。

    读不到用户或设置时整轮跳过；单个用户出错只记录，不影响其他用户。
    ``load_settings`` 为假时不读取设置，``deliver`` 收到的设置包为空字典。
    """

    run = _ScheduleRun(context, db, datetime.now(UTC))
    try:
        if load_settings:
            user_ids, bundles = await _active_user_bundles(db)
        else:
            user_ids, bundles = await _get_active_user_ids(db), {}
    except Exception as exc:
        log_public_error(
            context,
            exc,
            component=f"pendo.scheduled.{component}",
        )
        return run.messages

    for user_id in user_ids:
        try:
            await deliver(run, user_id, bundles[user_id] if load_settings else {})
        except Exception as exc:
            log_public_error(
                context,
                exc,
                component=f"pendo.scheduled.{component}_user",
            )
    return run.messages


async def send_daily_briefings(context: object, db: Database) -> ActionList:
    """向到达本地配置时刻且尚未发送的用户投递每日简报。"""

    return await _run_for_active_users(context, db, "daily_briefing", _send_daily_briefing_for_user)


async def _send_diary_reminder_for_user(
    run: _ScheduleRun,
    user_id: str,
    bundle: SettingsBundle,
) -> None:
    """在单用户边界内检查日记并投递当日提醒。"""

    custom_settings = bundle["custom_settings"]
    user_settings   = bundle["settings"]
    user_now        = cast(datetime, get_user_now_from_settings(user_settings, run.current_utc))
    current_date    = user_now.date().isoformat()
    first_due       = custom_settings.get(
        "last_diary_remind_date"
    ) != current_date and _is_within_schedule_window(
        user_now, str(user_settings.get("diary_remind_time") or "21:30")
    )
    periods = await _periods_to_deliver(
        run,
        "diary_reminder",
        user_id,
        current_date if first_due else None,
    )
    for period_key in periods:
        await _deliver_diary_reminder(run, user_id, period_key, current_date)


async def _deliver_diary_reminder(
    run: _ScheduleRun,
    user_id: str,
    period_key: str,
    current_date: str,
) -> None:
    """按提醒所属日期检查日记，并在补写后完成原周期。"""

    async def compose() -> str | None:
        if await run_sync(run.db.has_diary_for_date, user_id, period_key):
            return None
        day_label = "今天" if period_key == current_date else period_key
        return f"📔 {day_label}还没有写日记，记录一下当天的生活吧。\n发送 /pendo diary 开始"

    await _deliver_periodic(
        run, "diary_reminder", user_id, period_key, "last_diary_remind_date", period_key, compose
    )


async def check_diary_reminders(context: object, db: Database) -> ActionList:
    """在每个用户的本地提醒时刻检查当天是否缺少日记。"""

    return await _run_for_active_users(context, db, "diary_reminder", _send_diary_reminder_for_user)


async def prune_operation_logs(_context: object, db: Database) -> ActionList:
    """执行审计日志保留策略，并记录本轮清理数量。"""

    result = cast(dict[str, int], await run_sync(db.prune_operation_logs))
    log.info(
        LogEvent(
            "operation_log.retention_done",
            deleted  = result["deleted"],
            redacted = result["redacted"],
        )
    )
    return []


def _finance_period(user_now: datetime, schedule: _FinanceSchedule) -> _FinancePeriod:
    """按用户本地日期构造本周或本月的闭区间。"""

    end_date = user_now.date()
    if schedule.kind == "weekly":
        start_date = end_date - timedelta(days=user_now.weekday())
        return _FinancePeriod(
            iso_week_key(user_now),
            start_date.isoformat(),
            end_date.isoformat(),
            f"{start_date.strftime('%m/%d')} - {end_date.strftime('%m/%d')}",
            schedule.title,
        )
    start_date = end_date.replace(day=1)
    return _FinancePeriod(
        f"{user_now.year:04d}-{user_now.month:02d}",
        start_date.isoformat(),
        end_date.isoformat(),
        f"{start_date.strftime('%Y/%m/%d')} - {end_date.strftime('%Y/%m/%d')}",
        schedule.title,
    )


async def _send_finance_summary_for_user(
    run: _ScheduleRun,
    user_id: str,
    bundle: SettingsBundle,
    schedule: _FinanceSchedule,
) -> None:
    """领取并投递一个用户的周/月财务总结。"""

    user_now = cast(
        datetime,
        get_user_now_from_settings(bundle["settings"], run.current_utc),
    )
    current_date  = user_now.date().isoformat()
    is_period_end = (
        user_now.weekday() == 6
        if schedule.kind == "weekly"
        else (user_now + timedelta(days=1)).month != user_now.month
    )
    first_due = (
        is_period_end
        and _is_within_schedule_window(user_now, "21:00")
        and bundle["custom_settings"].get(schedule.marker_name) != current_date
    )
    periods = await _periods_to_deliver(
        run,
        schedule.task_name,
        user_id,
        _finance_period(user_now, schedule).key if first_due else None,
    )
    for period_key in periods:
        if schedule.kind == "weekly":
            year_text, week_text = period_key.split("-W")
            period_end = date.fromisocalendar(int(year_text), int(week_text), 7)
        else:
            year, month = map(int, period_key.split("-"))
            period_end = date(year, month, calendar.monthrange(year, month)[1])
        period_time = user_now.replace(
            year  = period_end.year,
            month = period_end.month,
            day   = period_end.day,
        )
        await _deliver_finance_summary(
            run, user_id, schedule, _finance_period(period_time, schedule)
        )


async def _deliver_finance_summary(
    run: _ScheduleRun,
    user_id: str,
    schedule: _FinanceSchedule,
    period: _FinancePeriod,
) -> None:
    """周期内没有账目时直接完成租约，不发空总结。"""

    async def compose() -> str | None:
        return await _generate_finance_summary_content(run.db, user_id, period) or None

    await _deliver_periodic(
        run, schedule.task_name, user_id, period.key, schedule.marker_name, period.end_date, compose
    )


async def _send_finance_summaries(
    context: object,
    db: Database,
    schedule: _FinanceSchedule,
) -> ActionList:
    """周报和月报共用同一套用户遍历，只有调度常量不同。"""

    async def deliver(run: _ScheduleRun, user_id: str, bundle: SettingsBundle) -> None:
        await _send_finance_summary_for_user(run, user_id, bundle, schedule)

    return await _run_for_active_users(context, db, schedule.component, deliver)


async def send_weekly_finance_summaries(context: object, db: Database) -> ActionList:
    """发送由周调度器触发的本周财务总结。"""

    return await _send_finance_summaries(context, db, _WEEKLY_FINANCE)


async def send_month_end_finance_summaries(context: object, db: Database) -> ActionList:
    """发送由月末调度器触发的本月财务总结。"""

    return await _send_finance_summaries(context, db, _MONTHLY_FINANCE)


async def cleanup_expired_demo_data(context: object, db: Database) -> ActionList:
    """定期清理过期的 Pendo Web demo 数据。"""
    try:
        cleaned = await run_sync(purge_expired_demo_users, db)
        if cleaned:
            log.info(LogEvent("demo_users.cleaned", count=cleaned))
    except Exception as exc:
        log_public_error(
            context,
            exc,
            component="pendo.scheduled.demo_cleanup",
        )
    return []


# ============================================================
# 辅助函数
# ============================================================


async def _offer(context: object, owner_id: str, material: JsonObject) -> JsonObject | None:
    """递进所有者私聊的主动素材账本，返回账本的回答；Pendo 的条目都只属于所有者，从不递进群里。

    不是 QQ 号的所有者（Web Demo 空间）没有账本，返回 None。
    """

    if not owner_id.isdigit():
        return None
    return await offer_material(context, {**material, "scope": f"u{owner_id}"})


async def _get_active_user_ids(db: Database) -> list[str]:
    """在线程池中读取至少有一条有效数据的用户。"""

    return cast(list[str], await run_sync(db.get_active_user_ids))


def _build_private_action(
    user_id: str,
    message: str,
    *,
    delivery_key: str | None = None,
) -> dict[str, Any] | None:
    """构造私聊动作；Web demo 等非 QQ 所有者不会进入 OneBot。"""

    try:
        numeric_user_id = int(str(user_id))
    except (TypeError, ValueError):
        log.debug(
            LogEvent("private_message.skip", reason_code="non_numeric_owner", owner_id=user_id)
        )
        return None
    action = build_action(segments(message), numeric_user_id, None)
    if action is not None and delivery_key:
        # 稳定键用于租约恢复后的去重和响应关联，且不暴露所有者或周期明文。
        action["echo"] = delivery_key
    return action


async def _claim_periodic_delivery(
    db: Database,
    task_name: str,
    owner_id: str,
    period_key: str,
    current_time: datetime,
) -> _PeriodicClaim | None:
    """领取周期投递租约；数据库返回的领取记录缺少令牌或投递键时视为契约被破坏并抛出。"""

    raw = cast(
        JsonObject | None,
        await run_sync(
            db.claim_scheduled_delivery,
            task_name,
            owner_id,
            period_key,
            now           = current_time.astimezone(UTC),
            lease_seconds = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
        ),
    )
    if raw is None:
        return None
    claim_token  = raw.get("claim_token")
    delivery_key = raw.get("delivery_key")
    if not isinstance(claim_token, str) or not isinstance(delivery_key, str):
        raise ValueError("scheduled delivery claim is missing token or delivery key")
    return _PeriodicClaim(task_name, owner_id, period_key, claim_token, delivery_key)


async def _complete_periodic_delivery(
    db: Database,
    claim: _PeriodicClaim,
) -> bool:
    """把已确认投递的租约原子标记为完成。"""

    return cast(
        bool,
        await run_sync(
            db.complete_scheduled_delivery,
            claim.task_name,
            claim.owner_id,
            claim.period_key,
            claim.claim_token,
        ),
    )


async def _release_periodic_delivery(
    db: Database,
    claim: _PeriodicClaim,
    *,
    retry_at: datetime | None = None,
) -> bool:
    """释放尚未确认投递的租约，使后续调度可以安全重试；``retry_at`` 是最早什么时候再试。"""

    return cast(
        bool,
        await run_sync(
            db.release_scheduled_delivery,
            claim.task_name,
            claim.owner_id,
            claim.period_key,
            claim.claim_token,
            retry_at=retry_at,
        ),
    )


async def _deliver_periodic(
    run: _ScheduleRun,
    task_name: str,
    user_id: str,
    period_key: str,
    marker_name: str,
    marker_value: str,
    compose: Callable[[], Awaitable[str | datetime | None]],
) -> bool | None:
    """领取一个周期的投递租约，发送 ``compose`` 生成的文本，确认后写入已发标记。

    ``compose`` 返回 ``None`` 表示这个周期无需发送，直接完成租约；返回一个时刻表示现在先不发，
    释放租约，到那个时刻再来（每日简报交给小青说的时候），这一轮返回 ``None``。租约已完成时返回
    ``True``，发送未被确认时返回 ``False``，没领到租约返回 ``None``；任何异常都会先释放
    还没交出的租约再抛出。
    """

    claim = await _claim_periodic_delivery(run.db, task_name, user_id, period_key, run.current_utc)
    if claim is None:
        return None
    try:
        message = await compose()
        if isinstance(message, datetime):
            await _release_periodic_delivery(run.db, claim, retry_at=message)
            return None
        if message is None:
            completed = await _complete_periodic_delivery(run.db, claim)
            claim     = None
        else:
            # 租约交给发送流程：它自己按确认结果完成或释放。
            delivery_claim = claim
            claim          = None
            completed      = await _send_claimed_private(
                run.context, run.messages, run.db, delivery_claim, message
            )
        if completed:
            await run_sync(save_user_setting, user_id, marker_name, marker_value, run.db)
    except Exception:
        if claim is not None:
            await _release_periodic_delivery(run.db, claim)
        raise
    return completed


async def _send_claimed_private(
    context: object,
    messages: ActionList,
    db: Database,
    claim: _PeriodicClaim,
    message: str,
) -> bool:
    """接管租约并发送；拒绝时释放，未知时保留，确认后完成。"""

    async def confirm() -> None:
        completed = await _complete_periodic_delivery(db, claim)
        if not completed:
            raise RuntimeError("scheduled delivery lease was lost after confirmed send")

    async def reject() -> None:
        await _release_periodic_delivery(db, claim)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = confirm,
        rollback         = reject,
        # 传输结果未知时不释放租约，避免下一轮立即重复发送。
        unknown=lambda: None,
    )

    try:
        outcome = await _send_private_or_collect(
            context,
            messages,
            claim.owner_id,
            message,
            delivery_key = claim.delivery_key,
            receipt      = receipt,
        )
    except Exception:
        await receipt.record(False)
        raise
    if not receipt.resolved:
        await receipt.record(outcome)
    if receipt.callback_error is not None:
        raise receipt.callback_error
    if receipt.outcome is None:
        log.warning(LogEvent("delivery.outcome_unknown", task=claim.task_name, claim_retained=True))
        return False
    return receipt.committed


async def _send_private_or_collect(
    context: object,
    messages: ActionList,
    user_id: str,
    message: str,
    *,
    delivery_key: str | None        = None,
    receipt: DeliveryReceipt | None = None,
) -> bool | None:
    action = _build_private_action(user_id, message, delivery_key=delivery_key)
    if action is None:
        return False
    if isinstance(context, _ActionSender):
        if receipt is not None:
            return await send_with_receipt(context.send_action, action, receipt)
        return await context.send_action(action)
    messages.append(action)
    # 返回动作不是送达确认，调用方不能据此写入已发送标记。
    return False


def _is_within_schedule_window(current_time: datetime, target_time: str) -> bool:
    """当前本地时间落在合法 ``HH:MM`` 起的补发窗口内时返回真。

    只认整分钟会让那一分钟恰好停机或卡顿的日子整天收不到；窗口不跨零点，
    当天是否已发由调用方的日期标记和投递记录保证只发一次。
    """

    target_minutes = parse_hhmm_to_minutes(target_time)
    if target_minutes is None:
        return False
    elapsed = current_time.hour * 60 + current_time.minute - target_minutes
    return 0 <= elapsed < PendoConfig.SCHEDULED_DELIVERY_GRACE_MINUTES


async def _generate_finance_summary_content(
    db: Database,
    user_id: str,
    period: _FinancePeriod,
) -> str:
    """读取指定周期的账目，并生成可直接投递的总结。"""

    items = cast(
        list[Item],
        await run_sync(
            db.query_items_by_date_range,
            user_id,
            ItemType.LEDGER.value,
            "ledger_date",
            period.start_date,
            period.end_date,
        ),
    )
    metrics = _summarize_finance_items(items)
    return _format_finance_summary(metrics, period) if metrics.item_count else ""


def _summarize_finance_items(items: Sequence[Item]) -> _FinanceMetrics:
    """单次遍历账目，汇总金额、分类、账户和转账流向。"""

    groups = group_by_currency(item for item in items if isinstance(item, LedgerItem))
    if len(groups) > 1:
        return _FinanceMetrics(
            item_count  = sum(len(rows) for rows in groups.values()),
            by_currency = {code: _summarize_finance_items(rows) for code, rows in groups.items()},
        )
    metrics = _FinanceMetrics(currency=next(iter(groups), "CNY"))
    for item in items:
        if not isinstance(item, LedgerItem):
            continue
        metrics.item_count += 1
        amount = ledger_amount_yuan(item)

        if item.transaction_type == "income":
            metrics.total_income += amount
            category                             = item.ledger_category or "其他"
            metrics.income_by_category[category] = (
                metrics.income_by_category.get(category, 0.0) + amount
            )
            account = item.account_name or "现金"
            flow    = metrics.account_flow.setdefault(account, {"income": 0.0, "expense": 0.0})
            flow["income"] += amount
            continue

        if item.transaction_type == "expense":
            metrics.total_expense += amount
            category                              = item.ledger_category or "其他"
            metrics.expense_by_category[category] = (
                metrics.expense_by_category.get(category, 0.0) + amount
            )
            account = item.account_name or "现金"
            flow    = metrics.account_flow.setdefault(account, {"income": 0.0, "expense": 0.0})
            flow["expense"] += amount
            if metrics.top_expense is None or amount > metrics.top_expense_amount:
                metrics.top_expense        = item
                metrics.top_expense_amount = amount
            continue

        if item.transaction_type == "transfer":
            metrics.total_transfer += amount
            metrics.transfer_count += 1
            source                           = item.account_name or "现金"
            destination                      = item.counter_account_name or "未指定账户"
            flow_name                        = f"{source} → {destination}"
            metrics.transfer_flow[flow_name] = metrics.transfer_flow.get(flow_name, 0.0) + amount

    return metrics


def _format_finance_summary(metrics: _FinanceMetrics, period: _FinancePeriod) -> str:
    """把已经聚合的财务指标格式化为稳定的中文摘要。"""

    if metrics.by_currency:
        return "\n\n".join(
            f"【{code}】\n{_format_finance_summary(group, period)}"
            for code, group in metrics.by_currency.items()
        )
    label          = currency_label(metrics.currency)
    balance        = metrics.total_income - metrics.total_expense
    balance_prefix = "+" if balance >= 0 else ""
    lines          = [
        period.title,
        f"📅 范围: {period.label}",
        f"🧾 共 {metrics.item_count} 笔流水",
        "",
        f"💰 收入: {label}{metrics.total_income:.2f}",
        f"💸 支出: {label}{metrics.total_expense:.2f}",
        f"📊 结余: {balance_prefix}{label}{balance:.2f}",
    ]
    _append_finance_highlights(lines, metrics, period)

    if metrics.expense_by_category:
        lines.extend(("", "支出前 3 分类:"))
        ranked_categories = sorted(
            metrics.expense_by_category.items(),
            key     = lambda pair: pair[1],
            reverse = True,
        )
        for index, (category, amount) in enumerate(ranked_categories[:3], 1):
            lines.append(f"  {index}. {category} {label}{amount:.2f}")

    if metrics.account_flow:
        lines.extend(("", "账户收支:"))
        ranked_accounts = sorted(
            metrics.account_flow.items(),
            key     = lambda pair: pair[1]["income"] + pair[1]["expense"],
            reverse = True,
        )
        for index, (account, flow) in enumerate(ranked_accounts[:5], 1):
            net        = flow["income"] - flow["expense"]
            net_prefix = "+" if net >= 0 else ""
            lines.append(
                f"  {index}. {account} 收入{label}{flow['income']:.2f} "
                f"支出{label}{flow['expense']:.2f} 净额{net_prefix}{label}{net:.2f}"
            )

    if metrics.transfer_flow:
        lines.extend(("", "转账流向:"))
        ranked_transfers = sorted(
            metrics.transfer_flow.items(),
            key     = lambda pair: pair[1],
            reverse = True,
        )
        for index, (flow_name, amount) in enumerate(ranked_transfers[:5], 1):
            lines.append(f"  {index}. {flow_name} {label}{amount:.2f}")

    return "\n".join(lines)


def _append_finance_highlights(
    lines: list[str],
    metrics: _FinanceMetrics,
    period: _FinancePeriod,
) -> None:
    """追加转账合计、主要分类和最大单笔支出。"""

    label = currency_label(metrics.currency)
    if metrics.transfer_count:
        lines.append(f"🔁 转账: {label}{metrics.total_transfer:.2f}")

    top_expense_category = max(
        metrics.expense_by_category.items(),
        key     = lambda pair: pair[1],
        default = None,
    )
    top_income_category = max(
        metrics.income_by_category.items(),
        key     = lambda pair: pair[1],
        default = None,
    )
    if top_expense_category:
        lines.append(
            f"📂 最大支出分类: {top_expense_category[0]} {label}{top_expense_category[1]:.2f}"
        )
    if top_income_category:
        lines.append(
            f"📥 主要收入来源: {top_income_category[0]} {label}{top_income_category[1]:.2f}"
        )
    if metrics.top_expense is not None:
        title       = metrics.top_expense.title or "未命名支出"
        ledger_date = metrics.top_expense.ledger_date or period.start_date
        lines.append(
            f"🔥 最大单笔支出: {title} {label}{metrics.top_expense_amount:.2f} ({ledger_date})"
        )


async def _generate_briefing_content(
    user_id: str,
    db: Database,
    *,
    period_date: str | None = None,
) -> str:
    """批量读取当天条目，并生成用户本地时区的每日简报。"""

    user_now = now_in_timezone(user_id, db)
    if period_date is not None:
        target_date = date.fromisoformat(period_date)
        user_now    = user_now.replace(
            year=target_date.year, month=target_date.month, day=target_date.day
        )
    today = user_now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    tomorrow = today + timedelta(days=1)
    events, tasks, overdue_tasks = cast(
        tuple[list[EventItem], list[TaskItem], list[TaskItem]],
        await run_sync(
            db.get_briefing_items,
            user_id,
            today.isoformat(),
            tomorrow.isoformat(),
        ),
    )

    collection_ids = [
        event.event_collection_id for event in events if event.event_collection_id is not None
    ]
    collections = (
        cast(
            dict[str, dict[str, Any]],
            await run_sync(db.get_event_collections_by_ids, user_id, collection_ids),
        )
        if collection_ids
        else {}
    )
    user_timezone = TimezoneHelper.get_user_timezone(user_id, db)
    event_entries = _build_briefing_event_entries(
        events,
        collections,
        user_timezone,
        today,
        tomorrow,
    )
    briefing = _format_daily_briefing(event_entries, tasks, user_now)

    if overdue_tasks:
        overdue_lines = ["", f"⚠️ 逾期待办 ({len(overdue_tasks)}项):"]
        for task in overdue_tasks[:_BRIEFING_OVERDUE_LIMIT]:
            deadline = _normalize_briefing_datetime(task.deadline_at, user_timezone)
            if deadline is not None:
                overdue_lines.append(
                    f"  - {task.title or '无标题'} (截止: {deadline.strftime('%m-%d')})"
                )
        briefing = f"{briefing}\n" + "\n".join(overdue_lines)

    return briefing


async def summarize_day(user_id: str, db: Database) -> dict[str, Any]:
    """返回用户今天的日程与待办负荷摘要（只读，供 xiaoqing_companion 感知用户当下状态）。

    ``upcoming`` 是还没开始的至多 5 场（钟点和标题）；``next_event_in_minutes`` 是离下一场开始还有几分钟
    （今天没有还没开始的为 None）；``busy_now`` 为真表示此刻有日程正在进行，或下一场在 ``_BUSY_LEAD`` 之内开始。
    """

    user_now = now_in_timezone(user_id, db)
    today = user_now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    tomorrow = today + timedelta(days=1)
    user_timezone = TimezoneHelper.get_user_timezone(user_id, db)
    events, tasks, overdue_tasks = cast(
        tuple[list[EventItem], list[TaskItem], list[TaskItem]],
        await run_sync(db.get_briefing_items, user_id, today.isoformat(), tomorrow.isoformat()),
    )
    collection_ids = [
        event.event_collection_id for event in events if event.event_collection_id is not None
    ]
    collections = (
        cast(
            dict[str, dict[str, Any]],
            await run_sync(db.get_event_collections_by_ids, user_id, collection_ids),
        )
        if collection_ids
        else {}
    )
    event_entries = _build_briefing_event_entries(
        events, collections, user_timezone, today, tomorrow
    )
    now_naive = user_now.replace(tzinfo=None)
    upcoming = [entry for entry in event_entries if entry.sort_time >= now_naive]
    ongoing  = any(entry.sort_time <= now_naive < entry.end_time for entry in event_entries)
    lead     = upcoming[0].sort_time - now_naive if upcoming else None
    return {
        "date"       : user_now.date().isoformat(),
        "event_count": len(event_entries),
        "upcoming"   : [
            {"time": entry.time_text, "title": entry.title[:60]} for entry in upcoming[:5]
        ],
        "open_tasks"           : len(tasks),
        "overdue_tasks"        : len(overdue_tasks),
        "busy_now"             : ongoing or (lead is not None and lead <= _BUSY_LEAD),
        "next_event_in_minutes": None if lead is None else int(lead.total_seconds() // 60),
    }


def _normalize_briefing_datetime(value: str | None, user_timezone: tzinfo) -> datetime | None:
    """将 ISO 时间归一化为用户时区的无时区对象，非法值直接忽略。"""

    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(user_timezone).replace(tzinfo=None)
    return parsed


def _build_briefing_event_entries(
    events: list[EventItem],
    collections: Mapping[str, Mapping[str, Any]],
    user_timezone: tzinfo,
    today: datetime,
    tomorrow: datetime,
) -> list[_BriefingEvent]:
    """构建当天日程；集合标题来自一次批量查询。"""

    entries: list[_BriefingEvent] = []
    for event in events:
        title = event.title or "无标题"
        if event.event_collection_id:
            collection_title = collections.get(event.event_collection_id, {}).get("title")
            if isinstance(collection_title, str) and collection_title:
                title = collection_node_title(collection_title, title)
        start_time = _normalize_briefing_datetime(event.start_time, user_timezone)
        if start_time is not None and today <= start_time < tomorrow:
            end_time = _normalize_briefing_datetime(event.end_time, user_timezone)
            entries.append(
                _BriefingEvent(
                    start_time,
                    end_time or start_time + _EVENT_DEFAULT_DURATION,
                    start_time.strftime("%H:%M"),
                    title,
                    event.location,
                )
            )

    entries.sort(key=lambda event: event.sort_time)
    return entries


def _format_daily_briefing(
    events: list[_BriefingEvent],
    tasks: list[TaskItem],
    current_dt: datetime,
) -> str:
    """格式化每日简报，不执行数据库或网络操作。"""
    current_date = current_dt.strftime("%Y年%m月%d日")
    weekday      = CN_WEEKDAYS[current_dt.weekday()]

    lines = [f"☀️ 早上好！今天是{current_date} {weekday}", ""]

    if events:
        lines.append("🗓️ 今日日程")
        for event in events[:_BRIEFING_LIST_LIMIT]:
            location = f" @{event.location}" if event.location else ""
            lines.append(f"  • {event.time_text} {event.title}{location}")
        if len(events) > _BRIEFING_LIST_LIMIT:
            lines.append(f"  ...还有 {len(events) - _BRIEFING_LIST_LIMIT} 项")
        lines.append("")
    else:
        lines.append("🗓️ 今日暂无日程安排")
        lines.append("")

    if tasks:
        lines.append("✅ 今日待办")
        for task in tasks[:_BRIEFING_LIST_LIMIT]:
            title         = task.title or "无标题"
            priority      = task.priority if isinstance(task.priority, int) else 3
            priority_mark = "🔴" if priority <= 2 else "🟡" if priority == 3 else "⚪"
            lines.append(f"  {priority_mark} {title}")
        if len(tasks) > _BRIEFING_LIST_LIMIT:
            lines.append(f"  ...还有 {len(tasks) - _BRIEFING_LIST_LIMIT} 项")
        lines.append("")
    else:
        lines.append("✅ 今日暂无待办事项")
        lines.append("")

    lines.append("🌟 祝你今天工作顺利！")
    return "\n".join(lines)


async def migrate_undone_todos(context: object, db: Database) -> ActionList:
    """按用户本地日期，原子迁移昨天仍未完成的待办。"""

    async def migrate(run: _ScheduleRun, user_id: str, _bundle: SettingsBundle) -> None:
        current_time = now_in_timezone(user_id, db)
        yesterday = (current_time - timedelta(days=1)).date().isoformat()
        today          = current_time.date().isoformat()
        migrated_count = cast(
            int,
            await run_sync(db.migrate_undone_tasks_to_date, user_id, yesterday, today),
        )
        if migrated_count > 0:
            await _send_private_or_collect(
                context,
                run.messages,
                user_id,
                f"📋 已将昨天的 {migrated_count} 个未完成待办迁移到今天"
                "\n\n💡 使用 /pendo todo list today 查看",
            )
        log.info(
            LogEvent(
                "todos.migrated",
                count     = migrated_count,
                user_id   = user_id,
                from_date = yesterday,
                to_date   = today,
            )
        )

    return await _run_for_active_users(context, db, "todo_migration", migrate, load_settings=False)
