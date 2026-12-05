"""参数校验、触发词、会话和导出命令。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from core.message import PluginRequest
from core.router import resolve_catalog_invocation
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.pendo_test_support import seed_sent_reminder


class TestCommandValidation:
    def test_note_add_invalid_category_returns_validation_error(self, db):

        from plugins.pendo.handlers.note import NoteHandler

        handler = NoteHandler(db)
        result  = asyncio.run(
            handler.create_note(
                "u-note-validation",
                "title:bad content body cat:<script>",
                SimpleNamespace(),
            )
        )

        assert result["status"] == "error"
        assert "分类名只能包含" in result["message"]
        assert db.get_items("u-note-validation", filters={"type": "note"}) == []

    def test_todo_add_invalid_priority_is_rejected(self, db):

        from plugins.pendo.handlers.task import TaskHandler

        handler = TaskHandler(db)
        result  = asyncio.run(
            handler.add_task(
                "u-task-validation",
                "非法优先级 p:9 cat:测试",
                SimpleNamespace(),
            )
        )

        assert result["status"] == "error"
        assert "优先级必须在1-5之间" in result["message"]
        assert db.get_items("u-task-validation", filters={"type": "task"}) == []


@pytest.mark.asyncio
async def test_help_uses_the_published_catalog_for_overview_sections_and_aliases(db, tmp_path):
    from core.router import resolve_catalog_invocation
    from plugins.pendo import main as pendo
    from tests.helpers.assertions import text_segments_text
    from tests.helpers.pendo_test_support import pendo_service_context

    with pendo_service_context(db, tmp_path) as context:

        async def help_for(query):
            result = await pendo.handle(
                PluginRequest(
                    command="pendo", args=f"help {query}".strip(), event={"user_id": 1001}
                ),
                context,
            )
            return text_segments_text(result)

        overview = await help_for("")
        assert "• /pendo event" in overview
        assert "/pendo export <文件名>" not in overview
        assert "/pendo export <文件名> [范围] [类型]" in await help_for("export")
        root = next(node for node in context.get_command_catalog() if node.name == "pendo")
        for alias, canonical in (
            ("calendar", "event"),
            ("idea", "note"),
            ("journal", "diary"),
            ("config", "settings"),
        ):
            assert await help_for(alias) == await help_for(canonical)
        for query in ("ledger add", "记账 add", "ledger edit", "event reminders set"):
            node = resolve_catalog_invocation(root, query).node
            text = await help_for(query)
            assert node.usage in text and node.help_text in text
            assert all(example in text for example in node.examples)


class TestSessions:
    def test_unknown_session_type_is_ended_so_user_can_restart(self):

        from plugins.pendo.commands import session as session_module

        end_calls = []

        class _Context:
            async def end_session(self):
                end_calls.append(True)
                return True

        result = asyncio.run(
            session_module.handle_session_message(
                "1001",
                "任意消息",
                {"type": "removed_session_type"},
                _Context(),
            )
        )

        assert result == {
            "status" : "error",
            "message": "未知的会话类型: removed_session_type",
        }
        assert end_calls == [True]

    def test_event_sessions_with_corrupt_data_end_session(self):

        from plugins.pendo.commands import session as session_module

        end_calls = []

        class _Context:
            async def end_session(self):
                end_calls.append(True)
                return True

        conflict_result = asyncio.run(
            session_module.handle_event_conflict_session(
                "1001",
                "是",
                {"data": "corrupt"},
                _Context(),
            )
        )
        info_result = asyncio.run(
            session_module.handle_event_info_session(
                "1001",
                "明天九点",
                {"data": "corrupt"},
                _Context(),
            )
        )

        expected = {"status": "error", "message": "日程会话状态损坏，请重新创建"}
        assert conflict_result == expected
        assert info_result == expected
        assert end_calls == [True, True]

    def test_event_info_only_fills_missing_fields_and_uses_original_offsets(self):

        from plugins.pendo.commands import session as session_module

        created      = []
        offset_calls = []
        end_calls    = []

        class _EventHandler:
            async def create_event(self, user_id, parsed_data, allow_conflict=False):
                created.append((user_id, dict(parsed_data), allow_conflict))
                return {"status": "success", "message": "ok"}

        class _AiParser:
            async def parse_event_with_ai(self, text, user_id, *, partial=False):
                assert partial is True
                return {
                    "title"         : "补充消息不应覆盖标题",
                    "content"       : "补充消息不应覆盖正文",
                    "start_time"    : "2030-01-02T09:00:00",
                    "remind_offsets": ["提前1小时"],
                }

            def build_remind_times_from_offsets(self, start_time, offsets, user_id=None):
                offset_calls.append((start_time, list(offsets), user_id))
                return ["2030-01-02T08:30:00"]

        class _Context:
            def __init__(self):
                self.state = {
                    "pendo_runtime": {
                        "services": {
                            "event_handler": _EventHandler(),
                            "ai_parser"    : _AiParser(),
                        }
                    }
                }

            async def end_session(self):
                end_calls.append(True)
                return True

        result = asyncio.run(
            session_module.handle_event_info_session(
                "1001",
                "明天九点",
                {
                    "data": {
                        "owner_id"      : "forged-owner",
                        "parse_source"  : "old",
                        "title"         : "原始标题",
                        "content"       : "原始正文",
                        "remind_offsets": [" 提前30分钟 "],
                    }
                },
                _Context(),
            )
        )

        assert result == {"status": "success", "message": "ok"}
        assert created == [
            (
                "1001",
                {
                    "title"       : "原始标题",
                    "content"     : "原始正文",
                    "start_time"  : "2030-01-02T09:00:00",
                    "remind_times": ["2030-01-02T08:30:00"],
                    "type"        : "event",
                },
                False,
            )
        ]
        assert offset_calls == [("2030-01-02T09:00:00", ["提前30分钟"], "1001")]
        assert end_calls == [True]

    def test_active_session_with_missing_raw_message_routes_explicit_command(self, db, tmp_path):

        from plugins.pendo import main as pendo_main
        from plugins.pendo.utils import db_ops

        args = "todo add CX_RAW_FALLBACK"
        root = next(
            spec.catalog
            for spec in shipped_commands("pendo", pendo_main.handle)
            if spec.name == "pendo"
        )
        context = SimpleNamespace(
            metrics          = None,
            data_dir         = tmp_path / "pendo-data",
            state            = {},
            current_user_id  = 1001,
            current_group_id = None,
            session_manager  = SimpleNamespace(
                peek=AsyncMock(return_value=SimpleNamespace(plugin_name="pendo"))
            ),
            end_session=AsyncMock(return_value=True),
            command_invocation  = resolve_catalog_invocation(root, args),
            get_command_catalog = lambda: (root,),
        )
        db_ops.set_database_singleton(db)
        try:
            result = asyncio.run(
                pendo_main.handle(
                    PluginRequest(
                        command = "pendo",
                        args    = args,
                        event   = {
                            "user_id"     : 1001,
                            "message_type": "private",
                            "raw_message" : None,
                        },
                    ),
                    context,
                )
            )
        finally:
            db_ops.set_database_singleton(None)

        assert result and result[0]["type"] == "text"
        context.session_manager.peek.assert_awaited_once_with(1001, None)
        context.end_session.assert_awaited_once()
        tasks = db.get_items("1001", filters={"type": "task"})
        assert [task.title for task in tasks] == ["CX_RAW_FALLBACK"]

    def test_event_info_session_keeps_new_conflict_session_active(self):

        from plugins.pendo.commands import session as session_module

        create_calls = []
        end_calls    = []

        class _Context:
            async def create_session(self, initial_data=None, timeout=300.0):
                create_calls.append((initial_data, timeout))

            async def end_session(self):
                end_calls.append(True)
                return True

        class _EventHandler:
            async def create_event(self, user_id, parsed_data, allow_conflict=False):
                return {
                    "status": "need_confirm",
                    "data"  : {"title": parsed_data.get("title", "会议")},
                }

        class _AiParser:
            async def parse_event_with_ai(self, text, user_id, *, partial=False):
                assert partial is True
                return {"title": "会议"}

        context       = _Context()
        context.state = {
            "pendo_runtime": {
                "services": {"event_handler": _EventHandler(), "ai_parser": _AiParser()}
            }
        }

        result = asyncio.run(
            session_module.handle_event_info_session(
                "u1", "补充信息", {"data": {"title": "会议"}}, context
            )
        )

        assert result["status"] == "need_confirm"
        assert len(create_calls) == 1
        assert end_calls == []


class TestOperationsAndExport:
    def test_confirm_handles_aware_reminder_times(self, db):
        from plugins.pendo.commands.operations import handle_confirm

        now = datetime.now(UTC).replace(microsecond=0)
        item_id = db.insert_item(
            {
                "owner_id"    : "u1",
                "type"        : "event",
                "title"       : "带时区提醒",
                "start_time"  : (now + timedelta(hours=5)).isoformat(),
                "remind_times": [
                    (now - timedelta(minutes=30))
                    .astimezone(timezone(timedelta(hours=8)))
                    .isoformat(),
                    (now + timedelta(hours=1)).astimezone(timezone(timedelta(hours=8))).isoformat(),
                ],
            }
        )
        sent_time = db.get_item(item_id, "u1").remind_times[0]
        seed_sent_reminder(db, item_id, sent_time)

        result = asyncio.run(handle_confirm("u1", item_id, db))

        assert result["status"] == "success"
        assert "后续还有 1 个提醒" in result["message"]
        confirmed = {row["remind_time"]: row for row in db.get_reminder_logs(item_id)}
        assert confirmed[sent_time]["user_action"] == "confirmed"
        assert [row["state"] for row in confirmed.values()] == ["confirmed", "pending"]

    def test_snooze_keeps_future_aware_reminders(self, db):
        from plugins.pendo.commands.operations import handle_snooze

        now = datetime.now(UTC).replace(microsecond=0)
        past_time = (now - timedelta(minutes=90)).astimezone(timezone(timedelta(hours=8)))
        later_time = (now + timedelta(hours=1)).astimezone(timezone(timedelta(hours=8)))
        item_id = db.insert_item(
            {
                "owner_id"    : "u1",
                "type"        : "event",
                "title"       : "延后测试",
                "start_time"  : (now + timedelta(hours=5)).isoformat(),
                "remind_times": [past_time.isoformat(), later_time.isoformat()],
            }
        )
        stored_later = db.get_item(item_id, "u1").remind_times[1]

        result = asyncio.run(handle_snooze("u1", f"{item_id} 10m", db))

        assert result["status"] == "success"
        snoozed, kept = db.get_item(item_id, "u1").remind_times
        assert kept == stored_later
        assert timedelta(minutes=9) < datetime.fromisoformat(snoozed) - now < timedelta(minutes=11)
        shown = datetime.fromisoformat(snoozed).astimezone(ZoneInfo("Asia/Shanghai"))
        assert result["message"] == f"已将提醒延后到: {shown:%m月%d日 %H:%M}"
        assert {row["state"] for row in db.get_reminder_logs(item_id)} == {"pending"}

    def test_snooze_missing_args_returns_error_result(self):

        from plugins.pendo.commands.operations import handle_snooze

        result = asyncio.run(handle_snooze("u1", "", None))

        assert result["status"] == "error"
        assert "请指定要延后的条目ID和时间" in result["message"]

    def test_export_markdown_writes_single_file_and_filters_types(self, tmp_path):

        from plugins.pendo.services.exporter import ExporterService

        event_item = SimpleNamespace(
            id           = "evt1",
            type         = "event",
            title        = "项目周会",
            category     = "工作",
            tags         = ["会议"],
            created_at   = "2026-03-10T09:00:00",
            updated_at   = "2026-03-10T10:00:00",
            start_time   = "2026-03-12T09:30:00",
            end_time     = "2026-03-12T10:30:00",
            location     = "腾讯会议",
            remind_times = ["2026-03-12T09:00:00"],
            notes        = "带上进度表",
            content      = "讨论本周排期",
        )
        task_item = SimpleNamespace(
            id           = "todo1",
            type         = "task",
            title        = "提交周报",
            category     = "工作",
            tags         = ["例行"],
            created_at   = "2026-03-08T08:00:00",
            updated_at   = "2026-03-09T08:00:00",
            plan_date    = "2026-03-15",
            deadline_at  = "2026-03-15T18:00:00",
            priority     = 2,
            status       = "open",
            completed_at = None,
            cancelled_at = None,
            content      = "同步给导师和组会群",
        )
        note_item = SimpleNamespace(
            id         = "note1",
            type       = "note",
            title      = "研究想法",
            category   = "灵感",
            tags       = ["论文"],
            created_at = "2026-03-11T08:00:00",
            updated_at = "2026-03-11T08:30:00",
            content    = "这条不应该被导出到 event,todo 结果里",
        )

        class _Repo:
            def get_all_items(self, user_id, filters, *, page_size):
                assert page_size == 500
                item_type = filters.get("type")
                if item_type == "event":
                    return [event_item]
                if item_type == "task":
                    return [task_item]
                if item_type == "note":
                    return [note_item]
                return []

        _repo              = _Repo()
        _repo.log_transfer = lambda **kwargs: 1
        service            = ExporterService(_repo, tmp_path)
        result             = service.export_markdown(
            "u1",
            "工作档案 2026-03-01..2026-03-31 event,todo",
        )

        assert result["status"] == "success"
        assert result["record_count"] == 2
        assert result["file_name"] == "工作档案.md"

        exported = (tmp_path / "u1" / "工作档案.md").read_text(encoding="utf-8")
        assert "# Pendo 导出档案 · 工作档案" in exported
        assert "## 导出摘要" in exported
        assert "## 日程" in exported
        assert "## 待办" in exported
        assert "项目周会" in exported
        assert "提交周报" in exported
        assert "研究想法" not in exported

    def test_export_markdown_includes_note_references(self, tmp_path):

        from plugins.pendo.services.exporter import ExporterService

        note_item = SimpleNamespace(
            id         = "note1",
            type       = "note",
            title      = "读书摘录",
            category   = "学习",
            tags       = ["阅读"],
            created_at = "2026-03-11T08:00:00",
            updated_at = "2026-03-11T08:30:00",
            content    = "正文",
            references = [
                {
                    "kind" : "item",
                    "id"   : "1234abcd" + "0" * 24,
                    "type" : "task",
                    "title": "整理卡片",
                }
            ],
        )

        class _Repo:
            def get_all_items(self, user_id, filters, *, page_size):
                assert page_size == 500
                return [note_item] if filters.get("type") == "note" else []

        _repo              = _Repo()
        _repo.log_transfer = lambda **kwargs: 1
        service            = ExporterService(_repo, tmp_path)
        result             = service.export_markdown("u1", "笔记档案 note")

        assert result["status"] == "success"
        exported = (tmp_path / "u1" / "笔记档案.md").read_text(encoding="utf-8")
        assert "**关联条目**" in exported
        assert "- 待办: 整理卡片 (`1234abcd`)" in exported
        assert "1234abcd" + "0" * 24 not in exported

    def test_export_markdown_requires_filename(self, tmp_path):

        from plugins.pendo.services.exporter import ExporterService

        service = ExporterService(SimpleNamespace(), tmp_path)
        result  = service.export_markdown("u1", "")

        assert result["status"] == "error"
        assert "请提供导出文件名" in result["message"]

    def test_export_markdown_uses_event_collection_context(self, tmp_path):

        from plugins.pendo.services.exporter import ExporterService

        event_item = SimpleNamespace(
            id                    = "conf2026_m01",
            owner_id              = "u1",
            type                  = "event",
            title                 = "摘要截止",
            category              = "未分类",
            tags                  = [],
            created_at            = "2026-03-01T09:00:00",
            updated_at            = "2026-03-01T09:00:00",
            start_time            = "2026-03-05T09:00:00",
            end_time              = None,
            location              = "",
            remind_times          = [],
            notes                 = "节点备注",
            content               = "",
            event_collection_id   = "conf2026",
            event_collection_kind = "multi_node",
        )

        class _Repo:
            def get_all_items(self, user_id, filters, *, page_size):
                assert page_size == 500
                return [event_item] if filters.get("type") == "event" else []

            def get_event_collection(self, collection_id, owner_id=None):
                return {
                    "id"      : collection_id,
                    "kind"    : "multi_node",
                    "title"   : "FRB2026会议",
                    "category": "学术",
                    "location": "上海",
                    "notes"   : "整体备注",
                }

        _repo              = _Repo()
        _repo.log_transfer = lambda **kwargs: 1
        service            = ExporterService(_repo, tmp_path)
        result             = service.export_markdown("u1", "日程导出 event")

        assert result["status"] == "success"
        exported = (tmp_path / "u1" / "日程导出.md").read_text(encoding="utf-8")
        assert "### 01. FRB2026会议 · 摘要截止" in exported
        assert "| 分类 | 学术 |" in exported
        assert "| 地点 | 上海 |" in exported
        assert "- 集合标题: FRB2026会议" in exported
        assert "- 集合类型: multi_node" in exported
