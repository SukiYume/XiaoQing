from __future__ import annotations

from datetime import datetime

import pytest

from plugins.pendo.services.db import Database
from tests.helpers.pendo_test_support import insert_item

try:
    from plugins.pendo.web.auth import generate_widget_token
except ModuleNotFoundError as exc:
    if exc.name != "jwt":
        raise
    pytest.skip("pendo web widget requires PyJWT", allow_module_level=True)
from plugins.pendo.web.api import widget as widget_api


def _seed_widget_data(db: Database, owner_id: str) -> None:
    """写入日程、待办、账目和笔记的小组件代表样本。"""

    for item in [
        {
            "id"        : "event_today",
            "owner_id"  : owner_id,
            "type"      : "event",
            "title"     : "今天会议",
            "start_time": "2026-03-25T10:00:00",
            "end_time"  : "2026-03-25T11:00:00",
            "location"  : "A1",
        },
        {
            "id"        : "event_tomorrow",
            "owner_id"  : owner_id,
            "type"      : "event",
            "title"     : "明天复盘",
            "start_time": "2026-03-26T14:00:00",
            "end_time"  : "2026-03-26T15:00:00",
            "location"  : "线上",
        },
        {
            "id"        : "event_later",
            "owner_id"  : owner_id,
            "type"      : "event",
            "title"     : "周末活动",
            "start_time": "2026-03-28T09:00:00",
            "end_time"  : "2026-03-28T10:30:00",
        },
        {
            "id"         : "task_focus",
            "owner_id"   : owner_id,
            "type"       : "task",
            "title"      : "处理周报",
            "status"     : "open",
            "priority"   : 1,
            "plan_date"  : "2026-03-25",
            "deadline_at": "2026-03-25T18:00:00",
            "created_at" : "2026-03-24T08:00:00",
            "updated_at" : "2026-03-25T08:30:00",
        },
        {
            "id"         : "task_next",
            "owner_id"   : owner_id,
            "type"       : "task",
            "title"      : "整理收据",
            "status"     : "open",
            "priority"   : 2,
            "plan_date"  : "2026-03-27",
            "deadline_at": "2026-03-27T18:00:00",
            "created_at" : "2026-03-24T08:00:00",
            "updated_at" : "2026-03-24T08:00:00",
        },
        {
            "id"              : "ledger_expense",
            "owner_id"        : owner_id,
            "type"            : "ledger",
            "title"           : "午饭",
            "amount"          : 35.5,
            "transaction_type": "expense",
            "ledger_category" : "餐饮",
            "ledger_date"     : "2026-03-20",
        },
        {
            "id"              : "ledger_income",
            "owner_id"        : owner_id,
            "type"            : "ledger",
            "title"           : "工资",
            "amount"          : 5000,
            "transaction_type": "income",
            "ledger_category" : "工资",
            "ledger_date"     : "2026-03-21",
        },
        {
            "id"        : "note_recent",
            "owner_id"  : owner_id,
            "type"      : "note",
            "title"     : "Radcliffe Wave 线索",
            "content"   : "整理近几天的观测想法和参考资料。",
            "category"  : "科研",
            "created_at": "2026-03-24T21:00:00",
            "updated_at": "2026-03-25T08:00:00",
            "tags"      : ["paper"],
        },
        {
            "id"        : "note_older",
            "owner_id"  : owner_id,
            "type"      : "note",
            "title"     : "SED 拆解",
            "content"   : "把滤光片组合和拟合过程记一下。",
            "category"  : "科研",
            "created_at": "2026-03-20T21:00:00",
            "updated_at": "2026-03-21T08:00:00",
        },
    ]:
        db.insert_item(item)


def _headers(token: str) -> dict[str, str]:
    """生成 Bearer 认证头。"""

    return {"Authorization": f"Bearer {token}"}


def test_widget_summary_returns_agenda_and_task_panel(client, db):
    """任务板块同时返回三十天议程与聚焦待办。"""

    owner_id = "u-widget"
    _seed_widget_data(db, owner_id)
    token = generate_widget_token(owner_id, db=db)

    res = client.get(
        "/api/widget/summary",
        params  = {"section": "tasks", "now": "2026-03-25T09:30:00"},
        headers = _headers(token),
    )

    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True

    data = body["data"]
    assert data["section"] == "tasks"
    assert data["section_requested"] == "tasks"
    assert data["agenda"]["today_count"] == 1
    assert data["agenda"]["tomorrow_count"] == 1
    assert [item["title"] for item in data["agenda"]["items"]] == [
        "今天会议",
        "明天复盘",
        "周末活动",
    ]
    assert data["panel"]["title"] == "待办"
    assert data["panel"]["summary"]["primary"] == "2 项待办"
    assert "今日聚焦" in data["panel"]["summary"]["secondary"]
    assert [item["title"] for item in data["panel"]["items"][:2]] == ["处理周报", "整理收据"]
    assert data["links"]["events"] == "#/events"
    assert data["links"]["tasks"] == "#/tasks"


def test_widget_calendar_sync_returns_gap_and_full_unbounded_item_list(client, db):
    """日历同步窗口包含两次运行间的历史缺口，且不受五条摘要上限约束。"""

    owner_id = "u-widget-calendar-gap"
    for index, day in enumerate(
        ["2026-08-01", "2026-08-03", "2026-08-05", "2026-08-07", "2026-08-09", "2026-08-11"],
        start=1,
    ):
        insert_item(
            db,
            owner_id,
            "event",
            f"补齐日程 {index}",
            id         = f"calendar-gap-{index}",
            start_time = f"{day}T10:00:00",
            end_time   = f"{day}T11:00:00",
        )
    insert_item(
        db, owner_id, "event", "窗口外日程", id="calendar-outside", start_time="2026-09-16T10:00:00"
    )
    insert_item(
        db,
        "u-widget-calendar-other",
        "event",
        "其他用户日程",
        id         = "calendar-other-owner",
        start_time = "2026-08-05T12:00:00",
    )

    response = client.get(
        "/api/widget/calendar",
        params={"start_date": "2026-07-31", "end_date": "2026-09-14"},
        headers=_headers(generate_widget_token(owner_id, db=db)),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["start_date"] == "2026-07-31"
    assert data["end_date"] == "2026-09-14"
    assert [item["title"] for item in data["items"]] == [
        f"补齐日程 {index}" for index in range(1, 7)
    ]
    assert [item["id"] for item in data["items"]] == [
        f"calendar-gap-{index}" for index in range(1, 7)
    ]


@pytest.mark.parametrize(
    ("timezone", "day", "hours"),
    [
        ("Asia/Shanghai", "2030-03-10", 24),
        ("America/Los_Angeles", "2030-03-10", 23),
        ("America/Los_Angeles", "2030-11-03", 25),
    ],
)
def test_calendar_response_supplies_absolute_account_timezone_window(
    client, db, timezone, day, hours
):
    """返回用户本地自然日的绝对边界，覆盖夏令时两种切换。"""
    owner = "calendar-window-timezone"
    db.update_user_settings(owner, {"timezone": timezone})
    response = client.get(
        "/api/widget/calendar",
        params={"start_date": day, "end_date": day},
        headers=_headers(generate_widget_token(owner, db=db)),
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["timezone"] == timezone
    start = datetime.fromisoformat(data["window_start"])
    end   = datetime.fromisoformat(data["window_end"])
    assert start.date().isoformat() == day
    assert start.hour == end.hour == 0
    assert (end - start).total_seconds() == hours * 3600


def test_widget_calendar_sync_uses_item_identity_instead_of_title_and_time(client, db):
    """同名同刻条目全部返回，同一跨天条目只返回一次。"""

    owner_id = "u-widget-calendar-identity"
    for event_id, location in (("same-time-a", "A 楼"), ("same-time-b", "B 楼")):
        insert_item(
            db,
            owner_id,
            "event",
            "同步会议",
            id         = event_id,
            start_time = "2026-08-10T10:00:00",
            end_time   = "2026-08-10T11:00:00",
            location   = location,
        )
    insert_item(
        db,
        owner_id,
        "event",
        "跨天出差",
        id         = "cross-day",
        start_time = "2026-08-11T10:00:00",
        end_time   = "2026-08-13T18:00:00",
    )

    response = client.get(
        "/api/widget/calendar",
        params={"start_date": "2026-08-10", "end_date": "2026-08-13"},
        headers=_headers(generate_widget_token(owner_id, db=db)),
    )

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert [(item["id"], item["location"]) for item in items] == [
        ("same-time-a", "A 楼"),
        ("same-time-b", "B 楼"),
        ("cross-day", ""),
    ]


@pytest.mark.parametrize(
    ("start_date", "end_date"),
    [
        ("not-a-date", "2026-09-14"),
        ("2026-07-31", "2026-02-30"),
        ("2026-09-14", "2026-07-31"),
        ("0001-01-01", "9999-12-31"),
    ],
)
def test_widget_calendar_sync_rejects_invalid_ranges(client, db, start_date: str, end_date: str):
    response = client.get(
        "/api/widget/calendar",
        params={"start_date": start_date, "end_date": end_date},
        headers=_headers(generate_widget_token("u-widget-calendar-invalid", db=db)),
    )

    assert response.status_code == 422


def test_widget_all_section_includes_every_panel_and_overdue_summary(db):
    """全量模式一次返回三个板块，并在待办副摘要中显示逾期数。"""

    owner_id = "u-widget-all"
    _seed_widget_data(db, owner_id)
    insert_item(
        db, owner_id, "task", "逾期任务", id="task-overdue", status="open", plan_date="2026-03-24"
    )

    data = widget_api.build_widget_summary(db, owner_id, section="all", now="2026-03-25T09:30:00")

    assert data["section"] == "all"
    assert list(data["panels"]) == ["tasks", "ledger", "notes"]
    assert "1 项逾期" in data["panels"]["tasks"]["summary"]["secondary"]


def test_widget_summary_supports_ledger_notes_and_auto_sections(client, db):
    """财务、笔记和按小时轮换的自动板块都保持公开响应形状。"""

    owner_id = "u-widget-sections"
    _seed_widget_data(db, owner_id)
    token = generate_widget_token(owner_id, db=db)

    ledger_res = client.get(
        "/api/widget/summary",
        params  = {"section": "ledger", "now": "2026-03-25T09:30:00"},
        headers = _headers(token),
    )
    notes_res = client.get(
        "/api/widget/summary",
        params  = {"section": "notes", "now": "2026-03-25T11:30:00"},
        headers = _headers(token),
    )
    auto_res = client.get(
        "/api/widget/summary",
        params  = {"section": "auto", "now": "2026-03-25T11:30:00"},
        headers = _headers(token),
    )

    ledger_data = ledger_res.json()["data"]
    notes_data  = notes_res.json()["data"]
    auto_data   = auto_res.json()["data"]

    assert ledger_data["section"] == "ledger"
    assert ledger_data["panel"]["title"] == "财务"
    assert ledger_data["panel"]["items"][0]["title"] == "午饭"
    assert ledger_data["panel"]["items"][0]["amount_text"] == "-¥36"

    assert notes_data["section"] == "notes"
    assert notes_data["panel"]["title"] == "笔记"
    assert notes_data["panel"]["items"][0]["title"] == "Radcliffe Wave 线索"
    assert "观测想法" in notes_data["panel"]["items"][0]["preview"]

    assert auto_data["section_requested"] == "auto"
    assert auto_data["section"] == "notes"
    assert auto_data["panel"]["title"] == "笔记"


@pytest.mark.parametrize(
    "params",
    [{"section": "unknown"}, {"section": "x" * 17}, {"now": "not-a-time"}, {"now": "2" * 65}],
)
def test_widget_endpoint_rejects_invalid_or_oversized_query_values(
    client, db, params: dict[str, str]
):
    """板块和时间查询在数据库工作前以 422 关闭失败。"""

    response = client.get(
        "/api/widget/summary",
        params=params,
        headers=_headers(generate_widget_token("u-widget-invalid-query", db=db)),
    )

    assert response.status_code == 422


def test_widget_ledger_panel_marks_transfer_transactions(db):
    """转账条目使用中性箭头，不伪装成收入或支出。"""

    owner_id = "u-widget-transfer"
    _seed_widget_data(db, owner_id)
    insert_item(
        db,
        owner_id,
        "ledger",
        "转到储蓄卡",
        id                   = "ledger_transfer",
        amount               = 1200,
        transaction_type     = "transfer",
        ledger_category      = "转账",
        ledger_date          = "2026-03-22",
        account_name         = "现金",
        counter_account_name = "储蓄卡",
    )

    data = widget_api.build_widget_summary(
        db, owner_id, section="ledger", now="2026-03-25T09:30:00"
    )
    transfer = next(item for item in data["panel"]["items"] if item["title"] == "转到储蓄卡")

    assert transfer["transaction_type"] == "transfer"
    assert transfer["amount_text"] == "↔ ¥1200"


def test_widget_token_is_limited_to_widget_endpoint(client, db):
    """小组件 token 只能访问小组件端点。"""

    owner_id = "u-widget-locked"
    _seed_widget_data(db, owner_id)
    token = generate_widget_token(owner_id, db=db)

    widget_res = client.get(
        "/api/widget/summary",
        params  = {"section": "tasks", "now": "2026-03-25T09:30:00"},
        headers = _headers(token),
    )
    dashboard_res = client.get("/api/dashboard", headers=_headers(token))

    assert widget_res.status_code == 200
    assert dashboard_res.status_code == 403
    assert "Widget token" in dashboard_res.json()["message"]


def test_revoked_widget_token_is_rejected_by_http_dependency(client, db):
    token = generate_widget_token("u-widget-revoked", db=db)
    assert db.revoke_widget_tokens("u-widget-revoked") == 1

    response = client.get("/api/widget/summary", headers=_headers(token))

    assert response.status_code == 401
    assert "revoked" in response.json()["message"]


def test_widget_endpoint_rejects_missing_auth(client):
    """未认证请求不能读取小组件数据。"""

    res = client.get("/api/widget/summary")

    assert res.status_code == 401
    assert "Missing web session" in res.json()["message"]
