"""Pendo Web 统计聚合接口。"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query

from ...config import PendoConfig
from ...models.item import EventItem
from ...services.db import Database
from ...utils.currency import currency_code
from ...utils.time_utils import TimezoneHelper, month_bounds, now_in_timezone, parse_strict_day
from ..analytics.dashboard_overview import build_dashboard_overview
from ..analytics.diary_overview import build_diary_overview
from ..analytics.ledger_insights import CompareMode, TransactionType, build_ledger_insights
from ..analytics.notes_overview import build_notes_overview
from ..analytics.task_overview import build_task_overview
from ..deps import get_current_user, get_db
from ..utils import clean_optional_text, preset_range

router     = APIRouter()
JsonObject = dict[str, Any]
StatsRange = Annotated[str | None, Query(alias="range", max_length=64)]
DateQuery = Annotated[str | None, Query(max_length=10)]
TextQuery = Annotated[str | None, Query(max_length=120)]


def _today(db: Database, owner_id: str) -> date:
    """集中提供用户时区下的当前日期，保证同次统计使用一致时钟并便于确定性测试。"""

    return now_in_timezone(owner_id, db).date()


def _local_datetime(value: object, user_timezone: ZoneInfo) -> datetime | None:
    """把混合 ISO 时间转换到用户时区；损坏值不进入统计。"""

    text = str(value or "").strip()
    if not text:
        return None
    try:
        return TimezoneHelper.parse(text, user_timezone)
    except (OverflowError, TypeError, ValueError):
        return None


def _validate_date_bounds(start: str, end: str) -> tuple[str, str]:
    """校验并规范化闭区间日期，拒绝模糊日期和反向区间。"""

    start_day = parse_strict_day(start.strip() if isinstance(start, str) else start)
    end_day   = parse_strict_day(end.strip() if isinstance(end, str) else end)
    if start_day is None or end_day is None:
        raise ValueError("日期范围必须使用 YYYY-MM-DD 格式")
    if start_day > end_day:
        raise ValueError("开始日期不能晚于结束日期")
    return start_day.isoformat(), end_day.isoformat()


def _parse_range(range_str: str | None, *, today: date) -> tuple[str, str]:
    """把预设、月份或显式区间解析为规范化的闭区间日期。

    ``all`` 不在这里解析：它的边界取自条目数据，见 :func:`_resolve_stats_range`。
    """

    value = str(range_str or "month").strip() or "month"
    if (bounds := preset_range(value, today)) is not None:
        start_day, end_day = bounds
    elif ".." in value:
        parts = value.split("..")
        if len(parts) != 2:
            raise ValueError("日期范围只能包含一个 '..' 分隔符")
        return _validate_date_bounds(parts[0], parts[1])
    elif len(value) == 7 and value[4] == "-":
        try:
            start_day = date.fromisoformat(f"{value}-01")
        except ValueError as exc:
            raise ValueError("月份范围必须使用 YYYY-MM 格式") from exc
        end_day = month_bounds(start_day)[1]
    else:
        raise ValueError("不支持的统计日期范围")
    return start_day.isoformat(), end_day.isoformat()


def _resolve_stats_range(
    range_str: str | None,
    start_date: str | None = None,
    end_date: str | None   = None,
    *,
    today: date,
    db: Database,
    owner_id: str,
    item_type: str,
    currency: str | None = None,
) -> tuple[str, str]:
    """解析路由日期参数，并统一转换为可读的 422 错误。

    ``all`` 取该类型条目的实际首末日期；没有条目时都是今天。
    """

    try:
        if (start_date is None) != (end_date is None):
            raise ValueError("start_date 与 end_date 必须同时提供")
        if start_date is not None and end_date is not None:
            return _validate_date_bounds(start_date, end_date)
        if str(range_str or "").strip() == "all":
            bounds = db.get_item_date_bounds(owner_id, item_type, currency=currency)
            fallback = today.isoformat()
            return bounds["start"] or fallback, bounds["end"] or fallback
        return _parse_range(range_str, today=today)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/stats/ledger")
def ledger_stats(
    range_str: StatsRange = None,
    start_date: DateQuery = None,
    end_date: DateQuery   = None,
    currency: Annotated[str, Query(pattern="^[A-Za-z]{3}$")] = "CNY",
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回指定日期范围内按币种独立结算的账本汇总。"""

    start, end = _resolve_stats_range(
        range_str,
        start_date,
        end_date,
        today     = _today(db, owner_id),
        db        = db,
        owner_id  = owner_id,
        item_type = "ledger",
        currency  = currency,
    )
    by_currency = db.aggregate_ledger_by_currency(
        owner_id,
        {"type": "ledger", "date_field": "ledger_date", "start_date": start, "end_date": end},
    )
    return {
        "ok"     : True,
        "data"   : {"currency": currency_code(currency), "by_currency": by_currency},
        "message": "",
    }


@router.get("/stats/ledger/insights")
def ledger_visual_insights(
    transaction_type: Annotated[TransactionType | None, Query()] = None,
    category: TextQuery                                          = None,
    account_name: TextQuery                                      = None,
    start_date: DateQuery                                        = None,
    end_date: DateQuery                                          = None,
    amount_min: Annotated[float | None, Query(ge=0)] = None,
    amount_max: Annotated[float | None, Query(ge=0)] = None,
    compare_mode: CompareMode = "previous_period",
    currency: Annotated[str, Query(pattern="^[A-Za-z]{3}$")] = "CNY",
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回账本页视觉卡片所需的紧凑洞察。"""

    if (start_date is None) != (end_date is None):
        raise HTTPException(status_code=422, detail="start_date 与 end_date 必须同时提供")
    if start_date is not None and end_date is not None:
        try:
            start_date, end_date = _validate_date_bounds(start_date, end_date)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    if amount_min is not None and amount_max is not None and amount_min > amount_max:
        raise HTTPException(status_code=422, detail="amount_min 不能大于 amount_max")

    return {
        "ok"  : True,
        "data": build_ledger_insights(
            db               = db,
            owner_id         = owner_id,
            transaction_type = transaction_type,
            category         = clean_optional_text(category),
            account_name     = clean_optional_text(account_name),
            start_date       = start_date,
            end_date         = end_date,
            amount_min       = amount_min,
            amount_max       = amount_max,
            compare_mode     = compare_mode,
            currency         = currency_code(currency),
        ),
        "message": "",
    }


@router.get("/stats/tasks")
def task_stats(
    range_str: StatsRange = None,
    owner_id: str         = Depends(get_current_user),
    db: Database          = Depends(get_db),
) -> JsonObject:
    """分别统计在用户本地日期范围内创建、完成及取消的任务。"""
    start, end = _resolve_stats_range(
        range_str, today=_today(db, owner_id), db=db, owner_id=owner_id, item_type="task"
    )
    zone = TimezoneHelper.get_user_timezone(owner_id, db).key
    # 旧任务可能混用带偏移和无偏移时间；转换到用户的本地日后再计数。
    row = (
        db.get_connection()
        .execute(
            """SELECT COUNT(*) FILTER (WHERE pendo_local_date(created_at, :zone) BETWEEN :start AND :end) AS created_count,
                  COUNT(*) FILTER (WHERE status='done' AND pendo_local_date(completed_at, :zone) BETWEEN :start AND :end) AS completed_count,
                  COUNT(*) FILTER (WHERE status='cancelled' AND pendo_local_date(cancelled_at, :zone) BETWEEN :start AND :end) AS cancelled_count
           FROM items WHERE owner_id=:owner AND type='task' AND deleted=0""",
            {"owner": owner_id, "start": start, "end": end, "zone": zone},
        )
        .fetchone()
    )
    return {"ok": True, "data": dict(row), "message": ""}


@router.get("/stats/tasks/overview")
def task_overview(
    today: DateQuery = None,
    owner_id: str    = Depends(get_current_user),
    db: Database     = Depends(get_db),
) -> JsonObject:
    """返回任务页所需的紧凑概览。"""

    try:
        data = build_task_overview(db=db, owner_id=owner_id, today=today)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": data, "message": ""}


@router.get("/stats/notes/overview")
def notes_overview(
    today: DateQuery      = None,
    start_date: DateQuery = None,
    end_date: DateQuery   = None,
    category: TextQuery   = None,
    tags: Annotated[str | None, Query(max_length=500)] = None,
    summary_only: bool = False,
    owner_id: str      = Depends(get_current_user),
    db: Database       = Depends(get_db),
) -> JsonObject:
    """返回笔记页所需的紧凑概览。"""

    try:
        data = build_notes_overview(
            summary_only = summary_only,
            db           = db,
            owner_id     = owner_id,
            today        = today,
            start_date   = start_date,
            end_date     = end_date,
            category     = clean_optional_text(category),
            tags         = clean_optional_text(tags),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": data, "message": ""}


@router.get("/stats/diary/overview")
def diary_overview(
    year: Annotated[int | None, Query(ge=1970, le=9999)] = None,
    month: Annotated[int | None, Query(ge=1, le=12)] = None,
    start_date: DateQuery = None,
    end_date: DateQuery = None,
    cadence_granularity: Literal["day", "week", "month", "year", "auto"] = "day",
    today: DateQuery = None,
    summary_only: bool = False,
    owner_id: str = Depends(get_current_user),
    db: Database = Depends(get_db),
) -> JsonObject:
    """返回日记页和统计范围卡片所需的紧凑概览。"""

    try:
        data = build_diary_overview(
            summary_only        = summary_only,
            db                  = db,
            owner_id            = owner_id,
            year                = year,
            month               = month,
            start_date          = start_date,
            end_date            = end_date,
            today               = today,
            cadence_granularity = cadence_granularity,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "data": data, "message": ""}


@router.get("/stats/events")
def event_stats(
    range_str: StatsRange = None,
    owner_id: str         = Depends(get_current_user),
    db: Database          = Depends(get_db),
) -> JsonObject:
    """返回日程的周趋势、时段矩阵和分类分布。"""

    start, end = _resolve_stats_range(
        range_str, today=_today(db, owner_id), db=db, owner_id=owner_id, item_type="event"
    )
    start_day = date.fromisoformat(start)
    end_day = date.fromisoformat(end)
    user_timezone = TimezoneHelper.get_user_timezone(owner_id, db)
    events = db.get_events_for_range(owner_id, f"{start}T00:00:00", f"{end}T23:59:59.999999")
    collection_ids = [
        event.event_collection_id
        for event in events
        if isinstance(event, EventItem) and event.event_collection_id
    ]
    collections = db.get_event_collections_by_ids(owner_id, collection_ids)

    categories: Counter[str] = Counter()
    for event in events:
        local = _local_datetime(event.start_time, user_timezone)
        if local is None or not start_day <= local.date() <= end_day:
            continue
        category = str(event.category or "").strip()
        if not category or category == PendoConfig.DEFAULT_CATEGORY:
            collection = collections.get(str(event.event_collection_id or ""), {})
            category   = str(collection.get("category") or "").strip()
        categories[category or PendoConfig.DEFAULT_CATEGORY] += 1
    rows = [
        {"category": category, "count": count}
        for category, count in sorted(categories.items(), key=lambda entry: (-entry[1], entry[0]))
    ]
    return {
        "ok"     : True,
        "data"   : {"total": sum(categories.values()), "by_category": rows},
        "message": "",
    }


dashboard_router = APIRouter()


@dashboard_router.get("/dashboard")
def get_dashboard(
    owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """在当前所有者范围内构建并返回看板概览。"""

    return {"ok": True, "data": build_dashboard_overview(db=db, owner_id=owner_id), "message": ""}
