"""为 Pendo Web 日记页生成紧凑、可直接渲染的统计数据。"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import Any

from ...models.item import DiaryItem, ItemType
from ...services.db import Database
from ...utils.time_utils import month_bounds
from ..utils import parse_day_range, resolve_today


def _resolve_period(
    year: int | None       = None,
    month: int | None      = None,
    start_date: str | None = None,
    end_date: str | None   = None,
) -> tuple[date, date]:
    """把自然月或显式日期范围归一为闭区间。"""

    if start_date is not None or end_date is not None:
        return parse_day_range(start_date, end_date)

    if year is None or month is None:
        raise ValueError("year and month are required when start_date/end_date are not provided")
    return month_bounds(date(year, month, 1))


def _load_diary_days(db: Database, owner_id: str) -> set[date]:
    """只读取历史日记日期，避免为连续记录统计反序列化完整条目。"""

    rows = db.get_connection().execute(
        """
        SELECT DISTINCT diary_date
        FROM items
        WHERE owner_id = ? AND type = 'diary' AND deleted = 0 AND diary_date IS NOT NULL
        """,
        (owner_id,),
    )
    return {date.fromisoformat(row[0]) for row in rows}


def _entry_sort_key(item: DiaryItem) -> str:
    """优先按日记发生时间排序，没有填写时按创建时间。"""

    return item.entry_time or item.created_at


def _current_streak(days: set[date], today: date) -> int:
    """计算截至今天的连续天数；今天未写时允许从昨天延续。"""

    cursor = today if today in days else today - timedelta(days=1)
    streak = 0
    while cursor in days:
        streak += 1
        cursor -= timedelta(days=1)
    return streak


def _longest_streak(days: set[date]) -> int:
    """计算一组日期中的最长连续区间。"""

    longest               = 0
    current               = 0
    previous: date | None = None
    for current_day in sorted(days):
        current = current + 1 if previous and current_day - previous == timedelta(days=1) else 1
        longest  = max(longest, current)
        previous = current_day
    return longest


def _build_cadence(start: date, end: date, day_words: dict[str, int]) -> list[dict[str, Any]]:
    """按天补齐范围内的空位并汇总字数；同一个月内的横轴只写日号。"""

    same_month = start.year == end.year and start.month == end.month
    cadence    = []
    for offset in range((end - start).days + 1):
        current = start + timedelta(days=offset)
        date_key = current.isoformat()
        cadence.append(
            {
                "date" : date_key,
                "label": str(current.day) if same_month else f"{current.month}/{current.day}",
                "words": day_words.get(date_key, 0),
            }
        )
    return cadence


def build_diary_overview(
    db: Database,
    owner_id: str,
    year: int | None       = None,
    month: int | None      = None,
    start_date: str | None = None,
    end_date: str | None   = None,
    today: str | None      = None,
    summary_only: bool     = False,
) -> dict[str, Any]:
    """生成指定自然月或显式日期范围的日记概览。"""

    start, end = _resolve_period(year=year, month=month, start_date=start_date, end_date=end_date)
    today_day = resolve_today(db, owner_id, today)

    window_items: list[DiaryItem] = []
    if summary_only:
        content_rows = db.get_connection().execute(
            """SELECT diary_date, content FROM items WHERE owner_id=? AND type='diary'
               AND deleted=0 AND diary_date BETWEEN ? AND ?""",
            (owner_id, start.isoformat(), end.isoformat()),
        )
        entries = ((str(row[0]), str(row[1] or "")) for row in content_rows)
    else:
        queried_items = db.query_items_by_date_range(
            owner_id, ItemType.DIARY.value, "diary_date", start.isoformat(), end.isoformat()
        )
        window_items = sorted(
            (item for item in queried_items if isinstance(item, DiaryItem)),
            key     = _entry_sort_key,
            reverse = True,
        )
        entries = ((str(item.diary_date), item.content) for item in window_items)
    day_counts: Counter[str] = Counter()
    day_words : Counter[str] = Counter()
    for key, content in entries:
        day_counts[key] += 1
        day_words[key] += len(content.strip())
    period_days = {date.fromisoformat(key) for key in day_counts}
    entry_count, total_words = sum(day_counts.values()), sum(day_words.values())

    all_days              = _load_diary_days(db, owner_id)
    current_streak        = _current_streak(all_days, today_day)
    longest_streak        = _longest_streak(all_days)
    period_longest_streak = _longest_streak(period_days)
    total_days            = (end - start).days + 1
    active_days           = len(period_days)

    busiest_day = None
    if day_words:
        # 字数和篇数相同时选择较新的日期，保证结果稳定且更贴近近期回顾。
        busiest_date = max(day_words, key=lambda day: (day_words[day], day_counts.get(day, 0), day))
        busiest_day = {
            "date" : busiest_date,
            "words": day_words[busiest_date],
        }

    summary = {
        "entry_count"          : entry_count,
        "active_days"          : active_days,
        "average_length"       : round(total_words / entry_count, 1) if entry_count else 0,
        "fill_rate"            : active_days / total_days,
        "current_streak"       : current_streak,
        "longest_streak"       : longest_streak,
        "period_longest_streak": period_longest_streak,
        "total_words"          : total_words,
        "busiest_day"          : busiest_day,
    }
    if summary_only:
        return {"summary": summary}

    mood_counts    : Counter[str] = Counter()
    template_counts: Counter[str] = Counter()
    for item in window_items:
        mood = (item.mood or "").strip()
        if mood:
            mood_counts[mood] += 1

        template_id = (item.template_id or "").strip()
        if template_id:
            template_counts[template_id] += 1

    mood_breakdown = [
        {"mood": mood, "count": count, "share": count / len(window_items)}
        for mood, count in sorted(mood_counts.items(), key=lambda item: (-item[1], item[0]))
    ]
    template_usage = [
        {"template_id": template_id, "count": count}
        for template_id, count in sorted(
            template_counts.items(), key=lambda item: (-item[1], item[0])
        )
    ]
    recent_entries = [
        {
            "id"             : item.id,
            "title"          : item.title,
            "diary_date"     : item.diary_date,
            "entry_time"     : item.entry_time,
            "created_at"     : item.created_at,
            "updated_at"     : item.updated_at,
            "mood"           : item.mood,
            "content_preview": item.content.strip()[:80],
        }
        for item in window_items[:6]
    ]

    return {
        "summary"       : summary,
        "mood_breakdown": mood_breakdown,
        "cadence"       : _build_cadence(start, end, day_words),
        "template_usage": template_usage,
        "recent_entries": recent_entries,
    }
