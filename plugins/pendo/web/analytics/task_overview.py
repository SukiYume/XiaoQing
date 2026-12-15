"""为 Pendo Web 任务页和 Widget 生成最小任务概览。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from ...models.item import TaskItem
from ...services.db import Database
from ...utils.time_utils import TimezoneHelper
from ..utils import item_fields

JsonObject = dict[str, Any]

# “再往后一周”的天数：计划日在今天之后、不晚于今天加这么多天的任务算“接下来”。
_UP_NEXT_DAYS = 7

# 计划日优先、没有计划日用本地截止日；今天之前是逾期、今天起一周内是接下来。任务页的 tasks.js 和
# 统计页的 stats_overview 用同一规则分桶，几处必须保持一致。
_TASK_PLAN_KEY_SQL = "COALESCE(plan_date, pendo_local_date(deadline_at, :timezone))"

_TASK_PAYLOAD_FIELDS = (
    "id",
    "title",
    "content",
    "category",
    "priority",
    "plan_date",
    "deadline_at",
    "completed_at",
    "cancelled_at",
    "created_at",
    "version",
    "status",
)


def build_task_widget_overview(
    db: Database, owner_id: str, today_day: date, zone: ZoneInfo, *, limit: int
) -> JsonObject:
    """用有界 SQL 聚合生成 Widget 所需的待办计数和预览；``today_day`` 是用户时区 ``zone`` 的今天。"""

    today_key = today_day.isoformat()
    next_week_key = (today_day + timedelta(days=_UP_NEXT_DAYS)).isoformat()
    timezone_name = zone.key
    active_cte    = f"""
        WITH active AS (
          SELECT id, title, status, priority, deadline_at, created_at,
                 {_TASK_PLAN_KEY_SQL} AS plan_key
          FROM items
          WHERE owner_id = :owner_id AND type = 'task' AND deleted = 0 AND status = 'open'
        )
    """
    conn         = db.get_connection()
    active_count = conn.execute(
        active_cte + "SELECT COUNT(*) FROM active",
        {"owner_id": owner_id, "timezone": timezone_name},
    ).fetchone()[0]
    rows = conn.execute(
        active_cte
        + """
        SELECT title, plan_key
        FROM active
        ORDER BY
          CASE
            WHEN plan_key != '' AND plan_key <= :today THEN 0
            WHEN plan_key != '' AND plan_key <= :next_week THEN 1
            WHEN plan_key = '' THEN 2
            ELSE 3
          END,
          CASE WHEN plan_key != '' AND plan_key < :today THEN 0 ELSE 1 END,
          priority,
          COALESCE(NULLIF(plan_key, ''), '9999-12-31'),
          deadline_at NULLS LAST,
          created_at,
          id
        LIMIT :limit
        """,
        {
            "owner_id" : owner_id,
            "timezone" : timezone_name,
            "today"    : today_key,
            "next_week": next_week_key,
            "limit"    : limit,
        },
    ).fetchall()
    return {"active_count": active_count, "items": [dict(row) for row in rows]}


def build_task_overview(db: Database, owner_id: str) -> JsonObject:
    """返回任务页的全部任务；分桶、排序和计数都在页面里按筛选结果重算。"""

    tasks = cast(list[TaskItem], db.get_all_items(owner_id, filters={"type": "task"}))
    zone = TimezoneHelper.get_user_timezone(owner_id, db)
    return {"all_tasks": [item_fields(task, _TASK_PAYLOAD_FIELDS, zone) for task in tasks]}
