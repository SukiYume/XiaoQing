"""为 Pendo Web 任务页和 Widget 生成最小任务概览。"""

from __future__ import annotations

from datetime import date, timedelta, tzinfo
from typing import Any, cast

from ...models.item import TaskItem, TaskStatus
from ...services.db import Database
from ...utils.time_utils import TimezoneHelper
from ..utils import resolve_today

JsonObject = dict[str, Any]

# “再往后一周”的天数：计划日在今天之后、不晚于今天加这么多天的任务算“接下来”。
_UP_NEXT_DAYS = 7

# 下面的 SQL 片段（Widget 的有界聚合）与 ``_plan_key``、``build_task_overview`` 里的 Python 规则
# （任务页的全量分桶）必须保持一致：计划日优先、没有计划日用本地截止日；今天之前是逾期、
# 今天起一周内是接下来。
_TASK_PLAN_KEY_SQL = "COALESCE(plan_date, pendo_local_date(deadline_at, :timezone))"

_TASK_PAYLOAD_FIELDS = (
    "id",
    "display_id",
    "title",
    "content",
    "category",
    "priority",
    "plan_date",
    "deadline_at",
    "completed_at",
    "cancelled_at",
    "created_at",
    "updated_at",
    "version",
)


def _task_payload(task: TaskItem) -> JsonObject:
    """只公开任务页规范化器消费的字段。"""

    return {
        **{field: getattr(task, field) for field in _TASK_PAYLOAD_FIELDS},
        "status": task.status.value,
    }


def _plan_key(task: TaskItem, user_timezone: tzinfo) -> str:
    """任务分桶用的日期：计划日优先，没有时取本地截止日，都没有是空串。"""

    if task.plan_date:
        return task.plan_date
    if task.deadline_at:
        return TimezoneHelper.parse(task.deadline_at, user_timezone).date().isoformat()
    return ""


def build_task_widget_overview(
    db: Database, owner_id: str, today_day: date, *, limit: int
) -> JsonObject:
    """用有界 SQL 聚合生成 Widget 所需的待办计数和预览。"""

    today_key = today_day.isoformat()
    next_week_key = (today_day + timedelta(days=_UP_NEXT_DAYS)).isoformat()
    timezone_name = TimezoneHelper.get_user_timezone(owner_id, db).key
    active_cte    = f"""
        WITH active AS (
          SELECT id, title, status, priority, deadline_at, created_at,
                 {_TASK_PLAN_KEY_SQL} AS plan_key
          FROM items
          WHERE owner_id = :owner_id AND type = 'task' AND deleted = 0 AND status = 'open'
        )
    """
    conn        = db.get_connection()
    summary_row = conn.execute(
        active_cte
        + """
        SELECT COUNT(*) AS active_count,
               COALESCE(SUM(CASE WHEN plan_key != '' AND plan_key <= :today THEN 1 ELSE 0 END), 0)
                  AS focus_count,
               COALESCE(SUM(CASE WHEN plan_key != '' AND plan_key < :today THEN 1 ELSE 0 END), 0)
                  AS overdue_count
        FROM active
        """,
        {"owner_id": owner_id, "timezone": timezone_name, "today": today_key},
    ).fetchone()
    rows = conn.execute(
        active_cte
        + """
        SELECT title, status, plan_key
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
    return {
        "summary": dict(summary_row),
        "items"  : [dict(row) for row in rows],
    }


def build_task_overview(db: Database, owner_id: str, today: str | None = None) -> JsonObject:
    """生成任务页所需的全量任务，以及逾期、聚焦、接下来、更晚和未排期的分组。"""

    today_day = resolve_today(db, owner_id, today)
    today_key = today_day.isoformat()
    next_week_key = (today_day + timedelta(days=_UP_NEXT_DAYS)).isoformat()
    zone  = TimezoneHelper.get_user_timezone(owner_id, db)
    tasks = cast(
        list[TaskItem], db.get_all_items(owner_id, filters={"type": "task"}, page_size=500)
    )
    plan_keys = {task.id: _plan_key(task, zone) for task in tasks}
    # 按优先级、计划日、截止时间和创建时间排序；存储时间是 UTC 文本，可以直接比较。
    active = sorted(
        (task for task in tasks if task.status is TaskStatus.OPEN),
        key=lambda task: (
            task.priority,
            plan_keys[task.id] or "9999-12-31",
            task.deadline_at or "9999",
            task.created_at,
        ),
    )

    overdue_tasks: list[TaskItem] = []
    today_tasks  : list[TaskItem] = []
    up_next_tasks: list[TaskItem] = []
    later_tasks  : list[TaskItem] = []
    backlog_tasks: list[TaskItem] = []
    for task in active:
        plan_key = plan_keys[task.id]
        if not plan_key:
            backlog_tasks.append(task)
        elif plan_key < today_key:
            overdue_tasks.append(task)
        elif plan_key == today_key:
            today_tasks.append(task)
        elif plan_key <= next_week_key:
            up_next_tasks.append(task)
        else:
            later_tasks.append(task)
    # 聚焦列表先展示逾期，再展示今天事项。
    focus_tasks = overdue_tasks + today_tasks
    return {
        "summary": {
            "active_count" : len(active),
            "focus_count"  : len(focus_tasks),
            "overdue_count": len(overdue_tasks),
        },
        "focus_tasks"  : [_task_payload(task) for task in focus_tasks],
        "up_next_tasks": [_task_payload(task) for task in up_next_tasks[:8]],
        "later_tasks"  : [_task_payload(task) for task in later_tasks[:8]],
        "backlog_tasks": [_task_payload(task) for task in backlog_tasks[:8]],
        "all_tasks"    : [_task_payload(task) for task in tasks],
    }
