"""按账本筛选条件生成 Web 端趋势、分类和对比洞察。"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any, Literal

from ...services.db import CURRENCY_CODE_SQL, Database
from ...utils.time_utils import months_in_range
from ..utils import amount_filter_cents

JsonObject      = dict[str, Any]
SqlParams       = list[str | int]
TransactionType = Literal["expense", "income", "transfer"]
CompareMode     = Literal["previous_period", "previous_year_to_date", "none"]
BucketMode      = Literal["day", "month"]

_DELTA_LABELS: dict[CompareMode, str] = {
    "previous_period"      : "较上一周期",
    "previous_year_to_date": "较去年同期",
    "none"                 : "无对比周期",
}
LEDGER_AMOUNT_TOTAL_EXPR = "ROUND(COALESCE(SUM(amount_cents), 0) / 100.0, 2)"


@dataclass(frozen=True, slots=True)
class LedgerFilters:
    """一次账本洞察查询使用的完整筛选条件。"""

    owner_id        : str
    currency        : str                    = "CNY"
    transaction_type: TransactionType | None = None
    category        : str | None             = None
    account_name    : str | None             = None
    start_date      : str | None             = None
    end_date        : str | None             = None
    amount_min      : float | None           = None
    amount_max      : float | None           = None


def _bucket_label(key: str, mode: BucketMode) -> str:
    """把内部桶键转换为图表横轴标签。"""

    if mode == "month":
        return key
    current = date.fromisoformat(key)
    return f"{current.month}/{current.day}"


def _iter_bucket_keys(start: date, end: date, mode: BucketMode) -> list[str]:
    """按日或月补齐闭区间内的全部桶键。"""

    if mode == "day":
        return [
            (start + timedelta(days=offset)).isoformat() for offset in range((end - start).days + 1)
        ]

    return [month.strftime("%Y-%m") for month in months_in_range(start, end)]


def build_ledger_where(filters: LedgerFilters) -> tuple[list[str], SqlParams]:
    """生成参数化账本查询条件；金额始终以整数分字段比较。"""

    where = ["type = 'ledger'", "owner_id = ?", "deleted = 0"]
    where.append(f"{CURRENCY_CODE_SQL} = ?")
    params: SqlParams = [filters.owner_id, filters.currency]

    if filters.transaction_type:
        where.append("transaction_type = ?")
        params.append(filters.transaction_type)
    if filters.category:
        where.append("ledger_category = ?")
        params.append(filters.category)
    if filters.account_name:
        where.append("(account_name = ? OR counter_account_name = ?)")
        params.extend([filters.account_name, filters.account_name])
    if filters.start_date:
        where.append("ledger_date >= ?")
        params.append(filters.start_date)
    if filters.end_date:
        where.append("ledger_date <= ?")
        params.append(filters.end_date)
    if filters.amount_min is not None:
        where.append("amount_cents >= ?")
        params.append(amount_filter_cents(filters.amount_min))
    if filters.amount_max is not None:
        where.append("amount_cents <= ?")
        params.append(amount_filter_cents(filters.amount_max))
    return where, params


def _previous_year_day(current: date) -> date:
    """向前平移一年，闰日落到上一年的 2 月 28 日。"""

    try:
        return current.replace(year=current.year - 1)
    except ValueError:
        return current.replace(year=current.year - 1, day=28)


def _build_period_delta(
    conn: sqlite3.Connection,
    filters: LedgerFilters,
    current_total: float,
    compare_mode: CompareMode,
) -> tuple[float | None, bool]:
    """按上一等长周期或去年同期计算金额变化比例，并单独返回是否首次发生。

    比例保留数学含义：上期 100、本期 200 时是 1.0（+100%）。上一周期为零时没有比例，
    用首次发生标记表达，不能也写成 1.0 和正常翻倍混在一起。
    """

    if compare_mode == "none" or not filters.start_date or not filters.end_date:
        return None, False

    start = date.fromisoformat(filters.start_date)
    end   = date.fromisoformat(filters.end_date)
    if compare_mode == "previous_year_to_date":
        previous_start = _previous_year_day(start)
        previous_end   = _previous_year_day(end)
    else:
        span_days = (end - start).days + 1
        previous_end = start - timedelta(days=1)
        previous_start = previous_end - timedelta(days=span_days - 1)

    previous_filters = replace(
        filters, start_date=previous_start.isoformat(), end_date=previous_end.isoformat()
    )
    previous_where, previous_params = build_ledger_where(previous_filters)
    previous_total = conn.execute(
        f"SELECT {LEDGER_AMOUNT_TOTAL_EXPR} FROM items WHERE {' AND '.join(previous_where)}",
        previous_params,
    ).fetchone()[0]
    if previous_total == 0:
        return None, current_total != 0
    return (current_total - previous_total) / previous_total, False


def _build_focus_details(
    conn: sqlite3.Connection, filters: LedgerFilters
) -> tuple[BucketMode, list[JsonObject], list[JsonObject], list[JsonObject]]:
    """生成当前焦点类型的补零趋势、分类占比和 K 线数据。"""

    where, params = build_ledger_where(filters)
    focus_start = filters.start_date
    focus_end   = filters.end_date
    if not focus_start or not focus_end:
        # 没有指定范围时取筛选结果里有日期账目的首末日期；没有账目时两者都是 NULL。
        focus_start, focus_end = conn.execute(
            f"""SELECT MIN(ledger_date), MAX(ledger_date)
                FROM items
                WHERE {" AND ".join(where)} AND ledger_date IS NOT NULL""",
            params,
        ).fetchone()
        if not focus_start:
            return "day", [], [], []

    start                   = date.fromisoformat(focus_start)
    end                     = date.fromisoformat(focus_end)
    bucket_mode: BucketMode = "day" if (end - start).days <= 62 else "month"
    bucket_keys             = _iter_bucket_keys(start, end, bucket_mode)
    trend_rows              = conn.execute(
        f"""SELECT ledger_date, ROUND(amount_cents / 100.0, 2)
            FROM items
            WHERE {" AND ".join(where)} AND ledger_date IS NOT NULL
            ORDER BY ledger_date, created_at, id""",
        params,
    ).fetchall()

    bucket_totals: defaultdict[str, float] = defaultdict(float)
    bucket_counts: defaultdict[str, int]   = defaultdict(int)
    candle_map   : dict[str, JsonObject]   = {}
    for ledger_date, amount in trend_rows:
        key            = ledger_date if bucket_mode == "day" else ledger_date[:7]
        numeric_amount = float(amount or 0)
        bucket_totals[key] += numeric_amount
        bucket_counts[key] += 1

        candle = candle_map.get(key)
        if candle is None:
            candle_map[key] = {
                "key"  : key,
                "label": _bucket_label(key, bucket_mode),
                "open" : numeric_amount,
                "close": numeric_amount,
                "high" : numeric_amount,
                "low"  : numeric_amount,
            }
            continue
        candle["high"]  = max(candle["high"], numeric_amount)
        candle["low"]   = min(candle["low"], numeric_amount)
        candle["close"] = numeric_amount

    trend: list[JsonObject] = [
        {
            "key"  : key,
            "label": _bucket_label(key, bucket_mode),
            "total": round(bucket_totals.get(key, 0), 2),
            "count": bucket_counts.get(key, 0),
        }
        for key in bucket_keys
    ]
    candles: list[JsonObject] = [
        {
            "key"  : key,
            "label": candle["label"],
            "open" : round(candle["open"], 2),
            "close": round(candle["close"], 2),
            "high" : round(candle["high"], 2),
            "low"  : round(candle["low"], 2),
        }
        for key in bucket_keys
        if (candle := candle_map.get(key)) is not None
    ]

    category_rows = conn.execute(
        f"""
        SELECT ledger_category AS category,
               {LEDGER_AMOUNT_TOTAL_EXPR} AS total,
               COUNT(*) AS count
        FROM items
        WHERE {" AND ".join(where)}
        GROUP BY ledger_category
        ORDER BY total DESC, category ASC
        """,
        params,
    ).fetchall()
    categories: list[JsonObject] = [
        {
            "category": str(row[0]),
            "total"   : round(float(row[1] or 0), 2),
            "count"   : int(row[2] or 0),
        }
        for row in category_rows
    ]
    return bucket_mode, trend, categories, candles


def build_ledger_insights(
    db: Database,
    owner_id: str,
    transaction_type: TransactionType | None = None,
    category: str | None                     = None,
    account_name: str | None                 = None,
    start_date: str | None                   = None,
    end_date: str | None                     = None,
    amount_min: float | None                 = None,
    amount_max: float | None                 = None,
    compare_mode: CompareMode                = "previous_period",
    currency: str                            = "CNY",
) -> JsonObject:
    """生成账本页的筛选洞察。"""

    filters = LedgerFilters(
        owner_id         = owner_id,
        currency         = currency,
        transaction_type = transaction_type,
        category         = category,
        account_name     = account_name,
        start_date       = start_date,
        end_date         = end_date,
        amount_min       = amount_min,
        amount_max       = amount_max,
    )
    conn = db.get_connection()

    focus_transaction_type: TransactionType = filters.transaction_type or "expense"
    focus_filters = replace(filters, transaction_type=focus_transaction_type)
    focus_where, focus_params = build_ledger_where(focus_filters)
    focus_total, focus_count = conn.execute(
        f"SELECT {LEDGER_AMOUNT_TOTAL_EXPR}, COUNT(*) FROM items WHERE {' AND '.join(focus_where)}",
        focus_params,
    ).fetchone()
    focus_total = round(focus_total, 2)
    bucket_mode, trend, categories, candles = _build_focus_details(conn, focus_filters)
    delta, first_occurrence = _build_period_delta(conn, focus_filters, focus_total, compare_mode)
    peak_bucket = max(
        (point for point in trend if point["count"]), key=lambda point: point["total"], default=None
    )

    return {
        "currency": filters.currency,
        "summary" : {
            "focus_transaction_type": focus_transaction_type,
            "focus_total"           : focus_total,
            "average_focus_amount"  : round(focus_total / focus_count, 2) if focus_count else 0,
            "bucket_mode"           : bucket_mode,
            "peak_bucket_label"     : peak_bucket["label"] if peak_bucket else "",
            "peak_bucket_total"     : peak_bucket["total"] if peak_bucket else 0,
            "delta_label"           : _DELTA_LABELS[compare_mode],
            "delta_vs_previous"     : round(delta, 4) if delta is not None else None,
            "first_occurrence"      : first_occurrence,
        },
        "expense_timeline"  : trend,
        "expense_categories": categories,
        "expense_candles"   : candles,
    }
