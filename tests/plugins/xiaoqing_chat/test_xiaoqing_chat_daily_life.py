"""她自己的一天（今天的小事、安排一次、钟点和细节、手头的事、心境、交给生活插件的那一份）、近况抽取的
私聊和群聊范围、话头改期，以及回复里的半截括号和发到一半过时的气泡。"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from core.sdk.message import PluginRequest
from core.sdk.persona import PersonaCard
from plugins.xiaoqing_chat import handlers
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.config.config import ResponsePostProcessConfig, XiaoQingChatConfig
from plugins.xiaoqing_chat.life import daily_life
from plugins.xiaoqing_chat.life import extract as life_extract
from plugins.xiaoqing_chat.life.daily_life import (
    MAX_PURSUITS,
    DailyLifeStore,
    DayEvent,
    DayRecord,
    Pursuit,
    advance,
    build_messages,
    current_mood,
    day_key,
    day_segments,
    due_today,
    ensure_today,
    pursuits_block,
    today_block,
)
from plugins.xiaoqing_chat.life.schedule import local_datetime, routine_block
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
    yield
    life_extract._last_state_read.clear()
    daily_life._last_failure.clear()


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
    assert "土星" not in block, "晚上的事下午还没发生"
    assert today_block(_record("2026-10-27"), MOMENT) == "", "昨天的记录不当成今天"
    assert today_block(_record(), datetime(2026, 10, 28, 7, 0, tzinfo=ZONE)) == ""
    # 她的一天到凌晨 5 点才结束：过了午夜还没睡，今天的事都还是今天的。
    late = datetime(2026, 10, 29, 0, 40, tzinfo=ZONE)
    assert "土星" in today_block(_record(), late)
    assert today_block(_record(), datetime(2026, 10, 29, 5, 10, tzinfo=ZONE)) == ""


async def test_a_chat_turn_arranges_today_once_when_nothing_is_planned_yet(
    mock_context, sample_private_event
):
    events = [{"slot": 1, "text": "熬夜看完一集番"}, {"slot": 2, "text": "泡了碗面"}]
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


# ---------------------------------------------------------------- 安排一天：钟点、手头的事、心境

CARD = PersonaCard.parse(
    """## 她
是个学生
## 心境〔心境〕
- 有点想吐槽
- 今天挺得意
## 作息〔作息〕
- 每天 23:30-07:00 ±20 睡觉（睡）
- 每天 08:00-12:00 上课（忙）
- 每天 12:00-13:00 ±10 吃午饭
## 手头〔手头〕
- 借来的书：读到第十二页
- 坏掉的台灯：还没报修
"""
)
DAWN = datetime(2026, 10, 28, 5, 30, tzinfo=ZONE)


def _span(moment: datetime, doing: str) -> tuple[int, int, int]:
    """这一天时间表里 ``doing`` 那一段的序号（从 1 数）和起止分钟。"""

    segments = day_segments(CARD, moment.date())
    index    = next(i for i, segment in enumerate(segments) if segment[2] == doing)
    return index + 1, *segments[index][:2]


async def _plan(
    data_dir, moment: datetime, *drafts: list[dict]
) -> tuple[DailyLifeStore, ScriptedChatModel, DayRecord | None]:
    """像早上的定时任务那样安排 ``moment`` 这一天：模型依次交回 ``drafts`` 里的各稿；返回存储、剧本模型和
    当天的记录。"""

    store = DailyLifeStore()
    store.bind(data_dir)
    model = ScriptedChatModel(
        reasoning=[json.dumps({"events": events}, ensure_ascii=False) for events in drafts]
    )
    record = await ensure_today(
        store       = store,
        card        = CARD,
        persona     = CARD.facts("小青"),
        moment      = moment,
        secrets     = {"_ai": model},
        llm         = XiaoQingChatConfig().llm_config("reasoning"),
        online_life = False,
    )
    return store, model, record


def test_the_routine_she_is_asked_about_is_the_card_as_parsed():
    """被问到作息时交给模型的整份日程：日子、起止和在做什么照人设卡，忙/睡的标记不带，浮动写出是多少分钟。"""

    sleep, lesson, lunch = routine_block(CARD.slots).splitlines()[1:]
    assert "每天 23:30-07:00" in sleep and "20" in sleep and sleep.endswith("睡觉")
    assert lesson == "- 每天 08:00-12:00 上课"
    assert "每天 12:00-13:00" in lunch and "10" in lunch and lunch.endswith("吃午饭")


async def test_planned_events_get_a_clock_inside_their_span_and_survive_reload(tmp_path):
    lesson, lesson_start, lesson_end = _span(DAWN, "上课")
    lunch, lunch_start, lunch_end = _span(DAWN, "吃午饭")
    events = [
        {"slot": lunch, "text": "打到最后一份里脊", "detail": "阿姨多给了半勺汁  还冒着热气"},
        {"slot": lesson, "text": "板书抄串了行", "mood": 1},
        {"slot": 99, "text": "时间表里没有这一段"},
    ]
    record = (await _plan(tmp_path / "a", DAWN, events))[2]
    assert record is not None
    first, second = record.events
    assert (first.text, first.mood) == ("板书抄串了行", "有点想吐槽")
    assert lesson_start <= first.minute < lesson_end and lunch_start <= second.minute < lunch_end
    assert second.detail == "阿姨多给了半勺汁 还冒着热气"
    # 存下来再读回是同一份；同一天照同一份安排再排一次，钟点也不变。
    again = DailyLifeStore()
    again.bind(tmp_path / "a")
    assert again.get("2026-10-28") == record
    assert (await _plan(tmp_path / "b", DAWN, events))[2] == record
    # 没到点的不交出去，到点的带着细节。
    noon = DAWN.replace(hour=11, minute=59)
    assert "打到最后一份里脊" not in today_block(record, noon)
    assert f"- {second.clock} 打到最后一份里脊（阿姨多给了半勺汁 还冒着热气）" in today_block(
        record, DAWN.replace(hour=14)
    )


async def test_events_that_repeat_an_earlier_day_are_sent_back_once_to_be_replaced(tmp_path):
    lesson = _span(DAWN, "上课")[0]
    lunch  = _span(DAWN, "吃午饭")[0]
    await _plan(
        tmp_path,
        DAWN - timedelta(days=1),
        [
            {
                "slot"  : lesson,
                "text"  : "板书抄串了行",
                "detail": "把第三行的系数抄进了第四行的式子里",
            },
            {"slot": lunch, "text": "打到最后一份里脊"},
        ],
    )
    repeated = {"slot": lesson, "text": "又抄串了", "detail": "把第三行的系数抄进了第四行"}
    fresh    = {"slot": lunch, "text": "同桌的笔滚到了讲台下"}
    replaced = {"slot": lesson, "text": "粉笔灰落了一袖子"}
    _store, model, record = await _plan(tmp_path, DAWN, [repeated, fresh], [replaced, fresh])
    assert record is not None
    assert [event.text for event in record.events] == ["粉笔灰落了一袖子", "同桌的笔滚到了讲台下"]
    _first, again = model.calls_of("reasoning")
    # 交回去重写时带着撞上的是哪句。
    assert "又抄串了" in again.text and "把第三行的系数抄进了第四行的式子里" in again.text
    # 没写重的日子只问一次；两周之内的钟点也不重样。
    clocks: list[str] = []
    for ahead in range(1, 13):
        events = [
            {"slot": lesson, "text": f"第{ahead}天上课的事"},
            {"slot": lunch, "text": f"第{ahead}天午饭的事"},
        ]
        _store, model, kept = await _plan(tmp_path, DAWN + timedelta(days=ahead), events)
        assert kept is not None and len(model.calls_of("reasoning")) == 1
        clocks += [event.clock for event in kept.events]
    assert len(set(clocks)) == len(clocks)


async def test_a_day_without_two_usable_events_is_not_kept(tmp_path):
    store, _model, record = await _plan(tmp_path, DAWN, [{"slot": 1, "text": "只有这一件"}])
    assert record is None and store.get("2026-10-28") is None


async def test_pursuits_move_once_their_event_has_happened_and_carry_into_the_next_day(tmp_path):
    lunch, _start, lunch_end = _span(DAWN, "吃午饭")
    events = [
        {
            "slot"    : lunch,
            "text"    : "吃饭时翻了几页",
            "pursuit" : "借来的书",
            "progress": "读到第二十页",
        },
        # 名字写得不全也认得出是清单里的那件
        {"slot": lunch, "text": "台灯自己又亮了", "pursuit": "台灯", "over": True},
        {"slot": lunch, "text": "想攒钱买目镜", "pursuit": "攒钱买目镜", "progress": "存了五十"},
        {"slot": lunch, "text": "只写了名字没写进展", "pursuit": "没头没尾的事"},
    ]
    store, _model, record = await _plan(tmp_path, DAWN, events)
    seed = CARD.pursuits
    # 午饭前她手头的事还是人设卡里写的起点；午饭那几件发生之后才往下走。
    assert [(p.name, p.progress) for p in store.pursuits(seed, DAWN)] == list(seed)
    evening = DAWN.replace(hour=lunch_end // 60 + 1)
    moved = [("借来的书", "读到第二十页"), ("攒钱买目镜", "存了五十")]
    assert [(p.name, p.progress) for p in store.pursuits(seed, evening)] == moved
    assert "借来的书：读到第二十页" in pursuits_block(store.pursuits(seed, evening))
    # 第二天安排新的一天时，进展存了下来（之后不再看人设卡里的起点），昨天的事也交给了模型。
    tomorrow = DAWN + timedelta(days=1)
    _store, model, _record = await _plan(
        tmp_path, tomorrow, [{"slot": 1, "text": "甲"}, {"slot": 2, "text": "乙"}]
    )
    assert "吃饭时翻了几页" in model.calls_of("reasoning")[0].text
    reopened = DailyLifeStore()
    reopened.bind(tmp_path)
    state = reopened.pursuits((), tomorrow)
    assert [(p.name, p.progress) for p in state] == moved
    # 轮到那件事的那天，交给模型的是它现在停在哪，和上回动它时记下的那句话。
    turn = next(
        day
        for day in (tomorrow + timedelta(days=ahead) for ahead in range(60))
        if any(pursuit.name == "借来的书" for pursuit in due_today(state, day.date()))
    )
    prompt = build_messages(
        persona     = "",
        moods       = (),
        moment      = turn,
        segments    = day_segments(CARD, turn.date()),
        due         = due_today(state, turn.date()),
        earlier     = [record],
        online_life = False,
    )[1]["content"]
    assert "借来的书：读到第二十页" in prompt and "吃饭时翻了几页" in prompt


def test_a_few_pursuits_come_due_each_day_and_never_the_day_after_they_moved():
    pursuits = tuple(Pursuit(f"第{n}件", "停着") for n in range(6))
    days = [date(2026, 10, 1) + timedelta(days=ahead) for ahead in range(60)]
    due = [due_today(pursuits, day) for day in days]
    assert due == [due_today(pursuits, day) for day in days], "同一天抽出来的不变"
    assert all(len(found) <= 2 for found in due) and not all(due), "多数日子一件，也有不碰的日子"
    assert {pursuit for found in due for pursuit in found} == set(pursuits), "每件都轮得到"
    busy = next(day for day, found in zip(days, due, strict=True) if found)
    just_moved = tuple(
        Pursuit(p.name, p.progress, (busy - timedelta(days=1)).isoformat()) for p in pursuits
    )
    assert due_today(just_moved, busy) == []


def test_a_full_list_of_pursuits_takes_no_new_one():
    full   = tuple(Pursuit(f"第{n}件", "停着") for n in range(MAX_PURSUITS))
    record = DayRecord(
        "2026-10-28",
        (
            DayEvent(600, "又惦记上一件", pursuit="新的一件", progress="刚开头"),
            DayEvent(610, "第0件动了", pursuit="第0件", progress="往前一步"),
        ),
    )
    after = advance(full, record, MOMENT)
    assert [p.name for p in after] == [p.name for p in full]
    assert after[0] == Pursuit("第0件", "往前一步", "2026-10-28")


def test_mood_comes_from_the_latest_tagged_event_and_fades():
    record = DayRecord(
        "2026-10-28",
        (
            DayEvent(9 * 60, "实验数据抄错一列", mood="有点想吐槽"),
            DayEvent(12 * 60, "食堂的面还行"),
            DayEvent(14 * 60, "家里发来猫的照片", mood="今天挺得意"),
        ),
    )

    def mood(hour: int, minute: int = 0, lasts: float = 6 * 3600) -> str:
        moment = datetime(2026, 10, 28, hour, minute, tzinfo=ZONE)
        return current_mood(record, moment, lasts_seconds=lasts)

    assert mood(8, 59) == "", "还没发生的事不带出心境"
    assert mood(13) == "有点想吐槽", "中间那件平常的事不改心境"
    assert mood(15) == "今天挺得意"
    assert mood(20, 1) == "" and mood(15, lasts=1800) == "", "过了这么久就淡了"
    assert current_mood(None, MOMENT, lasts_seconds=3600) == ""


async def test_a_chat_turn_carries_her_mood_and_what_she_has_on_hand(
    mock_context, sample_private_event, clock
):
    model = ScriptedChatModel(reply="在呢")
    scripted_chat_context(mock_context, model, {"life": {"enable_daily_life": True}})
    moment = local_datetime()
    minute = moment.hour * 60 + moment.minute
    record = DayRecord(
        day_key(moment),
        (
            DayEvent(
                minute - 20,
                "把卡住的那关打过去了",
                mood     = "憋着一股得意劲",
                pursuit  = "卡了很久的那一关",
                progress = "停在下一关门口",
            ),
            DayEvent(minute + 90, "晚上的事还没发生", mood="不该出现的心境"),
        ),
    )
    bound_state(mock_context).daily_life.save(record, now=moment)

    event = chat_message_event(sample_private_event, "在干嘛")
    await ack_reply_delivery(
        await handlers.handle_smalltalk(PluginRequest(text="在干嘛", event=event), mock_context)
    )
    prompt = model.calls_of("reply")[0].text
    assert "憋着一股得意劲" in prompt and "不该出现的心境" not in prompt
    assert "卡了很久的那一关：停在下一关门口" in prompt
    # 生活插件睡前来取这一天：只有已经发生的小事，和手头的事此刻的进展。
    day = await chat_main.day({"day": record.day}, mock_context)
    assert [row["text"] for row in day["events"]] == ["把卡住的那关打过去了"]
    assert {"name": "卡了很久的那一关", "progress": "停在下一关门口"} in day["pursuits"]
    assert (await chat_main.day({"day": "2026-01-01"}, mock_context))["events"] == []
    await settle_chat_background(mock_context, model)
