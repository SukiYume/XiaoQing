"""她自己的一天（今天的小事、安排一次、细节）、近况抽取的私聊和群聊范围、话头改期，以及回复里的半截括号和
发到一半过时的气泡。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from core.sdk.message import PluginRequest
from core.sdk.plugin_base import write_json
from plugins.xiaoqing_chat import handlers
from plugins.xiaoqing_chat.config.config import ResponsePostProcessConfig, XiaoQingChatConfig
from plugins.xiaoqing_chat.life import daily_life
from plugins.xiaoqing_chat.life import extract as life_extract
from plugins.xiaoqing_chat.life.daily_life import (
    DailyLifeStore,
    DayEvent,
    DayRecord,
    day_key,
    today_block,
)
from plugins.xiaoqing_chat.life.schedule import local_datetime
from plugins.xiaoqing_chat.llm.postprocess import process_llm_response
from plugins.xiaoqing_chat.runtime_state import (
    MAX_REPLY_RECENT_MESSAGES,
    ChatRuntimeState,
    bound_state,
)
from tests.helpers import group_scope, private_scope
from tests.helpers.assertions import message_parts
from tests.helpers.xiaoqing_chat_test_support import (
    MemoryHarness,
    ScriptedChatModel,
    ack_reply_delivery,
    bot_message,
    chat_message_event,
    put_history,
    scripted_chat_context,
    self_texts,
    settle_chat_background,
    user_message,
)

# 时间都按 Core 配置的时区理解，测试里同样带上时区。
ZONE = ZoneInfo("Asia/Shanghai")
MOMENT = datetime(2026, 10, 28, 15, 0, tzinfo=ZONE)


@pytest.fixture(autouse=True)
def _fresh_module_state():
    # 限频记录放在进程级的字典和全局量里，换一个测试就要清空。
    life_extract._last_state_read.clear()
    daily_life._last_failure.clear()
    handlers._last_mood_check_at = 0.0
    yield
    life_extract._last_state_read.clear()
    daily_life._last_failure.clear()
    handlers._last_mood_check_at = 0.0


# ---------------------------------------------------------------- 今天的生活


def _record(day: str = "2026-10-28") -> DayRecord:
    return DayRecord(
        day    = day,
        events = (
            DayEvent(8 * 60 + 10, "早八差点迟到"),
            DayEvent(12 * 60, "食堂糖醋里脊卖完了"),
            DayEvent(20 * 60, "天文社看了土星"),
        ),
    )


def test_today_block_only_reveals_what_already_happened():
    block = today_block(_record(), MOMENT)
    assert "早八差点迟到" in block and "糖醋里脊卖完了" in block
    assert "（" not in block.split("\n", 1)[1], "没有细节的旧记录照原样列出"
    assert "土星" not in block, "晚上的事下午还没发生"
    assert today_block(_record("2026-10-27"), MOMENT) == "", "昨天的记录不当成今天"
    assert today_block(_record(), datetime(2026, 10, 28, 7, 0, tzinfo=ZONE)) == ""


async def test_a_chat_turn_arranges_today_once_when_nothing_is_planned_yet(
    mock_context, sample_private_event
):
    events = [{"at": "00:00", "text": "熬夜看完一集番"}, {"at": "00:01", "text": "泡了碗面"}]
    day = json.dumps({"events": events}, ensure_ascii=False)
    model = ScriptedChatModel(reply="在呢", reasoning=day)
    scripted_chat_context(mock_context, model, {"life": {"enable_daily_life": True}})

    for text in ("你好", "在干嘛"):
        event  = chat_message_event(sample_private_event, text)
        result = await handlers.handle_smalltalk(
            PluginRequest(text=text, event=event), mock_context
        )
        await ack_reply_delivery(result)
        await settle_chat_background(mock_context, model)

    today = bound_state(mock_context).daily_life.get(day_key(local_datetime()))
    assert today is not None
    assert [event.text for event in today.events] == ["熬夜看完一集番", "泡了碗面"]
    day_calls = [call for call in model.calls if '"events"' in call.text]
    assert len(day_calls) == 1, "今天已经安排过，第二轮不再安排"


# ---------------------------------------------------------------- 分句气泡


def test_unpaired_lenticular_brackets_copied_from_summaries_are_dropped():
    cfg = ResponsePostProcessConfig()
    # 读图摘要里的【】被抄了半截进回复。
    assert process_llm_response("reader@example.com】【。", cfg, bot_name="小青") == [
        "reader@example.com。"
    ]
    assert process_llm_response("【重要】周五交报告", cfg, bot_name="小青") == [
        "【重要】周五交报告"
    ]


# ---------------------------------------------------------------- 抽取限频与私聊范围


def _state(tmp_path):
    state = ChatRuntimeState()
    state.memory_store.bind_data_dir(tmp_path)
    return state, MemoryHarness(tmp_path), tmp_path


async def _extract(setup, chat_id: str, reply: str, model, said: str = "在干嘛") -> bool:
    state, memory, data_dir = setup
    now     = time.time()
    history = put_history(state, chat_id, [user_message(said, now - 5), bot_message(reply, now)])
    services = SimpleNamespace(memory=memory.service(chat_id))
    return await life_extract.extract_life_records(
        context=SimpleNamespace(data_dir=data_dir, capabilities=services),
        state    = state,
        life_cfg = XiaoQingChatConfig().life,
        secrets  = {"_ai": model},
        llm      = XiaoQingChatConfig().llm_config("reasoning"),
        chat_id  = chat_id,
        bot_name = "小青",
        history  = history,
        source   = "chat",
    )


async def test_what_she_says_in_private_stays_there_and_group_words_are_shared(tmp_path):
    state = _state(tmp_path)

    def said(*texts: str) -> ScriptedChatModel:
        rows = [{"kind": "state", "text": text, "hours": 2} for text in texts]
        return ScriptedChatModel(reasoning=json.dumps({"self": rows}, ensure_ascii=False))

    assert await _extract(
        state,
        private_scope(7),
        "刚跟你打完电话，现在在宿舍摸鱼",
        said("刚跟阿梨打完电话", "在宿舍摸鱼"),
    )
    assert await _extract(state, group_scope(1), "刚下课，在食堂排队", said("在食堂排队"))
    memory = state[1]
    # 私聊里说的只在这个私聊记得；群里说的照旧各处共用
    assert sorted(await self_texts(memory, private_scope(7))) == sorted(
        ["刚跟阿梨打完电话", "在宿舍摸鱼", "在食堂排队"]
    )
    assert (
        await self_texts(memory, private_scope(8))
        == await self_texts(memory, group_scope(2))
        == ["在食堂排队"]
    )


async def test_a_friends_event_moves_with_its_new_time_and_is_asked_about_only_after_it(tmp_path):
    """群友改了一件事的时间：原来那条话头跟着改，不另记一条；日子没到时聊到它不算问过，到时候照样问。
    他在群里提过的事私聊里也看得到，但只在群里改。"""

    setup  = _state(tmp_path)
    memory = setup[1]
    group  = group_scope(1)
    due    = time.time() + 2 * 86400

    def loops(**extra) -> ScriptedChatModel:
        return ScriptedChatModel(reasoning=json.dumps(extra, ensure_ascii=False))

    def due_text(ts: float) -> str:
        return datetime.fromtimestamp(ts, ZONE).strftime("%Y-%m-%dT%H:%M")

    first = {"user_id": 7, "user_name": "阿梨", "title": "后天的体检", "due": due_text(due)}
    assert await _extract(setup, group, "体检别紧张", loops(loops=[first]), said="后天体检好慌")
    (loop_id,) = [n.id for n in memory.store.notes(group).values() if n.kind == "person.loop"]
    moved = {**first, "id": loop_id, "title": "改到周末的体检", "due": due_text(due + 3 * 86400)}
    assert await _extract(
        setup,
        group,
        "改到周末也好，准备得充分点",
        loops(loops=[moved], asked_loops=[loop_id]),
        said="体检改到周末了",
    )
    (loop,) = [n for n in memory.store.notes(group).values() if n.kind == "person.loop"]
    assert loop.id == loop_id and loop.text == "改到周末的体检" and loop.data["loop"] == "open"
    assert abs(loop.data["due_at"] - (due + 3 * 86400)) < 60
    # 私聊里也看得到他在群里提过的这件事，只拿来对照：在私聊里结束不了群里记的话头。
    private = loops(resolved_loops=[loop_id])
    assert await _extract(setup, private_scope(7), "周末加油", private, said="周末那个体检好烦")
    assert "改到周末的体检" in str(private.calls_of("reasoning")[0].messages)
    assert memory.store.note(group, loop_id).status == "active"


# ---------------------------------------------------------------- 气泡之间真的停顿


def _bubble_turn_context(mock_context, reply: str, sent: list, on_send=None):
    """私聊里模型回一段分成几个气泡的回复；发出去的气泡记在 ``sent``（发送这条边界上的替身）。"""

    model = ScriptedChatModel(reply=reply)
    scripted_chat_context(mock_context, model, {"humanize": {"enable_typing_delay": True}})

    async def send_action(action):
        sent.append(action)
        if on_send is not None:
            on_send(len(sent))
        return True

    mock_context.send_action = send_action
    return model


async def test_turn_going_stale_after_a_sent_bubble_records_only_what_went_out(
    mock_context, sample_private_event
):
    sent: list = []

    def friend_floods_chat(sent_count: int) -> None:
        # 第二个气泡发出时，对方又连着发来很多条：要接的那句已经太远，后面的气泡不再发。
        if sent_count == 2:
            for index in range(MAX_REPLY_RECENT_MESSAGES):
                bound_state(mock_context).memory_store.append(
                    private_scope(12345),
                    role    = "user",
                    name    = "TestUser",
                    user_id = 12345,
                    content = f"又一句{index}",
                )

    _bubble_turn_context(mock_context, "一\n\n二\n\n三\n\n四", sent, friend_floods_chat)
    event = chat_message_event(sample_private_event, "你好", direct_replies=True)
    with patch.object(asyncio, "sleep", AsyncMock()):
        result = await handlers.handle_smalltalk(
            PluginRequest(text="你好", event=event), mock_context
        )

    assert result == []
    assert len(sent) == 2
    # 聊天记录只记发出去的两个气泡，没发出去的最后一个气泡不算她说过。
    went_out  = [message_parts(action)[0]["data"]["text"] for action in sent]
    history   = await bound_state(mock_context).memory_store.get_async(private_scope(12345))
    assistant = [message.content for message in history if message.role == "assistant"]
    assert assistant == ["\n\n".join(went_out)]
    assert "四" not in assistant[0]


def test_event_detail_is_kept_shown_and_survives_reload(tmp_path):
    raw = [
        {
            "at"    : "12:10",
            "text"  : "午饭打了糖醋里脊",
            "detail": "排到我正好是最后一份  阿姨多给了半勺汁",
        },
        {"at": "20:00", "text": "天文社看了土星", "detail": "环看得很清楚"},
        {"at": "08:05", "text": "早八踩点进教室"},
    ]
    write_json(tmp_path / "life" / "days" / "2026-10-28.json", {"events": raw})
    first = DailyLifeStore()
    first.bind(tmp_path)
    events = first.get("2026-10-28").events
    assert [e.detail for e in events] == [
        "",
        "排到我正好是最后一份 阿姨多给了半勺汁",
        "环看得很清楚",
    ]
    first.save(DayRecord(day="2026-10-28", events=events), now=MOMENT)
    again = DailyLifeStore()
    again.bind(tmp_path)
    record = again.get("2026-10-28")
    assert record is not None and record.events == events
    block = today_block(record, MOMENT)
    assert "- 12:10 午饭打了糖醋里脊（排到我正好是最后一份 阿姨多给了半勺汁）" in block
    assert "- 08:05 早八踩点进教室\n" in block and "土星" not in block
    assert today_block(record, MOMENT, header="今天的事：").startswith("今天的事：\n- 08:05")
