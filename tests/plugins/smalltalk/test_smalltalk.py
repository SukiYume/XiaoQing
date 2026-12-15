"""Smalltalk 的路由、持久化、provider 与异常边界测试。"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.runtime.context import PluginContext
from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from core.sdk.message import PluginRequest
from plugins.smalltalk import main as smalltalk
from tests.helpers import group_scope
from tests.helpers.assertions import text_segments_text
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context


def _context(data_dir: Path, *, user_id: int = 123, group_id: int | None = None) -> PluginContext:
    """``user_id`` 在私聊（给了 ``group_id`` 时在群里）发起的上下文；聊天服务 ``chat.reply`` 是假的。"""

    return plugin_test_context(
        data_dir,
        "smalltalk",
        data_dir  = data_dir,
        principal = PluginPrincipal(
            kind="user", user_id=user_id, group_id=group_id, is_private=group_id is None
        ),
        current_user_id  = user_id,
        current_group_id = group_id,
        request_id       = "smalltalk-test-request",
        config           = {"plugins": {"smalltalk": {"voice_probability": 0.0}}},
        capabilities     = PluginCapabilities(
            services={"chat.reply": AsyncMock(return_value=smalltalk.segments("provider response"))}
        ),
        get_command_catalog=lambda: tuple(
            spec.catalog for spec in shipped_commands("smalltalk", smalltalk.handle)
        ),
    )


def _voice_service() -> AsyncMock:
    """装进服务表的假语音合成：交回一段录音。"""

    return AsyncMock(return_value=[{"type": "record", "data": {"file": "voice.wav"}}])


@pytest.fixture
def context(tmp_path: Path) -> PluginContext:
    return _context(tmp_path)


@pytest.fixture
def event() -> dict[str, object]:
    return {"user_id": 123, "message_type": "private", "message": "test"}


def _write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def _set_voice_probability(context: PluginContext, value: object) -> None:
    context.config = {"plugins": {"smalltalk": {"voice_probability": value}}}


async def test_bot_name_only_uses_clean_response(monkeypatch, context):
    monkeypatch.setattr(smalltalk.random, "choice", lambda values: values[-1])
    assert (
        text_segments_text(await smalltalk.call_bot_name_only(PluginRequest(), context))
        == smalltalk.DEFAULT_RESPONSES[-1]
    )
    _write_json(context.data_dir / "小青.json", {"小青": ["第一", "第二"]})

    assert (
        text_segments_text(await smalltalk.call_bot_name_only(PluginRequest(), context)) == "第二"
    )


@pytest.mark.parametrize("payload", ['{"旧问题": ["旧回答"', "[]"], ids=["broken", "list"])
async def test_unreadable_qa_files_are_kept_and_chat_still_replies(
    context, event: dict[str, object], payload: str
):
    qa_file = context.data_dir / f"QA_{context.principal.scope}.json"
    qa_file.write_text(payload, encoding="utf-8")
    before = qa_file.read_bytes()

    for command, args in (("qa", "新问题 新回答"), ("qa_list", ""), ("qa_remove", "旧问题")):
        reply = text_segments_text(
            await smalltalk.handle(PluginRequest(command=command, args=args, event=event), context)
        )
        assert "问答文件无法读取" in reply
    chat = await smalltalk.handle_smalltalk(PluginRequest(text="旧问题", event=event), context)

    assert text_segments_text(chat) == "provider response"
    assert qa_file.read_bytes() == before

    # 失败的读取不进缓存，手动修好后直接可用。
    _write_json(qa_file, {"旧问题": ["旧回答"]})
    fixed = await smalltalk.handle_smalltalk(PluginRequest(text="旧问题", event=event), context)
    assert text_segments_text(fixed) == "旧回答"


async def test_qa_command_changes_only_the_selected_chat_and_falls_back_after_removal(
    tmp_path, event
):
    private = _context(tmp_path)
    group = _context(tmp_path, group_id=7)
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
    context.capabilities.services["chat.reply"].assert_not_awaited()


@pytest.mark.parametrize("missing", [True, False])
async def test_missing_or_failed_chat_provider_uses_fallback(context, missing):
    if missing:
        context.capabilities.services.clear()
    else:
        context.capabilities.services["chat.reply"].side_effect = RuntimeError(
            "private provider detail"
        )
    reply = text_segments_text(
        await smalltalk.handle_smalltalk(PluginRequest(text="test"), context)
    )
    assert "稍后再试" in reply and "private provider detail" not in reply


async def test_unmatched_smalltalk_is_answered_by_the_chat_provider(
    context, event: dict[str, object]
):
    result = await smalltalk.handle_smalltalk(PluginRequest(text="随便聊聊", event=event), context)

    assert text_segments_text(result) == "provider response"
    context.capabilities.services["chat.reply"].assert_awaited_once()


async def test_voice_success_concatenates_bounded_text(context):
    _set_voice_probability(context, 1.0)
    voice = context.capabilities.services["voice.synthesize_text"] = _voice_service()
    reply = [{"type": "text", "data": {"text": "第一"}}, {"type": "text", "data": {"text": "第二"}}]

    context.capabilities.services["chat.reply"].return_value = reply
    result = await smalltalk.handle_smalltalk(PluginRequest(text="聊天"), context)

    assert result == [{"type": "record", "data": {"file": "voice.wav"}}]
    voice.assert_awaited_once_with({"text": "第一第二"})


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
    voice = context.capabilities.services["voice.synthesize_text"] = _voice_service()

    context.capabilities.services["chat.reply"].return_value = reply
    await smalltalk.handle_smalltalk(PluginRequest(text="聊天"), context)
    voice.assert_not_awaited()


async def test_voice_provider_exception_keeps_text(context):
    _set_voice_probability(context, 1.0)
    voice = context.capabilities.services["voice.synthesize_text"] = _voice_service()
    voice.side_effect = RuntimeError("private voice detail")
    reply             = smalltalk.segments("文字")

    context.capabilities.services["chat.reply"].return_value = reply
    result = await smalltalk.handle_smalltalk(PluginRequest(text="聊天"), context)

    assert result == reply
    assert "private voice detail" not in text_segments_text(result)


async def test_smalltalk_cancel_preserves_committed_snapshot(tmp_path, monkeypatch):
    context = _context(tmp_path, user_id=1)
    qa_file = f"QA_{context.principal.scope}.json"
    started, release = (threading.Event(), threading.Event())
    real_replace = os.replace

    def delayed_replace(source, destination):
        # 第一次落盘停在磁盘边界，让取消落在写盘线程运行期间。
        if Path(str(destination)).name == qa_file and not started.is_set():
            started.set()
            assert release.wait(3)
        real_replace(source, destination)

    monkeypatch.setattr(os, "replace", delayed_replace)

    def add(args: str):
        return smalltalk.handle(PluginRequest(command="qa", args=args), context)

    task = asyncio.create_task(add("first answer"))
    try:
        assert await asyncio.to_thread(started.wait, 3)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        await add("second answer")
        assert json.loads((tmp_path / qa_file).read_text("utf-8")) == {
            "first" : ["answer"],
            "second": ["answer"],
        }
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
