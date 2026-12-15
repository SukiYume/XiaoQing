"""Pendo Web 统计聚合接口。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from ...services.db import Database
from ...utils.currency import currency_code
from ...utils.time_utils import TimezoneHelper, month_bounds
from ..analytics.dashboard_overview import build_dashboard_overview
from ..analytics.diary_overview import build_diary_overview
from ..analytics.ledger_insights import CompareMode, TransactionType, build_ledger_insights
from ..analytics.notes_overview import build_notes_overview
from ..analytics.stats_overview import build_stats_overview
from ..analytics.task_overview import build_task_overview
from ..deps import get_current_user, get_db
from ..utils import clean_optional_text, parse_day_range

router     = APIRouter()
JsonObject = dict[str, Any]
StatsRange = Annotated[Literal["all"] | None, Query(alias="range")]
DateQuery = Annotated[str | None, Query(max_length=10)]
DayQuery = Annotated[str, Query(max_length=10)]
TextQuery = Annotated[str | None, Query(max_length=120)]
ITEM_KINDS = ("event", "task", "note", "diary", "ledger")


def _resolve_stats_range(
    range_str: str | None,
    start_date: str | None,
    end_date: str | None,
    *,
    today: date,
    db: Database,
    owner_id: str,
) -> tuple[date, date]:
    """统计时段：起止日期，或者 ``range=all``。

    ``all`` 从各模块最早一条记录算到最晚一条；还没有记录时是今天。起止日期写错时返回 422。
    """

    if range_str == "all" and start_date is None and end_date is None:
        bounds = [db.get_item_date_bounds(owner_id, kind) for kind in ITEM_KINDS]
        first  = min(
            (str(row["start"]) for row in bounds if row["start"]), default=today.isoformat()
        )
        last = max((str(row["end"]) for row in bounds if row["end"]), default=today.isoformat())
        return date.fromisoformat(first), date.fromisoformat(last)
    try:
        return parse_day_range(start_date, end_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/stats/overview")
def stats_overview(
    range_str: StatsRange = None,
    start_date: DateQuery = None,
    end_date: DateQuery   = None,
    currency: Annotated[str, Query(pattern="^[A-Za-z]{3}$")] = "CNY",
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回统计页的整组数据：各模块的走势、分布和排行，全年活动，近几个月的收支对比。"""

    zone  = TimezoneHelper.get_user_timezone(owner_id, db)
    today = TimezoneHelper.now(zone).date()
    start, end = _resolve_stats_range(
        range_str, start_date, end_date, today=today, db=db, owner_id=owner_id
    )
    data = build_stats_overview(db, owner_id, start, end, today, zone, currency_code(currency))
    return {"ok": True, "data": data, "message": ""}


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

    if start_date is not None or end_date is not None:
        try:
            start_day, end_day = parse_day_range(start_date, end_date)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        start_date, end_date = start_day.isoformat(), end_day.isoformat()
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


@router.get("/stats/tasks/overview")
def task_overview(
    owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> JsonObject:
    """返回任务页的全部任务。"""

    return {"ok": True, "data": build_task_overview(db=db, owner_id=owner_id), "message": ""}


@router.get("/stats/notes/overview")
def notes_overview(
    start_date: DayQuery,
    end_date: DayQuery,
    category: TextQuery = None,
    tags: Annotated[str | None, Query(max_length=500)] = None,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回笔记页所需的紧凑概览。"""

    try:
        start, end = parse_day_range(start_date, end_date)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    zone = TimezoneHelper.get_user_timezone(owner_id, db)
    data = build_notes_overview(
        db, owner_id, start, end, TimezoneHelper.now(zone).date(), zone, category, tags
    )
    return {"ok": True, "data": data, "message": ""}


@router.get("/stats/diary/overview")
def diary_overview(
    year: Annotated[int, Query(ge=1970, le=9999)],
    month: Annotated[int, Query(ge=1, le=12)],
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回日记页一个自然月的紧凑概览。"""

    start, end = month_bounds(date(year, month, 1))
    zone = TimezoneHelper.get_user_timezone(owner_id, db)
    data = build_diary_overview(db, owner_id, start, end, TimezoneHelper.now(zone).date(), zone)
    return {"ok": True, "data": data, "message": ""}


dashboard_router = APIRouter()


@dashboard_router.get("/dashboard")
def get_dashboard(
    owner_id: str = Depends(get_current_user), db: Database = Depends(get_db)
) -> dict[str, object]:
    """在当前所有者范围内构建并返回看板概览。"""

    return {"ok": True, "data": build_dashboard_overview(db=db, owner_id=owner_id), "message": ""}
