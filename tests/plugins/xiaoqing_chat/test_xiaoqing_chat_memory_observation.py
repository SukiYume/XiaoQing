"""记忆持久化和消息观察。"""

from __future__ import annotations

from core.sdk.message import PluginRequest
from plugins.xiaoqing_chat.memory.memory import (
    MemoryStore,
    active_conversation_suffix,
    idle_gap_before_turn,
)
from plugins.xiaoqing_chat.message_parts import message_parts_to_content
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState, bound_state
from tests.helpers import group_scope, private_scope
from tests.helpers.assertions import message_action
from tests.helpers.xiaoqing_chat_test_support import (
    ScriptedChatModel,
    chat_message_event,
    history_message,
    scripted_chat_context,
    settle_chat_background,
)


async def test_external_source_survives_reload_and_keeps_chat_turn_boundaries(tmp_path):

    from plugins.xiaoqing_chat.llm.prompt_builder import build_dialogue_prompt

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
    assert "小青[插件通知:earthquake]" in rendered
    assert "小青(你)" not in rendered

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

    chat_id = "media-only-history"
    store   = MemoryStore(tmp_path)
    store.append(
        chat_id,
        role        = "assistant",
        name        = "小青",
        content     = "[[xc_media_1]]",
        media_items = [{"kind": "builtin_sticker", "face_id": "14", "marker": "[内置表情：微笑]"}],
    )
    store.persist(chat_id)

    reloaded = MemoryStore(tmp_path).get(chat_id)

    assert len(reloaded) == 1
    assert reloaded[0].content == "[[xc_media_1]]"
    assert reloaded[0].media_items[0]["face_id"] == "14"


def test_memory_store_persists_message_parts_round_trip(tmp_path):

    chat_id = "parts-round-trip"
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
    from plugins.xiaoqing_chat.handlers import observe_message

    context, model, state = _chat(mock_context)
    event = chat_message_event(sample_group_event, "/xc 你好")

    result = await observe_message(PluginRequest(text="xc 你好", event=event), context)

    assert result == []
    assert state.memory_store.get(group_scope(67890)) == []
    await settle_chat_background(context, model)


def _group_push(*segments: dict, group_id: int = 67890, **extra) -> dict:
    return {**message_action(list(segments), group_id=group_id).model_dump(), **extra}


async def test_observe_outgoing_action_records_external_plugin_text_only(mock_context):
    from plugins.xiaoqing_chat.handlers import observe_outgoing_action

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


async def test_observe_outgoing_action_skips_sensitive_external_plugin_output(mock_context):
    from plugins.xiaoqing_chat.handlers import observe_outgoing_action

    context, model, state = _chat(mock_context)
    action = {
        "action": "send_private_msg",
        "params": {
            "user_id": 123456789,
            "message": [
                {
                    "type": "text",
                    "data": {
                        "text": (
                            "🔑 Pendo Web 登录 Token\n"
                            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
                            "eyJzdWIiOiIxMjMifQ.signature"
                        )
                    },
                }
            ],
        },
    }

    await observe_outgoing_action({"action": action, "source_plugin": "pendo"}, context)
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
