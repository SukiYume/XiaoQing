"""为 Pendo Web 笔记页和 Widget 生成新增趋势与分类概览。"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import Any

from ...services.db import Database
from ...utils.time_utils import TimezoneHelper
from ..utils import (
    BucketGranularity,
    bucket_key,
    bucket_slots,
    clean_optional_text,
    parse_day_range,
    resolve_today,
)

JsonObject = dict[str, Any]

_NOTE_CREATED_DAY_SQL = "pendo_local_date(i.created_at, :timezone)"
# “近 7 天新增”含参照日，窗口从 :week_start 到 :week_end，调用方传入这两个参数。
_NOTE_WEEK_NEW_COUNT_SQL = f"""COALESCE(SUM(CASE WHEN {_NOTE_CREATED_DAY_SQL} BETWEEN :week_start AND :week_end
                                 THEN 1 ELSE 0 END), 0) AS week_new_count"""
_WEEK_NEW_WINDOW_DAYS = 7


def _bucket_granularity(start: date, end: date) -> BucketGranularity:
    """按闭区间的天数选趋势图粒度：7 天及以内按日，8 到 62 天按周，更长按月，跨年按年。"""

    if start.year != end.year:
        return "year"
    days = (end - start).days + 1
    if days > 62:
        return "month"
    return "week" if days > 7 else "day"


def _build_cadence(
    counter: Counter[str], start_day: date, end_day: date, granularity: BucketGranularity
) -> list[JsonObject]:
    """把数据库返回的创建日计数合并到完整轴槽。"""

    return [
        {"label": label, "count": counter.get(key, 0)}
        for key, label in bucket_slots(start_day, end_day, granularity)
    ]


def _note_where(
    owner_id: str, start: date, last: date, category: str | None, tag_query: str
) -> tuple[str, dict[str, Any]]:
    """生成 overview 各条聚合查询共用的笔记过滤条件：``start`` 到 ``last`` 之间新建的笔记。"""

    where = [
        "i.owner_id = :owner_id",
        "i.type = 'note'",
        "i.deleted = 0",
        f"{_NOTE_CREATED_DAY_SQL} BETWEEN :range_start AND :range_end",
    ]
    params: dict[str, Any] = {
        "owner_id"   : owner_id,
        "range_start": start.isoformat(),
        "range_end"  : last.isoformat(),
    }
    if category is not None:
        where.append("i.category = :category")
        params["category"] = category
    if tag_query:
        where.append(
            """
            EXISTS (
              SELECT 1 FROM json_each(i.tags) AS requested_tag
              WHERE pendo_casefold(TRIM(CAST(requested_tag.value AS TEXT))) = :tag_query
            )
            """
        )
        params["tag_query"] = tag_query
    return " AND ".join(where), params


def build_notes_overview(
    db: Database,
    owner_id: str,
    start_date: str,
    end_date: str,
    category: str | None = None,
    tags: str | None     = None,
) -> JsonObject:
    """生成指定范围内的笔记数量、分类、标签和趋势。

    范围含今天时只统计到今天，“近 7 天新增”也以这一天为参照；否则统计到范围末日。
    """

    start, end = parse_day_range(start_date, end_date)
    today       = resolve_today(db, owner_id)
    last        = today if start <= today <= end else end
    granularity = _bucket_granularity(start, end)
    tag_query   = (tags or "").strip().casefold()
    where, params = _note_where(owner_id, start, last, clean_optional_text(category), tag_query)
    params["timezone"] = TimezoneHelper.get_user_timezone(owner_id, db).key
    week_start = last - timedelta(days=_WEEK_NEW_WINDOW_DAYS - 1)
    conn    = db.get_connection()
    summary = conn.execute(
        f"""
        SELECT COUNT(*) AS total_count,
               COALESCE(SUM(LENGTH(TRIM(COALESCE(i.content, '')))), 0) AS total_length,
               COALESCE(SUM(CASE WHEN json_array_length(i.tags) > 0
                                 THEN 1 ELSE 0 END), 0) AS tagged_count,
               {_NOTE_WEEK_NEW_COUNT_SQL}
        FROM items AS i
        WHERE {where}
        """,
        {
            **params,
            "week_start": week_start.isoformat(),
            "week_end"  : last.isoformat(),
        },
    ).fetchone()
    total_count  = summary["total_count"]
    total_length = summary["total_length"]
    tagged_count = summary["tagged_count"]

    summary_data = {
        "total_count"   : total_count,
        "week_new_count": summary["week_new_count"],
        "average_length": round(total_length / total_count, 1) if total_count else 0,
        "tagged_rate"   : round(tagged_count / total_count, 4) if total_count else 0,
    }

    category_rows = conn.execute(
        f"""
        SELECT i.category, COUNT(*) AS item_count
        FROM items AS i
        WHERE {where}
        GROUP BY i.category
        ORDER BY item_count DESC, i.category
        LIMIT 6
        """,
        params,
    ).fetchall()
    categories = [
        {
            "category": str(row["category"]),
            "count"   : int(row["item_count"]),
            "share"   : int(row["item_count"]) / total_count if total_count else 0,
        }
        for row in category_rows
    ]

    tag_rows = conn.execute(
        f"""
        SELECT MIN(TRIM(CAST(note_tag.value AS TEXT))) AS tag_label,
               COUNT(DISTINCT i.id) AS item_count
        FROM items AS i
        JOIN json_each(i.tags) AS note_tag
        WHERE {where}
          AND note_tag.type IN ('text', 'integer', 'real')
          AND TRIM(CAST(note_tag.value AS TEXT)) != ''
        GROUP BY pendo_casefold(TRIM(CAST(note_tag.value AS TEXT)))
        ORDER BY item_count DESC, pendo_casefold(tag_label)
        LIMIT 8
        """,
        params,
    ).fetchall()
    hot_tags = [{"tag": str(row["tag_label"]), "count": int(row["item_count"])} for row in tag_rows]

    cadence_rows = conn.execute(
        f"""
        SELECT {_NOTE_CREATED_DAY_SQL} AS created_day, COUNT(*) AS item_count
        FROM items AS i
        WHERE {where}
        GROUP BY created_day
        """,
        params,
    ).fetchall()
    cadence_counter: Counter[str] = Counter()
    for row in cadence_rows:
        created_day = date.fromisoformat(row["created_day"])
        cadence_counter[bucket_key(created_day, granularity)] += row["item_count"]

    cadence        = _build_cadence(cadence_counter, start, last, granularity)
    all_categories = [
        str(row["category"])
        for row in conn.execute(
            """
            SELECT DISTINCT category FROM items
            WHERE owner_id = ? AND type = 'note' AND deleted = 0
            ORDER BY category
            """,
            (owner_id,),
        ).fetchall()
    ]

    return {
        "summary"            : summary_data,
        "categories"         : categories,
        "hot_tags"           : hot_tags,
        "cadence"            : cadence,
        "cadence_granularity": granularity,
        "all_categories"     : all_categories,
    }


def build_notes_widget_overview(db: Database, owner_id: str, *, limit: int) -> JsonObject:
    """用计数与有界预览生成 Widget 笔记摘要。"""

    conn        = db.get_connection()
    total_count = conn.execute(
        "SELECT COUNT(*) FROM items WHERE owner_id = ? AND type = 'note' AND deleted = 0",
        (owner_id,),
    ).fetchone()[0]
    recent_notes = conn.execute(
        """
        SELECT i.title
        FROM items AS i
        WHERE i.owner_id = ? AND i.type = 'note' AND i.deleted = 0
        ORDER BY i.updated_at DESC, i.id DESC
        LIMIT ?
        """,
        (owner_id, limit),
    ).fetchall()
    return {"total_count": total_count, "recent_notes": [dict(row) for row in recent_notes]}
