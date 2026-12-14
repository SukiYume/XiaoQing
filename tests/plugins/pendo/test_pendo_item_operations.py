"""聊天命令和网页接口写入条目时用同一套默认值和联动规则。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from plugins.pendo.web.auth import issue_login_code
from tests.helpers.pendo_test_support import freeze_pendo_reminder_clock

OWNER = "qq:1001"
MOMENT = datetime(2031, 6, 20, 21, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
EVENT = {
    "title"     : "组会",
    "location"  : "302",
    "start_time": "2031-06-23T15:00",
    "end_time"  : "2031-06-23T16:00",
}


@pytest.fixture
def entries(db, client, pendo_chat, monkeypatch):
    """同一个人从聊天和从网页操作；``rows`` 是他的全部条目，按写入先后。"""

    freeze_pendo_reminder_clock(monkeypatch, MOMENT)
    db.update_user_settings(OWNER, {"default_category": "工作"})
    code = issue_login_code(OWNER, db=db)
    session = client.post("/api/auth/exchange", json={"code": code}).json()["data"]
    headers = {"X-CSRF-Token": session["csrf_token"]}
    send, _ = pendo_chat

    def web(method, path, body=None):
        response = client.request(method, f"/api{path}", json=body, headers=headers)
        assert response.is_success, response.text
        return response.json()["data"]

    def rows():
        found = db.get_connection().execute("SELECT * FROM items ORDER BY rowid").fetchall()
        return [
            {key: value for key, value in dict(row).items() if key not in {"id", "updated_at"}}
            for row in found
        ]

    return send, web, rows


@pytest.mark.parametrize(
    ("command", "body"),
    [
        (
            "todo add 交报告 p:2 cat:学习",
            {"type": "task", "title": "交报告", "priority": 2, "category": "学习"},
        ),
        ("todo add 以后再说 plan:none", {"type": "task", "title": "以后再说", "plan_date": None}),
        (
            "note add 望远镜的焦距是 400mm #设备",
            {"type": "note", "content": "望远镜的焦距是 400mm", "tags": ["设备"]},
        ),
        (
            "diary add 今天特别开心，考试通过了",
            {"type": "diary", "content": "今天特别开心，考试通过了", "mood": ""},
        ),
        (
            "ledger quick 12.5 午饭 cat:餐饮",
            {"type": "ledger", "title": "午饭", "amount": 12.5, "ledger_category": "餐饮"},
        ),
        (
            "event record "
            + json.dumps({"kind": "single", "content": "组会", **EVENT}, ensure_ascii=False),
            {"type": "event", "content": "组会", **EVENT},
        ),
    ],
    ids=["task", "unscheduled-task", "note", "diary", "ledger", "event"],
)
async def test_chat_and_web_create_the_same_item(entries, command, body):
    send, web, rows = entries
    await send(command)
    web("POST", "/items", body)
    from_chat, from_web = rows()
    assert from_chat == from_web


async def test_late_evening_task_is_planned_for_tomorrow_and_the_form_shows_it(entries):
    send, web, rows = entries
    await send("todo add 交报告")
    tomorrow = f"{MOMENT + timedelta(days=1):%Y-%m-%d}"
    assert rows()[0]["plan_date"] == tomorrow
    assert web("GET", "/items/defaults") == {"plan_date": tomorrow, "category": "工作"}


async def test_moving_an_event_keeps_its_length_from_both_entries(entries, db):
    send, web, rows = entries
    for _ in range(2):
        web("POST", "/items", {"type": "event", **EVENT})
    first, second = (row["id"] for row in db.get_connection().execute("SELECT id FROM items"))
    assert "结束" in await send(f"event edit {first} 时间改为 2031-06-23 17:00")
    web("PUT", f"/items/{second}", {"start_time": "2031-06-23T17:00"})
    from_chat, from_web = rows()
    assert from_chat == from_web
    assert from_chat["end_time"] == "2031-06-23T10:00:00+00:00"


async def test_finishing_a_task_in_chat_can_be_undone(entries, db):
    send, _web, rows = entries
    await send("todo add 交报告")
    task = db.get_connection().execute("SELECT id FROM items").fetchone()[0]
    await send(f"todo done {task}")
    assert rows()[0]["status"] == "done" and rows()[0]["completed_at"]
    assert "已撤销" in await send("undo")
    assert (rows()[0]["status"], rows()[0]["completed_at"]) == ("open", None)


async def test_note_with_a_deleted_reference_still_accepts_new_ones(entries, db):
    send, web, _rows = entries
    first, second, note = (
        web("POST", "/items", {"type": "note", "content": text})["id"]
        for text in ("要删掉的", "新的参考", "正文")
    )
    web("PUT", f"/items/{note}", {"related_items": [first]})
    web("DELETE", f"/items/{first}")
    assert "已关联" in await send(f"note link {note} {second}")
    assert db.get_item(note, OWNER).related_items == [first, second]
