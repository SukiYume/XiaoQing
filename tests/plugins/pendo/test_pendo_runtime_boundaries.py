"""Pendo 配置发布、路由、导出、Web 与生命周期边界。"""

from __future__ import annotations

import asyncio
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.sdk.interfaces import PluginCapabilities
from plugins.pendo.core.exceptions import AmbiguousIdentifierException
from plugins.pendo.models.item import DiaryItem, EventItem, LedgerItem, NoteItem, TaskItem
from plugins.pendo.services.event_graph import load_event_family
from plugins.pendo.services.reminder import ReminderService
from plugins.pendo.services.runtime import PendoRuntimeService
from plugins.pendo.utils import db_ops
from plugins.pendo.utils.identifiers import is_canonical_internal_id, public_id, public_id_matches
from tests.helpers import private_scope
from tests.helpers.assertions import logged_events
from tests.helpers.pendo_test_support import insert_item, reset_pendo_runtime_config


class TestPendoRuntimeBoundaries:
    def test_runtime_config_rejects_stale_and_conflicting_revisions(self):
        from plugins.pendo.config import PendoConfig

        reset_pendo_runtime_config()
        assert PendoConfig.configure({"web_port": 12_010}, settings_revision=10)

        assert not PendoConfig.configure({"web_port": 12_009}, settings_revision=9)
        assert PendoConfig.runtime().web_port == 12_010

        with pytest.raises(RuntimeError, match="same revision"):
            PendoConfig.configure({"web_port": 12_011}, settings_revision=10)

        assert PendoConfig.runtime().web_port == 12_010

    async def test_init_reads_demo_switch_from_global_config(self, monkeypatch, tmp_path):
        from plugins.pendo import main as pendo_main
        from plugins.pendo.config import PendoConfig
        from plugins.pendo.web import server as web_server
        from tests.helpers.settings_snapshot import settings_snapshot

        web_starts = []

        initial_snapshot = settings_snapshot(
            config   = {"plugins": {"pendo": {"web_enabled": False, "web_demo_enabled": True}}},
            revision = 1,
        )
        context = SimpleNamespace(
            config                = initial_snapshot.config,
            config_manager        = None,
            capabilities          = PluginCapabilities(),
            state                 = {},
            data_dir              = tmp_path / "plugin-data" / "pendo",
            get_settings_snapshot = lambda: initial_snapshot,
        )

        # Web 监听是边界：不真的启动 uvicorn，只记录启动时已发布的端点。
        def fake_start(db):
            runtime = PendoConfig.runtime()
            web_starts.append((db, runtime.web_host, runtime.web_port))
            return True

        monkeypatch.setattr(web_server, "is_running", lambda: False)
        monkeypatch.setattr(web_server, "start", fake_start)
        reset_pendo_runtime_config()
        db_ops.set_database_singleton(None)

        await pendo_main.init(context)
        try:
            database = pendo_main._runtime_service.database
            assert database is not None
            connection = database.get_connection()

            assert PendoConfig.runtime().web_demo_enabled is True
            assert Path(database.db_path) == context.data_dir / PendoConfig.DB_FILENAME
            before = PendoConfig.runtime()
            assert (before.web_enabled, before.web_host, before.web_port) == (
                False,
                "127.0.0.1",
                12001,
            )
            assert web_starts == []

            await pendo_main.shutdown(context)

            assert context.state["pendo_runtime"] == {}
            with pytest.raises(sqlite3.ProgrammingError, match="closed"):
                connection.execute("SELECT 1")
            assert db_ops.detach_database_singleton() is None
        finally:
            await pendo_main.shutdown(context)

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

    def test_start_web_server_does_not_start_when_old_server_cannot_stop(self, monkeypatch):
        from plugins.pendo.services.runtime import PendoRuntimeService
        from plugins.pendo.web import server as web_server

        calls = []
        state = {"running": True}

        monkeypatch.setattr(web_server, "is_running", lambda: state["running"])

        def fake_stop():
            calls.append("stop")
            return False

        def fake_start(_db):
            calls.append("start")
            return True

        monkeypatch.setattr(web_server, "stop", fake_stop)
        monkeypatch.setattr(web_server, "start", fake_start)

        assert PendoRuntimeService().start_web(object()) is False
        assert calls == ["stop"]

    def test_shutdown_retains_resources_until_web_stops(self, monkeypatch):
        from plugins.pendo import main as pendo_main
        from plugins.pendo.services.runtime import PendoRuntimeService
        from plugins.pendo.web import server as web_server

        cleaned = []
        database = SimpleNamespace(cleanup=lambda: cleaned.append("db"))
        service = PendoRuntimeService()
        service.adopt_database(database)
        stopped = [False]

        # Web 监听是边界：停不掉时 stop() 为假且服务线程仍在运行。
        monkeypatch.setattr(web_server, "stop", lambda *_args, **_kwargs: stopped[0])
        monkeypatch.setattr(web_server, "is_managed_running", lambda: not stopped[0])
        runtime = {"services": {"ready": True}, "lifecycle_service": service}
        context = SimpleNamespace(state={"pendo_runtime": runtime})

        asyncio.run(pendo_main.shutdown(context))
        assert cleaned == []
        assert service.database is database
        assert runtime["services"] == {"ready": True}
        stopped[0] = True
        asyncio.run(pendo_main.shutdown(context))
        assert cleaned == ["db"]
        assert service.database is None
        assert runtime == {}

    def test_run_scheduled_task_propagates_cancellation(self, caplog):
        from plugins.pendo import main as pendo_main

        metrics: list[tuple[str, float, bool]] = []

        class _Metrics:
            async def record_plugin_execution(self, plugin, name, duration, *, is_error=False):
                assert plugin == "pendo"
                metrics.append((name, duration, is_error))

        context = SimpleNamespace(metrics=_Metrics())

        async def cancelled_task():
            raise asyncio.CancelledError()

        with caplog.at_level("INFO"), pytest.raises(asyncio.CancelledError):
            asyncio.run(pendo_main._run_scheduled_task(context, "daily_briefings", cancelled_task))
        assert metrics and metrics[0][0] == "scheduled.daily_briefings"
        assert metrics[0][2] is False
        assert [
            event.fields["task"] for event in logged_events(caplog, "scheduled_task.cancelled")
        ] == ["daily_briefings"]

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

        result = asyncio.run(handler.list_tasks("u1", "done page:2", {}))

        assert result["status"] == "success"
        message = result["message"]
        assert "📂 work" in message
        assert "w3" in message
        assert "w7" in message
        assert "w1" not in message


class _DummyDatabase:
    def __init__(self, path: str = ":memory:") -> None:
        self.db_path       = path
        self.cleanup_count = 0

    def cleanup(self) -> None:
        self.cleanup_count += 1


def test_runtime_owns_database_path_and_closes_shared_object_once(tmp_path):
    db_ops.set_database_singleton(None)
    service = PendoRuntimeService()
    context = SimpleNamespace(data_dir=tmp_path / "pendo")

    database = service.open_database(context, _DummyDatabase)
    assert service.database is database
    assert service.database_path == context.data_dir / "pendo.db"
    assert db_ops.get_database(SimpleNamespace()) is database

    assert service.close_databases() == ()
    assert database.cleanup_count == 1
    assert service.database is None
    assert service.database_path is None


def test_runtime_never_overwrites_another_database_generation(tmp_path):
    existing                         = _DummyDatabase("existing")
    candidates: list[_DummyDatabase] = []
    db_ops.set_database_singleton(existing)
    service = PendoRuntimeService()

    def factory(path: str) -> _DummyDatabase:
        candidate = _DummyDatabase(path)
        candidates.append(candidate)
        return candidate

    try:
        with pytest.raises(RuntimeError, match="already owned"):
            service.open_database(SimpleNamespace(data_dir=tmp_path), factory)

        assert service.database is None
        assert len(candidates) == 1
        assert candidates[0].cleanup_count == 1
        assert db_ops.get_database(SimpleNamespace()) is existing
    finally:
        db_ops.set_database_singleton(None)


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
    assert db.update_item("01234567", {"title": "A2"}, owner_id=owner_a)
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
    assert captured.value.matched_ids == [first_id, second_id]

    with pytest.raises(AmbiguousIdentifierException):
        db.update_item("deadbeef", {"title": "wrong"}, owner_id=owner_id)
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


def test_reminder_commands_show_short_id_and_confirmation_resolves_it(db):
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

    message = ReminderService(db)._build_reminder_message(event, remind_time)
    assert f"/pendo confirm {event.display_id}" in message
    assert f"/pendo snooze {event.display_id} 10m" in message
    assert item_id not in message

    db.confirm_reminder(
        event.display_id, owner_id=owner_id, remind_time=remind_time, allow_future=True
    )
    logs = db.get_reminder_logs(item_id)
    assert len(logs) == 1
    assert logs[0]["confirmed_at"] is not None


def test_web_returns_conflict_for_ambiguous_short_id(client, db):
    from plugins.pendo.web.deps import get_current_user

    owner_id  = "uuid-web-ambiguous-owner"
    first_id  = "decafbad" + "0" * 24
    second_id = "decafbad" + "1" * 24
    db.insert_item(NoteItem(id=first_id, owner_id=owner_id, title="first"))
    db.insert_item(NoteItem(id=second_id, owner_id=owner_id, title="second"))
    client.app.dependency_overrides[get_current_user] = lambda: owner_id
    try:
        response = client.get("/api/items/decafbad")
    finally:
        client.app.dependency_overrides.pop(get_current_user, None)

    assert response.status_code == 409
    payload = response.json()
    assert payload["ok"] is False
    assert "请使用完整 ID" in payload["message"]
    assert first_id in payload["message"]
    assert second_id in payload["message"]
