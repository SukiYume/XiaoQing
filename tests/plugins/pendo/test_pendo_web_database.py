"""Web、撤销、索引和数据库迁移。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from plugins.pendo.handlers.event import EventHandler
from plugins.pendo.handlers.note import NoteHandler
from plugins.pendo.handlers.task import TaskHandler
from plugins.pendo.services.db import Database
from plugins.pendo.utils import time_utils
from plugins.pendo.web.api import transfer as pendo_transfer
from tests.helpers.pendo_review_test_support import seed_event_batch_fixture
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


def test_web_item_create_uses_user_clock_and_update_uses_database_clock(
    db,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """创建时间取用户墙钟；后续存储更新由数据库入口统一盖章。"""
    from plugins.pendo.web.api import items as items_api

    owner_id = "u-web-item-clock"

    # 创建时用户所在时区（默认上海）的墙钟是 2030-01-02 09:10:11。
    clock = freeze_pendo_clock(
        monkeypatch,
        datetime(2030, 1, 2, 9, 10, 11, tzinfo=ZoneInfo("Asia/Shanghai")),
        time_utils,
    )

    created = items_api.create_item(
        items_api.ItemCreate(type="note", title="按用户时间创建"),
        owner_id = owner_id,
        db       = db,
    )
    item_id = str(created["data"]["id"])
    initial = db.get_item(item_id, owner_id=owner_id)

    assert initial is not None
    assert initial.created_at == "2030-01-02T01:10:11+00:00"
    assert initial.updated_at == "2030-01-02T01:10:11+00:00"

    clock.instant = datetime(2040, 2, 3, 4, 5, 6, tzinfo=UTC)
    items_api.update_item(
        item_id,
        items_api.ItemUpdate(title="数据库时间更新"),
        owner_id = owner_id,
        db       = db,
    )
    updated = db.get_item(item_id, owner_id=owner_id)

    assert updated is not None
    assert updated.created_at == "2030-01-02T01:10:11+00:00"
    assert updated.updated_at == "2040-02-03T04:05:06+00:00"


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


def test_web_list_and_search_http_endpoints_reject_out_of_range_pagination(db) -> None:
    """分页上限必须由真实 FastAPI 请求层在进入业务处理前拒绝。"""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from plugins.pendo.web.api import items as items_api
    from plugins.pendo.web.api import search as search_api

    app = FastAPI()
    app.include_router(items_api.router)
    app.include_router(search_api.router)
    app.dependency_overrides[items_api.get_current_user] = lambda: "u-pagination"
    app.dependency_overrides[items_api.get_db]           = lambda: db

    with TestClient(app) as client:
        responses = [
            client.get("/items", params={"page": 0}),
            client.get("/items", params={"page_size": 101}),
            client.get("/search", params={"q": "测试", "page": 0}),
            client.get("/search", params={"q": "测试", "page_size": 101}),
        ]

    assert [response.status_code for response in responses] == [422, 422, 422, 422]


def test_undo_delete_restores_logged_task_and_note_batches(db):
    owner_id = "u-undo-batch"

    for item_id, title in (("task-a", "A"), ("task-b", "B")):
        db.insert_item(
            {
                "id"        : item_id,
                "owner_id"  : owner_id,
                "type"      : "task",
                "title"     : title,
                "category"  : "工作",
                "status"    : "open",
                "priority"  : 3,
                "created_at": "2026-04-30T09:00:00",
                "updated_at": "2026-04-30T09:00:00",
            }
        )

    deleted = asyncio.run(TaskHandler(db)._delete_category_tasks(owner_id, "工作"))
    assert deleted["status"] == "success"
    assert db.get_item("task-a", owner_id) is None
    assert db.get_item("task-b", owner_id) is None

    restored = db.undo_delete(owner_id)
    assert restored["status"] == "success"
    assert restored["affected"] == 2
    assert db.get_item("task-a", owner_id).title == "A"
    assert db.get_item("task-b", owner_id).title == "B"
    task_logs = (
        db.get_connection()
        .execute(
            """
        SELECT id, action, undone_at, undo_log_id
        FROM operation_logs WHERE user_id = ? ORDER BY id
        """,
            (owner_id,),
        )
        .fetchall()
    )
    assert [row["action"] for row in task_logs] == [
        "delete_task",
        "delete_task",
        "undo_delete_task",
    ]
    assert all(row["undone_at"] is not None for row in task_logs[:2])
    assert {row["undo_log_id"] for row in task_logs[:2]} == {task_logs[2]["id"]}
    assert db.undo_delete(owner_id)["status"] == "error"

    for item_id, title in (("note-a", "NA"), ("note-b", "NB")):
        db.insert_item(
            {
                "id"        : item_id,
                "owner_id"  : owner_id,
                "type"      : "note",
                "title"     : title,
                "content"   : "body",
                "category"  : "知识",
                "created_at": "2026-04-30T10:00:00",
                "updated_at": "2026-04-30T10:00:00",
            }
        )

    deleted_notes = asyncio.run(
        NoteHandler(db)._delete_category_notes(owner_id, "知识", SimpleNamespace())
    )
    assert deleted_notes["status"] == "success"
    assert db.get_item("note-a", owner_id) is None
    assert db.get_item("note-b", owner_id) is None

    restored_notes = db.undo_delete(owner_id)
    assert restored_notes["status"] == "success"
    assert restored_notes["affected"] == 2
    assert db.get_item("note-a", owner_id).title == "NA"
    assert db.get_item("note-b", owner_id).title == "NB"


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


def test_database_reinitialization_does_not_rewrite_reminder_data(db):
    conn = db.get_connection()
    conn.execute(
        """
        INSERT INTO reminder_logs
            (item_id, remind_time, sent_at, state, repeat_count, failure_count)
        VALUES ('manual-row', '2030-01-01T00:00:00+00:00',
                '2030-01-01T00:00:01+00:00', 'pending', 1, 0)
        """
    )
    conn.commit()

    db._init_database()

    row = conn.execute(
        "SELECT state, sent_at FROM reminder_logs WHERE item_id = 'manual-row'"
    ).fetchone()
    assert tuple(row) == ("pending", "2030-01-01T00:00:01+00:00")


def test_event_range_query_clamps_its_sql_prefilter_at_datetime_limits(db):

    assert (
        db.get_events_for_range("u-range-limits", "0001-01-01T00:00:00", "0001-01-02T00:00:00")
        == []
    )
    assert (
        db.get_events_for_range("u-range-limits", "9999-12-30T00:00:00", "9999-12-31T23:59:59")
        == []
    )


def test_database_initialization_helpers_share_one_rollback_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from plugins.pendo.services import db as db_module
    from plugins.pendo.services import db_schema as db_schema_module

    db_path                          = tmp_path / "pendo-init-rollback.db"
    db                               = db_module.Database(str(db_path))
    original_create_event_schema     = db_schema_module._create_event_schema
    helper_connection_ids: list[int] = []

    def fail_after_event_schema(cursor: sqlite3.Cursor) -> None:
        helper_connection_ids.append(id(cursor.connection))
        original_create_event_schema(cursor)
        cursor.execute(
            """
            INSERT INTO items (id, type, created_at, updated_at, owner_id)
            VALUES ('must-rollback', 'note', '2030-01-01', '2030-01-01', 'owner')
            """
        )
        raise RuntimeError("injected initialization failure")

    monkeypatch.setattr(db_schema_module, "_create_event_schema", fail_after_event_schema)
    try:
        with pytest.raises(RuntimeError, match="injected initialization failure"):
            db._init_database()

        assert helper_connection_ids == [id(db.get_connection())]
        assert (
            db.get_connection().execute("SELECT 1 FROM items WHERE id = 'must-rollback'").fetchone()
            is None
        )
    finally:
        db.cleanup()


@pytest.mark.asyncio
async def test_event_range_lists_batch_collection_and_reminder_queries(
    monkeypatch: pytest.MonkeyPatch,
    db,
) -> None:
    owner_id = "u-event-batch"
    seed_event_batch_fixture(db, owner_id)
    handler              = EventHandler(db, SimpleNamespace(), SimpleNamespace())
    original_collections = db.get_event_collections_by_ids
    original_logs        = db.get_reminder_logs_by_item_ids
    calls                = {"collections": 0, "logs": 0}

    def counted_collections(request_owner: str, collection_ids: list[str]):
        calls["collections"] += 1
        return original_collections(request_owner, collection_ids)

    def counted_logs(request_owner: str, item_ids: list[str]):
        calls["logs"] += 1
        return original_logs(request_owner, item_ids)

    def forbid_single_query(*_args, **_kwargs):
        raise AssertionError("range rendering must not issue per-row queries")

    monkeypatch.setattr(db, "get_event_collections_by_ids", counted_collections)
    monkeypatch.setattr(db, "get_reminder_logs_by_item_ids", counted_logs)
    monkeypatch.setattr(db, "get_event_collection", forbid_single_query)
    monkeypatch.setattr(db, "get_reminder_logs", forbid_single_query)

    event_result = await handler.list_events(
        owner_id,
        "2030-01-01..2030-01-02",
    )
    assert event_result["status"] == "success"
    assert "项目甲" in event_result["message"]
    assert "项目乙" in event_result["message"]
    assert calls == {"collections": 1, "logs": 0}

    calls.update(collections=0, logs=0)
    reminder_result = await handler.list_reminders(
        owner_id,
        "2030-01-01..2030-01-02",
    )
    assert reminder_result["status"] == "success"
    assert "项目甲" in reminder_result["message"]
    assert "项目乙" in reminder_result["message"]
    assert calls == {"collections": 1, "logs": 1}


CANARY = "SECRET_CANARY"


SENSITIVE_ERROR = (
    f"用户原话 {CANARY} "
    f"Authorization: Bearer {CANARY} token={CANARY} Cookie: session={CANARY} "
    f'{{"api_key": "{CANARY}"}} '
    f"https://user:password@example.test/api?token={CANARY} "
    rf"C:\Users\user\{CANARY}.txt /home/user/{CANARY}"
)


def test_unique_constraint_detection_uses_error_code_not_message() -> None:
    connection = sqlite3.connect(":memory:")
    try:
        connection.execute("CREATE TABLE sample (id TEXT UNIQUE)")
        connection.execute("INSERT INTO sample VALUES ('same')")
        with pytest.raises(sqlite3.IntegrityError) as sqlite_failure:
            connection.execute("INSERT INTO sample VALUES ('same')")
        try:
            raise RuntimeError("stable import wrapper") from sqlite_failure.value
        except RuntimeError as wrapped:
            assert pendo_transfer._is_unique_constraint_failure(wrapped) is True
    finally:
        connection.close()

    forged = RuntimeError("UNIQUE constraint failed: items.id " + SENSITIVE_ERROR)
    assert pendo_transfer._is_unique_constraint_failure(forged) is False
