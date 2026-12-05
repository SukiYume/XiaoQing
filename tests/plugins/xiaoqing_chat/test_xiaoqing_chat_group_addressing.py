"""群聊里分清在叫谁：@ 对象保留、点名他人不抢答、配额排队与观望不阻塞。"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.message import PluginRequest
from plugins.xiaoqing_chat.generation_limiter import (
    CHAT_SUPERSEDED,
    GenerationLimiter,
    GenerationLimitExceeded,
)
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from tests.helpers.xiaoqing_chat_test_support import (
    GROUP_GATE_OPEN,
    ScriptedChatModel,
    ack_reply_delivery,
    chat_message_event,
    scripted_chat_context,
    settle_chat_background,
)

mock_context       = _fixture_support.mock_context
sample_group_event = _fixture_support.sample_group_event

BOT_ID   = 11111
OTHER_ID = "20003"


def _group_event(*segments: dict) -> dict:
    return {
        "self_id"   : BOT_ID,
        "group_id"  : 30001,
        "user_id"   : 10002,
        "message_id": 9,
        "message"   : list(segments),
        "sender"    : {"card": "阿禾"},
    }


def _at(qq, name: str | None = None) -> dict:
    data = {"qq": str(qq)}
    if name is not None:
        data["name"] = name
    return {"type": "at", "data": data}


def _text(text: str) -> dict:
    return {"type": "text", "data": {"text": text}}


def _state_with_history(*messages: StoredMessage):
    state = MagicMock()
    state.memory_store.get_recent_async = AsyncMock(return_value=list(messages))
    return state


async def _chat_text(event: dict, clean_text: str, state=None) -> str:
    from plugins.xiaoqing_chat.handlers import _chat_text_for_turn

    return await _chat_text_for_turn(
        clean_text, event, "小青", state or _state_with_history(), "g123456789"
    )


# @ 对象保留在本轮文本里


@pytest.mark.asyncio
async def test_mention_of_another_member_is_kept_with_recent_speaker_name():
    state = _state_with_history(
        StoredMessage(role="user", name="小橘", ts=1.0, user_id=int(OTHER_ID), content="在。")
    )
    from plugins.xiaoqing_chat.media.event_media import _compose_effective_user_parts

    event = _group_event(
        _at(OTHER_ID), _text(" 看这个"), {"type": "image", "data": {"file": "x.png"}}
    )
    text = await _chat_text(event, "看这个", state)
    assert text == "@小橘 看这个"
    assert _compose_effective_user_parts(clean_text=text, event=event, rendered_items=[]) == (
        {"kind": "text", "text": "@小橘 看这个"},
    )


@pytest.mark.asyncio
async def test_bot_mention_keeps_vocative_alongside_other_mention():
    event = _group_event(_at(BOT_ID), _text(" "), _at("222", "Momo"), _text(" 你俩比一下"))

    assert await _chat_text(event, "你俩比一下") == "小青，@Momo 你俩比一下"


def test_effective_text_and_parts_interleave_media_in_message_order():
    from plugins.xiaoqing_chat.media.event_media import (
        _compose_effective_user_parts,
        _compose_effective_user_text,
    )
    from plugins.xiaoqing_chat.media.models import RenderedMedia

    event = _group_event(
        _text("先看这个"), {"type": "image", "data": {"file": "x.png"}}, _text("好笑吧")
    )
    rendered = [RenderedMedia("h1", "image", "一只猫在打哈欠", (), "[图片：一只猫在打哈欠]")]
    kwargs   = {"clean_text": "先看这个好笑吧", "event": event, "rendered_items": rendered}

    text  = _compose_effective_user_text(**kwargs)
    parts = _compose_effective_user_parts(**kwargs)

    assert text == "先看这个\n[图片：一只猫在打哈欠]\n好笑吧"
    assert [part["kind"] for part in parts] == ["text", "image", "text"]
    assert parts[1]["marker"] == "[图片：一只猫在打哈欠]"


# 点名他人不抢答


def _group_chat_context(mock_context, model, *config: dict) -> object:
    """群里没叫她时插话概率为 1（门控必放行）的上下文。"""

    return scripted_chat_context(mock_context, model, GROUP_GATE_OPEN, *config)


# 生成配额：同会话排队，最新的一轮接手


def _admit(limiter: GenerationLimiter, chat_id: str, user_id: str, *, wait: float = 5.0):
    return limiter.admit(
        chat_id                    = chat_id,
        user_id                    = user_id,
        max_global                 = 4,
        max_per_chat               = 1,
        max_per_user               = 1,
        max_calls_per_user_per_day = 100,
        chat_wait_seconds          = wait,
    )


async def _hold_slot(limiter: GenerationLimiter, entered: asyncio.Event, release: asyncio.Event):
    async with _admit(limiter, "g1", "u1"):
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=10)


@pytest.mark.asyncio
async def test_queued_turn_is_superseded_by_a_newer_one():
    limiter = GenerationLimiter()
    entered, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold_slot(limiter, entered, release))
    owned  = [holder]
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)

        async def queued(user_id: str):
            async with _admit(limiter, "g1", user_id):
                return user_id

        older = asyncio.create_task(queued("u2"))
        owned.append(older)
        async with asyncio.timeout(5):
            while "g1" not in limiter._chat_waiters:
                await asyncio.sleep(0)
        newer = asyncio.create_task(queued("u3"))
        owned.append(newer)

        with pytest.raises(GenerationLimitExceeded, match=CHAT_SUPERSEDED):
            await asyncio.wait_for(older, 1)
        release.set()
        assert await asyncio.wait_for(newer, 1) == "u3"
        await holder
    finally:
        release.set()
        for task in owned:
            task.cancel()
        await asyncio.gather(*owned, return_exceptions=True)


@pytest.mark.asyncio
async def test_chat_slot_wait_is_bounded_and_other_chats_are_unaffected():
    limiter = GenerationLimiter()
    entered, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold_slot(limiter, entered, release))
    owned  = [holder]
    try:
        await asyncio.wait_for(entered.wait(), timeout=10)

        with pytest.raises(GenerationLimitExceeded, match="chat_inflight"):
            async with _admit(limiter, "g1", "u2", wait=0.05):
                pass
        with pytest.raises(GenerationLimitExceeded, match="chat_inflight"):
            async with _admit(limiter, "g1", "u2", wait=0):
                pass
        async with _admit(limiter, "g2", "u3", wait=0):
            pass

        release.set()
        await holder
    finally:
        release.set()
        for task in owned:
            task.cancel()
        await asyncio.gather(*owned, return_exceptions=True)


# 群聊点名


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text,entry",
    [
        ("小青来点推荐", "plain"),
        ("这句先放着", "bot_at"),
        ("这件事说完了", "reply"),
        ("聊聊刚才的事", "command"),
    ],
)
async def test_group_turns_addressed_to_her_get_a_direct_reply(
    mock_context, sample_group_event, text, entry
):
    result, model = await _run_group_turn(mock_context, sample_group_event, text, entry)
    assert len(model.calls_of("reply")) == 1
    assert result == [{"type": "text", "data": {"text": "接话内容"}}]


async def _run_group_turn(mock_context, sample_group_event, text: str, entry: str):
    """在已有点名和回复的群聊里接收一条新消息。"""

    from plugins.xiaoqing_chat.handlers import handle_smalltalk
    from plugins.xiaoqing_chat.runtime_state import bound_state

    chat_id = "g67890"
    model = ScriptedChatModel(reply="接话内容")
    _group_chat_context(mock_context, model)
    state = bound_state(mock_context)
    now   = time.time()
    state.memory_store.append(
        chat_id, role="user", name="甲", user_id=2, ts=now - 60, local_id="m1", content="小青"
    )
    state.memory_store.append(
        chat_id,
        role       = "assistant",
        name       = "小青",
        ts         = now - 50,
        local_id   = "m2",
        message_id = 88,
        content    = "刚才已经回答了",
    )
    segments = [_text(text)]
    if entry == "bot_at":
        segments.insert(0, _at(BOT_ID))
    if entry == "other_at":
        segments.insert(0, _at(OTHER_ID))
    if entry == "reply":
        segments.insert(0, {"type": "reply", "data": {"id": "88"}})
    extra = {"_xc_command_forced": True} if entry == "command" else {}
    event = chat_message_event(sample_group_event, text, message=segments, **extra)

    result = await handle_smalltalk(PluginRequest(text=text, event=event), mock_context)
    if result:
        await ack_reply_delivery(result)
    await settle_chat_background(mock_context, model)
    return result, model
