"""撤销、审计与集合标题。"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from plugins.pendo.handlers.event import EventHandler
from plugins.pendo.handlers.note import NoteHandler
from plugins.pendo.handlers.task import TaskHandler
from plugins.pendo.utils import time_utils
from tests.helpers.pendo_test_support import (
    freeze_pendo_clock,
    insert_item,
    log_operation,
)


def test_undo_edit_marks_source_and_appends_audit_record(db):
    owner_id = "u-undo-edit-audit"
    item_id  = "note-undo-edit-audit"
    insert_item(db, owner_id, "note", "旧标题", id=item_id, content="正文")
    assert db.update_item(
        item_id,
        {"title": "新标题"},
        owner_id,
        item_type     = "note",
        operation_log = {
            "user_id"  : owner_id,
            "action"   : "edit_note",
            "item_type": "note",
            "item_id"  : item_id,
            "details"  : {"old_values": {"title": "旧标题"}},
        },
    )

    result = db.undo_edit(owner_id)

    assert result["status"] == "success"
    assert db.get_item(item_id, owner_id).title == "旧标题"
    rows = (
        db.get_connection()
        .execute(
            """
        SELECT id, action, undone_at, undo_log_id, details
        FROM operation_logs WHERE user_id = ? ORDER BY id
        """,
            (owner_id,),
        )
        .fetchall()
    )
    assert [row["action"] for row in rows] == ["edit_note", "undo_edit_note"]
    assert rows[0]["undone_at"] is not None
    assert rows[0]["undo_log_id"] == rows[1]["id"]
    undo_details = json.loads(rows[1]["details"])
    assert undo_details["source_log_ids"] == [rows[0]["id"]]
    assert undo_details["restored_item_ids"] == [item_id]
    assert db.undo_edit(owner_id)["status"] == "error"


@pytest.mark.parametrize(
    "kind,fields",
    [
        ("event", {"start_time": "2030-01-01T09:00:00"}),
        ("task", {"plan_date": "2030-01-01"}),
        ("note", {"content": "正文"}),
        ("diary", {"diary_date": "2030-01-01", "content": "日记"}),
        (
            "ledger",
            {
                "amount"          : 1,
                "amount_cents"    : 100,
                "transaction_type": "expense",
                "ledger_date"     : "2030-01-01",
                "ledger_category" : "餐饮",
            },
        ),
    ],
)
def test_cross_client_edits_undo_in_order_with_versions(db, kind, fields):
    from plugins.pendo.web.api.items import ItemUpdate, update_item

    owner, item_id = "undo-chain", f"undo-{kind}"
    db.insert_item({"id": item_id, "owner_id": owner, "type": kind, "title": "原始", **fields})
    db.update_item(
        item_id,
        {"title": "聊天修改"},
        owner,
        operation_log={"user_id": owner, "action": f"edit_{kind}", "item_type": kind},
    )
    update_item(item_id, ItemUpdate(title="Web 修改", version=1), owner, db)
    assert db.undo_edit(owner)["status"] == "success"
    assert db.get_item(item_id, owner).title == "聊天修改"
    assert db.undo_edit(owner)["status"] == "success"
    assert db.get_item(item_id, owner).title == "原始"
    assert db.get_item(item_id, owner).version == 4


def test_undo_preserves_a_later_write_without_an_edit_log(db):
    owner, item_id = "undo-protected", "note-protected"
    insert_item(db, owner, "note", "原始", id=item_id)
    db.update_item(
        item_id,
        {"title": "聊天修改"},
        owner,
        operation_log={"user_id": owner, "action": "edit_note", "item_type": "note"},
    )
    db.update_item(item_id, {"title": "导入后的最新内容"}, owner)
    assert db.undo_edit(owner)["status"] == "error"
    assert db.get_item(item_id, owner).title == "导入后的最新内容"


def test_latest_undoable_operation_uses_log_id_for_same_second(db, monkeypatch):
    freeze_pendo_clock(monkeypatch, datetime(2030, 1, 1, tzinfo=UTC), time_utils)
    log_operation(db, "edit-last", "delete", "event", "event-a")
    log_operation(db, "edit-last", "edit_note", "note", "note-a")
    log_operation(db, "delete-last", "edit_note", "note", "note-b")
    log_operation(db, "delete-last", "delete", "event", "event-b")

    assert db.get_latest_undoable_operation("edit-last")["type"] == "edit"
    assert db.get_latest_undoable_operation("delete-last")["type"] == "delete"


async def test_rrule_generation_stops_iterating_at_the_configured_bound(db):
    """无界重复规则只生成配置上限内的实例。"""
    from plugins.pendo.config import PendoConfig

    owner_id = "u-rrule-bound"
    handler  = EventHandler(db, SimpleNamespace(), SimpleNamespace())

    result = await handler.create_event(
        owner_id,
        {"title": "无界重复", "start_time": "2030-01-02T09:00:00", "rrule": "FREQ=DAILY"},
        allow_conflict=True,
    )

    assert result["status"] == "success"
    assert len(db.get_all_items(owner_id, {"type": "event"})) == PendoConfig.EVENT_MAX_RRULE_COUNT


@pytest.mark.parametrize(("kind", "category"), [("task", "工作"), ("note", "知识")])
def test_undo_delete_restores_owner_category_batch_and_audit(db, kind, category):
    owner = "u-undo-batch"
    for item_id, user in (("first", owner), ("next", owner), ("unrelated", "other")):
        insert_item(
            db, user, kind, f"标题-{item_id}", id=item_id, category=category, content="正文"
        )

    delete = TaskHandler(db).delete_task if kind == "task" else NoteHandler(db).delete_note
    result = asyncio.run(delete(owner, f"cat:{category}"))
    assert result["status"] == "success"
    assert all(db.get_item(key, owner) is None for key in ("first", "next"))
    assert db.get_item("unrelated", "other").title == "标题-unrelated"

    restored = db.undo_delete(owner)
    assert restored["status"] == "success" and restored["affected"] == 2
    assert [db.get_item(key, owner).title for key in ("first", "next")] == [
        "标题-first",
        "标题-next",
    ]
    logs = (
        db.get_connection()
        .execute(
            "SELECT id, action, undone_at, undo_log_id FROM operation_logs WHERE user_id=? ORDER BY id",
            (owner,),
        )
        .fetchall()
    )
    assert [row["action"] for row in logs] == [
        f"delete_{kind}",
        f"delete_{kind}",
        f"undo_delete_{kind}",
    ]
    assert all(row["undone_at"] and row["undo_log_id"] == logs[-1]["id"] for row in logs[:2])
    assert db.undo_delete(owner)["status"] == "error"


def test_undo_delete_restores_event_collection_and_children_from_log(db):
    owner_id = "u-undo-collection"

    db.create_event_collection(
        {
            "id"        : "coll-undo",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "项目发布",
            "category"  : "项目",
            "start_time": "2030-05-01T10:00:00",
            "end_time"  : "2030-05-02T18:00:00",
            "created_at": "2026-04-30T09:00:00",
            "updated_at": "2026-04-30T09:00:00",
        }
    )
    for item_id, index, title, start_time in (
        ("coll-undo_m01", 1, "提审", "2030-05-01T10:00:00"),
        ("coll-undo_m02", 2, "上线", "2030-05-02T18:00:00"),
    ):
        insert_item(
            db,
            owner_id,
            "event",
            title,
            id                    = item_id,
            category              = "项目",
            start_time            = start_time,
            event_role            = "multi_node_child",
            event_collection_id   = "coll-undo",
            event_collection_kind = "multi_node",
            event_index           = index,
            created_at            = "2026-04-30T09:00:00",
            updated_at            = "2026-04-30T09:00:00",
        )

    assert db.delete_event_collection("coll-undo", owner_id) is True
    assert db.get_event_collection("coll-undo", owner_id) is None
    assert db.get_item("coll-undo_m01", owner_id) is None

    restored = db.undo_delete(owner_id)
    assert restored["status"] == "success"
    assert restored["collection_id"] == "coll-undo"
    assert db.get_event_collection("coll-undo", owner_id)["title"] == "项目发布"
    assert db.get_item("coll-undo_m01", owner_id).title == "提审"
    assert db.get_item("coll-undo_m02", owner_id).title == "上线"


async def test_event_and_reminder_lists_show_the_matching_collection_titles(db):
    owner = "u-event-range"
    for day, title in ((1, "项目甲"), (2, "项目乙"), (3, "项目丙")):
        when       = f"2030-01-{day:02}T10:00:00"
        collection = db.create_event_collection(
            {"owner_id": owner, "kind": "multi_node", "title": title, "start_time": when}
        )
        insert_item(
            db,
            owner,
            "event",
            "检查点",
            event_collection_id   = collection,
            event_role            = "multi_node_child",
            event_collection_kind = "multi_node",
            event_index           = 1,
            start_time            = when,
            remind_times          = [when],
        )
    handler = EventHandler(db, SimpleNamespace(), SimpleNamespace())
    for listing in (handler.list_events, handler.list_reminders):
        result = await listing(owner, "2030-01-01..2030-01-02")
        assert result["status"] == "success"
        assert "项目甲" in result["message"] and "项目乙" in result["message"]
        assert "项目丙" not in result["message"]
