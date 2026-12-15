"""Pendo 的生命周期、命令、导出、定时任务取消和短 ID 边界。"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from core.sdk.interfaces import PluginCapabilities
from plugins.pendo.commands.operations import handle_confirm
from plugins.pendo.core.exceptions import AmbiguousIdentifierException
from plugins.pendo.handlers.note import NoteHandler
from plugins.pendo.models.item import DiaryItem, EventItem, LedgerItem, NoteItem, TaskItem
from plugins.pendo.services.event_graph import load_event_family
from plugins.pendo.services.reminder import ReminderService
from plugins.pendo.utils import db_ops
from plugins.pendo.utils.identifiers import is_canonical_internal_id, public_id, public_id_matches
from tests.helpers import private_scope
from tests.helpers.app_test_support import log_in
from tests.helpers.assertions import logged_events
from tests.helpers.pendo_test_support import (
    freeze_pendo_reminder_clock,
    insert_item,
    pendo_context,
    pendo_service_context,
)


class TestPendoRuntimeBoundaries:
    async def test_database_lives_from_init_to_shutdown_and_is_never_replaced(self, tmp_path):
        from plugins.pendo import main as pendo_main

        context = pendo_context(data_dir=tmp_path / "pendo")
        await pendo_main.init(context)
        try:
            database   = db_ops.get_database(context)
            connection = database.get_connection()
            assert Path(database.db_path) == context.data_dir / "pendo.db"
            with pytest.raises(RuntimeError, match="already owned"):
                await pendo_main.init(pendo_context(data_dir=tmp_path / "other"))
            assert db_ops.get_database(context) is database
        finally:
            await pendo_main.shutdown(context)
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
        assert db_ops.detach_database_singleton() is None

    async def test_multiline_note_is_preserved_by_command(self, pendo_chat, db):
        send, _ = pendo_chat
        reply = await send("note add title:周末书单\n1. 三体\n2. 活着\ncat:其他 #阅读")
        [note] = db.get_items("qq:1001", {"type": "note"})
        assert note.title == "周末书单" and note.title in reply
        assert (
            note.content == "1. 三体\n2. 活着" and note.category == "其他" and note.tags == ["阅读"]
        )

    async def test_export_command_uploads_private_markdown_file(self, pendo_chat):
        send, context = pendo_chat
        # 显式清空计划日，使导出按 created_at 判定，避免晚间默认顺延至次日后落出 last30d。
        await send("todo add 导出的待办 plan:none")
        uploaded = []

        async def receive_file(action):
            temporary = Path(action.file_path)
            uploaded.append((action, temporary.read_text(encoding="utf-8")))
            return True

        context.send_action = receive_file
        assert "已通过私聊文件发送给你" in await send("export 工作档案 last30d event,todo")
        [(action, content)] = uploaded
        assert (action.kind, action.target.kind) == (
            "upload_file",
            "private",
        ) and action.target.user_id == "1001"
        assert action.file_name == "工作档案.md"
        archive = context.data_dir / "exports" / private_scope(1001) / "工作档案.md"
        assert content == archive.read_text(encoding="utf-8") and "导出的待办" in content
        assert not Path(action.file_path).exists()

        # MM-DD 是今年的这一天；读不出的范围报错，不导出别的时间段。
        today = datetime.now(ZoneInfo("Asia/Shanghai"))
        await send(f"export 当天 {today:%m-%d} todo")
        await send("export 坏范围 2026-13")
        assert [action.file_name for action, _content in uploaded] == ["工作档案.md", "当天.md"]
        assert "导出的待办" in uploaded[1][1]

    async def test_scheduled_task_propagates_cancellation(self, db, tmp_path, monkeypatch, caplog):
        from plugins.pendo import main as pendo_main

        metrics: list[tuple[str, float, bool]] = []

        class _Metrics:
            async def record_plugin_execution(self, plugin, name, duration, *, is_error=False):
                assert plugin == "pendo"
                metrics.append((name, duration, is_error))

        async def cancelled_offer(_material):
            raise asyncio.CancelledError()

        fire = datetime(2030, 1, 1, 9, tzinfo=UTC)
        insert_item(
            db,
            "qq:1001",
            "event",
            "取消中的提醒",
            start_time   = fire.isoformat(),
            remind_times = [fire.isoformat()],
        )
        freeze_pendo_reminder_clock(monkeypatch, fire)
        companion = SimpleNamespace(offer=cancelled_offer)

        with (
            caplog.at_level("INFO"),
            pendo_service_context(
                db,
                tmp_path,
                metrics=_Metrics(),
                capabilities=PluginCapabilities(companion=companion),
            ) as context,
            pytest.raises(asyncio.CancelledError),
        ):
            await pendo_main.scheduled(context)

        assert metrics and metrics[0][0] == "scheduled.reminders"
        assert metrics[0][2] is False
        assert [
            event.fields["task"] for event in logged_events(caplog, "scheduled_task.cancelled")
        ] == ["reminders"]

    def test_task_status_pagination_page_two_spans_categories(self, db):
        from plugins.pendo.handlers.task import TaskHandler

        for category, prefix, count in [("2026-02-10", "d", 8), ("work", "w", 7)]:
            for index in range(1, count + 1):
                insert_item(
                    db,
                    "u1",
                    "task",
                    f"{prefix}{index}",
                    id         = f"{prefix}{index}",
                    category   = category,
                    status     = "done",
                    created_at = f"2026-02-10T08:00:0{index}",
                )
        handler = TaskHandler(db)

        result = asyncio.run(handler.list_tasks("u1", "done page:2"))

        assert result["status"] == "success"
        message = result["message"]
        assert "📂 work" in message
        assert "w3" in message
        assert "w7" in message
        assert "w1" not in message


def test_every_new_item_type_uses_full_uuid_and_eight_character_display_id():
    items = [EventItem(), TaskItem(), NoteItem(), DiaryItem(), LedgerItem()]

    assert len({item.id for item in items}) == len(items)
    assert all(is_canonical_internal_id(item.id) for item in items)
    assert all(re.fullmatch(r"[0-9a-f]{8}", item.display_id) for item in items)
    assert all(item.display_id == item.id[:8] for item in items)


@pytest.mark.parametrize(
    ("stored_id", "expected"),
    [
        ("5FAE8AC89F474F53B191966934C2C00D", "5fae8ac8"),
        ("5fae8ac89f474f53b191966934c2c00d", "5fae8ac8"),
        ("5fae8ac8-9f47-4f53-b191-966934c2c00d", "5fae8ac8-9f47-4f53-b191-966934c2c00d"),
        ("5fae8ac89f474f53b191966934c2c00d_20260825", "5fae8ac89f474f53b191966934c2c00d_20260825"),
        ("legacy-event-id", "legacy-event-id"),
    ],
)
def test_public_id_only_shortens_canonical_internal_uuid(stored_id: str, expected: str):
    assert public_id(stored_id) == expected
    assert public_id_matches(stored_id, expected)


def test_database_resolves_short_ids_per_owner_and_mutates_canonical_row(db):
    owner_a   = "uuid-owner-a"
    owner_b   = "uuid-owner-b"
    item_a_id = "01234567" + "a" * 24
    item_b_id = "01234567" + "b" * 24
    db.insert_item(NoteItem(id=item_a_id, owner_id=owner_a, title="A"))
    db.insert_item(NoteItem(id=item_b_id, owner_id=owner_b, title="B"))

    assert db.resolve_item_id(owner_a, "01234567") == item_a_id
    assert db.resolve_item_id(owner_b, "01234567") == item_b_id
    assert db.update_item(db.resolve_item_id(owner_a, "01234567"), {"title": "A2"}, owner_a)
    assert db.get_item(item_a_id, owner_id=owner_a).title == "A2"
    assert db.get_item(item_b_id, owner_id=owner_b).title == "B"


def test_database_default_event_collection_id_uses_full_uuid(db):
    collection_id = db.create_event_collection(
        {"owner_id": "uuid-default-collection-owner", "kind": "multi_node", "title": "默认集合 ID"}
    )

    assert is_canonical_internal_id(collection_id)
    assert public_id(collection_id) == collection_id[:8]


def test_database_rejects_ambiguous_short_id_without_touching_rows(db):
    owner_id  = "uuid-ambiguous-owner"
    first_id  = "deadbeef" + "0" * 24
    second_id = "deadbeef" + "1" * 24
    db.insert_item(NoteItem(id=first_id, owner_id=owner_id, title="first"))
    db.insert_item(NoteItem(id=second_id, owner_id=owner_id, title="second"))

    with pytest.raises(AmbiguousIdentifierException) as captured:
        db.resolve_item_id(owner_id, "deadbeef")
    assert first_id in captured.value.user_message and second_id in captured.value.user_message

    with pytest.raises(AmbiguousIdentifierException):
        asyncio.run(NoteHandler(db).edit_note(owner_id, "deadbeef wrong"))
    assert db.get_item(first_id, owner_id=owner_id).title == "first"
    assert db.get_item(second_id, owner_id=owner_id).title == "second"


def test_event_graph_rejects_short_id_shared_by_leaf_and_collection(db):
    owner_id      = "uuid-event-namespace-owner"
    leaf_id       = "badc0ffe" + "0" * 24
    collection_id = "badc0ffe" + "1" * 24
    db.insert_item(EventItem(id=leaf_id, owner_id=owner_id, title="叶子"))
    db.create_event_collection(
        {"id": collection_id, "owner_id": owner_id, "kind": "multi_node", "title": "集合"}
    )

    with pytest.raises(AmbiguousIdentifierException):
        load_event_family(db, owner_id, "badc0ffe")


def test_reminder_commands_show_short_id_and_confirmation_resolves_it(db, monkeypatch):
    owner_id    = "uuid-reminder-owner"
    item_id     = "facefeed" + "2" * 24
    remind_time = "2035-08-25T18:00:00+00:00"
    event       = EventItem(
        id           = item_id,
        owner_id     = owner_id,
        title        = "UUID 提醒",
        start_time   = remind_time,
        remind_times = [remind_time],
    )
    db.insert_item(event)

    freeze_pendo_reminder_clock(monkeypatch, datetime.fromisoformat(remind_time))
    [claim] = ReminderService(db).claim_due_reminders()
    message = claim["message"]
    assert f"/pendo confirm {event.display_id}" in message
    assert f"/pendo snooze {event.display_id} 10m" in message
    assert item_id not in message

    assert db.complete_reminder(item_id, remind_time, claim["claim_token"])
    confirmed = asyncio.run(handle_confirm(owner_id, event.display_id, db))
    assert confirmed["status"] == "success"
    logs = db.get_reminder_logs(item_id)
    assert len(logs) == 1
    assert logs[0]["confirmed_at"] is not None


def test_web_returns_conflict_for_ambiguous_short_id(client, web, db):
    owner_id  = "uuid-web-ambiguous-owner"
    first_id  = "decafbad" + "0" * 24
    second_id = "decafbad" + "1" * 24
    db.insert_item(NoteItem(id=first_id, owner_id=owner_id, title="first"))
    db.insert_item(NoteItem(id=second_id, owner_id=owner_id, title="second"))
    log_in(client, web, owner_id)
    response = client.get("/api/items/decafbad")

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert "请使用完整 ID" in payload["message"]
    assert first_id in payload["message"]
    assert second_id in payload["message"]
