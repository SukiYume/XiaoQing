"""统计页的整组数据：所选时段内各模块的走势、分布和排行，外加全年活动和近 6 个月的收支对比。

各模块的走势用同一组时间桶，45 天以内按日，210 天以内按周（周一起），更长按月。
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from functools import cached_property
from typing import Any

from ...config import PendoConfig
from ...services.db import CURRENCY_CODE_SQL, Database
from ...utils.time_utils import TimezoneHelper, month_bounds, months_in_range
from ..utils import BucketGranularity, bucket_key, bucket_slots
from .diary_overview import build_diary_overview
from .ledger_insights import LEDGER_AMOUNT_TOTAL_EXPR, LedgerFilters, build_ledger_where
from .notes_overview import build_notes_overview

JsonObject = dict[str, Any]

DAY_BUCKET_LIMIT  = 45  # 时段不超过这么多天时按日分桶
WEEK_BUCKET_LIMIT = 210  # 不超过这么多天时按周分桶，再长按月
TOP_ROWS          = 8  # 分类排行最多列出的行数，其余并入“其他”
COMPARE_MONTHS    = 6  # 收支对比的月数
# 单笔支出金额的区间（元，左闭右开）
AMOUNT_BUCKETS = ((0, 20), (20, 50), (50, 100), (100, 200), (200, 500), (500, 1000), (1000, None))
# 一天里的七个时段（起始小时）
SLOT_STARTS = (0, 6, 9, 12, 14, 18, 21)


@dataclass(frozen=True)
class Axis:
    """统计图共用的时间轴：时段不超过 45 天按日，不超过 210 天按周，更长按月。"""

    granularity: BucketGranularity
    slots      : list[tuple[str, str]]

    @classmethod
    def covering(cls, start: date, end: date) -> Axis:
        span                           = (end - start).days + 1
        granularity: BucketGranularity = (
            "day" if span <= DAY_BUCKET_LIMIT else "week" if span <= WEEK_BUCKET_LIMIT else "month"
        )
        return cls(granularity, bucket_slots(start, end, granularity))

    @cached_property
    def position(self) -> dict[str, int]:
        return {key: index for index, (key, _label) in enumerate(self.slots)}

    def index(self, day: date) -> int | None:
        """本地日期落在第几个桶；时段外返回 ``None``。"""

        return self.position.get(bucket_key(day, self.granularity))


def _ranking(counter: Mapping[str, float]) -> list[JsonObject]:
    """按数量降序列出前几名，其余并入“其他”。"""

    rows = sorted(counter.items(), key=lambda row: (-row[1], row[0]))
    ranked = [{"name": name, "value": round(value, 2)} for name, value in rows[:TOP_ROWS]]
    if rest := sum(value for _name, value in rows[TOP_ROWS:]):
        ranked.append({"name": f"其余 {len(rows) - TOP_ROWS} 类", "value": round(rest, 2)})
    return ranked


def _ledger(
    db: Database, owner_id: str, currency: str, start: date, end: date, latest: date, axis: Axis
) -> JsonObject:
    """所选币种的收支走势、分类、账户、金额分布、星期分布，以及截至 ``latest`` 所在月的近几个月对比。"""

    conn = db.get_connection()
    where, params = build_ledger_where(
        LedgerFilters(
            owner_id   = owner_id,
            currency   = currency,
            start_date = start.isoformat(),
            end_date   = end.isoformat(),
        )
    )
    rows = conn.execute(
        f"""SELECT ledger_date, transaction_type, ledger_category, account_name, amount_cents
            FROM items WHERE {" AND ".join(where)}""",
        params,
    ).fetchall()

    trend                             = [{"income": 0.0, "expense": 0.0} for _ in axis.slots]
    totals                            = {"income": 0.0, "expense": 0.0, "count": len(rows)}
    expense : defaultdict[str, float] = defaultdict(float)
    income  : defaultdict[str, float] = defaultdict(float)
    accounts: defaultdict[str, float] = defaultdict(float)
    amounts                           = [0] * len(AMOUNT_BUCKETS)
    weekdays                          = [0.0] * 7
    for ledger_date, kind, category, account, cents in rows:
        amount   = (cents or 0) / 100
        day      = date.fromisoformat(ledger_date)
        position = axis.index(day)
        if kind == "income":
            totals["income"] += amount
            income[category] += amount
            if position is not None:
                trend[position]["income"] += amount
        elif kind == "expense":
            totals["expense"] += amount
            expense[category] += amount
            accounts[account] += amount
            weekdays[day.weekday()] += amount
            size = next(
                i for i, (_low, high) in enumerate(AMOUNT_BUCKETS) if high is None or amount < high
            )
            amounts[size] += 1
            if position is not None:
                trend[position]["expense"] += amount

    # 近几个月的收支，和去年同月的支出比较
    last_month = latest.replace(day=1)
    first = last_month
    for _ in range(COMPARE_MONTHS - 1):
        first = (first - timedelta(days=1)).replace(day=1)
    monthly: dict[tuple[str, str], float] = {}
    for month, kind, total in conn.execute(
        f"""SELECT strftime('%Y-%m', ledger_date) AS month, transaction_type, {LEDGER_AMOUNT_TOTAL_EXPR}
            FROM items WHERE type = 'ledger' AND owner_id = ? AND deleted = 0 AND {CURRENCY_CODE_SQL} = ?
              AND ledger_date BETWEEN ? AND ?
            GROUP BY month, transaction_type""",
        (
            owner_id,
            currency,
            first.replace(year=first.year - 1).isoformat(),
            month_bounds(last_month)[1].isoformat(),
        ),
    ):
        monthly[(month, kind)] = float(total)
    months = [
        {
            "month"      : month.strftime("%Y-%m"),
            "income"     : monthly.get((month.strftime("%Y-%m"), "income"), 0.0),
            "expense"    : monthly.get((month.strftime("%Y-%m"), "expense"), 0.0),
            "yoy_expense": monthly.get(
                (month.replace(year=month.year - 1).strftime("%Y-%m"), "expense"), 0.0
            ),
        }
        for month in months_in_range(first, last_month)
    ]

    return {
        "totals": {
            **{key: round(value, 2) for key, value in totals.items()},
            "balance": round(totals["income"] - totals["expense"], 2),
        },
        "trend": [{key: round(value, 2) for key, value in row.items()} for row in trend],
        "expense_categories": _ranking(expense),
        "income_categories": _ranking(income),
        "accounts": _ranking(accounts),
        "amounts": [
            {"label": f"{low}+" if high is None else f"<{high}", "value": count}
            for (low, high), count in zip(AMOUNT_BUCKETS, amounts, strict=True)
        ],
        "weekdays": [round(value, 2) for value in weekdays],
        "months"  : months,
    }


def _tasks(
    db: Database, owner_id: str, zone: str, start: date, end: date, today: date, axis: Axis
) -> JsonObject:
    """时段内新建、完成、取消的任务，以及未完成任务的优先级、计划日期和分类。"""

    rows = (
        db.get_connection()
        .execute(
            """SELECT status, category, priority, plan_date,
                  pendo_local_date(deadline_at, :zone), pendo_local_date(created_at, :zone),
                  pendo_local_date(completed_at, :zone), pendo_local_date(cancelled_at, :zone)
           FROM items WHERE owner_id = :owner AND type = 'task' AND deleted = 0""",
            {"owner": owner_id, "zone": zone},
        )
        .fetchall()
    )

    flow                     = [{"created": 0, "done": 0, "cancelled": 0} for _ in axis.slots]
    totals                   = {"created": 0, "done": 0, "cancelled": 0, "open": 0}
    priorities: Counter[int] = Counter()
    plans     : Counter[str] = Counter()
    categories: Counter[str] = Counter()
    week_end = today + timedelta(days=7)
    for status, category, priority, plan_date, deadline, created, completed, cancelled in rows:
        for key, local in (("created", created), ("done", completed), ("cancelled", cancelled)):
            day = date.fromisoformat(local) if local else None
            if day is None or not start <= day <= end or (key != "created" and status != key):
                continue
            totals[key] += 1
            if (position := axis.index(day)) is not None:
                flow[position][key] += 1
        if status != "open":
            continue
        totals["open"] += 1
        priorities[priority] += 1
        if category and category != PendoConfig.DEFAULT_CATEGORY:
            categories[category] += 1
        planned = plan_date or deadline
        if not planned:
            plans["未安排"] += 1
        elif (day := date.fromisoformat(planned)) < today:
            plans["已逾期"] += 1
        elif day == today:
            plans["今天"] += 1
        elif day <= week_end:
            plans["7 天内"] += 1
        else:
            plans["更晚"] += 1

    return {
        "totals"    : totals,
        "flow"      : flow,
        "priorities": [{"value": priorities[level]} for level in range(1, 6)],
        "plans"     : [
            {"name": name, "value": plans[name]}
            for name in ("已逾期", "今天", "7 天内", "更晚", "未安排")
        ],
        "categories": _ranking(categories),
    }


def _events(db: Database, owner_id: str, start: date, end: date, axis: Axis) -> JsonObject:
    """按开始时间统计日程的密度、时段、周内时段和分类；节点没写分类时用所属集合的。"""

    zone        = TimezoneHelper.get_user_timezone(owner_id, db)
    events      = db.get_events_for_range(owner_id, f"{start}T00:00:00", f"{end}T23:59:59.999999")
    collections = db.get_event_collections_by_ids(
        owner_id, [event.event_collection_id for event in events if event.event_collection_id]
    )

    density                  = [0] * len(axis.slots)
    slots                    = [0] * len(SLOT_STARTS)
    heat                     = [[0] * len(SLOT_STARTS) for _ in range(7)]
    categories: Counter[str] = Counter()
    for event in events:
        local = TimezoneHelper.parse(event.start_time or "", zone)
        if not start <= local.date() <= end:
            continue
        slot = max(index for index, hour in enumerate(SLOT_STARTS) if local.hour >= hour)
        slots[slot] += 1
        heat[local.weekday()][slot] += 1
        if (position := axis.index(local.date())) is not None:
            density[position] += 1
        category = event.category
        if category == PendoConfig.DEFAULT_CATEGORY:
            category = (
                collections.get(event.event_collection_id or "", {}).get("category") or category
            )
        categories[category] += 1

    return {
        "total"     : sum(slots),
        "density"   : density,
        "slots"     : slots,
        "heat"      : heat,
        "categories": _ranking(categories),
    }


def _notes(
    db: Database, owner_id: str, zone: str, start: date, end: date, axis: Axis
) -> JsonObject:
    """笔记的新增走势；分类和高频标签用笔记页的概览。"""

    trend = [0] * len(axis.slots)
    for (local,) in db.get_connection().execute(
        """SELECT pendo_local_date(created_at, ?) FROM items
           WHERE owner_id = ? AND type = 'note' AND deleted = 0""",
        (zone, owner_id),
    ):
        day = date.fromisoformat(local)
        if start <= day <= end and (position := axis.index(day)) is not None:
            trend[position] += 1
    overview = build_notes_overview(
        db=db, owner_id=owner_id, start_date=start.isoformat(), end_date=end.isoformat()
    )
    return {
        "total"     : sum(trend),
        "summary"   : overview["summary"],
        "trend"     : trend,
        "categories": [
            {"name": row["category"], "value": row["count"]} for row in overview["categories"]
        ],
        "tags": [{"name": row["tag"], "value": row["count"]} for row in overview["hot_tags"]],
    }


def _diary(db: Database, owner_id: str, start: date, end: date, axis: Axis) -> JsonObject:
    """日记的篇数、字数和心情走势；连续天数、心情分布和模板用日记页的概览。"""

    trend = [{"entries": 0, "words": 0, "mood_total": 0.0, "mood_count": 0} for _ in axis.slots]
    for diary_date, content, mood_score in db.get_connection().execute(
        """SELECT diary_date, content, mood_score FROM items
           WHERE owner_id = ? AND type = 'diary' AND deleted = 0 AND diary_date BETWEEN ? AND ?""",
        (owner_id, start.isoformat(), end.isoformat()),
    ):
        if (position := axis.index(date.fromisoformat(diary_date))) is None:
            continue
        bucket = trend[position]
        bucket["entries"] += 1
        bucket["words"] += len((content or "").strip())
        if mood_score is not None:
            bucket["mood_total"] += mood_score
            bucket["mood_count"] += 1
    overview = build_diary_overview(
        db=db, owner_id=owner_id, start_date=start.isoformat(), end_date=end.isoformat()
    )
    return {
        "summary": overview["summary"],
        "trend"  : [
            {
                "entries": bucket["entries"],
                "words"  : bucket["words"],
                "mood"   : round(bucket["mood_total"] / bucket["mood_count"], 1)
                if bucket["mood_count"]
                else None,
            }
            for bucket in trend
        ],
        "moods": [
            {"name": row["mood"], "value": row["count"]} for row in overview["mood_breakdown"]
        ],
        "templates": [
            {"name": row["template_id"], "value": row["count"]}
            for row in overview["template_usage"]
        ],
    }


def _activity(db: Database, owner_id: str, zone: str, year: int) -> JsonObject:
    """一整年每天的条目数：账目和日记按记录日期，日程按开始时间，待办和笔记按新建时间。"""

    days: dict[str, Counter[str]] = {
        (date(year, 1, 1) + timedelta(days=offset)).isoformat(): Counter()
        for offset in range((date(year, 12, 31) - date(year, 1, 1)).days + 1)
    }
    for kind, local in db.get_connection().execute(
        """SELECT type, CASE type WHEN 'ledger' THEN ledger_date WHEN 'diary' THEN diary_date
                                  WHEN 'event' THEN pendo_local_date(start_time, ?)
                                  ELSE pendo_local_date(created_at, ?) END
           FROM items WHERE owner_id = ? AND deleted = 0""",
        (zone, zone, owner_id),
    ):
        if local in days:
            days[local][kind] += 1
    kinds = ("event", "task", "ledger", "note", "diary")
    return {
        "year" : year,
        "kinds": kinds,
        "days" : [[day, *(counts[kind] for kind in kinds)] for day, counts in days.items()],
    }


def build_stats_overview(
    db: Database, owner_id: str, start: date, end: date, today: date, currency: str
) -> JsonObject:
    """组装统计页需要的全部数据。收支对比和全年活动看时段终点和今天里较早的那天，时段延到将来时不会落在空月份。"""

    latest     = min(end, today)
    zone       = TimezoneHelper.get_user_timezone(owner_id, db).key
    axis       = Axis.covering(start, end)
    currencies = sorted(db.aggregate_ledger_by_currency(owner_id, {"type": "ledger"}))
    return {
        "range": {
            "start"  : start.isoformat(),
            "end"    : end.isoformat(),
            "buckets": [label for _key, label in axis.slots],
        },
        "currency"  : currency,
        "currencies": currencies,
        "ledger"    : _ledger(db, owner_id, currency, start, end, latest, axis),
        "tasks"     : _tasks(db, owner_id, zone, start, end, today, axis),
        "events"    : _events(db, owner_id, start, end, axis),
        "notes"     : _notes(db, owner_id, zone, start, end, axis),
        "diary"     : _diary(db, owner_id, start, end, axis),
        "activity"  : _activity(db, owner_id, zone, latest.year),
    }
