"""聚合 Pendo Web 看板所需的日程、任务、账本和日记摘要。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, tzinfo
from typing import Any, cast
from zoneinfo import ZoneInfo

from ...models.item import TaskItem
from ...services.db import Database
from ...utils.time_utils import TimezoneHelper, month_bounds
from ..utils import collection_payload, item_to_dict
from .event_schedule import build_event_schedule, ensure_datetime, event_display_fields

JsonObject     = dict[str, Any]
ScheduledEvent = tuple[date, JsonObject]


def _local_datetime(user_timezone: tzinfo, value: datetime | None) -> datetime:
    """把当前时间统一到用户时区下的无时区墙钟。"""

    if value is None:
        return cast(datetime, TimezoneHelper.now(user_timezone)).replace(tzinfo=None, microsecond=0)
    if value.tzinfo is not None:
        return value.astimezone(user_timezone).replace(tzinfo=None, microsecond=0)
    return value.replace(microsecond=0)


def _scheduled_events(
    db: Database, owner_id: str, start: date, end: date, zone: tzinfo
) -> list[ScheduledEvent]:
    """看板只列每场一次，跨天事件按范围内首次出现的日期归入月视图或议程。"""
    events      = db.get_events_for_range(owner_id, f"{start}T00:00:00", f"{end}T23:59:59.999999")
    collections = db.get_event_collections_by_ids(
        owner_id, [e.event_collection_id for e in events if e.event_collection_id]
    )
    entries: list[ScheduledEvent] = []
    for item in events:
        local = ensure_datetime(item.start_time, zone)
        if local is None or local.date() > end:
            continue
        day  = max(start, local.date())
        rows = build_event_schedule(item, day, day, zone)["day_entries"].get(day.isoformat())
        if not rows:
            continue
        row        = rows[0]
        collection = collections.get(item.event_collection_id or "")
        header     = collection if collection and collection["kind"] == "multi_node" else None
        title      = header["title"] if header else row["title"]
        entries.append(
            (
                day,
                {
                    **item_to_dict(item),
                    **event_display_fields(item, header),
                    "title"           : title,
                    "display_title"   : title,
                    "node_title"      : row["title"],
                    "display_subtitle": row["title"] if row["title"] != title else row["subtitle"],
                    "collection"      : collection_payload(collection),
                    "entry_kind"      : row["kind"],
                    **{
                        key: row[key]
                        for key in ("start_time", "end_time", "start_epoch_ms", "end_epoch_ms")
                    },
                },
            )
        )
    return sorted(entries, key=lambda pair: pair[1]["start_time"])


def _recent_counts(
    db: Database,
    owner_id: str,
    user_timezone: ZoneInfo,
    start_time: datetime,
    end_time: datetime,
) -> tuple[int, int]:
    """用一次聚合查询统计近三十天日记和已完成任务。"""

    row = (
        db.get_connection()
        .execute(
            """
        SELECT
          COUNT(CASE
            WHEN type = 'diary' AND diary_date BETWEEN ? AND ? THEN 1
          END) AS recent_diary_count,
          COUNT(CASE
            WHEN type = 'task'
             AND status = 'done'
             AND completed_at BETWEEN ? AND ?
            THEN 1
          END) AS recent_completed_count
        FROM items
        WHERE owner_id = ? AND deleted = 0
        """,
            (
                start_time.date().isoformat(),
                end_time.date().isoformat(),
                TimezoneHelper.format_for_storage(start_time.replace(tzinfo=user_timezone)),
                TimezoneHelper.format_for_storage(end_time.replace(tzinfo=user_timezone)),
                owner_id,
            ),
        )
        .fetchone()
    )
    return int(row[0]), int(row[1])


def build_dashboard_overview(
    db: Database, owner_id: str, now: datetime | None = None
) -> JsonObject:
    """构建当前用户的完整看板响应。"""

    user_timezone = TimezoneHelper.get_user_timezone(owner_id, db)
    current       = _local_datetime(user_timezone, now)
    today_date    = current.date()
    month_start_date, month_end_date = month_bounds(today_date)
    agenda_end_date = (current + timedelta(days=21)).date()
    coverage_end_date = max(month_end_date, agenda_end_date)
    today             = today_date.isoformat()

    active_task_filters = {"type": "task", "status": "open"}
    active_task_count   = db.count_items(owner_id, active_task_filters)
    active_tasks = db.get_active_task_preview(owner_id, limit=8)
    tasks_completed = cast(
        list[TaskItem],
        db.get_items(
            owner_id,
            filters={
                "type"      : "task",
                "status"    : "done",
                "sort_field": "updated_at",
                "sort_order": "DESC",
            },
            limit     = 16,
            use_cache = True,
        ),
    )

    month_filters = {
        "type"      : "ledger",
        "date_field": "ledger_date",
        "start_date": month_start_date.isoformat(),
        "end_date"  : today,
    }
    recent_ledger = db.get_items(
        owner_id, {**month_filters, "sort_field": "ledger_date", "sort_order": "DESC"}, limit=8
    )
    month_ledger = db.aggregate_ledger_amounts_by_day(owner_id, month_filters)
    by_currency  = db.aggregate_ledger_by_currency(owner_id, month_filters)

    cny = by_currency.get("CNY", {})
    month_expense, month_income = cny.get("expense", 0), cny.get("income", 0)
    spending_trend = []
    for offset in range((today_date - month_start_date).days + 1):
        day = (month_start_date + timedelta(days=offset)).isoformat()
        spending_trend.append({"date": day, "amount": month_ledger.get(day, (0, 0))[0] / 100})

    scheduled_events = _scheduled_events(
        db, owner_id, month_start_date, coverage_end_date, user_timezone
    )

    # 三天的日程算一场；月视图和议程均从本月第一天开始。
    events_month  = [entry for day, entry in scheduled_events if day <= month_end_date]
    events_agenda = [entry for day, entry in scheduled_events if day <= agenda_end_date]

    recent_diary_count, recent_completed_count = _recent_counts(
        db, owner_id, user_timezone, current - timedelta(days=30), current
    )
    tasks_completed.sort(key=lambda task: task.completed_at or task.updated_at, reverse=True)

    return {
        "summary": {
            "events_month"        : len(events_month),
            "tasks_pending"       : active_task_count,
            "tasks_done_recent"   : recent_completed_count,
            "ledger_month_expense": round(month_expense, 2),
            "diary_recent"        : recent_diary_count,
        },
        "events_month" : events_month,
        "events_agenda": events_agenda,
        "tasks"        : {
            "active"   : [item_to_dict(task) for task in active_tasks],
            "completed": [item_to_dict(task) for task in tasks_completed[:4]],
        },
        "recent_ledger"     : [item_to_dict(item) for item in recent_ledger],
        "spending_trend"    : spending_trend,
        "ledger_by_currency": by_currency,
        "month_summary"     : {
            "income" : round(month_income, 2),
            "expense": round(month_expense, 2),
            "balance": round(month_income - month_expense, 2),
        },
    }
