"""执行 Pendo 的提醒投递、周期摘要、迁移和数据保留任务。"""

from __future__ import annotations

import asyncio
import calendar
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from typing import Any, Final, Literal, cast

from core.sdk.address import format_scope, parse_owner_id
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import DeliveryTarget, PluginContextProtocol
from core.sdk.plugin_base import has_companion, offer_material, run_sync, segments
from core.sdk.public_errors import log_public_error
from core.shared.log import LogEvent

from ..config import PendoConfig
from ..models.item import EventItem, ItemType, LedgerItem, TaskItem
from ..services.db import Database
from ..services.reminder import ReminderService
from ..utils.currency import currency_label, group_by_currency
from ..utils.db_ops import get_database
from ..utils.formatters import collection_node_title
from ..utils.time_utils import (
    CN_WEEKDAYS,
    TimezoneHelper,
    get_user_now_from_settings,
    iso_week_key,
    parse_hhmm_to_minutes,
)

log = logging.getLogger(__name__)

JsonObject        = dict[str, Any]
DeliveryList      = list[ScheduledDelivery]
FinancePeriodKind = Literal["weekly", "monthly"]


@dataclass(slots=True)
class _ScheduleRun:
    """一次周期任务共享的数据库、发送上下文、时钟、补发起点和返回动作。"""

    context    : PluginContextProtocol
    db         : Database
    current_utc: datetime
    due_since  : datetime  # 这一轮认作到点的最早时刻，见 ``_catch_up_start``
    messages   : DeliveryList = field(default_factory=list)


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


def _amounts() -> defaultdict[str, float]:
    return defaultdict(float)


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
    expense_by_category: defaultdict[str, float] = field(default_factory=_amounts)
    income_by_category : defaultdict[str, float] = field(default_factory=_amounts)
    account_flow       : defaultdict[str, dict[str, float]] = field(
        default_factory=lambda: defaultdict(lambda: {"income": 0.0, "expense": 0.0})
    )
    transfer_flow     : defaultdict[str, float] = field(default_factory=_amounts)
    top_expense       : LedgerItem | None = None
    top_expense_amount: float             = 0.0


@dataclass(frozen=True, slots=True)
class _BriefingEvent:
    """每日简报中已经完成时区归一化的日程。"""

    sort_time: datetime
    end_time : datetime  # 结束时刻；没写结束时间的按开始后 ``_EVENT_DEFAULT_DURATION`` 算
    time_text: str
    title    : str
    location : str


# 提醒回执要带回的租约字段。
_REMINDER_PAYLOAD_FIELDS: Final = ("item_id", "remind_time", "claim_token")

WEEKLY_FINANCE: Final = _FinanceSchedule(
    "weekly",
    "weekly_finance_summary",
    "last_weekly_finance_summary_date",
    "weekly_finance",
    "📆 本周财务总结",
)
MONTHLY_FINANCE: Final = _FinanceSchedule(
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


async def _settle_reminder_delivery(
    db: Database, claim: Mapping[str, Any], *, delivered: bool
) -> None:
    """按通道确认结果完成或释放提醒租约。"""

    identity = (claim["item_id"], claim["remind_time"], claim["claim_token"])
    # 通道暂时离线时不能每分钟重新领取同一批历史提醒，否则每条消息的
    # 网络超时会串成持续刷屏。复用“未确认提醒”的配置间隔，把失败租约延后
    # 到下一次允许尝试的时间；提醒本身仍保持 pending，不会被误记为已送达。
    if delivered:
        await run_sync(db.complete_reminder, *identity)
    else:
        await run_sync(db.release_reminder, *identity, retry_at=_next_reminder_retry_at())


async def confirm_delivery(payload: Mapping[str, Any], context: PluginContextProtocol) -> bool:
    """Core 发送前用当前数据库复核租约，取消、改期、过期和重新领取都会使旧票失效。"""
    db = get_database(context)
    if "task_name" in payload:
        return bool(
            await run_sync(
                db.owns_periodic_claim,
                payload["task_name"],
                payload["owner_id"],
                payload["period_key"],
                payload["claim_token"],
            )
        )
    return bool(
        await run_sync(
            db.owns_reminder_claim,
            payload["item_id"],
            payload["remind_time"],
            payload["claim_token"],
        )
    )


async def settle_delivery(
    payload: Mapping[str, Any],
    delivered: bool | None,
    _ids: list[int],
    _ticket: object,
    context: PluginContextProtocol,
) -> None:
    """结果未知时保留原租约至过期，避免下一轮重新发送可能已到达的提醒。"""
    if delivered is None:
        return
    await _settle_lease(get_database(context), payload, delivered)


async def _settle_lease(db: Database, payload: Mapping[str, Any], delivered: bool) -> None:
    if "task_name" in payload:
        identity = (
            payload["task_name"],
            payload["owner_id"],
            payload["period_key"],
            payload["claim_token"],
        )
        if delivered:
            await run_sync(
                db.complete_scheduled_delivery,
                *identity,
                marker=(payload["marker_name"], payload["marker_value"]),
            )
        else:
            await run_sync(db.release_scheduled_delivery, *identity)
        return
    await _settle_reminder_delivery(db, payload, delivered=delivered)


def _private_delivery(
    user_id: str, message: str, payload: JsonObject | None = None
) -> ScheduledDelivery | None:
    try:
        channel, person = parse_owner_id(user_id)
        target = DeliveryTarget("private", person, channel)
    except (ValueError, TypeError):
        return None
    if payload is None:
        return ScheduledDelivery(target, tuple(segments(message)))
    return ScheduledDelivery(
        target,
        tuple(segments(message)),
        confirm = "confirm_delivery",
        settle  = "settle_delivery",
        payload = payload,
    )


async def check_reminders(
    context: PluginContextProtocol, db: Database, reminder_service: ReminderService
) -> DeliveryList:
    """领取到期提醒，交出命名回执；每次首次提醒同时进入该用户的主动素材账本。"""
    messages: DeliveryList = []
    result = cast(JsonObject, await run_sync(reminder_service.check_and_send_reminders))
    claims = result["messages"]
    try:
        for claim in claims:
            payload  = {key: claim[key] for key in _REMINDER_PAYLOAD_FIELDS}
            outgoing = _private_delivery(claim["user_id"], claim["message"], payload)
            if outgoing is None:
                await _settle_reminder_delivery(db, claim, delivered=False)
                continue
            messages.append(outgoing)
            # 首次提醒同时递给主动开口，重复提醒没有素材。
            if material := claim.get("material"):
                await _offer(context, claim["user_id"], {**material, "tags": ["schedule"]})
    except BaseException:
        # 整批仍在本次回调中，Core 尚未收到任何一条。
        for claim in claims:
            await _settle_reminder_delivery(db, claim, delivered=False)
        raise
    return messages


async def _periods_to_deliver(
    run: _ScheduleRun, task_name: str, user_id: str, new_period: str | None
) -> list[str]:
    """首次发送按本地时刻入队，已入队周期按持久化租约恢复。"""
    periods = cast(
        list[str],
        await run_sync(
            run.db.get_due_scheduled_delivery_periods, task_name, user_id, now=run.current_utc
        ),
    )
    if new_period is not None and new_period not in periods:
        periods.append(new_period)
    return periods


async def send_daily_briefing_for_user(
    run: _ScheduleRun, user_id: str, settings: JsonObject
) -> None:
    """在单用户边界内领取、投递并标记每日简报。"""

    custom = settings["settings_json"]
    if not custom["daily_briefing_enabled"]:
        return
    user_now     = get_user_now_from_settings(settings, run.current_utc)
    current_date = user_now.date().isoformat()
    report_time  = settings["daily_report_time"]
    first_due    = custom.get("last_daily_briefing_date") != current_date and _is_due(
        run, user_now, report_time
    )
    periods = await _periods_to_deliver(
        run, "daily_briefing", user_id, current_date if first_due else None
    )
    for period_key in periods:
        await _deliver_daily_briefing(run, user_id, period_key, user_now, report_time)


async def _hand_over(
    run: _ScheduleRun,
    user_id: str,
    material: JsonObject,
    due_at: datetime | None,
    template: str,
) -> str | None:
    """简报和日记提醒二选一：账本收下或已有同一份时交给小青说，返回 ``None``，Pendo 不再发模板；
    账本关着或不可用时返回模板 ``template``。

    ``material`` 是素材的种类、标题、去重键、原文和标签；``due_at`` 是设定的时刻，素材从这时起在账本里
    留 ``COMPANION_HANDOVER_WAIT_MINUTES``。设定时刻写错（``None``）时没有时刻可交，直接发模板。
    """

    if due_at is None or not has_companion(run.context):
        return template
    expires_at = due_at + timedelta(minutes=PendoConfig.COMPANION_HANDOVER_WAIT_MINUTES)
    material = {**material, "due_at": due_at.timestamp(), "expires_at": expires_at.timestamp()}
    answer   = await _offer(run.context, user_id, material)
    if answer and (answer.get("accepted") or answer.get("reason") == "duplicate"):
        return None
    return template


async def _deliver_daily_briefing(
    run: _ScheduleRun, user_id: str, period_key: str, user_now: datetime, report_time: str
) -> None:
    """使用原始简报日期恢复投递，并保留当前租约时钟；账本开着时交给小青说，否则发模板简报。

    ``report_time`` 是设定的 ``HH:MM``。
    """

    async def compose() -> str | None:
        briefing = await _generate_briefing_content(user_id, run.db, period_key)
        if period_key != user_now.date().isoformat():
            briefing = f"📬 补发 {period_key} 每日简报\n{briefing}"
        material = {
            "kind"      : "briefing",
            "title"     : f"{period_key} 的每日简报",
            "dedupe_key": f"daily_briefing:{period_key}",
            "detail"    : briefing,
            "tags"      : ["briefing"],
        }
        report_at = _local_moment(date.fromisoformat(period_key), report_time, user_now.tzinfo)
        return await _hand_over(run, user_id, material, report_at, briefing)

    await _deliver_periodic(
        run, "daily_briefing", user_id, period_key, "last_daily_briefing_date", period_key, compose
    )


async def run_for_active_users(
    context: PluginContextProtocol,
    db: Database,
    component: str,
    deliver: Callable[[_ScheduleRun, str, JsonObject], Awaitable[None]],
) -> DeliveryList:
    """对每个活跃用户执行一次定时投递，``deliver`` 按设置判断该用户的本地触发时刻。

    单个用户出错只记录，不影响其他用户。每个用户都处理完时把这一轮记成 ``component`` 的上次检查时刻；
    有用户出错时不记，下一轮仍从之前的检查时刻起补发，出错的用户不会因此错过当天。
    """

    current_utc  = datetime.now(UTC)
    last_check   = await run_sync(db.get_scheduler_heartbeat, component)
    run          = _ScheduleRun(context, db, current_utc, _catch_up_start(current_utc, last_check))
    user_ids     = await run_sync(db.get_active_user_ids)
    settings_map = await run_sync(db.get_user_settings_batch, user_ids)
    completed    = True
    try:
        for user_id in user_ids:
            try:
                await deliver(run, user_id, settings_map[user_id])
            except Exception as exc:
                completed = False
                log_public_error(context, exc, component=f"pendo.scheduled.{component}_user")
    except asyncio.CancelledError:
        for message in run.messages:
            if message.settle:
                await _settle_lease(db, message.payload, False)
        raise
    if completed:
        await run_sync(db.set_scheduler_heartbeat, component, current_utc)
    return run.messages


async def send_diary_reminder_for_user(
    run: _ScheduleRun, user_id: str, settings: JsonObject
) -> None:
    """在单用户边界内检查日记并投递当日提醒。"""

    user_now     = get_user_now_from_settings(settings, run.current_utc)
    current_date = user_now.date().isoformat()
    remind_time  = settings["diary_remind_time"]
    first_due    = settings["settings_json"].get("last_diary_remind_date") != current_date and (
        _is_due(run, user_now, remind_time)
    )
    periods = await _periods_to_deliver(
        run, "diary_reminder", user_id, current_date if first_due else None
    )
    for period_key in periods:
        await _deliver_diary_reminder(run, user_id, period_key, user_now, remind_time)


async def _deliver_diary_reminder(
    run: _ScheduleRun, user_id: str, period_key: str, user_now: datetime, remind_time: str
) -> None:
    """按提醒所属日期检查日记，已经补写时完成原周期；没写时账本开着交给小青说，否则发模板提醒。

    ``remind_time`` 是设定的 ``HH:MM``。
    """

    async def compose() -> str | None:
        if await run_sync(run.db.has_diary_for_date, user_id, period_key):
            return None
        day_label = "今天" if period_key == user_now.date().isoformat() else period_key
        template  = f"📔 {day_label}还没有写日记，记录一下当天的生活吧。\n发送 /pendo diary 开始"
        material  = {
            "kind"      : "diary",
            "title"     : f"{period_key} 的日记",
            "dedupe_key": f"diary_reminder:{period_key}",
            "detail"    : f"到了日记提醒时间，{period_key} 还没有写日记",
            "tags"      : ["diary"],
        }
        remind_at = _local_moment(date.fromisoformat(period_key), remind_time, user_now.tzinfo)
        return await _hand_over(run, user_id, material, remind_at, template)

    await _deliver_periodic(
        run, "diary_reminder", user_id, period_key, "last_diary_remind_date", period_key, compose
    )


async def prune_history(db: Database) -> None:
    """执行审计日志和已确认提醒历史的保留策略，并记录本轮清理数量。"""

    result = cast(dict[str, int], await run_sync(db.prune_operation_logs))
    log.info(
        LogEvent(
            "operation_log.retention_done", deleted=result["deleted"], redacted=result["redacted"]
        )
    )
    cutoff = datetime.now(UTC) - timedelta(days=PendoConfig.REMINDER_LOG_RETENTION_DAYS)
    await run_sync(db.prune_reminder_logs, before=cutoff)


def _finance_period(end_date: date, schedule: _FinanceSchedule) -> _FinancePeriod:
    """按用户本地日期构造截至 ``end_date`` 的本周或本月闭区间。"""

    if schedule.kind == "weekly":
        start_date = end_date - timedelta(days=end_date.weekday())
        key   = iso_week_key(end_date)
        label = f"{start_date.strftime('%m/%d')} - {end_date.strftime('%m/%d')}"
    else:
        start_date = end_date.replace(day=1)
        key   = f"{end_date.year:04d}-{end_date.month:02d}"
        label = f"{start_date.strftime('%Y/%m/%d')} - {end_date.strftime('%Y/%m/%d')}"
    return _FinancePeriod(key, start_date.isoformat(), end_date.isoformat(), label, schedule.title)


def _finance_period_end(period_key: str, schedule: _FinanceSchedule) -> date:
    """周期键对应的最后一天。"""

    if schedule.kind == "weekly":
        year_text, week_text = period_key.split("-W")
        return date.fromisocalendar(int(year_text), int(week_text), 7)
    year, month = map(int, period_key.split("-"))
    return date(year, month, calendar.monthrange(year, month)[1])


async def _send_finance_summary_for_user(
    run: _ScheduleRun, user_id: str, settings: JsonObject, schedule: _FinanceSchedule
) -> None:
    """领取并投递一个用户的周/月财务总结。"""

    user_now      = get_user_now_from_settings(settings, run.current_utc)
    current_date  = user_now.date()
    is_period_end = (
        user_now.weekday() == 6
        if schedule.kind == "weekly"
        else (user_now + timedelta(days=1)).month != user_now.month
    )
    first_due = (
        is_period_end
        and _is_due(run, user_now, "21:00")
        and settings["settings_json"].get(schedule.marker_name) != current_date.isoformat()
    )
    periods = await _periods_to_deliver(
        run,
        schedule.task_name,
        user_id,
        _finance_period(current_date, schedule).key if first_due else None,
    )
    for period_key in periods:
        period = _finance_period(_finance_period_end(period_key, schedule), schedule)
        await _deliver_finance_summary(run, user_id, schedule, period)


async def _deliver_finance_summary(
    run: _ScheduleRun, user_id: str, schedule: _FinanceSchedule, period: _FinancePeriod
) -> None:
    """周期内没有账目时直接完成租约，不发空总结。"""

    async def compose() -> str | None:
        return await _generate_finance_summary_content(run.db, user_id, period) or None

    await _deliver_periodic(
        run, schedule.task_name, user_id, period.key, schedule.marker_name, period.end_date, compose
    )


async def send_finance_summaries(
    context: PluginContextProtocol, db: Database, schedule: _FinanceSchedule
) -> DeliveryList:
    """周报和月报共用同一套用户遍历，只有调度常量不同。"""

    async def deliver(run: _ScheduleRun, user_id: str, settings: JsonObject) -> None:
        await _send_finance_summary_for_user(run, user_id, settings, schedule)

    return await run_for_active_users(context, db, schedule.component, deliver)


async def cleanup_expired_demo_data(db: Database) -> None:
    """定期清理过期的 Pendo Web demo 数据。"""

    # 延迟导入：普通命令不因此依赖 PyJWT。
    from ..web.services.demo_space import purge_expired_demo_users

    cleaned = await run_sync(purge_expired_demo_users, db)
    if cleaned:
        log.info(LogEvent("demo_users.cleaned", count=cleaned))


# ============================================================
# 辅助函数
# ============================================================


async def _offer(
    context: PluginContextProtocol, owner_id: str, material: JsonObject
) -> JsonObject | None:
    """递进所有者私聊的主动素材账本，返回账本的回答；Pendo 的条目都只属于所有者，从不递进群里。

    演示空间使用独立的所有者标识，只有真实账号接收主动素材。
    """

    try:
        channel, person = parse_owner_id(owner_id)
    except ValueError:
        return None
    return await offer_material(
        context, {**material, "scope": format_scope(channel, "private", person)}
    )


async def _deliver_periodic(
    run: _ScheduleRun,
    task_name: str,
    user_id: str,
    period_key: str,
    marker_name: str,
    marker_value: str,
    compose: Callable[[], Awaitable[str | None]],
) -> None:
    """领取周期租约。无需发送时立即入账，其余在 Core 回执后结算；已送达、租约有效或未到重试时间时不处理。"""

    claim_token = await run_sync(
        run.db.claim_scheduled_delivery,
        task_name,
        user_id,
        period_key,
        now           = run.current_utc,
        lease_seconds = PendoConfig.REMINDER_CLAIM_LEASE_SECONDS,
    )
    if not claim_token:
        return
    settled = False
    try:
        message = await compose()
        if message is None:
            await run_sync(
                run.db.complete_scheduled_delivery,
                task_name,
                user_id,
                period_key,
                claim_token,
                marker=(marker_name, marker_value),
            )
            settled = True
            return
        payload = {
            "task_name"   : task_name,
            "owner_id"    : user_id,
            "period_key"  : period_key,
            "claim_token" : claim_token,
            "marker_name" : marker_name,
            "marker_value": marker_value,
        }
        if (outgoing := _private_delivery(user_id, message, payload)) is not None:
            run.messages.append(outgoing)
            settled = True
    finally:
        if not settled:
            await run_sync(
                run.db.release_scheduled_delivery,
                task_name,
                user_id,
                period_key,
                claim_token,
            )


def _catch_up_start(current_utc: datetime, last_check: datetime | None) -> datetime:
    """这一轮最早认哪个时刻到点，规则和日程提醒的补发相同。

    上次检查（``last_check``）之后才到的设定时刻是停机或卡顿期间错过的，在
    ``SCHEDULED_DELIVERY_GRACE_MINUTES`` 内照常补发；上次检查时就已经过了的（例如用户这时才开始用
    Pendo，或者刚把时间改到已经过去的钟点）当天不再补发。从没检查过时只认最近
    ``REMINDER_CHECK_WINDOW_SECONDS`` 内的时刻。
    """

    window = timedelta(seconds=PendoConfig.REMINDER_CHECK_WINDOW_SECONDS)
    start = current_utc - window
    if last_check is None:
        return start
    grace = timedelta(minutes=PendoConfig.SCHEDULED_DELIVERY_GRACE_MINUTES)
    return min(start, max(last_check - window, current_utc - grace))


def _local_moment(day: date, hhmm: str, zone: tzinfo | None) -> datetime | None:
    """``day`` 这天用户时区 ``zone`` 里设定的 ``HH:MM`` 时刻；写错的设定为 ``None``。"""

    minutes = parse_hhmm_to_minutes(hhmm)
    if minutes is None:
        return None
    return datetime.combine(day, time(minutes // 60, minutes % 60), zone)


def _is_due(run: _ScheduleRun, user_now: datetime, hhmm: str) -> bool:
    """今天设定的 ``HH:MM`` 是否在这一轮到点：不早于 ``run.due_since``，不晚于此刻。

    只看今天，补发不跨零点；当天是否已发由调用方的日期标记和投递记录保证只发一次。
    """

    moment = _local_moment(user_now.date(), hhmm, user_now.tzinfo)
    return moment is not None and run.due_since <= moment <= user_now


async def _generate_finance_summary_content(
    db: Database, user_id: str, period: _FinancePeriod
) -> str:
    """读取指定周期的账目，并生成可直接投递的总结。"""

    items = cast(
        list[LedgerItem],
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


def _summarize_finance_items(items: Sequence[LedgerItem]) -> _FinanceMetrics:
    """单次遍历账目，汇总金额、分类、账户和转账流向。"""

    groups = group_by_currency(items)
    if len(groups) > 1:
        return _FinanceMetrics(
            item_count  = sum(len(rows) for rows in groups.values()),
            by_currency = {code: _summarize_finance_items(rows) for code, rows in groups.items()},
        )
    metrics = _FinanceMetrics(currency=next(iter(groups), "CNY"))
    for item in items:
        metrics.item_count += 1
        amount = item.amount_cents / 100

        if item.transaction_type == "transfer":
            metrics.total_transfer += amount
            metrics.transfer_count += 1
            metrics.transfer_flow[f"{item.account_name} → {item.counter_account_name}"] += amount
            continue

        metrics.account_flow[item.account_name][item.transaction_type] += amount
        if item.transaction_type == "income":
            metrics.total_income += amount
            metrics.income_by_category[item.ledger_category] += amount
            continue
        metrics.total_expense += amount
        metrics.expense_by_category[item.ledger_category] += amount
        if amount > metrics.top_expense_amount:
            metrics.top_expense        = item
            metrics.top_expense_amount = amount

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
    _append_finance_highlights(lines, metrics)

    if metrics.expense_by_category:
        lines.extend(("", "支出前 3 分类:"))
        ranked_categories = sorted(
            metrics.expense_by_category.items(), key=lambda pair: pair[1], reverse=True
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
            metrics.transfer_flow.items(), key=lambda pair: pair[1], reverse=True
        )
        for index, (flow_name, amount) in enumerate(ranked_transfers[:5], 1):
            lines.append(f"  {index}. {flow_name} {label}{amount:.2f}")

    return "\n".join(lines)


def _append_finance_highlights(lines: list[str], metrics: _FinanceMetrics) -> None:
    """追加转账合计、主要分类和最大单笔支出。"""

    label = currency_label(metrics.currency)
    if metrics.transfer_count:
        lines.append(f"🔁 转账: {label}{metrics.total_transfer:.2f}")

    top_expense_category = max(
        metrics.expense_by_category.items(), key=lambda pair: pair[1], default=None
    )
    top_income_category = max(
        metrics.income_by_category.items(), key=lambda pair: pair[1], default=None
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
        title = metrics.top_expense.title or "未命名支出"
        lines.append(
            f"🔥 最大单笔支出: {title} {label}{metrics.top_expense_amount:.2f} "
            f"({metrics.top_expense.ledger_date})"
        )


async def _daily_agenda(
    user_id: str, db: Database, user_now: datetime, zone: tzinfo
) -> tuple[list[_BriefingEvent], list[TaskItem], list[TaskItem]]:
    """简报与状态摘要共用用户本地日期、日程集合和待办的读取规则；``zone`` 是用户时区。"""
    today = user_now.replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    tomorrow = today + timedelta(days=1)
    events, tasks, overdue_tasks = cast(
        tuple[list[EventItem], list[TaskItem], list[TaskItem]],
        await run_sync(db.get_briefing_items, user_id, today.isoformat(), tomorrow.isoformat()),
    )

    collections = await run_sync(
        db.get_event_collections_by_ids,
        user_id,
        [event.event_collection_id for event in events if event.event_collection_id],
    )
    event_entries = _build_briefing_event_entries(events, collections, zone, today, tomorrow)
    return event_entries, tasks, overdue_tasks


async def _generate_briefing_content(user_id: str, db: Database, period_date: str) -> str:
    """批量读取指定日期的条目，并生成用户本地时区的每日简报。"""

    target_date = date.fromisoformat(period_date)
    zone        = await run_sync(TimezoneHelper.get_user_timezone, user_id, db)
    user_now    = TimezoneHelper.now(zone).replace(
        year=target_date.year, month=target_date.month, day=target_date.day
    )
    event_entries, tasks, overdue_tasks = await _daily_agenda(user_id, db, user_now, zone)
    briefing = _format_daily_briefing(event_entries, tasks, user_now)

    if overdue_tasks:
        overdue_lines = ["", f"⚠️ 逾期待办 ({len(overdue_tasks)}项):"]
        for task in overdue_tasks[:_BRIEFING_OVERDUE_LIMIT]:
            deadline = _local_wall(task.deadline_at or "", zone)
            overdue_lines.append(
                f"  - {task.title or '无标题'} (截止: {deadline.strftime('%m-%d')})"
            )
        briefing = f"{briefing}\n" + "\n".join(overdue_lines)

    return briefing


def current_agenda(owner: str, db: Database) -> list[dict[str, Any]]:
    """读取未来两周仍有效的日程和当前待办。"""

    zone = TimezoneHelper.get_user_timezone(owner, db)
    now  = TimezoneHelper.now(zone)
    events = db.get_events_for_range(owner, now.isoformat(), (now + timedelta(days=14)).isoformat())
    rows = [
        {
            "text": f"{_local_wall(event.start_time or '', zone):%Y-%m-%d %H:%M} {event.title}",
            "source": "Pendo 日程",
            "confirmed_at": now.timestamp(),
        }
        for event in events[:16]
    ]
    for task in db.get_active_task_preview(owner):
        rows.append({"text": task.title, "source": "Pendo 待办", "confirmed_at": now.timestamp()})
    return rows


async def summarize_day(user_id: str, db: Database) -> dict[str, Any]:
    """返回用户今天的日程与待办负荷摘要（只读，供 xiaoqing_companion 感知用户当下状态）。

    ``upcoming`` 是还没开始的至多 5 场（钟点和标题）；``next_event_in_minutes`` 是离下一场开始还有几分钟
    （今天没有还没开始的为 None）；``busy_now`` 为真表示此刻有日程正在进行，或下一场在 ``_BUSY_LEAD`` 之内开始。
    """

    zone     = await run_sync(TimezoneHelper.get_user_timezone, user_id, db)
    user_now = TimezoneHelper.now(zone)
    event_entries, tasks, overdue_tasks = await _daily_agenda(user_id, db, user_now, zone)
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


def _local_wall(value: str, user_timezone: tzinfo) -> datetime:
    """存储的 UTC 时间换成用户时区的无时区墙钟。"""

    return TimezoneHelper.parse(value, user_timezone).replace(tzinfo=None)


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
        if collection := collections.get(event.event_collection_id or ""):
            title = collection_node_title(collection["title"], title)
        start_time = _local_wall(event.start_time or "", user_timezone)
        if today <= start_time < tomorrow:
            end_time = _local_wall(event.end_time, user_timezone) if event.end_time else None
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
    events: list[_BriefingEvent], tasks: list[TaskItem], current_dt: datetime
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
            priority_mark = "🔴" if task.priority <= 2 else "🟡" if task.priority == 3 else "⚪"
            lines.append(f"  {priority_mark} {task.title or '无标题'}")
        if len(tasks) > _BRIEFING_LIST_LIMIT:
            lines.append(f"  ...还有 {len(tasks) - _BRIEFING_LIST_LIMIT} 项")
        lines.append("")
    else:
        lines.append("✅ 今日暂无待办事项")
        lines.append("")

    lines.append("🌟 祝你今天工作顺利！")
    return "\n".join(lines)


async def migrate_undone_todos(context: PluginContextProtocol, db: Database) -> DeliveryList:
    """按用户本地日期，原子迁移昨天仍未完成的待办。"""

    async def migrate(run: _ScheduleRun, user_id: str, settings: JsonObject) -> None:
        current_time = get_user_now_from_settings(settings, run.current_utc)
        yesterday = (current_time - timedelta(days=1)).date().isoformat()
        today          = current_time.date().isoformat()
        migrated_count = cast(
            int, await run_sync(db.migrate_undone_tasks_to_date, user_id, yesterday, today)
        )
        if migrated_count > 0:
            outgoing = _private_delivery(
                user_id,
                f"📋 已将昨天的 {migrated_count} 个未完成待办迁移到今天\n\n💡 使用 /pendo todo list today 查看",
            )
            if outgoing is not None:
                run.messages.append(outgoing)
        log.info(
            LogEvent(
                "todos.migrated",
                count     = migrated_count,
                user_id   = user_id,
                from_date = yesterday,
                to_date   = today,
            )
        )

    return await run_for_active_users(context, db, "todo_migration", migrate)
