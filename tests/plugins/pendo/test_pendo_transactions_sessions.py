"""事务、会话、导出和时间解析。"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from plugins.pendo.handlers.ledger import LedgerHandler
from plugins.pendo.services.ai_parser import AIParser
from plugins.pendo.services.db import Database
from plugins.pendo.services.reminder import ReminderService
from plugins.pendo.utils.db_ops import DbOpsMixin
from tests.helpers.pendo_test_support import freeze_pendo_clock, reject_inserts, seed_sent_reminder


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["create", "update", "delete"])
async def test_qq_crud_and_operation_log_share_one_transaction(
    tmp_path: Path,
    operation: str,
) -> None:
    db     = Database(str(tmp_path / "pendo-qq-transaction.db"))
    ledger = LedgerHandler(db)
    owner  = "owner"
    try:
        create    = 'record {"amount_cents":1037,"title":"午餐","currency":"USD"}'
        entry     = await ledger.handle(owner, create, {})
        canonical = entry["item_id"]
        command   = {
            "create": create,
            "update": f"edit {canonical} amount:18.85",
            "delete": f"delete {canonical}",
        }[operation]
        reject_inserts(db, "operation_logs", "injected QQ audit failure")
        with pytest.raises(sqlite3.Error, match="injected QQ audit failure"):
            await ledger.handle(owner, command, {})
        db.cache_clear()
        rows = db.get_all_items(owner)
        assert [(r.id, r.amount_cents, r.currency) for r in rows] == [(canonical, 1037, "USD")]
        assert db.get_latest_undoable_operation(owner, 5).get("type") is None
    finally:
        db.cleanup()


@pytest.mark.asyncio
async def test_chat_update_rejects_a_stale_item_version(tmp_path: Path) -> None:
    from plugins.pendo.core.exceptions import ItemVersionConflictException

    db       = Database(str(tmp_path / "pendo-chat-cas.db"))
    ops      = DbOpsMixin()
    ops.db   = db
    owner_id = "chat-cas-user"
    item_id  = "chat-cas-note"
    db.insert_item(
        {
            "id"      : item_id,
            "owner_id": owner_id,
            "type"    : "note",
            "title"   : "original",
            "content" : "original",
        }
    )
    stale = db.get_item(item_id, owner_id)
    assert stale is not None
    assert db.update_item(
        item_id,
        {"title": "concurrent"},
        owner_id,
        expected_version=stale.version,
    )

    with pytest.raises(ItemVersionConflictException):
        await ops._db_update_with_log(
            item_id,
            {"title": "stale", "type": "note"},
            owner_id,
            action           = "edit_note",
            expected_version = stale.version,
        )

    current = db.get_item(item_id, owner_id)
    assert current is not None
    assert current.title == "concurrent"
    assert db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0] == 0
    db.cleanup()


@pytest.mark.parametrize("operation", ["update", "delete"])
def test_event_collection_change_and_operation_log_share_one_transaction(
    tmp_path: Path,
    operation: str,
) -> None:
    """集合内容、子日程与审计日志必须在同一事务中提交。"""
    db            = Database(str(tmp_path / f"pendo-collection-{operation}.db"))
    owner_id      = "collection-transaction-user"
    collection_id = "collection-transaction"
    child_id      = "collection-transaction-child"
    db.create_event_collection(
        {
            "id"      : collection_id,
            "owner_id": owner_id,
            "kind"    : "multi_node",
            "title"   : "修改前",
        },
        [
            (
                child_id,
                {
                    "title": "子日程",
                },
            )
        ],
    )
    baseline_log_count = (
        db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0]
    )

    reject_inserts(db, "operation_logs", "注入集合审计失败")
    operation_log = {
        "user_id": owner_id,
        "action" : f"{operation}_event_collection",
    }
    with pytest.raises(sqlite3.Error, match="注入集合审计失败"):
        if operation == "update":
            db.update_event_collection(
                collection_id,
                {"title": "修改后"},
                owner_id,
                operation_log=operation_log,
            )
        else:
            db.delete_event_collection(
                collection_id,
                owner_id,
                cascade       = True,
                operation_log = operation_log,
            )

    assert db.get_event_collection(collection_id, owner_id)["title"] == "修改前"
    assert db.get_item(child_id, owner_id) is not None
    assert (
        db.get_connection().execute("SELECT COUNT(*) FROM operation_logs").fetchone()[0]
        == baseline_log_count
    )
    db.cleanup()


def test_event_reminder_shift_preserves_absolute_offset_across_iso_zones() -> None:
    from plugins.pendo.handlers.event_support import recalculate_event_reminders

    event = SimpleNamespace(
        start_time     = "2030-01-01T09:00:00+08:00",
        remind_times   = ["2030-01-01T00:00:00+00:00"],
        reminder_rules = [],
    )

    shifted = recalculate_event_reminders(
        event,
        {"start_time": "2030-01-02T09:00:00+08:00"},
    )

    assert shifted == ["2030-01-02T08:00:00+08:00", "2030-01-02T09:00:00+08:00"]


@pytest.mark.asyncio
async def test_event_dialog_retries_conflict_after_staged_replacement_fails(
    pendo_chat, db, monkeypatch
):
    from plugins.pendo.config import PendoConfig

    send, context = pendo_chat
    manager = context.session_manager
    await send(
        'event record {"kind":"single","title":"已占用","start_time":"2030-01-02T10:00","end_time":"2030-01-02T11:00"}'
    )
    create   = manager.create
    original = await create(
        1001,
        None,
        "pendo",
        {"type": PendoConfig.SESSION_TYPE_EVENT_INFO, "data": {"title": "组会"}},
    )
    ai = AsyncMock(return_value=SimpleNamespace(content='{"location":"A 会议室"}'))
    context.capabilities = SimpleNamespace(ai=SimpleNamespace(complete=ai))
    context.request_id = None
    await send("地点待确认", followup=True)
    pending = await manager.peek(1001, None)
    assert (
        pending.session_id == original.session_id and pending.get("data")["location"] == "A 会议室"
    )
    ai.return_value = SimpleNamespace(
        content='{"start_time":"2030-01-02T10:00:00","end_time":"2030-01-02T11:00:00"}'
    )

    async def fail_after_staging(*args, **kwargs):
        await create(*args, **kwargs)
        raise RuntimeError("replacement failed")

    with monkeypatch.context() as patch:
        patch.setattr(manager, "create", fail_after_staging)
        with pytest.raises(RuntimeError, match="replacement failed"):
            await send("确定时间", followup=True)
    rolled_back = await manager.peek(1001, None)
    assert rolled_back.session_id == original.session_id and rolled_back.get("data") == pending.get(
        "data"
    )
    await send("确定时间", followup=True)
    conflict = await manager.peek(1001, None)
    assert conflict.session_id != original.session_id
    assert conflict.get("type") == PendoConfig.SESSION_TYPE_EVENT_CONFLICT
    await send("是", followup=True)
    assert await manager.peek(1001, None) is None
    events = {event.title: event.location for event in db.get_all_items("1001", {"type": "event"})}
    assert len(events) == 2 and events["组会"] == "A 会议室"


@pytest.mark.asyncio
async def test_task_dialog_rolls_back_on_service_error(pendo_chat, monkeypatch):
    from plugins.pendo.core.exceptions import PendoException
    from plugins.pendo.handlers.task import TaskHandler

    send, context = pendo_chat
    await send("todo add")
    original = await context.session_manager.peek(1001, None)
    advance  = TaskHandler.handle_session_step

    async def fail_after_title(*args, **kwargs):
        await advance(*args, **kwargs)
        raise PendoException("database unavailable")

    monkeypatch.setattr(TaskHandler, "handle_session_step", fail_after_title)
    with pytest.raises(PendoException, match="database unavailable"):
        await send("待办事项", followup=True)
    current = await context.session_manager.peek(1001, None)
    assert current.session_id == original.session_id and current.get("step") == original.get("step")
    assert current.get("data") == original.get("data")


def test_search_items_applies_date_range_filters(db):
    owner_id = "u-search-range"

    db.insert_item(
        {
            "id"        : "note_april",
            "owner_id"  : owner_id,
            "type"      : "note",
            "title"     : "会议纪要",
            "content"   : "四月版本",
            "created_at": "2026-04-10T09:00:00",
            "updated_at": "2026-04-10T09:00:00",
        }
    )
    db.insert_item(
        {
            "id"        : "note_january",
            "owner_id"  : owner_id,
            "type"      : "note",
            "title"     : "会议纪要",
            "content"   : "一月版本",
            "created_at": "2026-01-10T09:00:00",
            "updated_at": "2026-01-10T09:00:00",
        }
    )

    results, total = db.search_items_page(
        owner_id,
        "会议",
        filters={
            "type"      : "note",
            "date_field": "created_at",
            "start_date": "2026-04-01T00:00:00",
            "end_date"  : "2026-04-30T23:59:59",
        },
        limit=10,
    )

    assert total == 1
    assert [item.id for item in results] == ["note_april"]


def test_ai_parser_build_remind_times_uses_user_timezone(db, monkeypatch):
    from plugins.pendo.utils import time_utils

    # 服务器时钟此刻是 UTC 2030-01-01 16:30，即用户所在的洛杉矶 08:30。
    freeze_pendo_clock(monkeypatch, datetime(2030, 1, 1, 16, 30, tzinfo=UTC), time_utils)
    db.update_user_settings("u-la", {"timezone": "America/Los_Angeles"})

    parser = AIParser(db=db)

    remind_times = parser.build_remind_times_from_offsets(
        "2030-01-01T10:00:00",
        ["提前1小时"],
        user_id="u-la",
    )

    assert remind_times == ["2030-01-01T09:00:00-08:00"]


@pytest.mark.asyncio
async def test_ai_parser_rule_fallback_preserves_absolute_reminder_times():
    # 没有接入模型能力，解析退回规则；规则按开始时间算出的绝对提醒时间必须原样保留。
    parser = AIParser(now_factory=lambda tz: datetime(2030, 1, 1, 8, 0, tzinfo=tz))

    result = await parser.parse_event_with_ai(
        "2030-01-02 10:00 开会，提前1小时提醒", "u-rule-reminder"
    )

    assert result["remind_times"] == ["2030-01-02T09:00:00+08:00"]


@pytest.mark.asyncio
async def test_cached_pendo_ai_parser_uses_live_core_capability(pendo_chat, db):
    from plugins.pendo.config import PendoConfig

    send, context = pendo_chat
    context.request_id = None
    for index, outcome in enumerate(
        (
            '{"location":"旧路由会议室"}',
            '{"location":"新路由会议室"}',
            RuntimeError("route removed"),
        ),
        start=1,
    ):
        complete = (
            AsyncMock(side_effect=outcome)
            if isinstance(outcome, Exception)
            else AsyncMock(return_value=SimpleNamespace(content=outcome))
        )
        context.capabilities = SimpleNamespace(ai=SimpleNamespace(complete=complete))
        data = {"title": f"第{index}次", "start_time": f"2030-01-0{index}T10:00:00"}
        await context.session_manager.create(
            1001, None, "pendo", {"type": PendoConfig.SESSION_TYPE_EVENT_INFO, "data": data}
        )
        await send("地点见通知", followup=True)
        assert complete.await_args.args[0] == "parse"
    events = sorted(db.get_all_items("1001", {"type": "event"}), key=lambda event: event.start_time)
    assert [event.location for event in events] == ["旧路由会议室", "新路由会议室", ""]


def test_reminder_dispatch_uses_owner_timezone(db, monkeypatch):
    from plugins.pendo.services import reminder as reminder_module
    from plugins.pendo.utils import time_utils

    # 服务器时钟此刻是 UTC 2030-01-01 17:00，即提醒所有者所在的洛杉矶 09:00。
    freeze_pendo_clock(
        monkeypatch, datetime(2030, 1, 1, 17, 0, tzinfo=UTC), reminder_module, time_utils
    )
    db.update_user_settings(
        "u-la",
        {
            "timezone"         : "America/Los_Angeles",
            "quiet_hours_start": "23:00",
            "quiet_hours_end"  : "07:00",
            "settings_json"    : {"reminder_enabled": True},
        },
    )
    item_id = db.insert_item(
        {
            "owner_id"    : "u-la",
            "type"        : "event",
            "title"       : "Morning sync",
            "start_time"  : "2030-01-01T10:00:00",
            "end_time"    : "2030-01-01T11:00:00",
            "remind_times": ["2030-01-01T09:00:00"],
            "location"    : "Room 1",
        }
    )

    result = ReminderService(db=db).check_and_send_reminders()

    assert result["sent"] == 1
    assert result["messages"][0]["user_id"] == "u-la"
    assert result["messages"][0]["item_id"] == item_id


def test_reminder_conflict_compares_absolute_time_across_offsets():
    existing = SimpleNamespace(
        id         = "evt-shanghai",
        title      = "跨时区会议",
        start_time = "2030-01-02T10:00:00+08:00",
        end_time   = "2030-01-02T11:00:00+08:00",
    )

    class _FakeDb:
        settings = SimpleNamespace(get_user_settings=lambda _user_id: {"timezone": "Asia/Shanghai"})

        def get_events_for_range(self, user_id, start_date, end_date):
            assert user_id == "u-shanghai"
            assert start_date <= end_date
            return [existing]

    service = ReminderService(db=_FakeDb())

    conflicts = service.detect_conflicts(
        "u-shanghai", [("2030-01-02T02:30:00+00:00", "2030-01-02T03:00:00+00:00")]
    )
    adjacent = service.detect_conflicts(
        "u-shanghai", [("2030-01-02T03:00:00+00:00", "2030-01-02T03:30:00+00:00")]
    )

    assert conflicts == [
        {
            "id"        : "evt-shanghai",
            "title"     : "跨时区会议",
            "start_time": "2030-01-02T10:00:00+08:00",
            "end_time"  : "2030-01-02T11:00:00+08:00",
        }
    ]
    assert adjacent == []


@pytest.mark.parametrize("repeat", [False, True])
@pytest.mark.parametrize(
    ("status", "enabled"), [("open", True), ("done", True), ("cancelled", True), ("open", False)]
)
def test_reminder_filters_task_state_and_settings(db, monkeypatch, repeat, status, enabled):
    from plugins.pendo.services import reminder as reminder_module
    from plugins.pendo.utils import time_utils

    fire  = datetime.fromisoformat("2030-01-01T09:00:00+00:00")
    owner = "1001"
    # 首次提醒在提醒点当刻领取；重复提醒在首次发送十分钟后领取。
    now = fire + timedelta(minutes=10) if repeat else fire
    freeze_pendo_clock(monkeypatch, now, reminder_module, time_utils)
    db.update_user_settings(
        owner, {"timezone": "UTC", "settings_json": {"reminder_enabled": enabled}}
    )
    item_id = db.insert_item(
        {
            "owner_id"    : owner,
            "type"        : "task",
            "title"       : "提醒验证",
            "status"      : status,
            "remind_times": [fire.isoformat()],
        }
    )
    if repeat:
        seed_sent_reminder(db, item_id, fire.isoformat())
        with db.get_connection() as conn:
            conn.execute(
                "UPDATE reminder_logs SET last_sent_at = ? WHERE item_id = ?",
                (fire.isoformat(), item_id),
            )
    messages = ReminderService(db).check_and_send_reminders()["messages"]
    expected = int(status == "open" and enabled)
    claimed  = (
        db.get_connection()
        .execute(
            "SELECT COUNT(*) FROM reminder_logs WHERE item_id = ? AND state = 'claimed'",
            (item_id,),
        )
        .fetchone()[0]
    )
    assert len(messages) == expected
    assert claimed == expected
    if expected:
        assert messages[0]["item_id"] == item_id
        assert messages[0]["claim_token"]


def test_item_producer_guard_rejects_an_uncovered_timestamp_field_and_rolls_back(
    db: Database,
) -> None:
    """笔记的 ``start_time`` 不在规范化覆盖的字段里，裸时间到 SQL 写入口会被整次拒绝。"""

    db.insert_item(
        {
            "id"      : "guarded-note",
            "owner_id": "guard-owner",
            "type"    : "note",
            "title"   : "原始标题",
        }
    )

    with pytest.raises(ValueError, match="start_time must use UTC"):
        db.update_item(
            "guarded-note",
            {"title": "不该落库", "start_time": "2030-01-02T09:00:00"},
            owner_id="guard-owner",
        )

    db.cache_clear()
    note = db.get_item("guarded-note", "guard-owner")
    assert note is not None
    assert note.title == "原始标题"
    assert getattr(note, "start_time", None) is None


def test_undo_normalizes_legacy_wall_time_snapshot_before_writing(db: Database) -> None:
    owner_id = "guard-owner"
    item_id  = "guarded-undo-event"
    db.insert_item(
        {
            "id"        : item_id,
            "owner_id"  : owner_id,
            "type"      : "event",
            "title"     : "当前值",
            "timezone"  : "America/Los_Angeles",
            "start_time": "2030-01-02T09:00:00",
        }
    )
    db.log_operation(
        owner_id,
        "edit_event",
        item_type = "event",
        item_id   = item_id,
        details   = {"old_values": {"start_time": "2030-01-01T09:00:00"}, "after_version": 0},
    )

    assert db.undo_edit(owner_id)["status"] == "success"
    db.cache_clear()
    assert db.get_item(item_id, owner_id).start_time == "2030-01-01T17:00:00+00:00"
