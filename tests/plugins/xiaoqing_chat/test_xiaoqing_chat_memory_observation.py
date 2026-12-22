"""记忆持久化和消息观察。"""

from __future__ import annotations

import time

import pytest

from core.sdk.message import PluginRequest
from plugins.xiaoqing_chat.handlers import observe_message, observe_outgoing_action
from plugins.xiaoqing_chat.llm.prompt_builder import build_dialogue_prompt
from plugins.xiaoqing_chat.memory.memory import (
    MemoryStore,
    StoredMessage,
    active_conversation_suffix,
    idle_gap_before_turn,
)
from plugins.xiaoqing_chat.message_parts import message_parts_to_content
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState, bound_state
from tests.helpers import group_scope, private_scope
from tests.helpers.assertions import message_action
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.xiaoqing_chat_test_support import (
    ScriptedChatModel,
    chat_message_event,
    history_message,
    put_history,
    scripted_chat_context,
    settle_chat_background,
    user_message,
)


async def test_external_source_survives_reload_and_keeps_chat_turn_boundaries(tmp_path):
    store = MemoryStore(tmp_path)
    for index in range(3):
        store.append(
            group_scope(1),
            role          = "assistant",
            name          = "小青",
            content       = f"自动通知 {index}",
            source_plugin = "earthquake",
            local_id      = f"notice-{index}",
            ts            = 100 + index,
        )
    store.persist(group_scope(1))
    loaded  = MemoryStore(tmp_path)
    history = await loaded.get_async(group_scope(1))

    assert all(message.source_plugin == "earthquake" for message in history)
    rendered = build_dialogue_prompt(history, bot_name="小青", truncate=False)
    assert "earthquake" in rendered
    assert "小青(你)" not in rendered
    # 办事时交回的话是她自己说的，不按别的插件的通知标。
    loaded.append(
        group_scope(1),
        role          = "assistant",
        name          = "小青",
        content       = "票订好了",
        source_plugin = "xiaoqing_agent",
        ts            = 104,
    )
    errand = build_dialogue_prompt(
        await loaded.get_async(group_scope(1)), bot_name="小青", truncate=False
    ).splitlines()[-1]
    assert "小青(你" in errand and "xiaoqing_agent" not in errand

    loaded.append(
        group_scope(1),
        role        = "assistant",
        name        = "小青",
        content     = "这天气真会挑日子",
        ts          = 108,
        message_ids = (100, 101),
    )
    loaded.persist(group_scope(1))
    history = await MemoryStore(tmp_path).get_async(group_scope(1))
    assert history[-1].message_id == 100
    assert history[-1].remote_ids() == (100, 101)


def test_memory_store_keeps_media_only_messages_on_reload(tmp_path):
    chat_id = group_scope(1)
    store   = MemoryStore(tmp_path)
    store.append(
        chat_id,
        role  = "assistant",
        name  = "小青",
        parts = [{"kind": "builtin_sticker", "face_id": "14", "marker": "[内置表情：微笑]"}],
    )
    store.persist(chat_id)

    reloaded = MemoryStore(tmp_path).get(chat_id)

    assert len(reloaded) == 1
    assert reloaded[0].content == "[[xc_media_1]]"
    assert reloaded[0].media_items[0]["face_id"] == "14"


def test_memory_store_persists_message_parts_round_trip(tmp_path):
    chat_id = private_scope(1)
    store   = MemoryStore(tmp_path)
    store.append(
        chat_id,
        role    = "assistant",
        name    = "小青",
        content = "",
        parts   = [
            {"kind": "text", "text": "先看这个"},
            {
                "kind"        : "emoji",
                "media_hash"  : "hash-emoji-1",
                "marker"      : "[表情包：猫猫翻白眼]",
                "description" : "猫猫翻白眼",
                "emotion_tags": ["无语"],
            },
            {"kind": "text", "text": "再说"},
            {
                "kind"   : "builtin_sticker",
                "face_id": "277",
                "marker" : "[内置表情：狗头]",
                "label"  : "狗头",
            },
        ],
    )
    store.persist(chat_id)

    reloaded = MemoryStore(tmp_path).get(chat_id)

    assert len(reloaded) == 1
    assert reloaded[0].content == "先看这个[[xc_media_1]]再说[[xc_media_2]]"
    assert [part["kind"] for part in reloaded[0].parts] == [
        "text",
        "emoji",
        "text",
        "builtin_sticker",
    ]
    assert reloaded[0].media_items[0]["media_hash"] == "hash-emoji-1"
    assert reloaded[0].media_items[1]["face_id"] == "277"


def _chat(mock_context, *config, model=None):
    """一个能跑真实记录 / 观察代码的聊天上下文：剧本模型 + 真实运行时状态。"""

    model   = model or ScriptedChatModel()
    context = scripted_chat_context(mock_context, model, *config)
    return context, model, bound_state(context)


async def test_observe_message_skips_prefixed_xc_command(mock_context, sample_group_event):
    context, model, state = _chat(mock_context)
    event = chat_message_event(sample_group_event, "/xc 你好")

    result = await observe_message(PluginRequest(text="xc 你好", event=event), context)

    assert result == []
    assert state.memory_store.get(group_scope(67890)) == []
    await settle_chat_background(context, model)


async def test_group_talk_she_never_answers_is_still_learned_in_batches(
    mock_context, sample_group_event
):
    """群友的话她回不回都拿去学：攒够条数后再来一条才起一批，这一批不含刚到的那条和交给办事的请求；
    下一批只学上一批之后的发言。通道的时钟比本机快也一样。"""

    context, model, state = _chat(
        mock_context,
        {"expression": {"enable_expression_learning": True}},
        model=ScriptedChatModel(reasoning="[]"),
    )
    chat_id = group_scope(67890)
    now     = int(time.time()) + 100
    errand  = StoredMessage(
        role          = "user",
        name          = "阿梨",
        ts            = now - 500,
        content       = "帮我记一笔午饭",
        source_plugin = "xiaoqing_agent",
    )
    put_history(
        state,
        chat_id,
        [*(user_message(f"第{index}句闲聊", now - 600 + index) for index in range(8)), errand],
    )

    async def observe(text: str, at: int, message_id: int) -> None:
        event = chat_message_event(sample_group_event, text, time=at, message_id=message_id)
        await observe_message(PluginRequest(text=text, event=event), context)

    # 群友的新发言还不够一批：什么都不学。
    await observe("先到的这一句", now - 30, 501)
    await wait_until(lambda: not state.background_tasks())
    assert model.calls == []
    put_history(state, chat_id, [user_message("又补了一句", now - 20)])
    await observe("刚到的这一句", now, 502)
    await wait_until(lambda: state.bw_recorder.get_last_time(chat_id) == now)

    learn, mine = model.calls_of("reasoning")
    assert "第0句闲聊" in learn.text and "先到的这一句" in learn.text and "又补了一句" in learn.text
    assert "刚到的这一句" not in learn.text + mine.text
    assert "帮我记一笔午饭" not in learn.text + mine.text

    put_history(
        state, chat_id, [user_message(f"后来的第{index}句", now + 60 + index) for index in range(9)]
    )
    await observe("隔了一阵的这一句", now + 100, 503)
    await wait_until(lambda: state.bw_recorder.get_last_time(chat_id) == now + 100)
    later = model.calls_of("reasoning")[2]
    assert "刚到的这一句" in later.text and "后来的第0句" in later.text
    assert "第0句闲聊" not in later.text and "隔了一阵的这一句" not in later.text
    await settle_chat_background(context, model)


def _group_push(*segments: dict, group_id: int = 67890, **extra) -> dict:
    return {**message_action(list(segments), group_id=group_id).model_dump(), **extra}


async def test_observe_outgoing_action_records_external_plugin_text_only(mock_context):
    context, model, state = _chat(mock_context)
    action = _group_push(
        {
            "type": "text",
            "data": {"text": "中国地震台网正式测定：04月24日11时18分在地中海东部发生5.7级地震。"},
        },
        {"type": "image", "data": {"file": "file:///tmp/quake.jpg"}},
    )

    await observe_outgoing_action({"action": action, "source_plugin": "earthquake"}, context)
    history = state.memory_store.get(group_scope(67890))
    assert len(history) == 1
    message = history[0]
    assert message.role == "assistant"
    assert message.name == "小青"
    assert message.source_plugin == "earthquake"
    content, media_items = message_parts_to_content(message.parts)
    assert "地中海东部" in content
    assert "5.7级地震" in content
    assert "[图片" not in content
    assert media_items == []
    # 全文和配图另存进推送记录，她主动开口时看得到
    [push] = state.push_log.since(group_scope(67890), 0.0)
    assert push.source == "earthquake" and push.local_id == message.local_id
    assert "5.7级地震" in push.text and push.images == ("/tmp/quake.jpg",)
    await settle_chat_background(context, model)


@pytest.mark.parametrize(
    ("source", "lead"),
    [
        pytest.param("pendo", "", id="another-plugin"),
        pytest.param("xiaoqing_agent", "查到的说明。" * 200, id="past-the-kept-part-of-her-result"),
    ],
)
async def test_observe_outgoing_action_skips_sensitive_external_plugin_output(
    mock_context, source, lead
):
    """带登录凭据的消息整条不记；凭据落在办事结果只记开头时会被截掉的那一段里也一样。"""

    context, model, state = _chat(mock_context)
    action = message_action(
        (
            f"{lead}🔑 Pendo Web 登录 Token\n"
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.signature"
        ),
        user_id=123456789,
    ).model_dump()

    await observe_outgoing_action({"action": action, "source_plugin": source}, context)
    assert state.memory_store.get(private_scope(123456789)) == []
    assert state.push_log.since(private_scope(123456789), 0.0) == []
    await settle_chat_background(context, model)


def test_active_conversation_suffix_drops_topic_before_three_day_gap():
    old_ts     = 1_700_000_000.0
    current_ts = old_ts + 3 * 86400
    history    = [
        history_message("[图片：一支烟] 这个烟太有格调了", ts=old_ts, local_id="old-user"),
        history_message("啥烟啊，发出来看看", ts=old_ts + 12, role="assistant"),
        history_message(
            "[图片：KIMI截图] 这个KIMI怎么蛤里蛤气的？", ts=current_ts, local_id="current-user"
        ),
    ]

    active = active_conversation_suffix(history, idle_gap_seconds=1800)

    assert [message.local_id for message in active] == ["current-user"]
    assert idle_gap_before_turn(history, current_local_id="current-user") > 2 * 86400


def test_local_ids_survive_restarts_and_idle_reset(tmp_path):
    for index in range(3):
        state = ChatRuntimeState()
        state.memory_store.bind_data_dir(tmp_path)
        number = state.fetch_and_increment_local_id(group_scope(1))
        assert number == index + 1
        state.memory_store.append(
            group_scope(1), role="user", name="u", content=str(index), local_id=f"m{number}"
        )
        state.memory_store.persist(group_scope(1))
        state.clear_transient_chat_state(group_scope(1))
        assert state.fetch_and_increment_local_id(group_scope(1)) == index + 2
    assert len(state.memory_store.get(group_scope(1))) == 3
