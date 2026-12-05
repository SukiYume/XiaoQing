"""日记查看、删除、情绪分析和 AI 建议。"""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

import pytest

from core.session import Session
from plugins.pendo.handlers.diary import DiaryHandler
from plugins.pendo.services.ai_parser import AIParser


class TestDiaryViewAndDelete:
    def test_view_diary_by_id_returns_full_entry(self, db):

        from plugins.pendo.handlers.diary import DiaryHandler
        from plugins.pendo.models.item import DiaryItem

        diary = DiaryItem(
            owner_id   = "u1",
            title      = "2026-03-28 日记",
            content    = "今天周六，十点多醒来，去华贸天地吃饭。",
            entry_time = "2026-03-28T13:32:59+00:00",
            diary_date = "2026-03-28",
            created_at = "2026-03-28T21:41:10",
            updated_at = "2026-03-28T21:41:10",
        )
        db.insert_item(diary, "82d34407")

        handler = DiaryHandler(db=db)
        result = asyncio.run(handler.view_diary("u1", "82d34407"))

        assert result["status"] == "success"
        assert "2026-03-28 的日记条目" in result["message"]
        assert "82d34407" in result["message"]
        assert "今天周六，十点多醒来" in result["message"]
        assert "21:32" in result["message"]

    def test_delete_diary_by_id_deletes_entry(self, db):

        from plugins.pendo.handlers.diary import DiaryHandler
        from plugins.pendo.models.item import DiaryItem

        diary = DiaryItem(
            owner_id   = "u1",
            title      = "2026-03-28 日记",
            content    = "今天周六，十点多醒来。",
            diary_date = "2026-03-28",
            created_at = "2026-03-28T21:41:10",
            updated_at = "2026-03-28T21:41:10",
        )
        db.insert_item(diary, "82d34407")

        handler = DiaryHandler(db=db)
        result = asyncio.run(handler.delete_diary("u1", "82d34407"))

        assert result["status"] == "success"
        assert "已删除 2026-03-28 的日记" in result["message"]
        assert db.get_item("82d34407", "u1") is None


class TestDiaryMoodAnalysis:
    def test_add_diary_creates_separate_entry_with_ai_mood(self, db):

        from plugins.pendo.handlers.diary import DiaryHandler
        from plugins.pendo.models.item import DiaryItem

        class _FakeAiParser:
            def __init__(self):
                self.calls = []

            async def analyze_diary_mood(self, text, user_id):
                self.calls.append(text)
                return "happy", 8

        ai_parser = _FakeAiParser()

        diary = DiaryItem(
            owner_id   = "u1",
            title      = "2026-03-28 日记",
            content    = "早上出门。",
            diary_date = "2026-03-28",
            mood       = "calm",
            mood_score = 5,
            category   = "日记",
            created_at = "2026-03-28T21:41:10",
            updated_at = "2026-03-28T21:41:10",
        )
        db.insert_item(diary, "dia12345")

        handler = DiaryHandler(db=db, ai_parser=ai_parser)
        result = asyncio.run(handler.add_diary("u1", "2026-03-28 晚上玩得很开心", None))

        original = db.get_item("dia12345", "u1")
        created  = db.get_item(result["item_id"], "u1")
        entries  = db.query_items_by_date_range(
            "u1",
            "diary",
            "diary_date",
            "2026-03-28",
            "2026-03-28",
        )

        assert result["status"] == "success"
        assert len(ai_parser.calls) == 1
        assert "早上出门。" not in ai_parser.calls[0]
        assert "晚上玩得很开心" in ai_parser.calls[0]
        assert original is not None
        assert original.mood == "calm"
        assert created is not None
        assert created.mood == "happy"
        assert created.mood_score == 8
        assert len(entries) == 2

    def test_add_diary_backfill_date_keeps_entry_time_on_diary_date(self, db):

        from plugins.pendo.handlers.diary import DiaryHandler

        handler = DiaryHandler(db=db, ai_parser=None)
        result = asyncio.run(
            handler.add_diary(
                "u1",
                "2026-01-31 mood:happy score:8 favorite:false 补写这一天。",
                None,
            )
        )

        saved = db.get_item(result["item_id"], "u1")

        assert result["status"] == "success"
        assert saved is not None
        assert saved.diary_date == "2026-01-31"
        assert (
            datetime.fromisoformat(saved.entry_time)
            .astimezone(ZoneInfo("Asia/Shanghai"))
            .date()
            .isoformat()
            == "2026-01-31"
        )
        assert saved.mood == "happy"
        assert saved.mood_score == 8
        assert saved.is_favorite is False

    def test_add_diary_rejects_score_without_mood_when_out_of_range(self, db):

        from plugins.pendo.handlers.diary import DiaryHandler

        handler = DiaryHandler(db=db, ai_parser=None)
        result = asyncio.run(
            handler.add_diary(
                "u1",
                "2026-01-31 score:99 补写这一天。",
                None,
            )
        )

        assert result["status"] == "error"
        assert "mood_score" in result["message"]
        assert (
            db.query_items_by_date_range("u1", "diary", "diary_date", "2026-01-31", "2026-01-31")
            == []
        )

    def test_create_diary_rejects_out_of_range_score_and_unsupported_template_answers(self, db):

        from plugins.pendo.handlers.diary import DiaryHandler

        handler = DiaryHandler(db=db, ai_parser=None)
        result = asyncio.run(
            handler.create_diary(
                "u1",
                "2026-03-28",
                {
                    "content"         : "今天记录一下。",
                    "mood"            : "happy",
                    "mood_score"      : 99,
                    "template_answers": "legacy text",
                },
            )
        )

        assert result["status"] == "error"
        assert "mood_score" in result["message"]

        template_result = asyncio.run(
            handler.create_diary(
                "u1",
                "2026-03-28",
                {
                    "content"         : "今天记录一下。",
                    "mood"            : "happy",
                    "mood_score"      : 8,
                    "template_answers": "legacy text",
                },
            )
        )

        assert template_result["status"] == "error"
        assert "template_answers" in template_result["message"]
        assert (
            db.query_items_by_date_range("u1", "diary", "diary_date", "2026-03-28", "2026-03-28")
            == []
        )


@pytest.mark.asyncio
async def test_diary_creation_observes_current_mood_analysis_consent(db):
    model = SimpleNamespace(
        complete=AsyncMock(return_value=SimpleNamespace(content='{"mood":"calm","mood_score":6}'))
    )
    parser = AIParser(context=SimpleNamespace(capabilities=SimpleNamespace(ai=model)), db=db)
    handler = DiaryHandler(db, ai_parser=parser)
    for consent in (None, True, False):
        if consent is not None:
            db.update_user_settings("u1", {"settings_json": {"ai_sensitive_data_consent": consent}})
        model.complete.reset_mock()
        result = await handler.create_diary("u1", "2026-03-28", {"content": "周六去吃饭。"})
        assert result["status"] == "success"
        saved = db.get_item(result["item_id"], "u1")
        if consent:
            assert model.complete.await_count == 1
            assert saved.mood == "calm" and saved.mood_score == 6
        else:
            model.complete.assert_not_awaited()


def test_diary_add_treats_leading_relative_future_word_as_content(db):
    handler = DiaryHandler(db)
    created = asyncio.run(handler.handle("10001", "add 明天 要考试了，有点紧张 mood:anxious", None))
    diary   = db.get_item(created["item_id"], "10001")
    zone    = asyncio.run(handler._user_zone("10001"))

    assert diary.diary_date == datetime.now(zone).strftime("%Y-%m-%d")
    assert diary.content == "明天 要考试了，有点紧张"

    dated = asyncio.run(handler.handle("10001", "add 昨天 补一篇 mood:calm", None))
    assert db.get_item(dated["item_id"], "10001").content == "补一篇"


def test_diary_template_keeps_answers_when_saving_fails(db):
    handler           = DiaryHandler(db)
    ended: list[bool] = []

    async def end_session() -> None:
        ended.append(True)

    context = SimpleNamespace(end_session=end_session)
    prompts = ["第一件好事:", "第二件好事:"]
    session = Session(
        10001,
        None,
        "pendo",
        data={
            "type"       : "diary_template",
            "template_id": "three_good",
            "diary_date" : "2031-05-01",
            "prompts"    : prompts,
            "step"       : 1,
            "answers"    : ["早起跑步"],
        },
    )

    failed = asyncio.run(handler.handle_session_message("10001", "长" * 50_001, context, session))

    assert failed["status"] == "info"
    assert "前面的回答已保留" in failed["message"]
    assert ended == []
    assert (session.get("step"), session.get("answers")) == (1, ["早起跑步"])

    saved = asyncio.run(handler.handle_session_message("10001", "读完一本书", context, session))
    assert saved["status"] == "success"
    assert ended == [True]
    assert "读完一本书" in db.get_item(saved["item_id"], "10001").content
