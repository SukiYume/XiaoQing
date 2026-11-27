"""主动开口接入网上生活：群聊分享候选与去重、私聊主动联系跟着账本开关走和它的每条协调规则（预算、间隔、
冷却、到期素材的放行、节律）、起草和投递期间关账本、重置与一次检查的时限、投递结果未知时记什么、
daily_life 探针、梗图字节二次校验。

主动开口从定时任务的处理函数 ``scheduled_proactive`` 进入，走真实的运行时状态、统一记忆、主动素材账本、
聊天记录和投递回执；只在边界上放替身：模型（按调用种类回答的剧本模型）、网上生活能力（候选列表）和时间
（假时钟）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import random
import time
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from core.interfaces import PluginPrincipal
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.life import daily_life, online, proactive
from plugins.xiaoqing_chat.life.proactive_state import ProactiveRecord
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.runtime_state import ChatRuntime, ChatRuntimeState
from plugins.xiaoqing_chat.store_binding import bound_state
from plugins.xiaoqing_chat.utils.wall_clock import local_datetime
from plugins.xiaoqing_companion import ledger as companion_ledger
from plugins.xiaoqing_memory.model import Note
from tests.helpers.assertions import logged_events
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness, put_history
from tests.helpers.xiaoqing_chat_test_support import (
    HOUR,
    NOW,
    SCENE_IDS,
    Run,
    bot_message,
    commit,
    group_run,
    proactive_model,
    scene,
    settle_chat_background,
)

mock_context        = _fixture_support.mock_context
clock               = _fixture_support.clock
no_swallowed_errors = _fixture_support.no_swallowed_errors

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
    assert judged == f"{material}\n\n她准备发：{draft}", "自检看到的就是起草时的那份材料"
    assert [offer["id"] for offer in companion.ledger(f"u{UID}")["inbox"]] == [paper], (
        "发出去之前不算说过"
    )

    await commit(run)
    book = companion.ledger(f"u{UID}")
    assert book["inbox"] == [] and [said["id"] for said in book["spoken"]] == [paper]
    assert book["outcomes"]["arxiv_demo"]["reply_needed"] == {"spoken": 1, "engaged": 0}
    # 带着素材起草的这条不交给生活记录抽取：转述的事不会成为她自己的近况
    assert run.model.calls_of("reasoning") == []
    assert memory.notes("global", f"u{UID}", kinds=("self.state",)) == []


@pytest.mark.asyncio
async def test_an_unknown_delivery_outcome_keeps_the_line_but_counts_nothing_as_said(
    mock_context, tmp_path
) -> None:
    """投递结果未知：她可能说了，聊天记录照记；素材不报成说过、不等结局，到期的事也不记为已问。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")
    paper = await companion.offer(f"u{UID}", "今天的论文简报", source="pendo_demo")
    harness = MemoryHarness(tmp_path / "memory")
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
    draft = "今天的论文简报我看了，另外考得怎么样呀"
    run   = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"' + draft + '","offer_refs":[1],"due_ref":true}',
        checker   = SEND_OK,
        life      = _NoLife(),
        facts     = "",
        memory    = harness,
        companion = companion,
        config    = {"life": {"enable_open_loops": True}},
    )
    await run.delivery.receipt.record(None)
    await settle_chat_background(mock_context, run.model)

    assert render_stored_message(run.state.memory_store.get(f"u{UID}")[-1]) == draft
    assert [offer["id"] for offer in companion.inbox(f"u{UID}")] == [paper]
    assert companion.ledger(f"u{UID}")["spoken"] == []
    assert run.state.proactive_state.get(f"private:{UID}").spoken_offers == ()
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == "open"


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
    from plugins.xiaoqing_chat.life.proactive_state import ProactiveStateStore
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


@pytest.mark.asyncio
async def test_switching_the_ledger_off_while_drafting_stops_the_private_message(
    mock_context, tmp_path
) -> None:
    """起草要几十秒：这期间对方关了账本，这一稿不发，也不算试过。"""

    companion = CompanionHarness(tmp_path / "companion", f"u{UID}")

    def switch_off(_call: Any) -> str:
        ledgers = companion.context.data_dir / "ledgers"
        companion_ledger.switch(ledgers, f"u{UID}", False, time.time())
        return SEND_DRAFT

    run = await private_run(
        mock_context, tmp_path, reply=switch_off, checker=SEND_OK, companion=companion
    )
    assert run.delivery is None and len(run.model.calls) == 2
    assert run.state.proactive_state.get(f"private:{UID}").last_attempt_ts == 0
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_a_reset_while_drafting_or_before_the_receipt_leaves_the_new_session_empty(
    mock_context, tmp_path
) -> None:
    """``/xc 重置``（``main.forget``）在起草期间：这一稿不发，新会话里也不记这次尝试；在交出投递之后、
    回执到达之前：回执什么也不写，素材也不报成说过。"""

    async def reset_then_send(_call: Any) -> str:
        await chat_main.forget(f"u{UID}", mock_context)
        return SEND_DRAFT

    run = await private_run(mock_context, tmp_path, reply=reset_then_send, checker=SEND_OK)
    assert run.delivery is None
    assert run.state.proactive_state.get(f"private:{UID}") == ProactiveRecord()
    await settle_chat_background(mock_context, run.model)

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
    assert run.delivery is not None
    await chat_main.forget(f"u{UID}", mock_context)
    await commit(run)
    assert run.state.memory_store.get(f"u{UID}") == []
    assert run.state.proactive_state.get(f"private:{UID}") == ProactiveRecord()
    assert [offer["id"] for offer in companion.inbox(f"u{UID}")] == [letter]


@pytest.mark.asyncio
async def test_slow_drafts_run_side_by_side_and_a_stuck_one_is_cut_without_a_cooldown(
    mock_context, tmp_path, monkeypatch
) -> None:
    """两人账本都开着，起草和自检各要 16 秒：各会话并发，赶在 Core 给定时回调的 60 秒时限之前返回，
    两人的消息都送出；第三人的起草卡住，到这次检查的时限取消，不记尝试。时间按 1:50 缩短。"""

    scale = 1 / 50
    monkeypatch.setattr(proactive, "_RUN_SECONDS", 50 * scale)

    async def slow(answer: str, call: Any) -> str:
        if "我是九十九号" in call.text:
            await asyncio.Event().wait()
        await asyncio.sleep(16 * scale)
        return answer

    harness   = MemoryHarness(tmp_path / "memory")
    companion = CompanionHarness(tmp_path / "companion", f"u{UID}", "u88", "u99")
    for user in (UID, 88, 99):
        _remember(harness, user, "喜欢猫咪，常看萌宠视频")
    model = proactive_model(lambda call: slow(SEND_DRAFT, call), lambda call: slow(SEND_OK, call))
    state = scene(
        mock_context,
        tmp_path,
        model,
        life      = FakeLife(SHARE),
        memory    = harness.service(""),
        companion = companion,
    )
    put_history(state, "u99", [_user("我是九十九号", NOW - 50 * HOUR, uid=99)])

    deliveries = await asyncio.wait_for(
        chat_main.scheduled_proactive(mock_context), timeout=60 * scale
    )
    assert sorted(delivery.target.target_id for delivery in deliveries) == [UID, 88]
    assert state.proactive_state.get(f"private:{UID}").last_attempt_ts == NOW
    assert state.proactive_state.get("private:99").last_attempt_ts == 0, "被时限截断的不进冷却"
    await settle_chat_background(mock_context, model)


@pytest.mark.asyncio
async def test_a_session_that_raises_while_drafting_does_not_drop_the_others(
    mock_context, tmp_path, caplog
) -> None:
    """一人的起草抛出异常：只丢这一人（记一条带会话键的错误日志，不记尝试），另一人的消息照常送出。"""

    def reply(call: Any) -> str:
        if "我是八十八号" in call.text:
            raise RuntimeError("draft blew up")
        return SEND_DRAFT

    harness   = MemoryHarness(tmp_path / "memory")
    companion = CompanionHarness(tmp_path / "companion", f"u{UID}", "u88")
    for user in (UID, 88):
        _remember(harness, user, "喜欢猫咪，常看萌宠视频")
    model = proactive_model(reply, SEND_OK)
    state = scene(
        mock_context,
        tmp_path,
        model,
        life      = FakeLife(SHARE),
        memory    = harness.service(""),
        companion = companion,
    )
    put_history(state, "u88", [_user("我是八十八号", NOW - 50 * HOUR, uid=88)])

    deliveries = await chat_main.scheduled_proactive(mock_context)
    assert [delivery.target.target_id for delivery in deliveries] == [UID]
    (error,) = logged_events(caplog, "public_error")
    assert error.fields["component"] == "xiaoqing_chat.proactive.private:88"
    assert state.proactive_state.get("private:88").last_attempt_ts == 0
    caplog.clear()  # 这条错误日志是预期的，不算被吞掉的异常
    await settle_chat_background(mock_context, model)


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
