"""单轮生成、提交和并发生命周期。"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.message import PluginRequest
from core.public_errors import PUBLIC_ERROR_PREFIX
from plugins.xiaoqing_chat.memory.memory import MAX_CACHED_MESSAGES_PER_CHAT, StoredMessage
from plugins.xiaoqing_chat.runtime_state import bound_state
from tests.helpers.assertions import logged_events, logged_records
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

_GROUP_CHAT = "g67890"
# 群里被她接话的那一句，以及她的回复。
_TARGET_TEXT = "那个车是不是换了"
_REPLY_TEXT  = "对，应该是换车底了"


def _group_speech(event: dict, text: str, *, message_id: int, user_id: int = 12345) -> dict:
    spoken = chat_message_event(event, text, message_id=message_id, user_id=user_id)
    spoken["sender"] = {**event["sender"], "user_id": user_id, "nickname": f"群友{user_id}"}
    return spoken


async def _hears(context, event: dict, text: str, *, message_id: int, user_id: int = 777) -> dict:
    """群里另一位群友发来一句话：走真实的收消息入口，记进聊天记录。"""

    from plugins.xiaoqing_chat.handlers import observe_message

    spoken = _group_speech(event, text, message_id=message_id, user_id=user_id)
    await observe_message(PluginRequest(text=text, event=spoken), context)
    return spoken


def _flood_group(context, count: int) -> None:
    """群里短时间刷了 ``count`` 条：直接写进聊天记录（这里被测的不是收消息的入口，条数又很多）。"""

    store = bound_state(context).memory_store
    for index in range(count):
        store.append(_GROUP_CHAT, role="user", name="路人", user_id=777, content=f"刷屏{index}")


def _later_texts(count: int) -> list[str]:
    return [f"后来第{index}句" for index in range(count)]


async def _target_with_later(
    context,
    event: dict,
    later: Sequence[str | tuple[str, str]] = (),
    *,
    before: Sequence[str] = (),
) -> dict:
    """群里先有人说了几句，再说了她要接的那句，后来又来了 ``later`` 里的消息；返回那句话的事件。

    ``later`` 里的字符串是群友说的话，``(角色, 文字)`` 可以写成 ``("assistant", ...)``，
    表示小青自己后来说的话。
    """

    for index, text in enumerate(before):
        await _hears(context, event, text, message_id=200 + index)
    target = _group_speech(event, _TARGET_TEXT, message_id=1)
    from plugins.xiaoqing_chat.handlers import observe_message

    await observe_message(PluginRequest(text=_TARGET_TEXT, event=target), context)
    for index, entry in enumerate(later):
        role, text = ("user", entry) if isinstance(entry, str) else entry
        if role == "user":
            await _hears(context, event, text, message_id=10 + index)
        else:
            bound_state(context).memory_store.append(
                _GROUP_CHAT, role=role, name="小青", content=text
            )
    return target


def _delivery_model(**script) -> ScriptedChatModel:
    """聊天模型按剧本生成文字。"""

    return ScriptedChatModel(**{"reply": _REPLY_TEXT, **script})


async def _reply_with_later(
    context, event: dict, model: ScriptedChatModel, later=(), *, before=()
) -> list:
    """群里有人说了一句话、后来又有人接着说了几句，之后她回复最早那一句。"""

    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    scripted_chat_context(context, model, GROUP_GATE_OPEN)
    target = await _target_with_later(context, event, later, before=before)
    return await handle_smalltalk(PluginRequest(text=_TARGET_TEXT, event=target), context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("later", "reason"),
    [
        pytest.param(15, "too_far", id="too-far"),
        # 聊天记录只留最近 200 条：生成期间来了更多，她要接的那句已经不在记录里。
        pytest.param(MAX_CACHED_MESSAGES_PER_CHAT + 1, "missing", id="scrolled-out"),
    ],
)
async def test_smalltalk_stale_generation_is_dropped_before_commit(
    mock_context, sample_group_event, caplog, later, reason
):
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    state = bound_state(mock_context)

    async def reply(_call) -> str:
        # 生成期间群里又来了很多条，她要接的那句已经太远了。
        if later > 15:
            _flood_group(mock_context, later)
        else:
            for index, text in enumerate(_later_texts(later)):
                await _hears(mock_context, sample_group_event, text, message_id=10 + index)
        return "生成完成"

    model = ScriptedChatModel(reply=reply)
    scripted_chat_context(mock_context, model, GROUP_GATE_OPEN)

    result = await handle_smalltalk(
        PluginRequest(text="继续聊", event=chat_message_event(sample_group_event, "继续聊")),
        mock_context,
    )

    assert result == []
    assert "assistant" not in [m.role for m in await state.memory_store.get_async(_GROUP_CHAT)]
    # 记录里找不到那句时没有“后来几条”可数。
    drops = logged_events(caplog, "smalltalk.stale.drop")
    assert [drop.fields["reason_code"] for drop in drops] == [reason]
    await settle_chat_background(mock_context, model)


# ---------------------------------------------------------------- 晚到的回复：近的直接接，远的引用，太远或换话题才丢


def _record_messages(chat_id: str, *entries: tuple[str, str] | tuple[str, str, str]) -> None:
    from plugins.xiaoqing_chat.message_parts import build_text_message_parts
    from plugins.xiaoqing_chat.runtime_state import get_state

    for local_id, role, *text in entries:
        get_state().memory_store.append(
            chat_id,
            role     = role,
            name     = "群友" if role == "user" else "小青",
            user_id  = 1 if role == "user" else None,
            local_id = local_id,
            parts    = build_text_message_parts(text[0] if text else f"{local_id} 的内容"),
        )


@pytest.mark.asyncio
async def test_reply_is_dropped_after_session_reset_even_without_new_messages(
    mock_context, sample_group_event, caplog
):
    from plugins.xiaoqing_chat.memory.person_profile import clear_profiles_and_memory

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    state = bound_state(mock_context)

    def reply(_call) -> str:
        # 生成期间会话被重置：聊天记录里没有新消息，要接的那句也还在。
        clear_profiles_and_memory(mock_context.data_dir, _GROUP_CHAT, state.memory_db)
        return _REPLY_TEXT

    model = _delivery_model(reply=reply)
    result = await _reply_with_later(mock_context, sample_group_event, model)

    assert result == []
    assert [m.role for m in await state.memory_store.get_async(_GROUP_CHAT)] == ["user"]
    assert logged_events(caplog, "smalltalk.stale.drop")
    await settle_chat_background(mock_context, model)


@pytest.mark.parametrize(
    ("later", "event", "quoted"),
    [
        (4, {"group_id": 1, "message_id": 555}, False),  # 还在最近 5 条里：直接接
        (5, {"group_id": 1, "message_id": 555}, True),
        (10, {"group_id": 1, "message_id": 555}, True),
        (6, {"group_id": None, "message_id": 555}, False),
        (6, {"group_id": 1}, False),
    ],
)
def test_reply_quotes_the_target_once_it_is_out_of_the_last_five(later, event, quoted):
    from plugins.xiaoqing_chat import turn_delivery

    _record_messages("g1", ("m1", "user"), *((f"m{index + 2}", "user") for index in range(later)))
    finalization = SimpleNamespace(
        generated=SimpleNamespace(local_id="m1"), hctx=SimpleNamespace(chat_id="g1"), event=event
    )
    first   = [{"type": "text", "data": {"text": "对"}}]
    batches = [first, [{"type": "text", "data": {"text": "就是这样"}}]]
    turn_delivery._quote_far_target(finalization, batches)
    if quoted:
        assert batches[0] == [{"type": "reply", "data": {"id": "555"}}, *first]
    else:
        assert batches[0] == first
    assert batches[1] == [{"type": "text", "data": {"text": "就是这样"}}]


@pytest.mark.asyncio
async def test_reply_is_dropped_when_its_target_scrolled_out_during_the_typing_wait(
    mock_context, sample_group_event, caplog
):
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    real_sleep = asyncio.sleep
    waited     = []

    async def flood_during_the_wait(delay, result=None):
        # 发送前模拟打字的等待期间，群里刷了几百条，她要接的那句被挤出了聊天记录。
        if delay > 0 and not waited:
            waited.append(delay)
            _flood_group(mock_context, MAX_CACHED_MESSAGES_PER_CHAT + 1)
        await real_sleep(0)
        return result

    model = _delivery_model()
    scripted_chat_context(
        mock_context,
        model,
        GROUP_GATE_OPEN,
        {"humanize": {"enable_typing_delay": True, "read_base_seconds": 3.0, "jitter_ratio": 0.0}},
    )
    target = await _target_with_later(mock_context, sample_group_event, _later_texts(5))

    with patch("asyncio.sleep", flood_during_the_wait):
        result = await handle_smalltalk(
            PluginRequest(text=_TARGET_TEXT, event=target), mock_context
        )

    assert waited
    assert result == []
    # 目标已经不在记录里，没有“后来几条”可数。
    assert model.calls_of("reasoning") == []
    (drop,) = logged_events(caplog, "smalltalk.stale.drop")
    assert "newer_messages" not in drop.fields
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [True, False])
async def test_reply_bubbles_release_the_chat_once_settled(
    mock_context, sample_group_event, outcome
):
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = _delivery_model(reply=["第一句回复", "第二句回复"])
    scripted_chat_context(mock_context, model, GROUP_GATE_OPEN)
    first = await handle_smalltalk(
        PluginRequest(
            text=_TARGET_TEXT, event=_group_speech(sample_group_event, _TARGET_TEXT, message_id=1)
        ),
        mock_context,
    )
    assert first

    # 上一条回复交给发送层、回执还没到：同一个会话的下一轮不开始生成。
    second_event = _group_speech(sample_group_event, "再问一句", message_id=2)
    second_turn = asyncio.create_task(
        handle_smalltalk(PluginRequest(text="再问一句", event=second_event), mock_context)
    )
    try:
        await asyncio.sleep(0.1)
        assert not second_turn.done()
        assert len(model.calls_of("reply")) == 1

        # 回执结算（送达或没送达都一样）之后，下一轮才开始。
        await ack_reply_delivery(first, delivered=outcome)
        second = await asyncio.wait_for(second_turn, 5)
    finally:
        second_turn.cancel()
        await asyncio.gather(second_turn, return_exceptions=True)
    assert len(model.calls_of("reply")) == 2
    if second:
        await ack_reply_delivery(second)
    await settle_chat_background(mock_context, model)


MESSAGE_CANARY = "XIAOQING_PRIVATE_MESSAGE_CANARY"


REPLY_CANARY = "XIAOQING_PRIVATE_REPLY_CANARY"


@pytest.mark.asyncio
async def test_a_turn_logs_its_steps_and_prompt_roles_but_no_conversation_text(
    mock_context, sample_private_event, caplog
) -> None:
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    caplog.set_level(logging.DEBUG, logger="plugins.xiaoqing_chat")
    model = ScriptedChatModel(reply=f"记下了 {REPLY_CANARY}")
    scripted_chat_context(mock_context, model)
    text = f"帮我记一下 {MESSAGE_CANARY}"

    result = await handle_smalltalk(
        PluginRequest(text=text, event=chat_message_event(sample_private_event, text)), mock_context
    )
    await ack_reply_delivery(result)
    await settle_chat_background(mock_context, model)

    assert REPLY_CANARY in str(result)
    assert logged_events(caplog, "smalltalk.recv") and logged_events(caplog, "smalltalk.done")
    # 提示词只在调试级记每条消息的角色和长度。
    prompts = logged_records(caplog, "reply.prompt")
    assert {record.levelno for record in prompts} == {logging.DEBUG}
    assert {"system", "user"} <= {record.msg.fields["role"] for record in prompts}
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert MESSAGE_CANARY not in logged
    assert REPLY_CANARY not in logged


def _message(
    content: str,
    *,
    ts: float,
    role: str     = "user",
    local_id: str = "",
) -> StoredMessage:
    return StoredMessage(
        role     = role,
        name     = "小青" if role == "assistant" else "群友",
        content  = content,
        ts       = ts,
        local_id = local_id,
    )


@pytest.mark.asyncio
async def test_idle_boundary_clears_transient_state_once_without_clearing_memory() -> None:
    from plugins.xiaoqing_chat.handlers import _maybe_reset_idle_conversation

    old_ts       = 1_700_000_000.0
    current_ts   = old_ts + 3 * 86400
    memory_store = SimpleNamespace(
        get_recent_async=AsyncMock(
            return_value=[
                _message("旧话题", ts=old_ts, local_id="old"),
                _message("新话题", ts=current_ts, local_id="current"),
            ]
        ),
        clear=MagicMock(),
    )
    state = SimpleNamespace(
        memory_store               = memory_store,
        clear_transient_chat_state = MagicMock(),
    )
    runtime = SimpleNamespace(
        cfg=SimpleNamespace(memory=SimpleNamespace(conversation_idle_gap_seconds=1800))
    )
    event = {"_xc_user_recorded_local_id": "current"}

    gap = await _maybe_reset_idle_conversation(event, runtime, state, chat_id="g1")
    repeated_gap = await _maybe_reset_idle_conversation(event, runtime, state, chat_id="g1")

    assert gap == pytest.approx(3 * 86400)
    assert repeated_gap == 0.0
    state.clear_transient_chat_state.assert_called_once_with("g1")
    memory_store.clear.assert_not_called()
    memory_store.get_recent_async.assert_awaited_once_with("g1", max_items=2)


@pytest.fixture
def fresh_stalled_notice(monkeypatch):
    from plugins.xiaoqing_chat import handlers

    monkeypatch.setattr(handlers, "_last_stalled_notice", {})


def _failing_model_script(call) -> str:
    raise RuntimeError("internal /tmp/secrets/token.txt leak")


@pytest.mark.asyncio
async def test_a_failed_private_turn_gets_one_in_character_line_and_no_error_code(
    mock_context, sample_private_event, caplog, fresh_stalled_notice
) -> None:
    from plugins.xiaoqing_chat.handlers import handle_smalltalk
    from plugins.xiaoqing_chat.reply_fallbacks import STALLED_REPLIES

    model = ScriptedChatModel(reply=_failing_model_script)
    scripted_chat_context(mock_context, model)

    first = await handle_smalltalk(
        PluginRequest(text="你好", event=chat_message_event(sample_private_event, "你好")),
        mock_context,
    )
    second = await handle_smalltalk(
        PluginRequest(
            text="在吗", event=chat_message_event(sample_private_event, "在吗", message_id=457)
        ),
        mock_context,
    )

    assert [segment["data"]["text"] for segment in first] == [first[0]["data"]["text"]]
    assert first[0]["data"]["text"] in STALLED_REPLIES
    # 故障还在持续：同一会话不再重复说，也不出现错误码和异常内容。
    assert second == []
    assert PUBLIC_ERROR_PREFIX not in str(first) and "internal" not in str(first)
    # 诊断信息照常记进日志，供排查。
    assert logged_events(caplog, "public_error")
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_a_failed_group_interjection_is_silent(
    mock_context, sample_group_event, caplog, fresh_stalled_notice
) -> None:
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    # 概率放行这句插话，模型生成失败。
    model = ScriptedChatModel(reply=_failing_model_script)
    scripted_chat_context(mock_context, model, GROUP_GATE_OPEN)

    interjection = chat_message_event(sample_group_event, "今天好冷")
    assert (
        await handle_smalltalk(PluginRequest(text="今天好冷", event=interjection), mock_context)
        == []
    )
    assert logged_events(caplog, "public_error")
    # 被点名时才说一句“卡了”。
    caplog.clear()
    addressed = await handle_smalltalk(
        PluginRequest(
            text="小青在吗", event=chat_message_event(sample_group_event, "小青在吗", message_id=2)
        ),
        mock_context,
    )
    assert len(addressed) == 1 and PUBLIC_ERROR_PREFIX not in str(addressed)
    assert logged_events(caplog, "public_error")
    await settle_chat_background(mock_context, model)
