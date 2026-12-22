"""单轮生成、提交和并发生命周期。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from unittest.mock import patch

import pytest
from PIL import Image

from core.sdk.message import PluginRequest
from core.sdk.public_errors import PUBLIC_ERROR_PREFIX
from plugins.xiaoqing_chat.llm.prompt_builder import recent_self_talk_note
from plugins.xiaoqing_chat.media.models import RenderedMedia
from plugins.xiaoqing_chat.memory.memory import MAX_CACHED_MESSAGES_PER_CHAT
from plugins.xiaoqing_chat.reply_payload import build_reply_payload_from_parts
from plugins.xiaoqing_chat.runtime_state import bound_state
from plugins.xiaoqing_chat.store_base import reset_generation
from tests.helpers import group_scope
from tests.helpers.assertions import logged_events, logged_records
from tests.helpers.xiaoqing_chat_test_support import (
    GROUP_GATE_OPEN,
    ScriptedChatModel,
    ack_reply_delivery,
    bot_message,
    chat_message_event,
    draft_reply,
    put_history,
    scripted_chat_context,
    settle_chat_background,
    user_message,
)

_GROUP_CHAT = group_scope(67890)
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
    context, event: dict, later: Sequence[str | tuple[str, str]] = (), *, before: Sequence[str] = ()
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
    drops = logged_events(caplog, "smalltalk.stale.drop")
    assert [drop.fields["reason_code"] for drop in drops] == [reason]


# ---------------------------------------------------------------- 晚到的回复：近的直接接，远的引用，太远或换话题才丢


async def test_reply_is_dropped_after_session_reset_even_without_new_messages(
    mock_context, sample_group_event, caplog
):
    from plugins.xiaoqing_chat.store_base import reset_generation

    caplog.set_level(logging.INFO, logger="plugins.xiaoqing_chat")
    state = bound_state(mock_context)

    def reply(_call) -> str:
        # 生成期间会话被重置：聊天记录里没有新消息，要接的那句也还在。
        reset_generation(mock_context.data_dir, _GROUP_CHAT)
        return _REPLY_TEXT

    model = _delivery_model(reply=reply)
    result = await _reply_with_later(mock_context, sample_group_event, model)

    assert result == []
    assert [m.role for m in await state.memory_store.get_async(_GROUP_CHAT)] == ["user"]
    assert logged_events(caplog, "smalltalk.stale.drop")


@pytest.mark.parametrize(
    ("later", "quoted"),
    [
        (4, False),  # 还在最近 5 条里：直接接
        (5, True),
        (10, True),
    ],
)
async def test_reply_quotes_the_target_once_it_is_out_of_the_last_five(
    mock_context, sample_group_event, later, quoted
):
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = _delivery_model()
    scripted_chat_context(
        mock_context, model, GROUP_GATE_OPEN, {"humanize": {"enable_typing_delay": False}}
    )
    target = await _target_with_later(mock_context, sample_group_event, _later_texts(later))

    result = await handle_smalltalk(PluginRequest(text=_TARGET_TEXT, event=target), mock_context)
    await ack_reply_delivery(result)

    assert result
    quote = {"type": "reply", "data": {"message_id": target["message_id"]}}
    assert (result[0] == quote) is quoted
    assert result[-1]["type"] == "text"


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
    assert len(logged_events(caplog, "smalltalk.stale.drop")) == 1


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


MESSAGE_CANARY = "XIAOQING_PRIVATE_MESSAGE_CANARY"


REPLY_CANARY = "XIAOQING_PRIVATE_REPLY_CANARY"


async def test_a_turn_logs_its_steps_and_prompt_roles_but_no_conversation_text(
    mock_context, sample_private_event, caplog
):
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


@pytest.mark.parametrize(("gap_seconds", "forgotten"), [(3 * 86400, True), (60, False)])
async def test_idle_boundary_clears_transient_state_without_clearing_memory(
    mock_context, sample_private_event, gap_seconds, forgotten
):
    from plugins.xiaoqing_chat.chat_event import event_chat_id
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = ScriptedChatModel(reply="在呢")
    scripted_chat_context(mock_context, model)
    state   = bound_state(mock_context)
    event   = chat_message_event(sample_private_event, "你好")
    chat_id = event_chat_id(event)
    state.memory_store.append(
        chat_id,
        role     = "user",
        name     = "u",
        content  = "旧话题",
        ts       = time.time() - gap_seconds,
        local_id = "old",
    )
    state.set_scheduled_lines(chat_id, ["旧话题里排着的定时任务"])

    result = await handle_smalltalk(PluginRequest(text="你好", event=event), mock_context)
    await ack_reply_delivery(result)
    await settle_chat_background(mock_context, model)

    assert (state.get_scheduled_lines(chat_id) == []) is forgotten
    assert [message.local_id for message in state.memory_store.get(chat_id)][0] == "old"
    assert len(state.memory_store.get(chat_id)) == 3


@pytest.mark.parametrize(
    ("her_last_reply", "reminded"),
    [
        pytest.param("我那张借书证也过期半年了", True, id="her-own-story"),
        pytest.param("那周末再去拿", False, id="the-other-sides-topic"),
    ],
)
async def test_after_her_own_story_the_next_turn_is_steered_back_to_the_other_side(
    mock_context, sample_private_event, her_last_reply, reminded
):
    """她上一条说的是自己的事时，下一轮的提示里多一句提醒，让她先接对方刚说的话。"""

    from plugins.xiaoqing_chat.chat_event import event_chat_id
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = ScriptedChatModel(reply="接话内容")
    scripted_chat_context(mock_context, model)
    event = chat_message_event(sample_private_event, "驿站六点就关门")
    now   = time.time()
    put_history(
        bound_state(mock_context),
        event_chat_id(event),
        [user_message("快递放了五天没拿", now - 40), bot_message(her_last_reply, now - 20)],
    )

    result = await handle_smalltalk(PluginRequest(text="驿站六点就关门", event=event), mock_context)
    await ack_reply_delivery(result)
    await settle_chat_background(mock_context, model)

    reminder = recent_self_talk_note([bot_message("我也一样", now)])
    assert reminder
    assert (reminder in model.calls_of("reply")[0].messages[-1]["content"]) is reminded


@pytest.fixture
def fresh_stalled_notice(monkeypatch):
    from plugins.xiaoqing_chat import handlers

    # “卡了”的提示按会话限频，记在进程级的字典里：每个测试换一份空的。
    monkeypatch.setattr(handlers, "_last_stalled_notice", {})


def _failing_model_script(call) -> str:
    raise RuntimeError("internal /tmp/secrets/token.txt leak")


async def test_a_failed_private_turn_gets_one_in_character_line_and_no_error_code(
    mock_context, sample_private_event, caplog, fresh_stalled_notice
):
    from plugins.xiaoqing_chat.constants import STALLED_REPLIES
    from plugins.xiaoqing_chat.handlers import handle_smalltalk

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


@pytest.mark.parametrize(
    ("farewell", "answer", "silent"),
    [
        pytest.param("行，晚安小林，被子盖好", "嗯嗯晚安", True, id="named-goodnight"),
        pytest.param("晚安小林", "晚安～", True, id="name-only"),
        pytest.param("晚安小林，明天几点起？", "晚安", False, id="she-asked"),
        pytest.param("行，晚安小林", "晚安，对了明早叫我", False, id="new-request"),
    ],
)
async def test_private_goodnight_answered_after_her_own_closing_gets_no_reply(
    mock_context, sample_private_event, farewell, answer, silent
):
    """她带着对方名字收过尾，对方只回一句收尾时不再接；她发了问或对方说了新事照常回。"""

    from plugins.xiaoqing_chat.handlers import handle_smalltalk

    model = ScriptedChatModel(reply=[farewell, "再接一句"])
    scripted_chat_context(mock_context, model, {"life": {"enable_private_closing_guard": True}})
    sender = {"user_id": 12345, "name": "小林"}
    first  = await handle_smalltalk(
        PluginRequest(
            text="我去睡了，晚安",
            event=chat_message_event(sample_private_event, "我去睡了，晚安", sender=sender),
        ),
        mock_context,
    )
    await ack_reply_delivery(first)
    second = await handle_smalltalk(
        PluginRequest(
            text=answer,
            event=chat_message_event(sample_private_event, answer, message_id=2, sender=sender),
        ),
        mock_context,
    )
    assert (second == []) is silent
    assert len(model.calls_of("reply")) == (1 if silent else 2)


async def test_a_failed_group_interjection_is_silent(
    mock_context, sample_group_event, caplog, fresh_stalled_notice
):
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


async def test_reply_route_gets_current_image_and_retains_the_text_projection(
    mock_context, sample_group_event, tmp_path
):
    path = tmp_path / "photo.png"
    Image.new("RGB", (2, 2), "blue").save(path)
    summary = "[图片：一张蓝色的图]"

    async def reply(call):
        adapter = call.kwargs["adapt_messages"]
        direct  = await adapter(call.messages, ("text", "image"))
        assert direct[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
        fallback = await adapter(call.messages, ("text",))
        assert fallback == call.messages
        assert summary in fallback[1]["content"]
        return "看到了。"

    model = ScriptedChatModel(reply=reply)
    scripted_chat_context(mock_context, model)
    event                             = chat_message_event(sample_group_event, "看这张图")
    event["_xc_effective_user_parts"] = (
        {"kind": "text", "text": "看这张图"},
        {
            "kind"       : "image",
            "marker"     : summary,
            "description": "一张蓝色的图",
            "file_path"  : str(path),
        },
    )
    event["_xc_rendered_media_items"] = [
        RenderedMedia("image-hash", "image", "一张蓝色的图", (), summary, cached_path=path)
    ]
    draft = await draft_reply(mock_context, event, text=f"看这张图{summary}")

    assert draft is not None and draft.text_parts == ("看到了。",)


async def test_generate_reply_draft_exposes_canonical_text_parts(mock_context, sample_group_event):
    model = ScriptedChatModel(reply="第一句。第二句")
    scripted_chat_context(mock_context, model)

    draft = await draft_reply(
        mock_context, chat_message_event(sample_group_event, "你好"), text="你好"
    )

    assert draft is not None
    # 最终发送按空行拆成与分段结果一致的两个气泡。
    assert draft.text_parts == ("第一句。", "第二句")
    payload = build_reply_payload_from_parts(draft.parts)
    assert len(payload.outbound_batches) == 2


@pytest.mark.parametrize(
    "first", ["[想发内置表情：微笑]", "去这里看看 https://unknown.example/link"]
)
async def test_unavailable_media_or_unsourced_link_is_repaired_before_delivery(
    mock_context, sample_group_event, first
):
    model = ScriptedChatModel(reply=[first, "好呀"])
    scripted_chat_context(mock_context, model)
    event = chat_message_event(sample_group_event, "好久不见")
    draft = await draft_reply(mock_context, event, text="好久不见", forced=True)
    assert draft is not None
    payload = build_reply_payload_from_parts(draft.parts)
    assert draft.text_parts == ("好呀",) and draft.media_marker is None
    assert len(payload.outbound_batches) == 1 and len(model.calls_of("reply")) == 2


async def test_reset_during_generation_discards_candidate(mock_context, sample_group_event):
    event = chat_message_event(sample_group_event, "晚上见")

    def reset_while_writing(call):
        reset_generation(mock_context.data_dir, group_scope(event["group_id"]))
        return "晚上见"

    model = ScriptedChatModel(reply=reset_while_writing)
    scripted_chat_context(mock_context, model)
    draft = await draft_reply(
        mock_context, event, text="晚上见", forced=True, session_generation=""
    )
    assert draft is None
    assert len(model.calls_of("reply")) == 1
