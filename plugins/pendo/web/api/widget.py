"""为 Scriptable 等轻量客户端提供紧凑的小组件摘要。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from typing import Annotated, Any, Final, Literal, cast

from fastapi import APIRouter, Depends, HTTPException, Query

from ...models.item import LedgerItem
from ...services.db import Database
from ...utils.currency import currency_label
from ...utils.identifiers import public_id
from ...utils.time_utils import CN_WEEKDAYS, TimezoneHelper, now_in_timezone
from ..analytics.event_schedule import build_event_schedule, event_display_fields
from ..analytics.ledger_insights import build_ledger_insights
from ..analytics.notes_overview import build_notes_widget_overview
from ..analytics.task_overview import build_task_widget_overview
from ..deps import get_current_user, get_db
from ..utils import parse_day_range

router = APIRouter()

JsonObject                          = dict[str, Any]
MAX_CALENDAR_SYNC_RANGE_DAYS: Final = 3660
PanelSection                        = Literal["tasks", "ledger", "notes"]
WidgetSection                       = Literal["tasks", "ledger", "notes", "all"]
PanelBuilder                        = Callable[[Database, str, datetime], JsonObject]

_SECTION_ORDER  : Final[tuple[PanelSection, ...]] = ("tasks", "ledger", "notes")
_MIN_WIDGET_YEAR: Final                           = 1970
_MAX_WIDGET_YEAR: Final                           = 9000
_LINKS          : Final                           = {
    "dashboard": "#/dashboard",
    "events"   : "#/events",
    "tasks"    : "#/tasks",
    "ledger"   : "#/ledger",
    "notes"    : "#/notes",
}


def _parse_now(value: str | None, owner_id: str, db: Database) -> datetime:
    """把输入时间统一为当前用户时区下的无时区墙钟时间。"""

    text = str(value or "").strip()
    if not text:
        return now_in_timezone(owner_id, db).replace(tzinfo=None, microsecond=0)
    try:
        parsed = TimezoneHelper.parse(text, TimezoneHelper.get_user_timezone(owner_id, db))
    except (TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(status_code=422, detail="now must be a valid ISO datetime") from exc
    # 摘要要往后展开三十天，贴着可表示范围两端的时刻会算出越界日期。
    if not _MIN_WIDGET_YEAR <= parsed.year <= _MAX_WIDGET_YEAR:
        raise HTTPException(status_code=422, detail="now is outside the supported range")
    return parsed.replace(tzinfo=None, microsecond=0)


def _section_for(value: str | None, now: datetime) -> WidgetSection:
    """解析显式板块，或按当前小时稳定轮换自动板块。"""

    normalized = str(value or "auto").strip().lower()
    if normalized == "all":
        return "all"
    if normalized in _SECTION_ORDER:
        return normalized
    if normalized != "auto":
        raise HTTPException(
            status_code=422, detail="section must be one of tasks, ledger, notes, all, auto"
        )
    return _SECTION_ORDER[now.hour % len(_SECTION_ORDER)]


def _title_text(value: str | None, fallback: str = "无标题", limit: int = 22) -> str:
    """生成单行标题，并给空标题提供稳定回退。"""

    text = str(value or "").strip() or fallback
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _preview_text(value: str | None, limit: int = 26) -> str:
    """折叠正文空白并截成适合小组件的预览。"""

    return _title_text(" ".join(str(value or "").split()), fallback="", limit=limit)


def _format_amount(value: float, *, signed: bool = False, currency: str = "CNY") -> str:
    """按小组件的整数元样式格式化金额。"""

    amount = float(value or 0)
    prefix = ""
    if signed:
        prefix = "+" if amount >= 0 else "-"
        amount = abs(amount)
    return f"{prefix}{currency_label(currency)}{amount:.0f}"


def _ledger_amount_text(item: LedgerItem) -> str:
    """带收支方向的账目金额。"""

    amount = _format_amount(item.amount_cents / 100, currency=item.currency)
    return {"income": "+", "expense": "-", "transfer": "↔ "}[item.transaction_type] + amount


def _format_event_meta(entry: JsonObject) -> str:
    """拼接日程时间段与地点。"""

    label = entry["start_time"][11:16]
    if entry["end_time"]:
        label = f"{label}-{entry['end_time'][11:16]}"
    return f"{label} · {entry['location']}" if entry["location"] else label


def _event_item_payload(entry: JsonObject) -> JsonObject:
    """把展开后的日程行收敛为 Widget 与日历同步共用的公开字段。"""

    return {
        "id"        : entry["id"],
        "display_id": public_id(entry["id"]),
        "title"     : entry["title"],
        "subtitle"  : entry["subtitle"],
        "meta"      : _format_event_meta(entry),
        "day"       : entry["day"],
        "start_time": entry["start_time"],
        "end_time"  : entry["end_time"],
        "location"  : entry["location"],
        "path"      : _LINKS["events"],
    }


def _format_task_meta(task: JsonObject, today_key: str) -> str:
    """拼接任务状态与计划日（``plan_key``：计划日优先，没有则取本地截止日）。"""

    status  = {"open": "待办", "done": "已完成", "cancelled": "已取消"}[task["status"]]
    due_key = task["plan_key"]
    if not due_key:
        return status
    due_label = "今天" if due_key == today_key else due_key[5:].replace("-", "/")
    return f"{status} · {due_label}"


def _event_rows(db: Database, owner_id: str, start_day: date, end_day: date) -> list[JsonObject]:
    """按开始时间列出范围内的日程，跨天日程每天一行；集合头一次批量补齐。"""

    zone        = TimezoneHelper.get_user_timezone(owner_id, db)
    events      = db.get_events_for_range(owner_id, f"{start_day}T00:00:00", f"{end_day}T23:59:59")
    collections = db.get_event_collections_by_ids(
        owner_id, [event.event_collection_id for event in events if event.event_collection_id]
    )

    def wall_time(epoch_ms: int) -> str:
        # 从真实时间轴换回墙钟，夏令时回拨的重叠时刻仍保持原始偏移。
        return datetime.fromtimestamp(epoch_ms / 1000, zone).isoformat()

    rows: list[JsonObject] = []
    for event in events:
        display  = event_display_fields(event, collections.get(event.event_collection_id or ""))
        schedule = build_event_schedule(event, start_day, end_day, zone)
        for day, (entry,) in schedule["day_entries"].items():
            end = entry["end_time"]
            rows.append(
                {
                    **display,
                    "id"           : event.id,
                    "day"          : day,
                    "subtitle"     : entry["subtitle"],
                    "start_time"   : wall_time(entry["start_epoch_ms"]),
                    "end_time"     : wall_time(entry["end_epoch_ms"]) if end else "",
                    "sort_time"    : datetime.fromisoformat(entry["start_time"]),
                    "end_sort_time": datetime.fromisoformat(end or entry["start_time"]),
                }
            )
    rows.sort(key=lambda row: row["sort_time"])
    return rows


def _build_agenda(db: Database, owner_id: str, now: datetime) -> dict[str, Any]:
    """构建今天起三十天内、最多五项的日程摘要。"""

    today = now.date()
    rows = _event_rows(db, owner_id, today, today + timedelta(days=30))
    # 跨天日程逐日展开成多行；摘要每场只保留一条，仍在进行中的日程按结束时刻判断是否展示。
    upcoming: dict[str, JsonObject] = {}
    for row in rows:
        if row["end_sort_time"] >= now:
            upcoming.setdefault(row["id"], row)
    today_key = today.isoformat()
    tomorrow_key = (today + timedelta(days=1)).isoformat()

    return {
        "date": {"weekday": CN_WEEKDAYS[now.weekday()], "month": now.month, "day": now.day},
        "today_count": sum(1 for row in rows if row["day"] == today_key),
        "tomorrow_count": sum(1 for row in rows if row["day"] == tomorrow_key),
        "items": [_event_item_payload(row) for row in list(upcoming.values())[:5]],
        "empty_text": "最近没有安排",
    }


def build_widget_calendar(
    db: Database, owner_id: str, *, start_date: str, end_date: str
) -> JsonObject:
    """返回一个闭区间内的完整日程集合，供 Scriptable 对账 iOS 日历。"""

    try:
        start_day, end_day = parse_day_range(start_date, end_date)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if start_day.year < _MIN_WIDGET_YEAR or end_day.year > _MAX_WIDGET_YEAR:
        raise HTTPException(status_code=422, detail="date is outside the supported range")
    if (end_day - start_day).days >= MAX_CALENDAR_SYNC_RANGE_DAYS:
        raise HTTPException(
            status_code=422,
            detail=f"calendar sync range must not exceed {MAX_CALENDAR_SYNC_RANGE_DAYS} days",
        )

    # 跨天日程每天一行，日历同步按条目 ID 收敛成一条；同名、同开始时刻的不同条目都保留。
    items: dict[str, JsonObject] = {}
    for row in _event_rows(db, owner_id, start_day, end_day):
        items.setdefault(row["id"], _event_item_payload(row))

    user_timezone = TimezoneHelper.get_user_timezone(owner_id, db)
    return {
        "start_date"  : start_day.isoformat(),
        "end_date"    : end_day.isoformat(),
        "timezone"    : user_timezone.key,
        "window_start": datetime.combine(start_day, time.min, user_timezone).isoformat(),
        "window_end"  : datetime.combine(
            end_day + timedelta(days=1), time.min, user_timezone
        ).isoformat(),
        "items": list(items.values()),
    }


def _build_task_panel(db: Database, owner_id: str, now: datetime) -> JsonObject:
    """构建待办概览：计数摘要和最该先处理的几项。"""

    today_key = now.date().isoformat()
    overview = build_task_widget_overview(db, owner_id, now.date(), limit=5)
    summary        = overview["summary"]
    secondary_bits = [f"{summary['focus_count']} 项今日聚焦"]
    if summary["overdue_count"]:
        secondary_bits.append(f"{summary['overdue_count']} 项逾期")

    return {
        "section": "tasks",
        "title"  : "待办",
        "path"   : _LINKS["tasks"],
        "summary": {
            "primary"  : f"{summary['active_count']} 项待办",
            "secondary": " · ".join(secondary_bits),
        },
        "items": [
            {
                "title": _title_text(task["title"], limit=18),
                "meta" : _format_task_meta(task, today_key),
            }
            for task in overview["items"]
        ],
        "empty_text": "当前没有待办",
    }


def _build_ledger_panel(db: Database, owner_id: str, now: datetime) -> JsonObject:
    """构建本月至今的财务摘要和最近账目。"""

    today_key = now.strftime("%Y-%m-%d")
    month_start = now.replace(day=1).strftime("%Y-%m-%d")
    insights = build_ledger_insights(
        db=db, owner_id=owner_id, start_date=month_start, end_date=today_key
    )
    recent_ledger = cast(
        list[LedgerItem],
        db.get_items(
            owner_id,
            filters={
                "type"      : "ledger",
                "date_field": "ledger_date",
                "start_date": month_start,
                "end_date"  : today_key,
                "sort_field": "ledger_date",
                "sort_order": "DESC",
            },
            limit     = 5,
            use_cache = True,
        ),
    )
    # 稳定排序只把支出放在前面；同组日期顺序沿用数据库的 DESC 结果。
    recent_ledger = sorted(recent_ledger, key=lambda item: item.transaction_type != "expense")
    summary          = insights["summary"]
    balance          = summary["income_total"] - summary["expense_total"]
    other_currencies = " · ".join(
        f"{code} 支出 {totals['expense']:.0f} / 收入 {totals['income']:.0f}"
        for code, totals in insights["by_currency"].items()
        if code != "CNY"
    )

    return {
        "section"    : "ledger",
        "title"      : "财务",
        "currency"   : "CNY",
        "by_currency": insights["by_currency"],
        "path"       : _LINKS["ledger"],
        "summary"    : {
            "primary": f"支出 {_format_amount(summary['expense_total'])}",
            "secondary": f"收入 {_format_amount(summary['income_total'])} · 结余 {_format_amount(balance, signed=True)}"
            + (f" · {other_currencies}" if other_currencies else ""),
        },
        "items": [
            {
                "title"           : _title_text(item.title, fallback="未命名账目", limit=18),
                "meta"            : f"{item.ledger_category} · {item.ledger_date}",
                "transaction_type": item.transaction_type,
                "amount_text"     : _ledger_amount_text(item),
            }
            for item in recent_ledger
        ],
        "empty_text": "本月还没有账目",
    }


def _build_note_panel(db: Database, owner_id: str, now: datetime) -> JsonObject:
    """构建笔记总量、近七天新增量与最近预览。"""

    overview = build_notes_widget_overview(db, owner_id, now.date(), limit=5)
    summary = overview["summary"]

    return {
        "section": "notes",
        "title"  : "笔记",
        "path"   : _LINKS["notes"],
        "summary": {
            "primary"  : f"{summary['total_count']} 条笔记",
            "secondary": f"近 7 天新增 {summary['week_new_count']} 条",
        },
        "items": [
            {
                "title"  : _title_text(note["title"], limit=18),
                "meta"   : note["category"],
                "preview": _preview_text(note["content"], limit=22),
            }
            for note in overview["recent_notes"]
        ],
        "empty_text": "最近没有笔记更新",
    }


def build_widget_summary(
    db: Database, owner_id: str, section: str = "auto", now: str | None = None
) -> JsonObject:
    """构建单板块或全板块小组件响应。"""

    current                                          = _parse_now(now, owner_id, db)
    resolved_section                                 = _section_for(section, current)
    panel_builders: dict[PanelSection, PanelBuilder] = {
        "tasks" : _build_task_panel,
        "ledger": _build_ledger_panel,
        "notes" : _build_note_panel,
    }
    base: JsonObject = {
        "generated_at"     : current.isoformat(),
        "section_requested": str(section or "auto").strip().lower() or "auto",
        "section"          : resolved_section,
        "agenda"           : _build_agenda(db=db, owner_id=owner_id, now=current),
        "links"            : dict(_LINKS),
    }
    if resolved_section == "all":
        base["panels"] = {
            key: builder(db, owner_id, current) for key, builder in panel_builders.items()
        }
    else:
        base["panel"] = panel_builders[resolved_section](db, owner_id, current)
    return base


@router.get("/widget/summary")
def get_widget_summary(
    section: Annotated[str, Query(max_length=16)] = "auto",
    now: Annotated[str | None, Query(max_length=64)] = None,
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回经认证所有者的小组件摘要。"""

    return {
        "ok"     : True,
        "data"   : build_widget_summary(db=db, owner_id=owner_id, section=section, now=now),
        "message": "",
    }


@router.get("/widget/calendar")
def get_widget_calendar(
    start_date: Annotated[str, Query(min_length=10, max_length=10)],
    end_date: Annotated[str, Query(min_length=10, max_length=10)],
    owner_id: str = Depends(get_current_user),
    db: Database  = Depends(get_db),
) -> JsonObject:
    """返回 Scriptable 覆盖游标指定窗口内的完整日程。"""

    return {
        "ok"     : True,
        "data"   : build_widget_calendar(db, owner_id, start_date=start_date, end_date=end_date),
        "message": "",
    }
