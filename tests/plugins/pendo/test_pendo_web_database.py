"""Web、撤销、索引和数据库迁移。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.pendo.handlers.event import EventHandler
from plugins.pendo.handlers.note import NoteHandler
from plugins.pendo.handlers.task import TaskHandler
from plugins.pendo.services.db import Database
from plugins.pendo.utils import time_utils
from tests.helpers.pendo_test_support import freeze_pendo_clock


def test_existing_operation_logs_are_migrated_without_losing_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "pendo-operation-migration.db"
    conn    = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE operation_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            action TEXT NOT NULL,
            item_type TEXT,
            item_id TEXT,
            details TEXT,
            created_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        INSERT INTO operation_logs
            (user_id, action, item_type, item_id, details, created_at)
        VALUES ('legacy-owner', 'edit_note', 'note', 'legacy-note', '{}', '2030-01-01')
        """
    )
    conn.commit()
    conn.close()

    db = Database(str(db_path))
    try:
        row = (
            db.get_connection()
            .execute("SELECT user_id, action, undone_at, undo_log_id FROM operation_logs")
            .fetchone()
        )
        assert tuple(row) == ("legacy-owner", "edit_note", None, None)
    finally:
        db.cleanup()


def test_undo_edit_marks_source_and_appends_audit_record(db) -> None:
    owner_id = "u-undo-edit-audit"
    item_id  = "note-undo-edit-audit"
    db.insert_item(
        {
            "id"      : item_id,
            "owner_id": owner_id,
            "type"    : "note",
            "title"   : "旧标题",
            "content" : "正文",
        }
    )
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
        operation_log={
            "user_id"  : owner,
            "action"   : f"edit_{kind}",
            "item_type": kind,
        },
    )
    update_item(item_id, ItemUpdate(title="Web 修改", version=1), owner, db)
    assert db.undo_edit(owner)["status"] == "success"
    assert db.get_item(item_id, owner).title == "聊天修改"
    assert db.undo_edit(owner)["status"] == "success"
    assert db.get_item(item_id, owner).title == "原始"
    assert db.get_item(item_id, owner).version == 4


def test_undo_preserves_a_later_write_without_an_edit_log(db):
    owner, item_id = "undo-protected", "note-protected"
    db.insert_item({"id": item_id, "owner_id": owner, "type": "note", "title": "原始"})
    db.update_item(
        item_id,
        {"title": "聊天修改"},
        owner,
        operation_log={
            "user_id"  : owner,
            "action"   : "edit_note",
            "item_type": "note",
        },
    )
    db.update_item(item_id, {"title": "导入后的最新内容"}, owner)
    assert db.undo_edit(owner)["status"] == "error"
    assert db.get_item(item_id, owner).title == "导入后的最新内容"


def test_latest_undoable_operation_uses_log_id_for_same_second(
    db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    freeze_pendo_clock(monkeypatch, datetime(2030, 1, 1, tzinfo=UTC), time_utils)
    db.log_operation("edit-last", "delete", "event", "event-a")
    db.log_operation("edit-last", "edit_note", "note", "note-a")
    db.log_operation("delete-last", "edit_note", "note", "note-b")
    db.log_operation("delete-last", "delete", "event", "event-b")

    assert db.get_latest_undoable_operation("edit-last")["type"] == "edit"
    assert db.get_latest_undoable_operation("delete-last")["type"] == "delete"


def test_rrule_generation_stops_iterating_at_the_configured_bound() -> None:
    """无界重复规则只返回配置上限内的实例。"""
    from plugins.pendo.config import PendoConfig

    start = datetime(2030, 1, 2, 9, 0)

    instances = EventHandler._expand_recurring_instances(
        "FREQ=DAILY",
        start,
        datetime(2030, 1, 1, 9, 0),
    )

    assert len(instances) == PendoConfig.EVENT_MAX_RRULE_COUNT


@pytest.mark.parametrize(("kind", "category"), [("task", "工作"), ("note", "知识")])
def test_undo_delete_restores_owner_category_batch_and_audit(db, kind, category):
    owner = "u-undo-batch"
    for item_id, user in (("first", owner), ("next", owner), ("unrelated", "other")):
        db.insert_item(
            {
                "id"      : item_id,
                "owner_id": user,
                "type"    : kind,
                "category": category,
                "title"   : f"标题-{item_id}",
                "content" : "正文",
            }
        )

    delete = TaskHandler(db).delete_task if kind == "task" else NoteHandler(db).delete_note
    result = asyncio.run(delete(owner, f"cat:{category}", SimpleNamespace()))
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
        db.insert_item(
            {
                "id"                   : item_id,
                "owner_id"             : owner_id,
                "type"                 : "event",
                "title"                : title,
                "category"             : "项目",
                "start_time"           : start_time,
                "event_role"           : "multi_node_child",
                "event_collection_id"  : "coll-undo",
                "event_collection_kind": "multi_node",
                "event_index"          : index,
                "created_at"           : "2026-04-30T09:00:00",
                "updated_at"           : "2026-04-30T09:00:00",
            }
        )

    assert db.delete_event_collection("coll-undo", owner_id, cascade=True) is True
    db.log_operation(owner_id, "delete_event_collection", item_type="event", item_id="coll-undo")
    assert db.get_event_collection("coll-undo", owner_id) is None
    assert db.get_item("coll-undo_m01", owner_id) is None

    restored = db.undo_delete(owner_id)
    assert restored["status"] == "success"
    assert restored["collection_id"] == "coll-undo"
    assert db.get_event_collection("coll-undo", owner_id)["title"] == "项目发布"
    assert db.get_item("coll-undo_m01", owner_id).title == "提审"
    assert db.get_item("coll-undo_m02", owner_id).title == "上线"


def test_schema_migrations_are_versioned_and_idempotent(db):
    from plugins.pendo.services import db_schema

    rows_before = (
        db.get_connection()
        .execute("SELECT version, name, sql FROM schema_migrations ORDER BY version")
        .fetchall()
    )
    assert rows_before
    add_column_count = len(db_schema._ADD_COLUMN_MIGRATIONS)
    add_column_rows  = rows_before[:add_column_count]
    assert [row["version"] for row in add_column_rows] == list(range(1, add_column_count + 1))
    assert all(row["name"].startswith("add-column-") for row in add_column_rows)
    assert all("ADD COLUMN" in row["sql"] for row in add_column_rows)
    data_rows = rows_before[add_column_count:]
    assert [row["version"] for row in data_rows] == [1001]

    db._init_database()
    rows_after = (
        db.get_connection()
        .execute("SELECT version, name, sql FROM schema_migrations ORDER BY version")
        .fetchall()
    )
    assert [tuple(row) for row in rows_after] == [tuple(row) for row in rows_before]

    # 旧库里网页天气选项存下的带符号取值在迁移时改成纯文字，用户自己写的天气保持原样。
    conn = db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE version = 1001")
    conn.executemany(
        "INSERT INTO items (id, type, created_at, updated_at, owner_id, weather) VALUES (?, ?, ?, ?, 'u1', ?)",
        [
            (
                "d-sunny",
                "diary",
                "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
                "☀️ 晴",
            ),
            (
                "d-cloudy",
                "diary",
                "2026-01-02T00:00:00+00:00",
                "2026-01-02T00:00:00+00:00",
                "⛅ 多云",
            ),
            (
                "d-custom",
                "diary",
                "2026-01-03T00:00:00+00:00",
                "2026-01-03T00:00:00+00:00",
                "☀️ 大晴天",
            ),
            (
                "d-plain",
                "diary",
                "2026-01-04T00:00:00+00:00",
                "2026-01-04T00:00:00+00:00",
                "雨",
            ),
        ],
    )
    conn.commit()
    db._init_database()
    weather = dict(
        db.get_connection().execute("SELECT id, weather FROM items WHERE id LIKE 'd-%'").fetchall()
    )
    assert weather == {
        "d-sunny" : "晴",
        "d-cloudy": "多云",
        "d-custom": "☀️ 大晴天",
        "d-plain" : "雨",
    }


@pytest.mark.asyncio
async def test_event_and_reminder_lists_show_the_matching_collection_titles(db) -> None:
    owner = "u-event-range"
    for day, title in ((1, "项目甲"), (2, "项目乙"), (3, "项目丙")):
        when       = f"2030-01-{day:02}T10:00:00"
        collection = db.create_event_collection(
            {"owner_id": owner, "kind": "multi_node", "title": title, "start_time": when}
        )
        db.insert_item(
            {
                "owner_id"             : owner,
                "type"                 : "event",
                "title"                : "检查点",
                "event_collection_id"  : collection,
                "event_role"           : "multi_node_child",
                "event_collection_kind": "multi_node",
                "event_index"          : 1,
                "start_time"           : when,
                "remind_times"         : [when],
            }
        )
    handler = EventHandler(db, SimpleNamespace(), SimpleNamespace())
    for listing in (handler.list_events, handler.list_reminders):
        result = await listing(owner, "2030-01-01..2030-01-02")
        assert result["status"] == "success"
        assert "项目甲" in result["message"] and "项目乙" in result["message"]
        assert "项目丙" not in result["message"]


CANARY = "SECRET_CANARY"


SENSITIVE_ERROR = (
    f"用户原话 {CANARY} "
    f"Authorization: Bearer {CANARY} token={CANARY} Cookie: session={CANARY} "
    f'{{"api_key": "{CANARY}"}} '
    f"https://user:password@example.test/api?token={CANARY} "
    rf"C:\Users\user\{CANARY}.txt /home/user/{CANARY}"
)
