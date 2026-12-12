"""Smalltalk 的路由、持久化、provider 与异常边界测试。"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from plugins.smalltalk import main as smalltalk
from tests.helpers import group_scope
from tests.helpers.assertions import text_segments_text
from tests.helpers.settings_snapshot import settings_snapshot


class _Context:
    def __init__(
        self, data_dir: Path, *, user_id: int | None = 123, group_id: int | None = None
    ) -> None:
        self.principal = (
            PluginPrincipal(
                kind="user", user_id=user_id, group_id=group_id, is_private=group_id is None
            )
            if user_id is not None
            else PluginPrincipal(kind="lifecycle")
        )
        self.data_dir         = data_dir
        self.current_user_id  = user_id
        self.current_group_id = group_id
        self.request_id       = "smalltalk-test-request"
        self.config: object   = {"plugins": {"smalltalk": {"voice_probability": 0.0}}}
        self.chat_reply = AsyncMock(return_value=smalltalk.segments("provider response"))
        self.voice_synthesis = AsyncMock(
            return_value=[{"type": "record", "data": {"file": "voice.wav"}}]
        )
        self.capabilities = SimpleNamespace(services={"chat.reply": self.chat_reply})

    def get_settings_snapshot(self):
        config = self.config if isinstance(self.config, dict) else {}
        return settings_snapshot(config=config)


@pytest.fixture
def context(tmp_path: Path) -> _Context:
    return _Context(tmp_path)


@pytest.fixture
def event() -> dict[str, object]:
    return {"user_id": 123, "message_type": "private", "message": "test"}


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _set_voice_probability(context: _Context, value: object) -> None:
    context.config = {"plugins": {"smalltalk": {"voice_probability": value}}}


async def test_bot_name_only_uses_clean_response(monkeypatch, context):
    monkeypatch.setattr(smalltalk.random, "choice", lambda values: values[-1])
    assert (
        text_segments_text(await smalltalk.call_bot_name_only(PluginRequest(), context))
        == smalltalk.DEFAULT_RESPONSES[-1]
    )
    _write_json(context.data_dir / "responses.json", {"responses": ["第一", "第二"]})

    assert (
        text_segments_text(await smalltalk.call_bot_name_only(PluginRequest(), context)) == "第二"
    )


@pytest.mark.parametrize("main_payload", [None, "{broken", "[]"], ids=["missing", "broken", "list"])
async def test_unusable_qa_file_is_restored_from_backup(
    context, event: dict[str, object], main_payload: str | None
):
    qa_file = context.data_dir / f"QA_{context.principal.scope}.json"
    _write_json(qa_file.with_name(f"{qa_file.name}.bak"), {"旧问题": ["旧回答"]})
    if main_payload is not None:
        qa_file.write_text(main_payload, encoding="utf-8")

    assert await smalltalk.get_qa_answer(context, "旧问题") == "旧回答"
    await smalltalk.handle(PluginRequest(command="qa", args="新问题 新回答", event=event), context)
    await smalltalk.handle(PluginRequest(command="qa", args="再加一个 回答", event=event), context)

    saved = json.loads(qa_file.read_text(encoding="utf-8"))
    assert saved == {"旧问题": ["旧回答"], "新问题": ["新回答"], "再加一个": ["回答"]}


async def test_qa_backup_tracks_latest_generation_across_first_write_update_and_delete(
    context, event: dict[str, object]
):
    qa_file = context.data_dir / f"QA_{context.principal.scope}.json"
    backup  = qa_file.with_name(f"{qa_file.name}.bak")

    # 1. 首次写入立即生成同代备份，主文件损坏后可完整恢复。
    await smalltalk.handle(PluginRequest(command="qa", args="初问 初答", event=event), context)
    assert backup.exists()
    qa_file.write_text("{broken", encoding="utf-8")
    assert await smalltalk.get_qa_answer(context, "初问") == "初答"

    # 2. 新增后主文件丢失，恢复不丢失最新写入。
    await smalltalk.handle(PluginRequest(command="qa", args="次问 次答", event=event), context)
    qa_file.unlink()
    assert await smalltalk.get_qa_answer(context, "次问") == "次答"

    # 3. 删除后主文件损坏，恢复不会复活已删除的问答。
    await smalltalk.handle(PluginRequest(command="qa_remove", args="初问", event=event), context)
    qa_file.write_text("{broken", encoding="utf-8")
    assert await smalltalk.get_qa_answer(context, "初问") is None
    assert await smalltalk.get_qa_answer(context, "次问") == "次答"


async def test_bot_name_only_recovers_responses_from_backup_when_primary_missing(
    monkeypatch, context
):
    backup = context.data_dir / "responses.json.bak"
    _write_json(backup, {"responses": ["备份回复"]})
    monkeypatch.setattr(smalltalk.random, "choice", lambda values: values[0])

    reply = await smalltalk.call_bot_name_only(PluginRequest(), context)
    assert text_segments_text(reply) == "备份回复"


async def test_unreadable_qa_files_are_kept_and_chat_still_replies(
    context, event: dict[str, object]
):
    qa_file = context.data_dir / f"QA_{context.principal.scope}.json"
    backup  = qa_file.with_name(f"{qa_file.name}.bak")
    qa_file.write_text('{"旧问题": ["旧回答"', encoding="utf-8")
    backup.write_text("[]", encoding="utf-8")
    before = (qa_file.read_bytes(), backup.read_bytes())

    for command, args in (("qa", "新问题 新回答"), ("qa_list", ""), ("qa_remove", "旧问题")):
        reply = text_segments_text(
            await smalltalk.handle(PluginRequest(command=command, args=args, event=event), context)
        )
        assert "问答文件无法读取" in reply
    chat = await smalltalk.handle_smalltalk(PluginRequest(text="旧问题", event=event), context)

    assert text_segments_text(chat) == "provider response"
    assert (qa_file.read_bytes(), backup.read_bytes()) == before

    # 失败的读取不进缓存，手动修好后直接可用。
    _write_json(qa_file, {"旧问题": ["旧回答"]})
    fixed = await smalltalk.handle_smalltalk(PluginRequest(text="旧问题", event=event), context)
    assert text_segments_text(fixed) == "旧回答"


async def test_qa_command_changes_only_the_selected_chat_and_falls_back_after_removal(
    tmp_path, event
):
    private = _Context(tmp_path)
    group = _Context(tmp_path, group_id=7)
    for context, answer in ((private, "私聊答复"), (group, "群聊答复")):
        reply = await smalltalk.handle(
            PluginRequest(command="qa", args=f"天气 {answer}", event=event), context
        )
        assert "成功" in text_segments_text(reply)
        listed = await smalltalk.handle(
            PluginRequest(command="qa_list", args="天气", event=event), context
        )
        assert answer in text_segments_text(listed)
        chat = await smalltalk.handle_smalltalk(PluginRequest(text="天气", event=event), context)
        assert text_segments_text(chat) == answer

    await smalltalk.handle(PluginRequest(command="qa_remove", args="天气", event=event), group)
    restored = await smalltalk.handle_smalltalk(PluginRequest(text="天气", event=event), group)
    assert text_segments_text(restored) == "provider response"
    kept = await smalltalk.handle_smalltalk(PluginRequest(text="天气", event=event), private)
    assert text_segments_text(kept) == "私聊答复"
    audit = json.loads((tmp_path / "QA_audit.json").read_text(encoding="utf-8"))
    assert audit["entries"][-1]["owner"] == "qq:123"
    assert audit["entries"][-1]["scope"] == group_scope(7)


@pytest.mark.parametrize(
    "command,alias,marker",
    [("qa", "帮助", "问答添加"), ("qa_list", "help", "问答查询"), ("qa_remove", "?", "问答删除")],
)
async def test_help_aliases(
    alias: str, command: str, marker: str, context, event: dict[str, object]
):
    result = await smalltalk.handle(
        PluginRequest(command=command, args=alias, event=event), context
    )

    assert marker in text_segments_text(result)


async def test_audit_failure_does_not_turn_committed_qa_into_false_failure(
    context,
):
    # 审计文件的位置上是一个目录，写审计一定失败。
    (context.data_dir / "QA_audit.json").mkdir()

    await smalltalk.handle(PluginRequest(command="qa", args="问题 回答"), context)
    assert await smalltalk.get_qa_answer(context, "问题") == "回答"


async def test_qa_write_failure_propagates_to_dispatcher(context, event: dict[str, object]):
    # 问答文件的位置上是一个目录，写入一定失败，系统错误文本里带着这个路径。
    qa_file = context.data_dir / f"QA_{context.principal.scope}.json"
    qa_file.mkdir()

    with pytest.raises(OSError):
        await smalltalk.handle(PluginRequest(command="qa", args="问题 回答", event=event), context)


async def test_concurrent_qa_additions_are_serialized(context):
    await asyncio.gather(
        *(
            smalltalk.handle(PluginRequest(command="qa", args=f"并发 回答{index}"), context)
            for index in range(smalltalk.MAX_ANSWERS_PER_QUESTION)
        )
    )

    saved = json.loads((context.data_dir / f"QA_{context.principal.scope}.json").read_text("utf-8"))
    assert len(saved["并发"]) == smalltalk.MAX_ANSWERS_PER_QUESTION
    audit = json.loads((context.data_dir / "QA_audit.json").read_text(encoding="utf-8"))
    assert len(audit["entries"]) == smalltalk.MAX_ANSWERS_PER_QUESTION


async def test_qa_match_bypasses_chat_provider(context, event: dict[str, object]):
    await smalltalk.handle(PluginRequest(command="qa", args="你好 你好呀", event=event), context)

    result = await smalltalk.handle_smalltalk(PluginRequest(text="你好", event=event), context)

    assert text_segments_text(result) == "你好呀"
    context.chat_reply.assert_not_awaited()


@pytest.mark.parametrize("missing", [True, False])
async def test_missing_or_failed_chat_provider_uses_fallback(context, missing):
    if missing:
        context.capabilities.services.clear()
    else:
        context.chat_reply.side_effect = RuntimeError("private provider detail")
    reply = text_segments_text(
        await smalltalk.handle_smalltalk(PluginRequest(text="test"), context)
    )
    assert "稍后再试" in reply and "private provider detail" not in reply


async def test_unmatched_smalltalk_is_answered_by_the_chat_provider(
    context, event: dict[str, object]
):
    result = await smalltalk.handle_smalltalk(PluginRequest(text="随便聊聊", event=event), context)

    assert text_segments_text(result) == "provider response"
    context.chat_reply.assert_awaited_once()


async def test_voice_success_concatenates_bounded_text(context):
    _set_voice_probability(context, 1.0)
    context.capabilities.services["voice.synthesize_text"] = context.voice_synthesis
    reply = [{"type": "text", "data": {"text": "第一"}}, {"type": "text", "data": {"text": "第二"}}]

    context.chat_reply.return_value = reply
    result = await smalltalk.handle_smalltalk(PluginRequest(text="聊天"), context)

    assert result == [{"type": "record", "data": {"file": "voice.wav"}}]
    context.voice_synthesis.assert_awaited_once_with("第一第二")


@pytest.mark.parametrize(
    "reply",
    [
        [],
        [{"type": "image", "data": {"file": "image.jpg"}}],
        [
            {"type": "text", "data": {"text": "文字"}},
            {"type": "image", "data": {"file": "image.jpg"}},
        ],
        [{"type": "text", "data": []}],
        [{"type": "text", "data": {"text": " "}}],
    ],
)
async def test_non_pure_text_reply_is_not_converted(reply: list[dict[str, object]], context):
    _set_voice_probability(context, 1.0)
    context.capabilities.services["voice.synthesize_text"] = context.voice_synthesis

    context.chat_reply.return_value = reply
    await smalltalk.handle_smalltalk(PluginRequest(text="聊天"), context)
    context.voice_synthesis.assert_not_awaited()


async def test_voice_provider_exception_keeps_text(context):
    _set_voice_probability(context, 1.0)
    context.capabilities.services["voice.synthesize_text"] = context.voice_synthesis
    context.voice_synthesis.side_effect                    = RuntimeError("private voice detail")
    reply                                                  = smalltalk.segments("文字")

    context.chat_reply.return_value = reply
    result = await smalltalk.handle_smalltalk(PluginRequest(text="聊天"), context)

    assert result == reply
    assert "private voice detail" not in text_segments_text(result)


async def test_smalltalk_cancel_preserves_committed_snapshot(tmp_path, monkeypatch):
    from plugins.smalltalk import main

    context = _Context(tmp_path, user_id=1)
    started, release = (threading.Event(), threading.Event())
    original = main._write_json

    def delayed(path, data):
        started.set()
        assert release.wait(3)
        original(path, data)

    monkeypatch.setattr(main, "_write_json", delayed)
    task = asyncio.create_task(main._add_qa(context, "first answer"))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        monkeypatch.setattr(main, "_write_json", original)
        await main._add_qa(context, "second answer")
        assert json.loads((tmp_path / f"QA_{context.principal.scope}.json").read_text("utf-8")) == {
            "first" : ["answer"],
            "second": ["answer"],
        }
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        main._qa_snapshot.cache_clear()
        main._audit_snapshot.cache_clear()
