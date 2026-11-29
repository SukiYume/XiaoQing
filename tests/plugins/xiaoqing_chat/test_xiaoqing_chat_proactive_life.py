"""主动开口接入网上生活：群聊分享候选与去重、私聊主动联系跟着账本开关走和它的每条协调规则（预算、间隔、
冷却、对方此刻忙、到期素材的放行、节律）、随消息发的附图和表情包、高优素材唤醒的检查、起草和投递期间
关账本、重置与一次检查的时限、投递结果未知时记什么、daily_life 探针、梗图字节二次校验。

主动开口从定时任务的处理函数 ``scheduled_proactive`` 进入，走真实的运行时状态、统一记忆、主动素材账本、
聊天记录和投递回执；只在边界上放替身：模型（按调用种类回答的剧本模型）、网上生活能力（候选列表）和时间
（假时钟）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import itertools
import json
import random
import time
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image

import tests.helpers.app_test_support as _app_support
import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.capabilities import COMPANION_METHODS, CompanionService
from core.delivery import ScheduledDelivery
from core.interfaces import ForgetOutcome, PluginPrincipal
from core.plugin_base import file_uri_to_path
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.life import daily_life, online, proactive, watch_requests
from plugins.xiaoqing_chat.life.proactive_state import (
    ProactiveRecord,
    ProactiveStateStore,
)
from plugins.xiaoqing_chat.memory import client as memory_client
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.memory.person_profile import get_profile_generation
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.runtime_state import ChatRuntime, ChatRuntimeState, reset_global_state
from plugins.xiaoqing_chat.store_binding import bound_state
from plugins.xiaoqing_chat.utils.wall_clock import local_datetime
from plugins.xiaoqing_companion import ledger as companion_ledger
from plugins.xiaoqing_companion import main as companion_main
from plugins.xiaoqing_memory.model import Note
from tests.helpers.assertions import logged_events
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.settings_snapshot import with_settings_reader
from tests.helpers.xiaoqing_chat_media_test_support import write_png
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness, put_history
from tests.helpers.xiaoqing_chat_test_support import (
    HOUR,
    NOW,
    SCENE_IDS,
    ChatCore,
    Run,
    bot_message,
    commit,
    deliver,
    fail_next_write,
    group_run,
    proactive_model,
    scene,
    settle_chat_background,
)

mock_context        = _fixture_support.mock_context
clock               = _fixture_support.clock
no_swallowed_errors = _fixture_support.no_swallowed_errors
temp_app_root       = _app_support.temp_app_root
# 热重载用例装入随仓库发行的插件：每个用例结束时把进程里的插件模块放回原样
_isolate_process_global_plugin_import_state = (
    _app_support._isolate_process_global_plugin_import_state
)

UID   = 77
SHARE = {
    "episode_id": "e1",
    "line"      : "今天 12:20 刷B站热门，点开了「猫猫的一天」（UP主 甲），讲的是：猫日常，你当时觉得：好可爱",
    "topics"    : ["猫咪"],
}
SHARE2 = {
    "episode_id": "e2",
    "line"      : "昨天 21:00 看知乎热榜，点开了「显卡」，你当时觉得：贵",
    "topics"    : ["装机"],
}
SEND_DRAFT = '{"decision":"send","text":"刷到个猫视频，想到你了","life_ref":1}'
SEND_OK    = '{"decision":"send","reason":"自然"}'
SKIP       = '{"decision":"skip"}'


def _user(text: str, ts: float, uid: int = UID) -> StoredMessage:
    return StoredMessage(role="user", name="阿梨", ts=ts, user_id=uid, content=text)


def _runtime(**overrides: Any) -> ChatRuntime:
    cfg = XiaoQingChatConfig.model_validate({"proactive": {"enabled": True, **overrides}})
    return ChatRuntime(cfg, [])


class FakeLife:
    """记录请求的假网上生活能力：返回候选，但像真的一样排除 exclude_ids。"""

    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows                           = list(rows)
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        kept = [r for r in self.rows if r["episode_id"] not in payload.get("exclude_ids", [])]
        return {"version": 1, "life_lines": "", "share_candidates": kept} if kept else None


class _NoLife:
    async def turn_context(self, payload: dict[str, Any]) -> Any:
        raise RuntimeError("boom")


def _remember(harness: MemoryHarness, user: int, facts: str) -> None:
    """她记得的这位朋友的事（私聊范围里的一条人物笔记）。"""

    if facts:
        now = time.time()
        harness.store.put_notes(
            f"u{user}",
            [
                Note(
                    id          = "nfacts",
                    kind        = "person.fact",
                    scope       = f"u{user}",
                    subject     = f"person:{user}",
                    text        = facts,
                    data        = {"name": "阿梨"},
                    created_at  = now,
                    observed_at = now,
                )
            ],
        )


async def private_run(
    context,
    tmp_path,
    history: Sequence[StoredMessage] = (),
    *,
    reply: Any                         = None,
    checker: Any                       = None,
    reasoning: Any                     = None,
    life: Any                          = None,
    facts: str                         = "喜欢猫咪，常看萌宠视频",
    seed: Any                          = None,
    user: int                          = UID,
    memory: MemoryHarness | None       = None,
    companion: CompanionHarness | None = None,
    config: dict[str, Any] | None      = None,
    **proactive_config: Any,
) -> Run:
    """跑一次定时检查：聊天记录 ``history`` 放在 ``user`` 的私聊里，``seed(state)`` 预置节奏记录。

    没给 ``companion`` 时 ``user`` 的账本按配置默认开着。
    """

    model     = proactive_model(reply, checker, reasoning)
    harness   = memory or MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    companion = companion or CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", f"u{user}")
    _remember(harness, user, facts)
    life  = FakeLife(SHARE) if life is None else life
    state = scene(
        context,
        tmp_path,
        model,
        life             = life,
        memory           = harness.service(""),
        companion        = companion,
        config           = config,
        proactive_config = proactive_config,
    )
    if history:
        put_history(state, f"u{user}", list(history))
    if seed is not None:
        seed(state)
    deliveries = await chat_main.scheduled_proactive(context)
    return Run(deliveries, model, state, life, context)


# ---- 私聊 -------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_private_sends_shared_discovery_and_records_under_private_key(
    mock_context, tmp_path
) -> None:
    run = await private_run(
        mock_context,
        tmp_path,
        [_user("今天好累", NOW - 5 * HOUR), bot_message("早点休息", NOW - 5 * HOUR + 30)],
        reply   = SEND_DRAFT,
        checker = SEND_OK,
        life    = FakeLife(SHARE, SHARE2),
    )
    delivery = run.delivery
    assert (
        delivery is not None
        and delivery.target.kind == "private"
        and delivery.target.target_id == UID
    )
    assert delivery.message[0]["data"]["text"] == "刷到个猫视频，想到你了"
    prompt = run.draft_material()
    assert "猫猫的一天" in prompt and "显卡" not in prompt  # 只给对得上兴趣的
    assert run.life.requests[0]["mode"] == "proactive"
    assert len(run.model.calls) == 2  # 起草 + 人设自检
    await commit(run)
    spoken = run.state.memory_store.get(f"u{UID}")[-1]
    assert spoken.role == "assistant" and render_stored_message(spoken) == "刷到个猫视频，想到你了"
    record = run.state.proactive_state.get(f"private:{UID}")
    assert record.count == 1 and record.last_ts > 0 and record.shared_life_ids == ("e1",)
    assert (
        run.state.proactive_state.get(f"u{UID}").count == 0
        and run.state.proactive_state.get(f"g{UID}").count == 0
    )


@pytest.mark.asyncio
async def test_private_rule_daily_budget_and_interval(mock_context, tmp_path) -> None:
    history = [_user("hi", NOW - 40 * HOUR)]
    today   = local_datetime(NOW).strftime("%Y-%m-%d")

    def budget_spent(state: ChatRuntimeState) -> None:
        for _ in range(4):  # 今天已经发满 4 次，但间隔够
            state.proactive_state.record(f"private:{UID}", ts=NOW - 100 * HOUR, day=today)

    run = await private_run(
        mock_context, tmp_path, history, seed=budget_spent, private_daily_budget=4
    )
    assert run.delivery is None and run.model.calls == []
    ok = await private_run(
        mock_context,
        tmp_path,
        history,
        reply                = SEND_DRAFT,
        checker              = SEND_OK,
        seed                 = budget_spent,
        private_daily_budget = 5,
    )
    assert ok.delivery is not None

    def sent_minutes_ago(minutes: float) -> Any:
        def seed(state: ChatRuntimeState) -> None:
            state.proactive_state.record(f"private:{UID}", ts=NOW - minutes * 60, day="2020-01-01")

        return seed

    answered = [bot_message("上次主动发的", NOW - 100 * 60), _user("收到", NOW - 60 * 60)]
    run = await private_run(mock_context, tmp_path, answered, seed=sent_minutes_ago(85))
    assert run.delivery is None and run.model.calls == []  # 90 分钟内不再发
    for minutes, overrides in ((100, {}), (85, {"private_min_interval_minutes": 60})):
        ok = await private_run(
            mock_context,
            tmp_path,
            answered,
            reply   = SEND_DRAFT,
            checker = SEND_OK,
            seed    = sent_minutes_ago(minutes),
            **overrides,
        )
        assert ok.delivery is not None


@pytest.mark.asyncio
async def test_private_rule_friend_spoke_recently_and_configurable_quiet_window(
    mock_context, tmp_path
) -> None:
    history = [_user("在忙", NOW - 20 * 60)]
    run     = await private_run(mock_context, tmp_path, history)
    assert run.delivery is None and run.model.calls == []
    ok = await private_run(
        mock_context,
        tmp_path,
        history,
        reply                 = SEND_DRAFT,
        checker               = SEND_OK,
        private_quiet_minutes = 10,
    )
    assert ok.delivery is not None
    older = await private_run(
        mock_context, tmp_path, [_user("早", NOW - 45 * 60)], reply=SEND_DRAFT, checker=SEND_OK
    )
    assert older.delivery is not None


@pytest.mark.asyncio
async def test_private_rule_unanswered_last_proactive_message(mock_context, tmp_path) -> None:
    def sent_30_hours_ago(state: ChatRuntimeState) -> None:
        state.proactive_state.record(f"private:{UID}", ts=NOW - 30 * HOUR, day="2020-01-01")

    run = await private_run(
        mock_context,
        tmp_path,
        [_user("更早的话", NOW - 40 * HOUR), bot_message("我上次发的", NOW - 30 * HOUR)],
        seed=sent_30_hours_ago,
    )
    assert run.delivery is None and run.model.calls == []
    ok = await private_run(
        mock_context,
        tmp_path,
        [bot_message("我上次发的", NOW - 30 * HOUR), _user("回了", NOW - 29 * HOUR)],
        reply   = SEND_DRAFT,
        checker = SEND_OK,
        seed    = sent_30_hours_ago,
    )
    assert ok.delivery is not None


@pytest.mark.asyncio
async def test_private_same_episode_is_shared_with_the_same_person_only_once(
    mock_context, tmp_path
) -> None:
    def shared_e1_before(state: ChatRuntimeState) -> None:
        state.proactive_state.record(
            f"private:{UID}", ts=NOW - 100 * HOUR, day="2020-01-01", shared_life_ids=["e1"]
        )

    out = await private_run(
        mock_context, tmp_path, [_user("好的", NOW - 50 * HOUR)], seed=shared_e1_before
    )
    assert (
        out.delivery is None
        and out.model.calls == []
        and out.life.requests[0]["exclude_ids"] == ["e1"]
    )
    both = FakeLife(SHARE, {**SHARE2, "topics": ["猫咪"]})
    ok   = await private_run(
        mock_context,
        tmp_path,
        [_user("好的", NOW - 50 * HOUR)],
        reply   = '{"decision":"send","text":"另一个","life_ref":1}',
        checker = '{"decision":"send","reason":"x"}',
        seed    = shared_e1_before,
        life    = both,
    )
    assert ok.delivery is not None and both.requests[0]["exclude_ids"] == ["e1"]
    # 别的朋友不受影响
    other = await private_run(
        mock_context,
        tmp_path,
        reply   = SEND_DRAFT,
        checker = SEND_OK,
        seed    = shared_e1_before,
        user    = 88,
    )
    assert other.delivery is not None


@pytest.mark.asyncio
async def test_private_needs_real_material_matching_this_friends_interests(
    mock_context, tmp_path
) -> None:
    run = await private_run(mock_context, tmp_path, facts="喜欢打篮球")  # 话题对不上
    assert run.delivery is None and run.model.calls == []
    run = await private_run(mock_context, tmp_path, facts="")
    assert run.delivery is None and run.model.calls == []
    run = await private_run(mock_context, tmp_path, life=_NoLife())
    assert run.delivery is None and run.model.calls == []
    run = await private_run(mock_context, tmp_path, config={"life": {"enable_life_share": False}})
    assert run.delivery is None and run.model.calls == []


@pytest.mark.asyncio
async def test_after_a_day_apart_one_moment_that_touched_her_is_a_material_off_their_interests(
    mock_context, tmp_path
) -> None:
    """两人一天以上没说话时，她触动过的一刻或刚查明白的事对不上兴趣也拿一件出来；刷到的普通经历还是要
    对得上兴趣，这一天里聊过时也不放宽。"""

    touched = {
        "episode_id": "resonance:r1",
        "line"      : "你昨天看「海边的落日」时被最后那段延时摄影打动了",
        "topics"    : ["风景"],
    }
    learned = {
        "episode_id": "learning:l1",
        "line"      : "你这几天自己查明白了一件事（潮汐）：大潮出现在新月和满月前后",
        "topics"    : ["潮汐"],
    }
    apart = await private_run(
        mock_context,
        tmp_path,
        [_user("晚安", NOW - 30 * HOUR)],
        reply   = '{"decision":"send","text":"昨天看了个落日延时，好治愈","life_ref":1}',
        checker = SEND_OK,
        life    = FakeLife(SHARE2, touched, learned),
        facts   = "喜欢打篮球",
    )
    material = apart.draft_material()
    assert apart.delivery is not None and "海边的落日" in material
    assert "显卡" not in material and "潮汐" not in material, "只拿一件，普通经历照样看兴趣"
    await commit(apart)
    assert apart.state.proactive_state.get(f"private:{UID}").shared_life_ids == ("resonance:r1",)

    same_day = await private_run(
        mock_context,
        tmp_path,
        [_user("晚安", NOW - 5 * HOUR)],
        life  = FakeLife(SHARE2, touched),
        facts = "喜欢打篮球",
    )
    assert same_day.delivery is None and same_day.model.calls == []


@pytest.mark.asyncio
async def test_private_missing_a_friend_after_days_of_silence_is_a_material(
    mock_context, tmp_path
) -> None:
    history = [
        _user("周末去爬山", NOW - 4 * 86400 - 60),
        bot_message("好耶，注意防晒", NOW - 4 * 86400),
    ]
    out = await private_run(
        mock_context,
        tmp_path,
        history,
        reply   = '{"decision":"send","text":"好几天没见你冒泡了，爬山晒黑没"}',
        checker = SEND_OK,
        life    = _NoLife(),
    )
    assert out.delivery is not None and out.delivery.message[0]["data"]["text"].startswith("好几天")
    assert "4 天没聊了" in out.draft_material()

    # 才隔一天、从没聊过、或者关掉了这一项，都不因为想念去找人。
    cases: list[tuple[list[StoredMessage], dict[str, Any]]] = [
        ([_user("周末去爬山", NOW - 86400)], {}),
        ([], {}),
        (history, {"private_miss_after_days": 0}),
    ]
    for case_history, overrides in cases:
        run = await private_run(mock_context, tmp_path, case_history, life=_NoLife(), **overrides)
        assert run.delivery is None and run.model.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("draft", "status"),
    [
        ('{"decision":"send","text":"考得怎么样呀","due_ref":true}', "asked"),
        ('{"decision":"send","text":"刚看完一篇论文，脑子有点满"}', "open"),
    ],
)
async def test_private_due_open_loop_is_marked_asked_only_when_the_draft_says_it_raised_it(
    mock_context, tmp_path, draft, status
) -> None:
    """到期的事是由头之一；草稿用 due_ref 说说到了它，送达后才记为已问，只说别的事时它还开着。"""

    harness = MemoryHarness(tmp_path / "memory")
    now     = time.time()
    harness.store.put_notes(
        f"u{UID}",
        [
            Note(
                id="nloop",
                kind="person.loop",
                scope=f"u{UID}",
                subject=f"person:{UID}",
                text="数电期末考试",
                created_at=now - 86400,
                observed_at=now - 86400,
                expires_at=now + 7 * 86400,
                data={"user_id": UID, "user_name": "阿梨", "due_at": now - 3600, "loop": "open"},
            )
        ],
    )
    run = await private_run(
        mock_context,
        tmp_path,
        reply     = draft,
        checker   = '{"decision":"send","reason":"x"}',
        reasoning = "{}",
        life      = _NoLife(),
        facts     = "",
        memory    = harness,
        config    = {"life": {"enable_open_loops": True}},
    )
    assert run.delivery is not None and "数电期末考试" in run.draft_material()
    await commit(run)
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == status
    assert run.state.proactive_state.get(f"private:{UID}").shared_life_ids == ()


@pytest.mark.asyncio
async def test_private_due_promise_is_a_material_and_is_raised_only_once(
    mock_context, tmp_path, clock
) -> None:
    harness  = MemoryHarness(tmp_path / "memory")
    promised = {"counterpart": "阿梨", "origin_scope": f"u{UID}", "due_at": NOW - HOUR}
    harness.store.put_notes(
        f"u{UID}",
        [
            Note(
                id          = "npromise",
                kind        = "self.promise",
                scope       = f"u{UID}",
                subject     = "self",
                text        = "帮对方查组会的教室",
                data        = promised,
                origin      = "self",
                created_at  = NOW - 86400,
                observed_at = NOW - 86400,
                expires_at  = NOW + 86400,
            )
        ],
    )

    async def check() -> Run:
        return await private_run(
            mock_context,
            tmp_path,
            reply     = '{"decision":"send","text":"组会教室我还在问，晚点告诉你","due_ref":true}',
            checker   = SEND_OK,
            reasoning = "{}",
            life      = _NoLife(),
            facts     = "",
            memory    = harness,
            config    = {"life": {"enable_open_loops": True}},
        )

    run = await check()
    assert run.delivery is not None
    assert "你答应过对方“帮对方查组会的教室”" in run.draft_material()
    await commit(run)
    assert harness.store.note(f"u{UID}", "npromise").data["loop"] == "asked"

    clock.advance(3 * HOUR)
    again = await check()
    assert again.delivery is None and again.model.calls == [], "提起过的承诺不再当由头"


@pytest.mark.asyncio
async def test_private_judge_or_local_check_can_still_stop_the_message(
    mock_context, tmp_path
) -> None:
    drop = '{"decision":"drop","reason":"突兀"}'
    run  = await private_run(
        mock_context, tmp_path, reply=[SEND_DRAFT, SEND_DRAFT], checker=[drop, drop]
    )
    assert run.delivery is None and len(run.model.calls) == 4  # 拦下后重写一次，第二稿还不过就不发
    run = await private_run(
        mock_context,
        tmp_path,
        [bot_message("刷到个猫视频，想到你了", NOW - 40 * HOUR)],
        reply   = SEND_DRAFT,
        checker = SEND_OK,
    )
    assert (
        run.delivery is None and len(run.model.calls) == 1
    )  # 和自己说过的一样：本地检查拦下，不必再自检


# ---- 私聊：账本递来的素材 ----------------------------------------------------------------------


def _sent_an_hour_ago(state: ChatRuntimeState) -> None:
    state.proactive_state.record(f"private:{UID}", ts=NOW - HOUR, day="2020-01-01")


def _sent_three_hours_ago(state: ChatRuntimeState) -> None:
    state.proactive_state.record(f"private:{UID}", ts=NOW - 3 * HOUR, day="2020-01-01")


@pytest.mark.asyncio
async def test_private_offers_reach_the_draft_and_the_judge_and_are_spoken_on_commit(
    mock_context, tmp_path
) -> None:
    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    paper     = await companion.offer(
        f"u{UID}",
        "新出了一篇暗物质晕的综述",
        source = "arxiv_demo",
        detail = "综述比较了三种晕密度剖面，结论是核心更平",
    )
    draft  = "刚看到一篇暗物质晕的综述，说核心更平，跟你在做的挺近"
    memory = MemoryHarness(tmp_path / "memory")
    run    = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"' + draft + '","offer_refs":[1]}',
        checker   = SEND_OK,
        reasoning = '{"self":[{"kind":"state","text":"刚读完暗物质晕的综述","hours":2}]}',
        life      = _NoLife(),
        facts     = "在做星系动力学",
        memory    = memory,
        companion = companion,
        config    = {"life": {"enable_self_timeline": True}},
    )
    material = run.draft_material()
    assert "1. 新出了一篇暗物质晕的综述（来自 arxiv_demo）" in material
    assert "综述比较了三种晕密度剖面，结论是核心更平" in material
    judged = run.model.calls_of("checker")[0].messages[1]["content"]
    assert judged.startswith(f"{material}\n\n她准备发：{draft}\n\n"), (
        "自检看到的就是起草时的那份材料"
    )
    assert "她自报这句话说到了：递来的事「新出了一篇暗物质晕的综述」。" in judged
    assert [offer["id"] for offer in companion.ledger(f"u{UID}")["inbox"]] == [paper], (
        "发出去之前不算说过"
    )

    await commit(run)
    book = companion.ledger(f"u{UID}")
    assert book["inbox"] == [] and [said["id"] for said in book["spoken"]] == [paper]
    assert book["outcomes"]["arxiv_demo"]["reply_needed"] == {
        "spoken"  : 1,
        "engaged" : 0,
        "declined": 0,
    }
    # 带着素材起草的这条不交给生活记录抽取：转述的事不会成为她自己的近况
    assert run.model.calls_of("reasoning") == []
    assert memory.notes("global", f"u{UID}", kinds=("self.state",)) == []


class _MemoryDown:
    """统一记忆能力的替身：写入时像插件正在重载一样抛错，读取照常转给真的记忆。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def record(self, payload: dict[str, Any]) -> Any:
        raise RuntimeError("memory is reloading")


def _due_exam(harness: MemoryHarness) -> None:
    """这位朋友提过的、时间已经过了一小时的“数电期末考试”（统一记忆里的未完话头 ``nloop``）。"""

    harness.store.put_notes(
        f"u{UID}",
        [
            Note(
                id="nloop",
                kind="person.loop",
                scope=f"u{UID}",
                subject=f"person:{UID}",
                text="数电期末考试",
                created_at=NOW - 86400,
                observed_at=NOW - 86400,
                expires_at=NOW + 7 * 86400,
                data={"user_id": UID, "user_name": "阿梨", "due_at": NOW - HOUR, "loop": "open"},
            )
        ],
    )


async def _brief_and_exam(
    context, tmp_path, *, reply: Any, checker: Any = SEND_OK, memory: Any = None
) -> tuple[Run, CompanionHarness, MemoryHarness, str]:
    """私聊里有一件递来的“今天的论文简报”和到期的考试，起草一次；返回现场、账本、记忆和简报的编号。"""

    companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", f"u{UID}")
    brief = await companion.offer(f"u{UID}", "今天的论文简报", source="pendo_demo")
    harness = MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    _due_exam(harness)
    run = await private_run(
        context,
        tmp_path,
        reply     = reply,
        checker   = checker,
        reasoning = "{}",
        life      = _NoLife(),
        facts     = "",
        memory    = harness,
        companion = companion,
        config    = {"life": {"enable_open_loops": True}},
    )
    return run, companion, harness, brief


async def _waiting(companion: CompanionHarness) -> list[str]:
    """账本此刻会交给起草的素材编号（认领着的不算）。"""

    return [
        offer["id"]
        for offer in (await companion.service().material({"scope": f"u{UID}"}))["offers"]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [None, False])
async def test_an_unknown_or_failed_delivery_counts_nothing_as_said_and_releases_the_offer(
    mock_context, tmp_path, outcome
) -> None:
    """投递结果未知：她可能说了，聊天记录照记；没发出去：什么也不记。两种都不把素材报成说过、不等结局、
    不把到期的事记为已问，发前认领的素材放开，回到可以说的素材里。"""

    draft = "今天的论文简报我看了，另外考得怎么样呀"
    run, companion, harness, brief = await _brief_and_exam(
        mock_context,
        tmp_path,
        reply='{"decision":"send","text":"' + draft + '","offer_refs":[1],"due_ref":true}',
    )
    await deliver(mock_context, run.delivery, outcome=outcome)
    await settle_chat_background(mock_context, run.model)

    said = [render_stored_message(m) for m in run.state.memory_store.get(f"u{UID}")]
    assert said == ([draft] if outcome is None else [])
    assert await _waiting(companion) == [brief]
    assert companion.ledger(f"u{UID}")["spoken"] == []
    assert run.state.proactive_state.get(f"private:{UID}").spoken_offers == ()
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == "open"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("refs", "claimed"),
    [
        (
            '"offer_refs":[1],"due_ref":true',
            "说到了：递来的事「今天的论文简报」；时间已经到了的事「数电期末考试」",
        ),
        ('"offer_refs":[1]', "说到了：递来的事「今天的论文简报」"),
        ("", "没说到上网看到的事、递来的事和时间已经到了的事"),
    ],
    ids=["over_claimed", "wrong_ref", "under_claimed"],
)
async def test_the_judge_checks_what_the_draft_says_it_mentions_against_the_text(
    mock_context, tmp_path, refs, claimed
) -> None:
    """草稿 JSON 里的 ``offer_refs``、``due_ref`` 是模型自己填的，正文可能根本没提（多填、填错），也可能
    提了却没填（漏填）：发送前自检拿到她自报的这几件，对着正文核对，对不上就拦下、带着理由重写一次；
    第二稿仍对不上就不发，简报不算说过，考试也不算问过。"""

    drop = '{"decision":"drop","reason":"自报和正文对不上"}'
    text = "听到一首好听的歌" if refs else "简报我看了，考得怎么样呀"
    run, companion, harness, brief = await _brief_and_exam(
        mock_context,
        tmp_path,
        reply   = '{"decision":"send","text":"' + text + '"' + ("," + refs if refs else "") + "}",
        checker = drop,
    )
    judged = [call.messages[1]["content"] for call in run.model.calls_of("checker")]
    assert len(judged) == 2 and all(f"她自报这句话{claimed}。" in one for one in judged)
    assert "自报和正文对不上" in run.model.calls_of("reply")[1].messages[1]["content"]
    assert run.deliveries == []
    assert await _waiting(companion) == [brief]
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == "open"
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
@pytest.mark.parametrize("disk", ["ok", "hiccup"])
async def test_a_due_thing_asked_while_memory_is_down_is_marked_asked_once_memory_is_back(
    mock_context, tmp_path, monkeypatch, disk
) -> None:
    """草稿问了到期的考试、投递确认，这时统一记忆不可用：记为已问的这次更新留在推送队列里，记忆恢复后
    下一次常规同步推过去，最后是已问。记进推送队列时磁盘还报错一次的，这次更新留在内存里，紧接着的推送
    先把它写下去；中间重启过（推送队列从磁盘读起）也照样补上。"""

    run, _companion, harness, _brief = await _brief_and_exam(
        mock_context,
        tmp_path,
        reply='{"decision":"send","text":"考得怎么样呀","due_ref":true}',
    )
    # 这个私聊早就和统一记忆同步过（旧数据已导入），之后推不成时推送队列不会再被别的写入带上
    await memory_client.push_pending(mock_context, run.state, f"u{UID}", bot_name="小青")
    working = mock_context.capabilities.memory
    mock_context.capabilities = replace(mock_context.capabilities, memory=_MemoryDown(working))
    failed = (
        fail_next_write(monkeypatch, "memory_outbox.json", containing='"asked"')
        if disk == "hiccup"
        else []
    )
    await commit(run)
    assert bool(failed) is (disk == "hiccup")
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == "open"

    monkeypatch.setattr(memory_client, "_outboxes", {})  # 重启：推送队列从磁盘读起
    mock_context.capabilities = replace(mock_context.capabilities, memory=working)
    await chat_main.scheduled_memory_sync(mock_context)
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == "asked"


@pytest.mark.asyncio
async def test_a_draft_whose_offer_is_taken_elsewhere_is_not_sent_and_the_rest_is_released(
    mock_context, tmp_path
) -> None:
    """发之前向账本认领草稿说到的素材：有一件没获准（别处正在说它，或者过期了），这条不交给传输，只记
    这次尝试；已经认领的那件放开，回到可以说的素材里。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    brief     = await companion.offer(f"u{UID}", "今天的简报")
    paper     = await companion.offer(f"u{UID}", "一篇综述")
    run       = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"今天的简报和一篇综述都到了","offer_refs":[1,2]}',
        checker   = SEND_OK,
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )
    assert (await companion.service().claim({"scope": f"u{UID}", "ids": [paper]}))["claimed"] == [
        paper
    ]
    assert await deliver(mock_context, run.delivery) == []
    record = run.state.proactive_state.get(f"private:{UID}")
    assert record.last_attempt_ts == NOW and record.count == 0
    assert run.state.memory_store.get(f"u{UID}") == []
    assert await _waiting(companion) == [brief], "简报放开了；综述还在别处认领着"
    assert companion.ledger(f"u{UID}")["spoken"] == []
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_offers_said_but_not_yet_reported_stay_out_of_drafts_however_many_wait(
    mock_context, tmp_path, clock
) -> None:
    """说出后报给账本没报成的素材留在这个会话里等着补报，积了多少次都留着、都不再交给起草（认领的租约
    过了它们会回到账本的收件箱）；账本恢复后一次补报，每件记一次说过。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    ids       = [await companion.offer(f"u{UID}", f"第{n}件事") for n in range(6)]
    run       = await private_run(
        mock_context, tmp_path, reply=SKIP, life=_NoLife(), facts="", companion=companion
    )
    for n, offer_id in enumerate(ids):
        run.state.proactive_state.record(
            f"private:{UID}",
            ts     = NOW - (6 - n) * 60,
            day    = "2020-01-01",
            text   = f"说了第{n}件事",
            offers = [(offer_id, f"第{n}件事")],
        )
    record = run.state.proactive_state.get(f"private:{UID}")
    assert [offers[0][0] for _ts, _text, offers in record.spoken_offers] == ids
    assert await proactive.ledger_offers(mock_context, f"u{UID}", record) == []

    clock.advance(20 * 60)
    await chat_main.scheduled_proactive(mock_context)
    book = companion.ledger(f"u{UID}")
    assert book["inbox"] == [] and sorted(said["id"] for said in book["spoken"]) == sorted(ids)
    assert book["outcomes"]["mail_demo"]["reply_needed"]["spoken"] == 6
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_an_offer_said_while_the_ledger_was_switched_off_still_counts_as_said(
    mock_context, tmp_path
) -> None:
    """消息已经在发的时候对方关了账本：话已经说出去了，账本照记说过；再打开时这件不会又交给起草。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    paper     = await companion.offer(f"u{UID}", "一篇综述")
    ledgers   = companion.context.data_dir / "ledgers"
    run       = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"有篇综述你会想看","offer_refs":[1]}',
        checker   = SEND_OK,
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )

    async def switch_off() -> None:
        companion_ledger.switch(ledgers, f"u{UID}", False, time.time())

    core         = ChatCore(mock_context)
    core.on_send = switch_off
    assert await core.deliver(run.deliveries)
    book = companion.ledger(f"u{UID}")
    assert [said["id"] for said in book["spoken"]] == [paper]
    assert book["outcomes"]["mail_demo"]["reply_needed"]["spoken"] == 1
    companion_ledger.switch(ledgers, f"u{UID}", True, time.time())
    assert await _waiting(companion) == []
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_private_offer_due_within_the_interval_is_not_held_back(
    mock_context, tmp_path
) -> None:
    """间隔没到、上一条还没回时，只放行到期时间就在间隔之内的素材；不急的素材和别的由头都等。"""

    async def run_with(seed: Any, *titles_and_dues: tuple[str, float | None]) -> Run:
        companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", f"u{UID}")
        for title, due_at in titles_and_dues:
            await companion.offer(f"u{UID}", title, due_at=due_at)
        return await private_run(
            mock_context,
            tmp_path,
            [_user("在吗", NOW - 5 * HOUR), bot_message("上次主动发的", NOW - 3 * HOUR)],
            reply     = '{"decision":"send","text":"组会改到三点了","offer_refs":[1]}',
            checker   = SEND_OK,
            seed      = seed,
            companion = companion,
        )

    offers = [("组会改到下午三点", NOW + HOUR), ("下周的报销", NOW + 5 * 86400), ("一篇综述", None)]
    for seed in (_sent_an_hour_ago, _sent_three_hours_ago):  # 间隔没到 / 间隔过了但上一条没回
        run = await run_with(seed, *offers)
        assert run.delivery is not None
        material = run.draft_material()
        assert "组会改到下午三点" in material
        assert "下周的报销" not in material and "一篇综述" not in material
        assert "猫猫的一天" not in material, "分享刷到的事也等"
        held = await run_with(seed, *offers[1:])
        assert held.delivery is None and held.model.calls == []


@pytest.mark.asyncio
async def test_an_offer_that_turns_urgent_after_the_last_attempt_is_not_held_by_the_cooldown(
    mock_context, tmp_path, clock
) -> None:
    """冷却里情况没变不再问模型；递来上次尝试时还没有的临近到期素材时放行一次，之后照样冷却。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    run       = await private_run(
        mock_context,
        tmp_path,
        reply     = [SEND_DRAFT, SKIP],
        checker   = SEND_OK,
        companion = companion,
    )
    await commit(run)

    clock.advance(20 * 60)
    await companion.offer(f"u{UID}", "组会改到四点", due_at=clock.now + HOUR)
    assert await chat_main.scheduled_proactive(mock_context) == []
    drafts = run.model.calls_of("reply")
    assert len(drafts) == 2 and "组会改到四点" in drafts[1].messages[1]["content"]

    clock.advance(20 * 60)
    assert await chat_main.scheduled_proactive(mock_context) == []
    assert len(run.model.calls_of("reply")) == 2, "同一件事在冷却里不再问第二遍"
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_after_a_message_is_sent_only_the_interval_holds_the_next_one(
    mock_context, tmp_path, clock
) -> None:
    """``retry_after_skip_minutes`` 只管“刚问过模型没发出去”：发出去一条之后，下一条只等
    ``private_min_interval_minutes``（默认 90 分钟）。对方回过话、过了安静期，第 100 分钟递来不急的素材时
    照常起草。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    run       = await private_run(
        mock_context, tmp_path, reply=[SEND_DRAFT, SKIP], checker=SEND_OK, companion=companion
    )
    await commit(run)
    assert run.state.proactive_state.get(f"private:{UID}").last_attempt_ts == 0

    clock.advance(40 * 60)
    put_history(run.state, f"u{UID}", [_user("哈哈好可爱", clock.now)])
    clock.advance(60 * 60)
    await companion.offer(f"u{UID}", "一篇综述")
    assert await chat_main.scheduled_proactive(mock_context) == []
    drafts = run.model.calls_of("reply")
    assert len(drafts) == 2 and "一篇综述" in drafts[1].messages[1]["content"]
    await settle_chat_background(mock_context, run.model)


class _Schedule(CompanionHarness):
    """真的账本，另外 ``companion.context`` 回一份状态快照：``busy`` 是对方此刻忙不忙（正在日程里或日程快开始
    了）；为异常时像账本这次没答上来一样抛出。"""

    def __init__(self, root: Any, *on: str, busy: bool | Exception) -> None:
        super().__init__(root, *on)
        self.busy = busy

    def service(self, caller: str = "xiaoqing_chat") -> CompanionService:
        ledger = super().service(caller)

        async def snapshot(_payload: dict[str, Any]) -> dict[str, Any]:
            if isinstance(self.busy, Exception):
                raise self.busy
            return {"enabled": True, "busy_now": self.busy, "summary": "十五分钟后有组会"}

        methods = {name: getattr(ledger, name) for name in COMPANION_METHODS}
        return CompanionService(caller, {**methods, "context": snapshot})


@pytest.mark.asyncio
async def test_while_the_friend_is_busy_only_things_due_soon_are_said(
    mock_context, tmp_path
) -> None:
    """对方此刻忙（状态快照的 ``busy_now``）：刷到的事和不急的素材都等，到期时间在间隔之内的照说；快照取不到
    （账本没答上来）时按不忙。"""

    async def run_with(busy: bool | Exception, *titles_and_dues: tuple[str, float | None]) -> Run:
        companion = _Schedule(tmp_path / f"companion{next(SCENE_IDS)}", f"u{UID}", busy=busy)
        for title, due_at in titles_and_dues:
            await companion.offer(f"u{UID}", title, due_at=due_at)
        return await private_run(
            mock_context,
            tmp_path,
            [_user("在吗", NOW - 5 * HOUR)],
            reply     = '{"decision":"send","text":"组会改到三点了","offer_refs":[1]}',
            checker   = SEND_OK,
            companion = companion,
        )

    busy     = await run_with(True, ("组会改到下午三点", NOW + HOUR), ("一篇综述", None))
    material = busy.draft_material()
    assert busy.delivery is not None and "组会改到下午三点" in material
    assert "一篇综述" not in material and "猫猫的一天" not in material
    assert "十五分钟后有组会" in material
    held = await run_with(True, ("一篇综述", None))
    assert held.delivery is None and held.model.calls == []
    for free in (False, TimeoutError("companion.context did not answer")):
        run = await run_with(free, ("一篇综述", None))
        assert run.delivery is not None
        assert "一篇综述" in run.draft_material() and "猫猫的一天" in run.draft_material()


@pytest.mark.asyncio
async def test_an_offer_picture_goes_out_with_the_text_and_a_missing_file_leaves_text_only(
    mock_context, tmp_path
) -> None:
    """草稿说到的素材带着本地图片时，材料里写着图片说明，图随文字一起发；图片文件不在了时材料里不提，只发
    文字。"""

    picture = write_png(tmp_path / "pictures" / "nebula.png")
    for path in (picture, tmp_path / "pictures" / "gone.png"):
        companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", f"u{UID}")
        await companion.offer(
            f"u{UID}",
            "今天的天文图",
            source = "apod_demo",
            media  = {"path": str(path), "caption": "猎户座大星云"},
        )
        run = await private_run(
            mock_context,
            tmp_path,
            reply     = '{"decision":"send","text":"今天的天文图好好看","offer_refs":[1]}',
            checker   = SEND_OK,
            life      = _NoLife(),
            facts     = "",
            companion = companion,
        )
        attached = path == picture
        assert ("附带图片：猎户座大星云" in run.draft_material()) == attached
        message = run.delivery.message
        assert [segment["type"] for segment in message] == (
            ["text", "image"] if attached else ["text"]
        )
        assert message[0]["data"]["text"] == "今天的天文图好好看"
        if attached:
            assert file_uri_to_path(message[1]["data"]["file"]) == picture.resolve()
            await commit(run)


def _emoji(context: Any, chat_id: str, name: str, mood: str) -> None:
    """表情库里放一张这个会话可用、情绪是 ``mood`` 的表情包（文件名 ``name``.png）。"""

    library = context.data_dir / "media" / "library"
    path    = write_png(library / f"{name}.png")
    digest  = hashlib.sha256(path.read_bytes()).hexdigest()
    record  = {
        "media_hash"     : digest,
        "file_path"      : f"media/library/{path.name}",
        "description"    : name,
        "emotion_tags"   : [mood],
        "usage_count"    : 0,
        "last_used_ts"   : 0.0,
        "marker"         : f"[表情包：{mood}]",
        "status"         : "active",
        "source"         : "manual",
        "source_chat_ids": [chat_id],
        "visibility"     : "chat",
    }
    (library / "index.json").write_text(
        json.dumps({"entries": {digest: record}}, ensure_ascii=False), encoding="utf-8"
    )


@pytest.mark.asyncio
async def test_a_draft_with_a_meme_mood_carries_a_matching_meme_from_the_library(
    mock_context, tmp_path
) -> None:
    """草稿 JSON 写了 ``meme_mood``、说到的事没有附图时，从这个私聊可用的表情库里挑一张情绪对得上的随文字发；
    挑不到时只发文字。"""

    draft = '{"decision":"send","text":"刷到个猫视频，想到你了","life_ref":1,"meme_mood":"%s"}'
    for mood, sent in (("开心", ["text", "image"]), ("生气", ["text"])):
        run = await private_run(
            mock_context,
            tmp_path,
            reply   = draft % mood,
            checker = SEND_OK,
            seed    = lambda _state: _emoji(mock_context, f"u{UID}", "跳起来的小狗", "开心"),
        )
        message = run.delivery.message
        assert [segment["type"] for segment in message] == sent
        if len(message) > 1:
            assert file_uri_to_path(message[1]["data"]["file"]).name == "跳起来的小狗.png"


class _LifeWithWatch(FakeLife):
    """网上生活：分享候选照 ``FakeLife``，另外看完了 ``w1`` 这个视频，回执记在 ``told``。"""

    def __init__(self) -> None:
        super().__init__(SHARE)
        self.told: list[list[str]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        if payload["mode"] == "followups":
            return {"version": 1, "followups": [{"id": "w1", "line": "你答应看的视频看完了"}]}
        if payload["mode"] == "told":
            self.told.append(list(payload["told_ids"]))
            return {"version": 1}
        return await super().turn_context(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [1, 2])
async def test_watch_replies_share_the_daily_budget_with_proactive_contact(
    mock_context, tmp_path, budget
) -> None:
    """看完视频的私聊回话和私聊主动联系共用每天的预算（``private_daily_budget``），今天已经主动找过一次：
    预算是 1 时两条定时任务都不起草；是 2 时同一轮两条都交出，只有先确认的那条发出，另一条不发（视频
    请求不回执，网上生活过一阵再交回）。一个请求只由一次送达完成。"""

    today = local_datetime(NOW).strftime("%Y-%m-%d")
    life  = _LifeWithWatch()

    def contacted_once(state: ChatRuntimeState) -> None:
        state.proactive_state.record(f"private:{UID}", ts=NOW - 100 * HOUR, day=today)

    run = await private_run(
        mock_context,
        tmp_path,
        [_user("好的", NOW - 50 * HOUR)],
        reply                = SEND_DRAFT,
        checker              = SEND_OK,
        life                 = life,
        seed                 = contacted_once,
        private_daily_budget = budget,
    )
    await watch_requests.remember(mock_context, "w1", {"user_id": UID, "sender": {}})
    watched = await chat_main.scheduled_life_followups(mock_context)
    if budget == 1:
        assert run.deliveries == [] and watched == [] and run.model.calls == []
        await settle_chat_background(mock_context, run.model)
        return

    sent = await asyncio.gather(
        ChatCore(mock_context).deliver(run.deliveries), ChatCore(mock_context).deliver(watched)
    )
    assert [len(actions) for actions in sent] in ([1, 0], [0, 1])
    assert run.state.proactive_state.get(f"private:{UID}").count == 2
    told = bool(sent[1])
    assert life.told == ([["w1"]] if told else [])
    assert await watch_requests.pending_ids(mock_context, f"u{UID}") == ([] if told else ["w1"])
    await settle_chat_background(mock_context, run.model)


_REVISIONS = itertools.count(1)


def _switch_off(context: Any, *path: str) -> None:
    """部署配置里 ``plugins.xiaoqing_chat.<path>`` 这个开关关掉，下一次读配置时生效。"""

    config  = deepcopy(context.config)
    section = config["plugins"]["xiaoqing_chat"]
    for key in path[:-1]:
        section = section.setdefault(key, {})
    section[path[-1]] = False
    context.config    = config
    with_settings_reader(context, revision=next(_REVISIONS))


@pytest.mark.asyncio
@pytest.mark.parametrize("moment", ["before_confirm", "awaiting_claim"])
@pytest.mark.parametrize(
    ("switch", "contact_sent", "watch_sent"),
    [
        (("proactive", "enabled"), False, True),
        (("enable_smalltalk",), False, False),
        (("life", "enable_watch_requests"), True, False),
    ],
)
async def test_messages_handed_over_are_not_sent_once_their_own_switch_is_off(
    mock_context, tmp_path, monkeypatch, moment, switch, contact_sent, watch_sent
) -> None:
    """私聊主动联系（认领了一件账本素材）和看完视频的回话都已经交给 Core，发之前部署配置关了一个开关
    （在 Core 确认之前，或者账本已经认领下、答复还没回到聊天的时候）：每种消息只看它自己的开关（主动联系
    看 ``proactive.enabled``，视频回话看 ``life.enable_watch_requests``，都看 ``enable_smalltalk``），关了的
    那种不交给传输、认领的素材放开，另一种照常送出。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    letter    = await companion.offer(f"u{UID}", "导师回信了")
    life      = _LifeWithWatch()
    run       = await private_run(
        mock_context,
        tmp_path,
        [_user("好的", NOW - 50 * HOUR)],
        reply     = '{"decision":"send","text":"导师回信了哦","offer_refs":[1]}',
        checker   = SEND_OK,
        life      = life,
        companion = companion,
    )
    await watch_requests.remember(mock_context, "w1", {"user_id": UID, "sender": {}})
    watched = await chat_main.scheduled_life_followups(mock_context)
    assert run.delivery is not None and len(watched) == 1

    real_claim = companion_main.claim

    async def claim(payload: dict[str, Any], context: Any) -> dict[str, Any]:
        answer = await real_claim(payload, context)
        _switch_off(mock_context, *switch)
        return answer

    if moment == "awaiting_claim":
        monkeypatch.setattr(companion_main, "claim", claim)
    else:
        _switch_off(mock_context, *switch)
    assert bool(await deliver(mock_context, run.delivery)) is contact_sent
    assert bool(await deliver(mock_context, *watched)) is watch_sent
    book = companion.ledger(f"u{UID}")
    assert [said["id"] for said in book["spoken"]] == ([letter] if contact_sent else [])
    assert [offer["id"] for offer in book["inbox"]] == ([] if contact_sent else [letter])
    assert book["claims"] == {}
    assert life.told == ([["w1"]] if watch_sent else [])
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_a_reset_stops_counting_the_rhythm_until_the_ledger_is_listed_again(
    mock_context, tmp_path
) -> None:
    """``/xc 重置`` 删掉这个会话的节律，也马上停止为它计数：账本还开着（配置默认开）时，下一次定时检查
    重新开始；手动打开的账本随重置一起清掉（回到默认的关），之后也不再记。内存里和重启后读到的一样。"""

    moment = local_datetime(NOW)
    key    = f"private:{UID}"

    def noted(state: ChatRuntimeState) -> bool:
        return state.proactive_state.note_message(key, weekday=moment.weekday(), hour=moment.hour)

    def saved_rhythm() -> int:
        store = ProactiveStateStore()
        store.bind(mock_context.data_dir)
        return sum(sum(row) for row in store.get(key).rhythm)

    run = await private_run(mock_context, tmp_path, reply=SKIP)  # 账本按配置默认开着
    assert noted(run.state)
    await chat_main.forget(f"u{UID}", mock_context)
    assert not noted(run.state) and run.state.proactive_state.get(key).rhythm == ()
    await chat_main.scheduled_proactive(mock_context)
    assert noted(run.state)
    await settle_chat_background(mock_context, run.model)
    assert saved_rhythm() == 1

    manual = CompanionHarness(tmp_path / "manual")
    companion_ledger.switch(manual.context.data_dir / "ledgers", f"u{UID}", True, time.time())
    run = await private_run(mock_context, tmp_path, reply=SKIP, companion=manual)
    assert noted(run.state)
    await chat_main.forget(f"u{UID}", mock_context)
    companion_ledger.forget(manual.context.data_dir / "ledgers", f"u{UID}")
    assert not noted(run.state)
    await chat_main.scheduled_proactive(mock_context)
    assert not noted(run.state)
    await settle_chat_background(mock_context, run.model)
    assert saved_rhythm() == 0


@pytest.mark.asyncio
async def test_private_offers_share_the_daily_budget_and_at_most_three_go_in_one_message(
    mock_context, tmp_path
) -> None:
    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    ids       = [
        await companion.offer(f"u{UID}", f"第{n}件事", importance=0.9 - n / 10) for n in range(5)
    ]
    run = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"有几件事跟你说","offer_refs":[1,3,4,"2",true]}',
        checker   = SEND_OK,
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )
    material = run.draft_material()
    assert [f"第{n}件事" in material for n in range(5)] == [True, True, True, False, False]
    await commit(run)
    book = companion.ledger(f"u{UID}")
    assert [said["id"] for said in book["spoken"]] == [ids[0], ids[2]], (
        "只报草稿说到的、在材料里的编号"
    )
    assert [offer["id"] for offer in book["inbox"]] == [ids[1], ids[3], ids[4]]

    today = local_datetime(NOW).strftime("%Y-%m-%d")

    def budget_spent(state: ChatRuntimeState) -> None:
        for _ in range(4):
            state.proactive_state.record(f"private:{UID}", ts=NOW - 100 * HOUR, day=today)

    await companion.offer(f"u{UID}", "马上开会", due_at=NOW + 600)
    spent = await private_run(
        mock_context, tmp_path, seed=budget_spent, companion=companion, private_daily_budget=4
    )
    assert spent.delivery is None and spent.model.calls == [], "快到期的素材也在每天的预算里"


def _rhythm_at(hour_shift: int, count: int) -> Any:
    """预置节律：``count`` 条消息都落在“现在”这个星期几、往后挪 ``hour_shift`` 小时的那一格。"""

    moment = local_datetime(NOW)

    def seed(state: ChatRuntimeState) -> None:
        state.proactive_state.count_rhythm([f"private:{UID}"])
        for _ in range(count):
            state.proactive_state.note_message(
                f"private:{UID}", weekday=moment.weekday(), hour=(moment.hour + hour_shift) % 24
            )

    return seed


@pytest.mark.asyncio
async def test_private_material_waits_for_the_hours_they_usually_talk(
    mock_context, tmp_path
) -> None:
    """记下的消息够多时，此刻这一格少于平均数就不是对方通常在的时候：不急的由头都等，快到期的不等；
    记下的还不够多时按活跃时段。"""

    async def sent(seed: Any, *dues: float) -> Run:
        companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", f"u{UID}")
        for n, due_at in enumerate(dues):
            await companion.offer(f"u{UID}", f"到点的事{n}", due_at=due_at)
        return await private_run(
            mock_context,
            tmp_path,
            reply     = SEND_DRAFT,
            checker   = SEND_OK,
            seed      = seed,
            companion = companion,
        )

    elsewhere = _rhythm_at(5, 200)
    quiet     = await sent(elsewhere)
    assert quiet.delivery is None and quiet.model.calls == []
    urgent = await sent(elsewhere, NOW + 1800)
    assert urgent.delivery is not None and "到点的事0" in urgent.draft_material()
    assert "猫猫的一天" not in urgent.draft_material()
    assert (await sent(_rhythm_at(0, 200))).delivery is not None, "这会儿正是对方常在的时候"
    assert (await sent(_rhythm_at(5, 100))).delivery is not None, "记下的还少：按活跃时段"


@pytest.mark.asyncio
async def test_rhythm_service_gives_the_hours_they_usually_talk(mock_context) -> None:
    """``chat.rhythm`` 给 /companion status 的那一行：按 Core 签发的主体找这个会话，门槛和起草时相同。"""

    state = bound_state(mock_context)
    mock_context.principal = PluginPrincipal(kind="user", user_id=UID, is_private=True)
    _rhythm_at(0, 100)(state)
    assert await chat_main.rhythm({}, mock_context) == {"messages": 100, "hours": []}
    _rhythm_at(3, 200)(state)
    _rhythm_at(9, 5)(state)
    now   = local_datetime(NOW).hour
    hours = sorted({now, (now + 3) % 24})
    assert await chat_main.rhythm({}, mock_context) == {"messages": 305, "hours": hours}, (
        "不少于每小时平均数的才算，零星几条的那个钟点不算"
    )


@pytest.mark.asyncio
async def test_rhythm_counts_messages_only_in_chats_whose_ledger_is_on(
    mock_context, tmp_path
) -> None:
    from plugins.xiaoqing_chat.chat_runtime import load_runtime
    from plugins.xiaoqing_chat.turn_generation import ensure_user_message_recorded

    run = await private_run(mock_context, tmp_path, reply=SKIP)  # 定时检查记下谁的账本开着
    moment = local_datetime(NOW)
    for user in (UID, 88):
        event = {
            "post_type"   : "message",
            "message_type": "private",
            "user_id"     : user,
            "message_id"  : user,
            "time"        : int(NOW),
            "sender"      : {"user_id": user, "nickname": "阿梨"},
            "message"     : [{"type": "text", "data": {"text": "在吗"}}],
        }
        await ensure_user_message_recorded(
            "在吗", event, mock_context, load_runtime(mock_context), state=run.state
        )
    await settle_chat_background(mock_context, run.model)

    saved = ProactiveStateStore()
    saved.bind(mock_context.data_dir)
    assert saved.get(f"private:{UID}").rhythm[moment.weekday()][moment.hour] == 1
    assert saved.get("private:88").rhythm == (), "账本关着的人不记节律"


@pytest.mark.asyncio
async def test_a_ledger_switch_starts_or_stops_counting_at_once(mock_context) -> None:
    """``chat.ledger_switched``：不等下一次定时检查，开了马上记节律，关了马上不记，记下的留着。"""

    store  = bound_state(mock_context).proactive_state
    moment = local_datetime(NOW)

    def noted() -> bool:
        return store.note_message(f"private:{UID}", weekday=moment.weekday(), hour=moment.hour)

    assert not noted()
    await chat_main.ledger_switched({"scope": f"u{UID}", "on": True}, mock_context)
    assert noted()
    await chat_main.ledger_switched({"scope": f"u{UID}", "on": False}, mock_context)
    assert not noted()
    assert store.get(f"private:{UID}").rhythm[moment.weekday()][moment.hour] == 1


@pytest.mark.asyncio
async def test_offers_never_leave_their_own_ledger(mock_context, tmp_path) -> None:
    companion = CompanionHarness(tmp_path / "companion", f"u{UID}", "u88", "g42")
    titles    = {f"u{UID}": "导师回信了", "u88": "快递到了", "g42": "组会改期了"}
    for scope, title in titles.items():
        await companion.offer(scope, title)

    def drafts(run: Run) -> list[str]:
        return [str(call.messages[1]["content"]) for call in run.model.calls_of("reply")]

    def only(draft: str, scope: str) -> bool:
        return all((title in draft) == (owner == scope) for owner, title in titles.items())

    private = await private_run(
        mock_context,
        tmp_path,
        [_user("我是八十八号", NOW - 50 * HOUR, uid=88)],
        reply     = SKIP,
        life      = _NoLife(),
        facts     = "",
        user      = 88,
        companion = companion,
    )
    theirs = [draft for draft in drafts(private) if "我是八十八号" in draft]
    mine   = [draft for draft in drafts(private) if "我是八十八号" not in draft]
    assert len(theirs) == len(mine) == 1
    assert only(theirs[0], "u88") and only(mine[0], f"u{UID}")

    group = await group_run(
        mock_context, tmp_path, [_user("晚上吃啥", NOW - 3 * HOUR)], reply=SKIP, companion=companion
    )
    (group_draft,) = [draft for draft in drafts(group) if "群里已经安静了" in draft]
    assert only(group_draft, "g42")


# ---- 起草和投递期间的变化 ---------------------------------------------------------------------


def _friends(tmp_path, *users: int) -> CompanionHarness:
    """这几个人的账本都开着。"""

    return CompanionHarness(tmp_path / "companion", *(f"u{user}" for user in users))


def _friends_scene(
    context, tmp_path, model, companion: CompanionHarness, *users: int
) -> ChatRuntimeState:
    """``users`` 都喜欢猫，网上生活给一件猫视频；每人的私聊里有一句“我是<号>号”认人。"""

    harness = MemoryHarness(tmp_path / "memory")
    for user in users:
        _remember(harness, user, "喜欢猫咪，常看萌宠视频")
    state = scene(
        context,
        tmp_path,
        model,
        life      = FakeLife(SHARE),
        memory    = harness.service(""),
        companion = companion,
    )
    for user in users:
        put_history(state, f"u{user}", [_user(f"我是{user}号", NOW - 50 * HOUR, uid=user)])
    return state


async def _change(change: str, context, companion: CompanionHarness, user: int) -> None:
    """``user`` 这边在起草或发送的半路上起的变化：关了账本（账本插件随即告诉聊天）、``/xc 重置``，或者
    发来一句话。"""

    if change == "ledger_off":
        companion_ledger.switch(
            companion.context.data_dir / "ledgers", f"u{user}", False, time.time()
        )
        await chat_main.ledger_switched({"scope": f"u{user}", "on": False}, context)
    elif change == "reset":
        await chat_main.forget(f"u{user}", context)
    else:
        put_history(bound_state(context), f"u{user}", [_user("刚看到", time.time() + 1, uid=user)])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["ledger_off", "reset", "friend_spoke"])
@pytest.mark.parametrize(
    "moment", ["drafting", "waiting_for_another", "previous_send", "awaiting_claim"]
)
async def test_a_private_message_is_not_handed_to_the_transport_once_things_changed(
    mock_context, tmp_path, monkeypatch, moment, change
) -> None:
    """起草要几十秒，交出后还要等别人起草、排在前一个收件人后面等发送和回执，发前确认还要等账本答复认领：
    这期间 88 关了账本、被 ``/xc 重置`` 或者发来一句话（草稿是按“对方安静”写的），88 的这条在交给传输
    之前被 Core 的发前确认拦下，也不算试过，它认领下的那件素材放开、回到账本的收件箱；77 的照常送出。
    四种时刻：88 自己起草时、88 起草完在等 77 起草时、77 的消息正在发的时候、账本已经认领下 88 的素材
    而答复还没回到聊天的时候。最后这个时刻关账不拦：账本批准认领时开着，这条已经在途，照发、照常结算；
    重置和发来一句话在认领之后核对，照样拦下。"""

    companion = _friends(tmp_path, UID, 88)
    letter    = await companion.offer("u88", "导师回信了")
    drafted   = asyncio.Event()

    async def reply(call: Any) -> str:
        if "我是88号" in call.text and moment == "drafting":
            await _change(change, mock_context, companion, 88)
        if "我是88号" not in call.text and moment == "waiting_for_another":
            await drafted.wait()
            await _change(change, mock_context, companion, 88)
        if "我是88号" in call.text:
            return '{"decision":"send","text":"导师回信了，还刷到个猫视频","life_ref":1,"offer_refs":[1]}'
        return SEND_DRAFT

    real_claim = companion_main.claim

    async def claim(payload: dict[str, Any], context: Any) -> dict[str, Any]:
        answer = await real_claim(payload, context)
        if payload["scope"] == "u88" and moment == "awaiting_claim":
            await _change(change, mock_context, companion, 88)
        return answer

    monkeypatch.setattr(companion_main, "claim", claim)

    def checker(call: Any) -> str:
        if "我是88号" in call.text:
            drafted.set()
        return SEND_OK

    model      = proactive_model(reply, checker)
    state      = _friends_scene(mock_context, tmp_path, model, companion, UID, 88)
    deliveries = await chat_main.scheduled_proactive(mock_context)
    assert [delivery.target.target_id for delivery in deliveries] == [UID, 88]

    core = ChatCore(mock_context)
    if moment == "previous_send":
        core.on_send = lambda: _change(change, mock_context, companion, 88)
    sent = await core.deliver(deliveries)
    assert state.proactive_state.get(f"private:{UID}").count == 1
    record = state.proactive_state.get("private:88")
    book   = companion.ledger("u88")
    assert book["claims"] == {}
    assert [action["params"]["user_id"] for action in sent] == [UID]
    assert record.count == 0 and record.last_attempt_ts == 0
    assert [m for m in state.memory_store.get("u88") if m.role == "assistant"] == []
    assert [offer["id"] for offer in book["inbox"]] == [letter]
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_a_reset_while_the_message_is_on_the_wire_leaves_the_new_session_empty(
    mock_context, tmp_path
) -> None:
    """已经交给传输的消息按它自己的回执结算：``/xc 重置``（``main.forget``）发生在发出之后、回执到达之前，
    回执什么也不写，素材也不报成说过。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    letter    = await companion.offer(f"u{UID}", "导师回信了")
    run       = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"导师回信了哦","offer_refs":[1]}',
        checker   = SEND_OK,
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )
    core         = ChatCore(mock_context)
    core.on_send = lambda: chat_main.forget(f"u{UID}", mock_context)
    assert await core.deliver(run.deliveries)
    await settle_chat_background(mock_context, run.model)
    assert run.state.memory_store.get(f"u{UID}") == []
    assert run.state.proactive_state.get(f"private:{UID}") == ProactiveRecord()
    assert [offer["id"] for offer in companion.inbox(f"u{UID}")] == [letter]


# ---- 高优素材唤醒 -----------------------------------------------------------------------------


async def _urgent(context: Any, user: int) -> None:
    """账本刚往 ``user`` 的账本里收下一条高优素材，经 ``chat.urgent_offer`` 告诉聊天。"""

    await chat_main.urgent_offer({"scope": f"u{user}", "offer_id": "o1"}, context)


@pytest.mark.asyncio
async def test_an_urgent_offer_wakes_one_check_of_that_chat_at_most_every_five_minutes(
    mock_context, tmp_path, clock
) -> None:
    """``chat.urgent_offer`` 把那个会话记进下一次高优检查：按定时检查同样的流程只看它；同一会话 5 分钟内再来
    的通知不再记，过了 5 分钟照记。没被唤醒时高优检查什么也不做，唤醒后照样受对方刚说过话这类规则约束。"""

    model = proactive_model(SEND_DRAFT, SEND_OK)
    state = _friends_scene(mock_context, tmp_path, model, _friends(tmp_path, UID, 88), UID, 88)
    assert await chat_main.scheduled_urgent_proactive(mock_context) == [] and model.calls == []

    await _urgent(mock_context, UID)
    woken = await chat_main.scheduled_urgent_proactive(mock_context)
    assert [delivery.target.target_id for delivery in woken] == [UID], "只看被唤醒的会话"
    assert await chat_main.scheduled_urgent_proactive(mock_context) == []

    clock.advance(4 * 60)
    await _urgent(mock_context, UID)
    assert await chat_main.scheduled_urgent_proactive(mock_context) == []
    assert len(model.calls_of("reply")) == 1, "5 分钟内再来的通知不再检查"

    clock.advance(60)
    await _urgent(mock_context, UID)
    assert len(await chat_main.scheduled_urgent_proactive(mock_context)) == 1
    assert len(model.calls_of("reply")) == 2

    clock.advance(5 * 60)
    put_history(state, f"u{UID}", [_user("在开会", clock.now - 60)])
    await _urgent(mock_context, UID)
    assert await chat_main.scheduled_urgent_proactive(mock_context) == []
    assert len(model.calls_of("reply")) == 2, "对方刚说过话，唤醒了也不打扰"
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_an_urgent_offer_for_a_chat_being_checked_is_not_queued_again(
    mock_context, tmp_path
) -> None:
    """定时检查正在给这个人起草时到的唤醒不记：这次检查已经看到了递来的东西；同一个会话也不会同时在两次
    检查里起草。"""

    async def reply(_call: Any) -> str:
        await _urgent(mock_context, UID)
        return SEND_DRAFT

    model = proactive_model(reply, SEND_OK)
    _friends_scene(mock_context, tmp_path, model, _friends(tmp_path, UID), UID)
    assert len(await chat_main.scheduled_proactive(mock_context)) == 1
    assert await chat_main.scheduled_urgent_proactive(mock_context) == []
    assert len(model.calls_of("reply")) == 1
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
@pytest.mark.parametrize("core_seconds", [60, 24])
async def test_a_slow_session_only_delays_itself_within_the_core_time_limit(
    mock_context, tmp_path, core_seconds
) -> None:
    """77 正常（起草和自检各 4 秒）；88 结算前一次说出的素材时判断卡住；99 起草卡住。Core 给这次回调
    60 秒（默认）或 24 秒：各会话一条流水并发，检查在 Core 的截止之前返回；77 的消息交出、送达，88 和 99
    被截断，都不记尝试。Core 收到消息之前不记任何东西，整批丢掉也不会留下冷却。时间按 1:50 缩短。"""

    scale = 1 / 50

    async def reply(call: Any) -> str:
        if "我是99号" in call.text:
            await asyncio.Event().wait()
        await asyncio.sleep(4 * scale)
        return SEND_DRAFT

    async def checker(call: Any) -> str:
        if "说到的事：" in call.text:  # 判断别人接话对说到的素材的态度
            await asyncio.Event().wait()
        await asyncio.sleep(4 * scale)
        return SEND_OK

    model  = proactive_model(reply, checker)
    people = (UID, 88, 99)
    state  = _friends_scene(mock_context, tmp_path, model, _friends(tmp_path, *people), *people)
    state.proactive_state.record(
        "private:88",
        ts     = NOW - 4 * HOUR,
        day    = "2020-01-01",
        text   = "组会改到周四了",
        offers = [("o1", "组会改到周四")],
    )
    put_history(state, "u88", [_user("收到", NOW - 3 * HOUR, uid=88)])
    loop                           = asyncio.get_running_loop()
    limit                          = loop.time() + core_seconds * scale
    mock_context.callback_deadline = lambda: limit

    deliveries = await chat_main.scheduled_proactive(mock_context)
    assert loop.time() < limit, "赶在 Core 的截止之前返回"
    assert [delivery.target.target_id for delivery in deliveries] == [UID]
    assert [state.proactive_state.get(f"private:{user}").last_attempt_ts for user in people] == [
        0,
        0,
        0,
    ]
    assert state.proactive_state.get(f"private:{UID}").count == 0, "交给 Core 之前什么也不记"
    assert await deliver(mock_context, *deliveries)
    assert state.proactive_state.get(f"private:{UID}").count == 1
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_a_session_that_raises_while_drafting_does_not_drop_the_others(
    mock_context, tmp_path, caplog
) -> None:
    """一人的起草抛出异常：只丢这一人（记一条带会话键的错误日志，不记尝试），另一人的消息照常送出。"""

    def reply(call: Any) -> str:
        if "我是88号" in call.text:
            raise RuntimeError("draft blew up")
        return SEND_DRAFT

    model = proactive_model(reply, SEND_OK)
    state = _friends_scene(mock_context, tmp_path, model, _friends(tmp_path, UID, 88), UID, 88)

    deliveries = await chat_main.scheduled_proactive(mock_context)
    assert [delivery.target.target_id for delivery in deliveries] == [UID]
    (error,) = logged_events(caplog, "public_error")
    assert error.fields["component"] == "xiaoqing_chat.proactive.private:88"
    assert state.proactive_state.get("private:88").last_attempt_ts == 0
    caplog.clear()  # 这条错误日志是预期的，不算被吞掉的异常
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
@pytest.mark.integration
@pytest.mark.parametrize("outcome", [True, None, False])
@pytest.mark.parametrize("reloaded", ["before_confirm", "on_the_wire"])
async def test_a_message_handed_over_before_a_hot_reload_is_settled_by_the_new_generation(
    temp_app_root, outcome, reloaded
) -> None:
    """经真实的插件管理器热重载聊天插件：旧一代交出的 77 这条，在 Core 确认之前（或已经确认、正在发的时候）
    重载；重载后新一代给 88 发了一条，99 被 ``/xc 重置``（Core 的忘掉一个范围），然后 77 这条送达、失败或
    结果未知。结算由此刻加载着的新一代来做：88 的记录还在，99 的原文没有回来，77 按传输结果记；关掉插件
    后从磁盘读到的也是这样。"""

    app = _app_support.XiaoQingApp(temp_app_root)
    principal = app.identity_service.issue(kind="scheduled_system", schedule_delivery="reply")
    _app_support.set_app_config(
        app,
        enable_plugin_schedules = False,
        plugins                 = {"xiaoqing_companion": {"default_on": ["u77", "u88", "u99"]}},
    )

    def said(user: int, text: str) -> ScheduledDelivery:
        """此刻加载着的这一代聊天插件交出的一条私聊主动消息（材料里有账本素材，不交给生活记录抽取）。"""

        loaded = app.plugin_manager.get("xiaoqing_chat")
        assert loaded is not None
        plugin   = loaded.module.confirm_delivery.__globals__
        data_dir = app.plugin_manager.build_context("xiaoqing_chat").data_dir
        out      = plugin["Outgoing"](
            chat_id    = f"u{user}",
            generation = get_profile_generation(data_dir, f"u{user}"),
            drafted_at = time.time(),
            text       = text,
            reasoning  = "private_contact",
            offered    = True,
            ledger     = True,
            quiet      = True,
            budget     = True,
        )
        return plugin["outgoing_delivery"](out, [{"type": "text", "data": {"text": text}}])

    async def deliver_now(*deliveries: ScheduledDelivery) -> None:
        await app._deliver_targeted_schedule_result(
            list(deliveries), "xiaoqing_chat", principal, "req"
        )

    async def meanwhile() -> None:
        await app.plugin_manager.reload_plugin("xiaoqing_chat")
        await deliver_now(said(88, "八十八号的新话"))
        assert await app._forget_scope("u99") == ForgetOutcome()

    async def transport(action: dict[str, Any]) -> bool:
        """OneBot 的 WebSocket 发送：77 这条回 ``outcome``（结果未知时像动作的响应等不到那样抛出）。"""

        if action["params"]["user_id"] != UID:
            return True
        if reloaded == "on_the_wire":
            await meanwhile()
        if outcome is None:
            raise _app_support.OneBotActionOutcomeUnknown("no response")
        return outcome

    app.ws_client = SimpleNamespace(
        credentials_trusted=True, connected=lambda: True, send_action=transport
    )
    try:
        await _app_support.load_shipped_plugin(app, "xiaoqing_companion")
        await _app_support.load_shipped_plugin(app, "xiaoqing_chat")
        data_dir = app.plugin_manager.build_context("xiaoqing_chat").data_dir
        await deliver_now(said(99, "九十九号的旧话"))
        handed_over = said(UID, "七十七号的这句")
        if reloaded == "before_confirm":
            await meanwhile()
        await deliver_now(handed_over)
    finally:
        for name in list(app.plugin_manager.list_plugins()):
            await app.plugin_manager.unload_plugin(name)
        await app.scheduler.shutdown_async()

    saved = ProactiveStateStore()
    saved.bind(data_dir)
    assert [text for _ts, text in saved.get("private:88").recent] == ["八十八号的新话"]
    assert saved.get("private:99") == ProactiveRecord()
    assert [text for _ts, text in saved.get(f"private:{UID}").recent] == (
        [] if outcome is False else ["七十七号的这句"]
    )
    on_disk = "".join(path.read_text("utf-8") for path in data_dir.rglob("*.json*"))
    assert "九十九号的旧话" not in on_disk and "八十八号的新话" in on_disk
    assert ("七十七号的这句" in on_disk) is (outcome is not False)


async def _hot_reload(context: Any) -> None:
    """聊天插件热重载：旧的一代关闭时把内存里的落盘，新的一代从磁盘读起。"""

    await chat_main.shutdown(context)
    reset_global_state()
    await chat_main.init(context)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [True, None, False])
@pytest.mark.parametrize("receipt", ["before_reload", "after_reload"])
async def test_a_hot_reload_around_the_receipt_settles_once_and_keeps_the_last_daily_slot(
    mock_context, tmp_path, outcome, receipt
) -> None:
    """私聊每天的预算是 1，77 这条认领了一件账本素材，正在发的时候聊天插件热重载。回执落在重载之前时由
    旧的一代结算；落在重载之后时（Core 等重载做完再交给结算）由新的一代按确认交回的票据结算。送达或结果
    未知只记一次；明确失败和结果未知都放开原认领，素材回到收件箱。这条在途时占着的最后一次预算新的一代
    照样认，这时同一个人的第二条确认不过。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    letter    = await companion.offer(f"u{UID}", "导师回信了")
    run       = await private_run(
        mock_context,
        tmp_path,
        reply                = '{"decision":"send","text":"导师回信了哦","offer_refs":[1]}',
        checker              = SEND_OK,
        life                 = _NoLife(),
        facts                = "",
        companion            = companion,
        private_daily_budget = 1,
    )

    async def reload_on_the_wire() -> None:
        await _hot_reload(mock_context)
        second = proactive.Outgoing(
            chat_id    = f"u{UID}",
            generation = get_profile_generation(mock_context.data_dir, f"u{UID}"),
            drafted_at = time.time(),
            text       = "还有一件事",
            reasoning  = "private_contact",
            ledger     = True,
            quiet      = True,
            budget     = True,
        )
        text = [{"type": "text", "data": {"text": second.text}}]
        assert await deliver(mock_context, proactive.outgoing_delivery(second, text)) == []

    core = ChatCore(mock_context, outcome)
    if receipt == "after_reload":
        core.on_send = reload_on_the_wire
    assert len(await core.deliver(run.deliveries)) == 1
    if receipt == "before_reload":
        await _hot_reload(mock_context)

    record = bound_state(mock_context).proactive_state.get(f"private:{UID}")
    assert [text for _ts, text in record.recent] == ([] if outcome is False else ["导师回信了哦"])
    assert record.count == (0 if outcome is False else 1) and record.sending == ()
    book = companion.ledger(f"u{UID}")
    assert [said["id"] for said in book["spoken"]] == ([letter] if outcome else [])
    assert [offer["id"] for offer in book["inbox"]] == ([] if outcome else [letter])
    assert book["claims"] == {}
    await settle_chat_background(mock_context, run.model)


def test_a_confirmed_message_holds_the_budget_until_settlement(tmp_path) -> None:
    store = ProactiveStateStore()
    store.bind(tmp_path)
    assert store.reserve("private:77", "first", now=NOW, day="d", limit=1)
    restored = ProactiveStateStore()
    restored.bind(tmp_path)
    assert not restored.reserve("private:77", "second", now=NOW + HOUR, day="d", limit=1)
    restored.release("private:77", "first")
    assert restored.reserve("private:77", "second", now=NOW + HOUR, day="d", limit=1)


@pytest.mark.asyncio
async def test_a_delivery_recorded_while_the_disk_hiccups_is_written_by_the_next_flush(
    mock_context, tmp_path, monkeypatch
) -> None:
    """送达后写节奏记录时磁盘报错一次：内存里照记、留着待落盘，关闭时（热重载、停机）的刷盘写下去；
    重新从磁盘读起，当日次数是 1、说的原话也在。"""

    run = await private_run(mock_context, tmp_path, reply=SEND_DRAFT, checker=SEND_OK)
    failed = fail_next_write(monkeypatch, "proactive_state.json", containing="刷到个猫视频")
    await commit(run)
    assert failed
    saved = ProactiveStateStore()
    saved.bind(mock_context.data_dir)
    record = saved.get(f"private:{UID}")
    assert record.count == 1 and [text for _ts, text in record.recent] == ["刷到个猫视频，想到你了"]


# ---- 定时任务入口：账本开关、作息、活跃时段 -----------------------------------------------------


@pytest.mark.asyncio
async def test_private_path_follows_the_ledger_and_never_runs_while_asleep_busy_or_outside_hours(
    mock_context, tmp_path, clock
) -> None:
    async def sent(companion: CompanionHarness | None = None, **proactive_config: Any) -> bool:
        run = await private_run(
            mock_context,
            tmp_path,
            reply     = SEND_DRAFT,
            checker   = SEND_OK,
            companion = companion,
            **proactive_config,
        )
        return run.delivery is not None

    assert not await sent(CompanionHarness(tmp_path / f"off{next(SCENE_IDS)}"))  # 账本关着
    assert await sent()
    clock.now = NOW - 4 * HOUR  # 周五 12:00：食堂吃午饭，作息里是明写的“空闲”
    assert await sent()
    clock.now = NOW + 17.5 * HOUR  # 周六 09:30：还在睡觉
    assert not await sent()
    clock.now = NOW + 65.5 * HOUR  # 周一 09:30：上课，忙
    assert not await sent()
    clock.now = NOW + 7.5 * HOUR  # 周五 23:30：过了活跃时段，作息里没有安排
    assert not await sent()
    clock.now = NOW
    assert not await sent(enabled=False)


@pytest.mark.asyncio
async def test_without_xiaoqing_companion_nobody_is_contacted_privately(
    mock_context, tmp_path
) -> None:
    model = proactive_model(SEND_DRAFT, SEND_OK)
    state = scene(
        mock_context,
        tmp_path,
        model,
        life   = FakeLife(SHARE),
        memory = MemoryHarness(tmp_path / "memory").service(""),
    )
    put_history(state, f"u{UID}", [_user("周末去爬山", NOW - 4 * 86400)])
    assert await chat_main.scheduled_proactive(mock_context) == []
    assert model.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("roll", "speaks"), [(0.2, False), (0.8, True)])
async def test_group_proactive_skips_about_half_the_time_while_busy(
    mock_context, tmp_path, clock, monkeypatch, roll, speaks
) -> None:
    clock.now = NOW + 65.5 * HOUR  # 周一 09:30：上课，忙
    monkeypatch.setattr(random, "random", lambda: roll)

    run = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", clock.now - 3 * HOUR)],
        reply   = '{"decision":"send","text":"食堂二楼走起"}',
        checker = SEND_OK,
    )

    # 在忙时她只有一半的概率抽空看群：没抽中就不起草，抽中了照常开口。
    assert (run.delivery is not None) is speaks
    assert bool(run.model.calls) is speaks
    if speaks:
        await commit(run)
    else:
        await settle_chat_background(mock_context, run.model)


def test_private_config_defaults_and_validation() -> None:
    cfg = XiaoQingChatConfig().proactive
    assert cfg.private_daily_budget == 6 and cfg.private_min_interval_minutes == 90
    assert cfg.private_quiet_minutes == 30 and cfg.private_miss_after_days == 3
    for bad in ({"private_daily_budget": -1}, {"private_min_interval_minutes": float("inf")}):
        with pytest.raises(ValueError):
            XiaoQingChatConfig.model_validate({"proactive": bad})


# ---- 群聊 -------------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_group_proactive_offers_candidates_and_records_the_shared_episode(
    mock_context, tmp_path, clock
) -> None:
    life = FakeLife(SHARE, SHARE2)
    run  = await group_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply   = ['{"decision":"send","text":"今天刷到个猫视频","life_ref":1}', SKIP],
        checker = '{"decision":"send","reason":"x"}',
        life    = life,
    )
    assert run.delivery is not None
    prompt = run.draft_material()
    assert (
        "1. 今天 12:20 刷B站热门" in prompt and "2. 昨天 21:00" in prompt and "life_ref" in prompt
    )
    assert life.requests[0]["exclude_ids"] == []
    await commit(run)
    record = run.state.proactive_state.get("g42")
    assert record.shared_life_ids == ("e1",) and record.count == 1

    # 再次开口时把已分享的当作 exclude_ids：隔了几个小时，群里又有人说了话。
    clock.advance(6 * HOUR)
    put_history(run.state, "g42", [_user("晚饭后再聊聊", NOW + 3 * HOUR)])
    assert await chat_main.scheduled_proactive(mock_context) == []
    assert life.requests[-1]["exclude_ids"] == ["e1"]
    assert "1. 昨天 21:00" in run.model.calls_of("reply")[1].messages[1]["content"]


def test_shared_ids_are_kept_to_twenty_and_survive_reload(tmp_path) -> None:
    state = ChatRuntimeState()
    state.proactive_state.bind(tmp_path)
    for n in range(25):
        state.proactive_state.record("g1", ts=NOW + n, day="d", shared_life_ids=[f"e{n}"])
    again = ChatRuntimeState()
    again.proactive_state.bind(tmp_path)
    ids = again.proactive_state.get("g1").shared_life_ids
    assert len(ids) == 20 and ids[-1] == "e24" and ids[0] == "e5"


@pytest.mark.asyncio
async def test_group_path_offers_no_shared_episode_without_the_capability_or_with_sharing_off(
    mock_context, tmp_path
) -> None:
    history = [_user("晚上吃啥", NOW - 3 * HOUR)]
    for life, config in (
        (None, None),
        (FakeLife(SHARE), {"life": {"enable_life_share": False}}),
    ):
        run = await group_run(mock_context, tmp_path, history, reply=SKIP, life=life, config=config)
        assert run.deliveries == []
        assert "life_ref" not in run.draft_material()
    assert (
        proactive.parse_life_ref('{"life_ref": 3}', [SHARE]) == []
        and proactive.parse_life_ref("坏", [SHARE]) == []
    )
    assert proactive.parse_life_ref('{"life_ref": true}', [SHARE]) == []


# ---- daily_life 探针 --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_probe_online_life_follows_the_capability_and_switch() -> None:
    runtime = _runtime()
    on      = SimpleNamespace(
        capabilities=SimpleNamespace(
            life_context=SimpleNamespace(
                turn_context=AsyncMock(return_value={"version": 1, "online_life": True})
            )
        )
    )
    assert await online.probe_online_life(on, runtime) is True
    on.capabilities.life_context.turn_context.assert_awaited_once_with(
        {"version": 1, "mode": "probe"}
    )
    off_result = SimpleNamespace(
        capabilities=SimpleNamespace(
            life_context=SimpleNamespace(turn_context=AsyncMock(return_value=None))
        )
    )
    assert await online.probe_online_life(off_result, runtime) is False
    assert (
        await online.probe_online_life(
            SimpleNamespace(capabilities=SimpleNamespace(life_context=None)), runtime
        )
        is False
    )
    boom = SimpleNamespace(
        capabilities=SimpleNamespace(
            life_context=SimpleNamespace(turn_context=AsyncMock(side_effect=RuntimeError("x")))
        )
    )
    assert await online.probe_online_life(boom, runtime) is False
    runtime.cfg.life.enable_online_life = False
    assert await online.probe_online_life(on, runtime) is False


def test_daily_life_rule_is_added_only_when_online_life_is_on() -> None:
    from datetime import datetime

    moment = datetime(2026, 11, 5, 8, 0)
    plain = daily_life.build_messages(persona="p", routine=[], moment=moment)[0]["content"]
    online_on = daily_life.build_messages(persona="p", routine=[], moment=moment, online_life=True)[
        0
    ]["content"]
    assert plain == f"p\n\n{daily_life._SYSTEM}"  # 关闭时不加这条规则
    assert online_on.startswith(plain) and online_on != plain


@pytest.mark.asyncio
async def test_scheduled_daily_life_passes_the_probe_result(mock_context, tmp_path) -> None:
    day = '{"events":[{"at":"08:10","text":"早八迟到"},{"at":"12:00","text":"食堂打饭"}]}'
    systems: dict[bool, str] = {}
    for probe in (True, False):
        model = proactive_model(reasoning=day)
        life = SimpleNamespace(
            turn_context=AsyncMock(return_value={"version": 1, "online_life": probe})
        )
        state = scene(
            mock_context, tmp_path, model, life=life, config={"life": {"enable_daily_life": True}}
        )
        await chat_main.scheduled_daily_life(mock_context)
        (call,) = model.calls_of("reasoning")
        systems[probe] = call.messages[0]["content"]
        assert state.daily_life.get(daily_life.day_key(local_datetime(NOW))) is not None
        await settle_chat_background(mock_context, model)
    # 探针说网上生活在线时，生成今天的小事多带一条规则。
    assert systems[True].startswith(systems[False]) and systems[True] != systems[False]


# ---- 梗图字节二次校验 -------------------------------------------------------------------------


def _png(size: tuple[int, int] = (16, 16)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (1, 2, 3)).save(buffer, format="PNG")
    return buffer.getvalue()


def _raw(image: bytes, mime: str = "image/png") -> dict[str, Any]:
    return {
        "sha256"      : hashlib.sha256(image).hexdigest(),
        "label"       : "名字",
        "mime"        : mime,
        "data_b64"    : base64.b64encode(image).decode(),
        "emotion_tags": [],
    }


def test_decode_meme_revalidates_bytes_with_the_emoji_library_budget() -> None:
    runtime = _runtime()
    assert online._decode_meme(_raw(_png()), runtime) is not None
    fake = b"GIF89a" + b"\x00" * 40  # 哈希对得上但不是合法图片
    assert online._decode_meme(_raw(fake, "image/gif"), runtime) is None
    mismatched_mime = _raw(_png(), "image/gif")
    assert online._decode_meme(mismatched_mime, runtime) is None
    runtime.cfg.media.max_image_pixels = 100
    assert online._decode_meme(_raw(_png((32, 32))), runtime) is None  # 超过表情库的像素预算
    runtime.cfg.media.max_image_pixels  = 20_000_000
    runtime.cfg.media.max_analyze_bytes = 50
    assert online._decode_meme(_raw(_png()), runtime) is None  # 超过字节预算


@pytest.mark.asyncio
@pytest.mark.parametrize("chat_kind", ["group", "private"])
async def test_proactive_does_not_repeat_a_shared_episode_from_the_self_page(
    mock_context, tmp_path, chat_kind
) -> None:
    """分享候选里已经有这条经历的细节，自我页里只引用它的行不再放；另有依据的行照常放。"""

    from plugins.xiaoqing_memory.model import GLOBAL, Page, PageLine
    from plugins.xiaoqing_memory.scopes import SELF_SUBJECT

    harness = MemoryHarness(tmp_path / "memory")
    now     = time.time()
    harness.store.put_notes(
        GLOBAL,
        [
            Note(
                id          = "n-cat",
                kind        = "episode",
                scope       = GLOBAL,
                subject     = SELF_SUBJECT,
                text        = "在B站看了「猫猫的一天」：好可爱",
                origin      = "web",
                sources     = ({"type": "external", "key": "e1", "origin": "web"},),
                created_at  = now,
                observed_at = now,
                expires_at  = now + 86400,
            ),
            Note(
                id          = "n-exam",
                kind        = "self.state",
                scope       = GLOBAL,
                subject     = SELF_SUBJECT,
                text        = "这周在准备期中考试",
                origin      = "self",
                sources     = ({"type": "event", "scope": "g42", "seq": 1, "origin": "self"},),
                created_at  = now,
                observed_at = now,
                expires_at  = now + 86400,
            ),
        ],
    )
    harness.store.put_page(
        Page(
            subject  = SELF_SUBJECT,
            scope    = GLOBAL,
            sections = {
                "doing"    : (PageLine(text="这周在准备期中考试", note_ids=("n-exam",)),),
                "interests": (PageLine(text="最近爱刷猫猫视频", note_ids=("n-cat",)),),
            },
            updated_at=now,
        )
    )
    config = {"life": {"enable_self_timeline": True}}
    if chat_kind == "group":
        run = await group_run(
            mock_context,
            tmp_path,
            [_user("晚上吃啥", NOW - 3 * HOUR)],
            reply   = SKIP,
            life    = FakeLife(SHARE),
            harness = harness,
            config  = config,
        )
    else:
        run = await private_run(
            mock_context,
            tmp_path,
            reply  = SKIP,
            life   = FakeLife(SHARE),
            memory = harness,
            config = config,
        )
    prompt = run.draft_material()
    assert "猫猫的一天" in prompt  # 分享候选的细节在
    assert "最近爱刷猫猫视频" not in prompt
    # 自我页和“最近说过的关于自己的事”各放一次这条依据充分的行。
    assert prompt.count("这周在准备期中考试") == 2


def test_offer_image_requires_an_existing_image_file(tmp_path) -> None:
    png = tmp_path / "apod.png"
    txt = tmp_path / "secret.txt"
    png.write_bytes(b"png")
    txt.write_text("not an image", encoding="utf-8")

    assert proactive.offer_image({"media": {"path": str(png)}}) == str(png)
    assert proactive.offer_image({"media": {"path": str(txt)}}) == ""
    assert proactive.offer_image({"media": {"path": str(tmp_path / "missing.jpg")}}) == ""


@pytest.mark.asyncio
async def test_urgent_wakeup_runs_private_contact_during_busy_slot_and_records_image(
    mock_context, tmp_path, clock
) -> None:
    clock.now = NOW + 65.5 * HOUR  # 周一 09:30：小青作息忙，普通私聊不会开口
    pic       = tmp_path / "apod.png"
    pic.write_bytes(b"png")
    companion = CompanionHarness(tmp_path / "companion", "u7")
    await companion.offer(
        "u7",
        "截稿提醒",
        due_at     = clock.now + 600,
        importance = 0.95,
        media      = {"path": str(pic), "caption": "日历截图"},
    )
    run = await private_run(
        mock_context,
        tmp_path,
        [_user("最近在忙论文", clock.now - 3 * HOUR)],
        reply     = '{"decision":"send","text":"论文截稿快到了，记得提交","offer_refs":[1]}',
        checker   = SEND_OK,
        companion = companion,
    )
    assert run.delivery is None, "普通定时检查在作息忙时不发起私聊"

    # 收到高优唤醒后，即使在作息忙时段也立刻处理，且送达后聊天记录保留图片段
    await chat_main.urgent_offer({"scope": "u7", "offer_id": "x"}, mock_context)
    woken = await chat_main.scheduled_urgent_proactive(mock_context)
    assert len(woken) == 1
    assert await deliver(mock_context, woken[0])
    await settle_chat_background(mock_context, run.model)
    last = run.state.memory_store.get("u7")[-1]
    assert any(
        part.get("kind") == "image" and part.get("file_path") == str(pic) for part in last.parts
    )
