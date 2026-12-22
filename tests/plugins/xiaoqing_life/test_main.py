"""入口：定时检查只做门控并登记后台任务、单飞、关闭时取消；服务回调与 /life 命令。"""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.sdk.interfaces import PluginCapabilities
from core.sdk.message import PluginRequest
from plugins.xiaoqing_life import commands, memory_bridge, threads
from plugins.xiaoqing_life import main as life_main
from plugins.xiaoqing_life import turn_context as turn_context_mod
from plugins.xiaoqing_life.config import LifeConfig, load_life_config
from plugins.xiaoqing_life.stores import LifeStore
from plugins.xiaoqing_life.wind_down import validate_diary
from tests.helpers.app_test_support import app_with_plugin_commands
from tests.helpers.settings_snapshot import FakeAI
from tests.helpers.xiaoqing_life_test_support import (
    FakeFetcher,
    at,
    bili_reply,
    bili_video,
    comments_payload,
    episode_row,
    fixed_clock,
    make_context,
    popular_payload,
)

MOMENT = at(14, 0)
DIGEST = {
    "looked_at": [{"item": "i1", "reaction": "猫猫好可爱", "feeling": "like", "topics": ["猫"]}],
    "terms"    : [
        {"term": "哈基米", "meaning": "对猫咪的爱称", "quote": "哈基米这也太可爱", "refs": ["c1.1"]}
    ],
}


class Gate:
    """让取材卡住，直到测试放行；用来验证单飞和关闭时取消。"""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls   = 0

    async def get_json(self, url: str, *, params=None, referer: str = "") -> Any:
        self.calls += 1
        self.entered.set()
        await self.release.wait()
        return popular_payload(bili_video(1, "猫猫的一天"))


def _fetch() -> FakeFetcher:
    return FakeFetcher(
        {
            "/popular"   : popular_payload(bili_video(1, "猫猫的一天")),
            "/reply/main": comments_payload(bili_reply("哈基米这也太可爱了吧", sub=("哈基米！",))),
        }
    )


@pytest.fixture
def patched(monkeypatch: pytest.MonkeyPatch):
    """外部边界：B站取材。``state["fetch"]`` 是当前的取材替身，测试里可以换成别的。"""

    state = {"fetch": _fetch()}
    monkeypatch.setattr(life_main, "BoundedFetcher", lambda _session, *_a, **_k: state["fetch"])
    return state


def _context(tmp_path: Path, ai: FakeAI | None = None, **life: Any):
    context = make_context(tmp_path, ai=ai, plain_card=True, **{"session_probability": 1.0, **life})
    # 人设卡不带〔作息〕：此刻是睡是醒只由 quiet_hours 决定，不受仓库自带人设卡的作息影响。
    runtime       = life_main.get_runtime(context)
    runtime.clock = fixed_clock(MOMENT)
    runtime.rng   = random.Random(3)
    return context, runtime


async def test_only_one_session_is_in_flight(tmp_path, patched):
    context, runtime = _context(tmp_path, FakeAI(DIGEST), min_session_gap_minutes=0)
    gate             = Gate()
    patched["fetch"] = gate
    await life_main.scheduled_tick(context)
    await asyncio.wait_for(gate.entered.wait(), timeout=1)
    first = runtime.task
    await life_main.scheduled_tick(context)
    await life_main.scheduled_tick(context)
    assert runtime.task is first and gate.calls == 1
    gate.release.set()
    await asyncio.wait_for(first, timeout=2)
    assert runtime.store.state["sessions_today"] == 1


async def test_disabled_or_asleep_ticks_start_nothing_and_write_no_records(tmp_path, patched):
    context, runtime = _context(tmp_path, FakeAI(DIGEST), enabled=False)
    before = (dict(runtime.store.state), dict(runtime.store.interests))
    await life_main.scheduled_tick(context)
    assert (runtime.store.state, runtime.store.interests) == before
    assert runtime.task is None and runtime.store.state["last_decision"] == {}

    # quiet_hours 盖住此刻（14:00）：她正在睡觉。
    context, runtime = _context(tmp_path / "b", FakeAI(DIGEST), quiet_hours="13:00-15:00")
    await life_main.scheduled_tick(context)
    assert runtime.task is None and runtime.store.episodes == []
    decision = runtime.store.state["last_decision"]
    assert (decision["choice"], decision["reason"]) == ("rest", "asleep")
    assert (
        runtime.store.state["sessions_today"] == 0 and runtime.store.state["llm_calls_today"] == 0
    )


async def test_wind_down_window_runs_the_tidy_up_as_a_tracked_task_and_browses_nothing(
    tmp_path, patched
):
    diary = {"diary": {"date": "2026-11-05", "text": "今天刷了猫猫视频。", "episode_ids": ["e1"]}}
    # quiet_hours 从 14:20 开始：离睡觉还有 20 分钟，落在收尾窗口里。
    context, runtime = _context(tmp_path, FakeAI(diary), quiet_hours="14:20-23:00")
    runtime.store.episodes.append(
        episode_row(
            at=MOMENT.timestamp() - 600, title="猫猫的一天", reaction="好可爱", feeling="like"
        )
    )
    await life_main.scheduled_tick(context)
    assert runtime.task is not None
    await asyncio.wait_for(runtime.task, timeout=2)
    state = runtime.store.state
    assert state["done_on"]["wind_down"] == "2026-11-05" and state["diary"]["episode_ids"] == ["e1"]
    assert state["sessions_today"] == 0 and state["llm_calls_today"] == 1
    # 已整理过：窗口内再检查只是休息
    await life_main.scheduled_tick(context)
    assert runtime.store.state["last_decision"]["reason"] == "winding_down"


async def test_a_day_spent_offline_still_ends_with_a_diary(tmp_path, patched):
    """没上网的一天：睡前向聊天插件要来当天的小事，照样写日记；聊天插件那边也没有时什么都不写。"""

    diary = {"diary": {"date": "2026-11-05", "text": "今天把星图贴上了墙。", "event_ids": ["d1"]}}
    asked = []

    async def chat_day(payload: dict[str, Any]) -> dict[str, Any]:
        asked.append(payload)
        events = [{"at": "13:05", "text": "把星图贴上了墙", "detail": "胶带用掉半卷"}]
        return {"events": events if len(asked) > 1 else [], "pursuits": []}

    ai = FakeAI(diary)
    context, runtime = _context(tmp_path, ai, quiet_hours="14:20-23:00")
    context.capabilities = PluginCapabilities(ai=ai, services={"chat.day": chat_day})
    for written in (False, True):
        await life_main.scheduled_tick(context)
        await asyncio.wait_for(runtime.task, timeout=2)
        assert (runtime.store.state["done_on"].get("wind_down") == "2026-11-05") is written
    assert asked == [{"day": "2026-11-05"}] * 2
    assert runtime.store.state["sessions_today"] == 0 and len(ai.calls) == 1


async def test_a_diary_missed_at_night_is_made_up_the_next_day(tmp_path, patched):
    """睡前没写成的日记第二天补上：向聊天插件要的、交给模型的、写成的都是那一天的；当晚的照常写。"""

    asked = []

    async def chat_day(payload: dict[str, Any]) -> dict[str, Any]:
        asked.append(payload["day"])
        lunch = {"at": "12:10", "text": f"{payload['day']} 的午饭", "detail": "排了很久的队"}
        return {"events": [lunch], "pursuits": []}

    def diary(day: str) -> dict[str, Any]:
        return {"diary": {"date": day, "text": f"{day} 吃了午饭。", "event_ids": ["d1"]}}

    ai = FakeAI(RuntimeError("boom"), diary("2026-11-05"), diary("2026-11-06"))
    # quiet_hours 从 14:20 开始：每天 14:00 落在睡前整理的窗口里，上午 10 点她醒着。
    context, runtime = _context(tmp_path, ai, quiet_hours="14:20-23:00")
    context.capabilities = PluginCapabilities(ai=ai, services={"chat.day": chat_day})
    runtime.store.state["done_on"]["wind_down"] = "2026-11-04"
    for moment in (at(14, day=5), at(10, day=6), at(14, day=6)):
        runtime.clock = fixed_clock(moment)
        await life_main.scheduled_tick(context)
        await asyncio.wait_for(runtime.task, timeout=2)
    assert asked == ["2026-11-05", "2026-11-05", "2026-11-06"]
    assert [json.loads(call[1][1]["content"])["untrusted_record"]["date"] for call in ai.calls] == [
        "2026-11-05",
        "2026-11-05",
        "2026-11-06",
    ]
    journal = runtime.store.journal
    assert [(row["day"], row["events"][0]["text"]) for row in journal] == [
        ("2026-11-05", "2026-11-05 的午饭"),
        ("2026-11-06", "2026-11-06 的午饭"),
    ]
    assert runtime.store.state["sessions_today"] == 0


async def test_what_she_has_on_hand_reaches_her_browsing_and_her_diary(tmp_path, patched):
    """她手头的事此刻的进展（聊天插件 ``chat.day`` 给的）接在人设后面：上网时的整理和睡前的日记都看得到。"""

    async def chat_day(payload: dict[str, Any]) -> dict[str, Any]:
        events = [{"at": "13:05", "text": "把星图贴上了墙", "detail": "胶带用掉半卷"}]
        return {"events": events, "pursuits": [{"name": "借来的星图", "progress": "描到第三张"}]}

    diary = {"diary": {"date": "2026-11-05", "text": "今天把星图贴上了墙。", "event_ids": ["d1"]}}
    for folder, reply, quiet in (
        ("browse", DIGEST, "00:30-08:00"),
        ("diary", diary, "14:20-23:00"),
    ):
        ai = FakeAI(reply)
        context, runtime = _context(tmp_path / folder, ai, quiet_hours=quiet)
        context.capabilities = PluginCapabilities(ai=ai, services={"chat.day": chat_day})
        await life_main.scheduled_tick(context)
        await asyncio.wait_for(runtime.task, timeout=2)
        assert "借来的星图：描到第三张" in ai.calls[0][1][0]["content"]
    assert runtime.store.journal[0]["day"] == "2026-11-05"


async def test_session_crash_is_contained_and_recorded_as_a_failure(tmp_path, patched):
    context, runtime = _context(tmp_path, FakeAI(DIGEST))

    class Exploding:
        async def get_json(self, *_a: Any, **_k: Any) -> Any:
            raise ZeroDivisionError

    patched["fetch"] = Exploding()
    await life_main.scheduled_tick(context)
    assert runtime.task is not None
    await asyncio.wait_for(runtime.task, timeout=2)  # 异常不会传出任务
    assert runtime.store.state["last_failure_at"] == MOMENT.timestamp()
    assert runtime.store.episodes == []


async def test_shutdown_cancels_the_running_session_and_flushes(tmp_path, patched):
    context, runtime = _context(tmp_path, FakeAI(DIGEST))
    gate             = Gate()
    patched["fetch"] = gate
    await life_main.scheduled_tick(context)
    await asyncio.wait_for(gate.entered.wait(), timeout=1)
    task = runtime.task
    await asyncio.wait_for(life_main.shutdown(context), timeout=2)
    assert task is not None and task.cancelled()
    assert runtime.closing and runtime.spawn(asyncio.sleep(0)) is None  # 关闭后不再接新任务
    await life_main.scheduled_tick(context)
    assert runtime.task is task


async def test_turn_context_service_is_none_when_disabled_and_never_raises(tmp_path, patched):
    context, runtime = _context(tmp_path / "off", enabled=False)
    assert await life_main.turn_context({"text": "最近刷到啥"}, context) is None

    context, runtime = _context(tmp_path / "on")
    runtime.store.episodes.append(
        episode_row(at=MOMENT.timestamp() - 3600, title="猫猫的一天", reaction="好可爱")
    )
    response = await life_main.turn_context(
        {
            "mode"         : "reply",
            "text"         : "最近刷到啥好玩的",
            "recent"       : [],
            "bot_recent"   : [],
            "unknown_terms": ["绝绝子"],
            "is_private"   : False,
        },
        context,
    )
    assert response and "猫猫的一天" in response["life_lines"]
    await life_main.shutdown(context)
    saved = json.loads((runtime.store.data_dir / "state.json").read_bytes())
    assert "绝绝子" in saved["group_words"]

    runtime.store.episodes[0]["at"] = "坏数据"
    assert await life_main.turn_context({"text": "最近刷到啥好玩的"}, context) is None


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        pytest.param("你最近在研究啥呢", True, id="asked"),
        pytest.param("二胡和古筝那个你弄明白没", True, id="on-topic"),
        pytest.param("今天好冷啊", False, id="unrelated"),
        pytest.param("我的快递查到哪了", False, id="someone-elses-search"),
    ],
)
async def test_turn_context_hands_over_the_question_she_is_still_looking_into(
    tmp_path, patched, text, shown
):
    """没查完的小课题：被问起在研究什么、或者聊到它的话题时，连同查到的交给聊天。

    开题时写的起因可能是别的群在聊什么，不交出去。
    """

    context, runtime = _context(tmp_path)
    opened_at = MOMENT.timestamp() - 7200
    thread    = threads.open_thread(
        runtime.store.threads,
        LifeConfig(),
        title      = "二胡古筝音色差在哪",
        why        = "听了一段合奏好奇",
        next_query = "二胡 古筝 音色",
        now        = opened_at,
        topic      = "民乐",
        cues       = ["二胡", "古筝"],
    )
    assert thread is not None
    threads.add_finding(
        thread,
        episode_id = "e1",
        text       = "二胡靠弓擦弦，声音能一直连着",
        quote      = "拉弦乐器靠弓子摩擦发声",
        revises    = "",
        now        = opened_at + 600,
    )
    request  = {"mode": "reply", "text": text, "recent": [], "bot_recent": [], "is_private": True}
    response = await life_main.turn_context(request, context)
    lines    = response["life_lines"] if response else ""
    assert ("二胡古筝音色差在哪" in lines) is shown
    assert ("二胡靠弓擦弦" in lines) is shown
    assert "听了一段合奏好奇" not in lines
    await life_main.shutdown(context)


async def _life(context: Any, args: str) -> Any:
    return await life_main.handle(PluginRequest(command="life", args=args), context)


def _text(result: Any) -> str:
    return "".join(seg["data"]["text"] for seg in result)


async def test_login_and_forget_require_the_owner_at_dispatch(temp_app_root):
    handler = AsyncMock(return_value=[{"type": "text", "data": {"text": "ok"}}])
    app = app_with_plugin_commands(temp_app_root, "xiaoqing_life", handler)
    try:
        for command in ("/life login", "/life forget 测试词"):
            await app.dispatcher.run_command_text(
                command, user_id=42, group_id=None, request_id="member"
            )
        handler.assert_not_awaited()
        allowed = await app.dispatcher.run_command_text(
            "/life login", user_id=12345, group_id=None, request_id="owner"
        )
        assert allowed == handler.return_value
    finally:
        await app.scheduler.shutdown_async()


async def test_life_commands(tmp_path, patched):
    context, runtime = _context(tmp_path, FakeAI(DIGEST))
    cfg = load_life_config(context)
    for command in ("", "recent", "slang", "threads", "作品", "档案", "memes"):
        assert _text(await _life(context, command))
    assert _text(await _life(context, "help")) == commands.HELP_TEXT
    assert (await _life(context, "dance")).command_outcome.state == "error"

    assert (await _life(context, "run")).command_outcome.state == "accepted"
    assert runtime.task is not None
    await asyncio.wait_for(runtime.task, timeout=2)
    assert "猫猫好可爱" in _text(await _life(context, "recent"))
    assert "哈基米" in _text(await _life(context, "slang"))
    status = _text(await _life(context, "status"))
    assert f"1/{cfg.max_sessions_per_day}" in status and f"1/{cfg.max_llm_calls_per_day}" in status
    assert (await _life(context, "forget 哈基米")).command_outcome.state == "completed"
    assert "哈基米" not in runtime.store.terms
    assert (await _life(context, "forget 哈基米")).command_outcome.state == "error"
    assert (await _life(context, "forget")).command_outcome.state == "error"


async def test_life_run_skips_dice_and_gap_but_not_the_switch_or_sleep(tmp_path, patched):
    context, runtime = _context(tmp_path, FakeAI(DIGEST), session_probability=0.0)
    runtime.store.state["last_session_end"] = MOMENT.timestamp() - 60
    assert (await _life(context, "run")).command_outcome.state == "accepted"
    await asyncio.wait_for(runtime.task, timeout=2)
    # 间隔内再来一次也行
    assert (await _life(context, "run")).command_outcome.state == "accepted"
    await asyncio.wait_for(runtime.task, timeout=2)
    assert runtime.store.state["sessions_today"] == 2
    runtime.clock = fixed_clock(at(2))
    assert (await _life(context, "run")).command_outcome.state == "error"
    assert runtime.store.state["last_decision"]["reason"] == "asleep"
    off, off_runtime = _context(tmp_path / "off", enabled=False)
    assert (await _life(off, "run")).command_outcome.state == "error"
    assert off_runtime.task is None


class FakeMemory:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail                           = fail
        self.payloads: list[dict[str, Any]] = []

    async def record(self, payload: dict[str, Any]) -> Any:
        self.payloads.append(payload)
        if self.fail:
            return {"error": "life_global_only"}
        return {"ids": [], "rejected": []}


def _store(tmp_path) -> LifeStore:
    store = LifeStore(tmp_path)
    store.load()
    store.episodes.append(
        episode_row(
            at       = 100.0,
            title    = "猎户座星云怎么拍",
            reaction = "三脚架一定要稳",
            feeling  = "like",
            topics   = ["天文摄影"],
        )
    )
    # 研究时为小课题读到的条目不单独发布：她在查的事由日记和查明白的收获代表
    store.episodes.append({**store.episodes[0], "id": "e2", "at": 150.0, "thread_id": "t1"})
    # 和睡前整理写进去的一样（``wind_down`` 里是 ``{"kind": "diary", "at": now, **diary}``）。
    diary = validate_diary(
        {"date": "2026-11-10", "text": "今天学了拍星云。", "episode_ids": ["e1"]},
        "2026-11-10",
        {"e1"},
        {},
        (),
    )
    assert diary is not None
    store.journal.append({"kind": "diary", "at": 200.0, **diary})
    store.learnings.append(
        {
            "id"        : "l1",
            "topic"     : "星云",
            "text"      : "拍星云要长曝光",
            "created_at": 300.0,
            "confidence": "verified",
            "sources"   : 2,
        }
    )
    return store


async def test_publish_sends_new_items_with_stable_keys_and_moves_the_cursor(tmp_path):
    store  = _store(tmp_path)
    memory = FakeMemory()
    context = SimpleNamespace(capabilities=PluginCapabilities(memory=memory))
    assert await memory_bridge.publish(context, store, LifeConfig(), 400.0, settled=True) == 3
    ops = memory.payloads[0]["ops"]
    assert memory.payloads[0]["scope"] == "global"
    assert [(op["kind"], op["key"]) for op in ops] == [
        ("episode", "e1"),
        ("self.diary", "diary:2026-11-10"),
        ("world.learning", "l1"),
    ]
    assert ops[0]["text"] == "在B站看了「猎户座星云怎么拍」：三脚架一定要稳"
    assert ops[2]["data"]["verified"] is True
    assert store.state[memory_bridge.CURSOR_KEY] == 400.0
    assert await memory_bridge.publish(context, store, LifeConfig(), 500.0, settled=True) == 0

    # 交给聊天的查明白的事报的是发布时的键：聊天据此不再放自我页里只引用这条的行。
    moment = datetime.fromtimestamp(400.0, MOMENT.tzinfo)
    reply, _ = turn_context_mod.turn_context(
        store,
        LifeConfig(),
        {"text": "最近学到了啥"},
        moment,
        random.Random(0),
        [],
        ready    = "now",
        activity = "",
    )
    offer, _ = turn_context_mod.turn_context(
        store,
        LifeConfig(),
        {"mode": "proactive"},
        moment,
        random.Random(0),
        [],
        ready    = "now",
        activity = "",
    )
    assert reply and "l1" in reply["shown_keys"]
    assert offer and "l1" in [row["episode_id"] for row in offer["share_candidates"]]


async def test_cursor_waits_while_a_session_is_running_so_late_entries_still_go_out(
    tmp_path,
):
    store  = _store(tmp_path)
    memory = FakeMemory()
    context = SimpleNamespace(capabilities=PluginCapabilities(memory=memory))
    # 睡前整理还在跑：已经写下的先发，游标不动。
    assert await memory_bridge.publish(context, store, LifeConfig(), 400.0, settled=False) == 3
    assert memory_bridge.CURSOR_KEY not in store.state
    # 它写下的日记带的是开始时的时间，早于刚才那次检查。
    diary = validate_diary(
        {"date": "2026-11-11", "text": "今天把三脚架调稳了。", "episode_ids": ["e1"]},
        "2026-11-11",
        {"e1"},
        {},
        (),
    )
    assert diary is not None
    store.journal.append({"kind": "diary", "at": 390.0, **diary})
    assert await memory_bridge.publish(context, store, LifeConfig(), 500.0, settled=True) == 4
    assert "diary:2026-11-11" in [op["key"] for op in memory.payloads[-1]["ops"]]
    assert store.state[memory_bridge.CURSOR_KEY] == 500.0


async def test_cursor_stays_when_memory_refuses_or_is_missing(tmp_path):
    store = _store(tmp_path)
    refused = SimpleNamespace(capabilities=PluginCapabilities(memory=FakeMemory(fail=True)))
    assert await memory_bridge.publish(refused, store, LifeConfig(), 400.0, settled=True) == 0
    assert memory_bridge.CURSOR_KEY not in store.state
    assert (
        await memory_bridge.publish(
            SimpleNamespace(capabilities=PluginCapabilities()),
            store,
            LifeConfig(),
            400.0,
            settled=True,
        )
        == 0
    )
