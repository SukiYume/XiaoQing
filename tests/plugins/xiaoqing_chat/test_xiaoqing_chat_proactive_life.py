"""私聊与群聊使用各自账本、配额、聊天记录与真实投递回执。"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from core.sdk.persona import day_key
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.chat_runtime import load_runtime
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.life import proactive
from plugins.xiaoqing_chat.life.daily_life import DayEvent, DayRecord
from plugins.xiaoqing_chat.life.proactive_state import ProactiveRecord, ProactiveStateStore
from plugins.xiaoqing_chat.life.push_log import Push
from plugins.xiaoqing_chat.life.schedule import local_datetime
from plugins.xiaoqing_chat.media.marker_resolver import offered_media
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState, bound_state
from plugins.xiaoqing_companion import main as companion_main
from plugins.xiaoqing_memory.model import Note
from plugins.xiaoqing_memory.scopes import group_subject
from tests.helpers import group_scope, private_scope
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.xiaoqing_chat_test_support import (
    HOUR,
    NOW,
    SCENE_IDS,
    MemoryHarness,
    Run,
    ScriptedChatModel,
    bot_message,
    commit,
    deliver,
    proactive_run,
    put_history,
    scene,
    seed_stickers,
    settle_chat_background,
    user_message,
)

pytestmark = pytest.mark.usefixtures("clock", "no_swallowed_errors")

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
SKIP       = '{"decision":"skip"}'


_user = partial(user_message, user_id=UID)


class FakeLife:
    """记录请求的假网上生活能力：返回候选，但像真的一样排除 exclude_ids。"""

    def __init__(self, *rows: dict[str, Any]) -> None:
        self.rows                           = list(rows)
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        kept = [r for r in self.rows if r["episode_id"] not in payload.get("exclude_ids", [])]
        return {"share_candidates": kept} if kept else None


class _NoLife:
    async def turn_context(self, payload: dict[str, Any]) -> Any:
        raise RuntimeError("boom")


def _remember(harness: MemoryHarness, user: int, facts: str) -> None:
    """她记得的这位朋友的事（私聊范围里的一条人物笔记）。"""

    if facts:
        now = time.time()
        harness.store.put_notes(
            private_scope(user),
            [
                Note(
                    id          = "nfacts",
                    kind        = "person.fact",
                    scope       = private_scope(user),
                    subject     = f"person:qq:{user}",
                    text        = facts,
                    data        = {"name": "阿梨"},
                    created_at  = now,
                    observed_at = now,
                )
            ],
        )


def _due_exam(harness: MemoryHarness) -> None:
    """这位朋友提过的、时间已经过了一小时的“数电期末考试”（统一记忆里的未完话头 ``nloop``）。"""

    harness.store.put_notes(
        private_scope(UID),
        [
            Note(
                id="nloop",
                kind="person.loop",
                scope=private_scope(UID),
                subject=f"person:qq:{UID}",
                text="数电期末考试",
                created_at=NOW - 86400,
                observed_at=NOW - 86400,
                expires_at=NOW + 7 * 86400,
                data={"user_id": UID, "user_name": "阿梨", "due_at": NOW - HOUR, "loop": "open"},
            )
        ],
    )


@pytest.mark.parametrize(
    "scope,delay,text,count,expected",
    [
        (private_scope(7), 45, "细说一下", 1, "engaged"),
        (private_scope(7), 45, "能展开说说吗？", 1, "engaged"),
        (private_scope(7), 45, "刚才那个能不能给我介绍一下", 1, "engaged"),
        (private_scope(7), 45, "看看", 1, "engaged"),
        (private_scope(7), 45, "结论是什么？", 1, "engaged"),
        (private_scope(7), 45, "别再发了", 1, "declined"),
        (private_scope(7), 45, "我出门买菜了", 1, ""),
        (private_scope(7), 45, "18.5 早餐豆浆 现金", 1, ""),
        (private_scope(7), 45, "/paper FRB", 1, ""),
        (private_scope(7), 301, "细说一下", 1, ""),
        (private_scope(7), 45, "细说一下", 2, ""),
        (group_scope(7), 45, "细说一下", 1, ""),
        (group_scope(7), 45, "别再发了", 1, ""),
        (group_scope(7), 600, "FRB 是怎么测的？", 1, "engaged"),
    ],
)
def test_spoken_offer_matches_the_following_reply(tmp_path, scope, delay, text, count, expected):
    state = ProactiveStateStore()
    state.bind(tmp_path)
    state.record(
        scope, ts=NOW, day="2026-12-02", offers=[("a", "FRB 论文"), ("b", "星云图片")][:count]
    )
    state.observe_response(scope, text, NOW + delay)
    assert state.get(scope).recent_offers[0][3] == expected


async def private_run(
    context,
    tmp_path,
    history: Sequence[StoredMessage] = (),
    *,
    reply: Any                         = None,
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

    harness   = memory or MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    companion = companion or CompanionHarness(
        tmp_path / f"companion{next(SCENE_IDS)}", private_scope(user)
    )
    _remember(harness, user, facts)
    return await proactive_run(
        context,
        tmp_path,
        history,
        scope     = private_scope(user),
        reply     = reply,
        reasoning = reasoning,
        harness   = harness,
        companion = companion,
        life      = FakeLife(SHARE) if life is None else life,
        seed      = seed,
        config    = config,
        **proactive_config,
    )


# ---- 私聊 -------------------------------------------------------------------------------------


async def test_private_sends_shared_discovery_and_records_under_private_key(mock_context, tmp_path):
    moment = local_datetime(NOW)
    minute = moment.hour * 60 + moment.minute

    def seed(state: ChatRuntimeState) -> None:
        reminder = Push(ts=NOW - HOUR, source="pendo", local_id="p1", text="提醒：四点半取快递")
        state.push_log.append(private_scope(UID), reminder)
        returned = DayEvent(
            minute - 30, "把借的伞还了", pursuit="借来的伞", progress="已经还回去了"
        )
        state.daily_life.save(DayRecord(day_key(moment), (returned,)), now=moment)

    run = await private_run(
        mock_context,
        tmp_path,
        [_user("今天好累", NOW - 5 * HOUR), bot_message("早点休息", NOW - 5 * HOUR + 30)],
        reply  = SEND_DRAFT,
        life   = FakeLife(SHARE, SHARE2),
        seed   = seed,
        config = {"life": {"enable_daily_life": True}},
    )
    delivery = run.delivery
    assert (
        delivery is not None
        and delivery.target.kind == "private"
        and delivery.target.target_id == str(UID)
    )
    assert delivery.message[0]["data"]["text"] == "刷到个猫视频，想到你了"
    prompt = run.draft_material()
    assert "猫猫的一天" in prompt and "显卡" not in prompt  # 只给对得上兴趣的
    # 别的插件今天已经发给他的提醒列在材料里：她知道这件事对方看到过了。
    assert "四点半取快递" in prompt
    # 她自己今天发生的事和手头的事此刻的进展也在手里。
    assert "把借的伞还了" in prompt and "借来的伞：已经还回去了" in prompt
    assert run.life.requests[0]["mode"] == "proactive"
    assert len(run.model.calls) == 1
    await commit(run)
    spoken = run.state.memory_store.get(private_scope(UID))[-1]
    assert spoken.role == "assistant" and render_stored_message(spoken) == "刷到个猫视频，想到你了"
    record = run.state.proactive_state.get(private_scope(UID))
    assert record.count == 1 and record.last_ts > 0 and record.shared_life_ids == ("e1",)
    assert run.state.proactive_state.get(group_scope(UID)).count == 0


async def test_a_reminder_sent_before_midnight_still_counts_as_today_while_she_is_up(
    mock_context, tmp_path, clock
):
    """“今天已经发给对方的提醒”按她的一天算：过了午夜她还没睡，睡前那条提醒仍在材料里。"""

    clock.now = NOW + 8.5 * HOUR  # 周六 00:30，她周五夜里还没睡

    def seed(state: ChatRuntimeState) -> None:
        reminder = Push(
            ts=clock.now - HOUR, source="pendo", local_id="p1", text="提醒：明早九点交表"
        )
        state.push_log.append(private_scope(UID), reminder)

    run = await private_run(
        mock_context,
        tmp_path,
        [_user("今天好累", clock.now - 5 * HOUR)],
        reply            = SEND_DRAFT,
        seed             = seed,
        active_hours_end = "02:00",
    )
    assert run.delivery is not None and "明早九点交表" in run.draft_material()


async def test_private_rule_daily_budget_and_interval(mock_context, tmp_path):
    history = [_user("hi", NOW - 40 * HOUR)]
    today   = local_datetime(NOW).strftime("%Y-%m-%d")

    def budget_spent(state: ChatRuntimeState) -> None:
        for _ in range(4):  # 今天已经发满 4 次，但间隔够
            state.proactive_state.record(private_scope(UID), ts=NOW - 100 * HOUR, day=today)

    run = await private_run(
        mock_context, tmp_path, history, seed=budget_spent, private_daily_budget=4
    )
    assert run.delivery is None and run.model.calls == []
    ok = await private_run(
        mock_context, tmp_path, history, reply=SEND_DRAFT, seed=budget_spent, private_daily_budget=5
    )
    assert ok.delivery is not None

    def sent_minutes_ago(minutes: float) -> Any:
        def seed(state: ChatRuntimeState) -> None:
            state.proactive_state.record(
                private_scope(UID), ts=NOW - minutes * 60, day="2020-01-01"
            )

        return seed

    answered = [bot_message("上次主动发的", NOW - 100 * 60), _user("收到", NOW - 60 * 60)]
    run = await private_run(mock_context, tmp_path, answered, seed=sent_minutes_ago(85))
    assert run.delivery is None and run.model.calls == []  # 90 分钟内不再发
    for minutes, overrides in ((100, {}), (85, {"private_min_interval_minutes": 60})):
        ok = await private_run(
            mock_context,
            tmp_path,
            answered,
            reply = SEND_DRAFT,
            seed  = sent_minutes_ago(minutes),
            **overrides,
        )
        assert ok.delivery is not None


@pytest.mark.parametrize(
    ("draft", "status"),
    [
        ('{"decision":"send","text":"考得怎么样呀","due_ref":true}', "asked"),
        ('{"decision":"send","text":"刚看完一篇论文，脑子有点满"}', "open"),
    ],
)
async def test_private_due_open_loop_is_marked_asked_only_when_the_draft_says_it_raised_it(
    mock_context, tmp_path, draft, status
):
    """到期的事是由头之一；草稿用 due_ref 说说到了它，送达后才记为已问，只说别的事时它还开着。"""

    harness = MemoryHarness(tmp_path / "memory")
    _due_exam(harness)
    run = await private_run(
        mock_context,
        tmp_path,
        reply     = draft,
        reasoning = "{}",
        life      = _NoLife(),
        facts     = "",
        memory    = harness,
        config    = {"life": {"enable_open_loops": True}},
    )
    assert run.delivery is not None and "数电期末考试" in run.draft_material()
    await commit(run)
    assert harness.store.note(private_scope(UID), "nloop").data["loop"] == status
    assert run.state.proactive_state.get(private_scope(UID)).shared_life_ids == ()


# ---- 私聊：账本递来的素材 ----------------------------------------------------------------------


async def _brief_and_exam(
    context, tmp_path, *, reply: Any
) -> tuple[Run, CompanionHarness, MemoryHarness, str]:
    """私聊里有一件递来的“今天的论文简报”和到期的考试，起草一次；返回现场、账本、记忆和简报的编号。"""

    companion = CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", private_scope(UID))
    brief = await companion.offer(private_scope(UID), "今天的论文简报", source="pendo_demo")
    harness = MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    _due_exam(harness)
    run = await private_run(
        context,
        tmp_path,
        reply     = reply,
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
        for offer in (await companion.service().material({"scope": private_scope(UID)}))["offers"]
    ]


@pytest.mark.parametrize("outcome", [None, False])
async def test_an_unknown_or_failed_delivery_counts_nothing_as_said_and_releases_the_offer(
    mock_context, tmp_path, outcome
):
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

    said = [render_stored_message(m) for m in run.state.memory_store.get(private_scope(UID))]
    assert said == ([draft] if outcome is None else [])
    assert await _waiting(companion) == [brief]
    assert companion.ledger(private_scope(UID))["spoken"] == []
    assert run.state.proactive_state.get(private_scope(UID)).pending_spoken == ()
    assert harness.store.note(private_scope(UID), "nloop").data["loop"] == "open"


async def test_a_draft_whose_offer_is_taken_elsewhere_is_not_sent_and_the_rest_is_released(
    mock_context, tmp_path
):
    """发之前向账本认领草稿说到的素材：有一件没获准（别处正在说它，或者过期了），这条不交给传输，只记
    这次尝试；已经认领的那件放开，回到可以说的素材里。"""

    companion = CompanionHarness(tmp_path / "companion", private_scope(UID))
    brief     = await companion.offer(private_scope(UID), "今天的简报")
    paper     = await companion.offer(private_scope(UID), "一篇综述")
    run       = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"今天的简报和一篇综述都到了","offer_refs":[1,2]}',
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )
    assert (await companion.service().claim({"scope": private_scope(UID), "ids": [paper]}))[
        "claimed"
    ] == [paper]
    assert await deliver(mock_context, run.delivery) == []
    record = run.state.proactive_state.get(private_scope(UID))
    assert record.last_attempt_ts == NOW and record.count == 0
    assert run.state.memory_store.get(private_scope(UID)) == []
    assert await _waiting(companion) == [brief], "简报放开了；综述还在别处认领着"
    assert companion.ledger(private_scope(UID))["spoken"] == []
    await settle_chat_background(mock_context, run.model)


async def test_offers_never_leave_their_own_ledger(mock_context, tmp_path):
    companion = CompanionHarness(
        tmp_path / "companion", private_scope(UID), private_scope(88), group_scope(42)
    )
    titles = {
        private_scope(UID): "导师回信了",
        private_scope(88) : "快递到了",
        group_scope(42)   : "组会改期了",
    }
    for scope, title in titles.items():
        await companion.offer(scope, title)

    def drafts(run: Run) -> list[str]:
        return [str(call.messages[1]["content"]) for call in run.model.calls_of("reply")]

    def only(draft: str, scope: str) -> bool:
        return all((title in draft) == (owner == scope) for owner, title in titles.items())

    private = await private_run(
        mock_context,
        tmp_path,
        [_user("我是八十八号", NOW - 50 * HOUR, user_id=88)],
        reply     = SKIP,
        life      = _NoLife(),
        facts     = "",
        user      = 88,
        companion = companion,
    )
    theirs = [draft for draft in drafts(private) if "我是八十八号" in draft]
    mine   = [draft for draft in drafts(private) if "我是八十八号" not in draft]
    assert len(theirs) == len(mine) == 1
    assert only(theirs[0], private_scope(88)) and only(mine[0], private_scope(UID))

    group = await proactive_run(
        mock_context, tmp_path, [_user("晚上吃啥", NOW - 3 * HOUR)], reply=SKIP, companion=companion
    )
    (group_draft,) = [draft for draft in drafts(group) if "群里已经安静了" in draft]
    assert only(group_draft, group_scope(42))


# ---- 起草和投递期间的变化 ---------------------------------------------------------------------


def _friends(tmp_path, *users: int) -> CompanionHarness:
    """这几个人的账本都开着。"""

    return CompanionHarness(tmp_path / "companion", *(private_scope(user) for user in users))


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
        put_history(
            state, private_scope(user), [_user(f"我是{user}号", NOW - 50 * HOUR, user_id=user)]
        )
    return state


async def _change(change: str, context, companion: CompanionHarness, user: int) -> None:
    """``user`` 这边在起草或发送的半路上起的变化：关了账本（账本插件随即告诉聊天）、``/xc 重置``，或者
    发来一句话。"""

    if change == "ledger_off":
        companion.switch(private_scope(user), False)
        await chat_main.ledger_switched({"scope": private_scope(user), "on": False}, context)
    elif change == "reset":
        await chat_main.forget(private_scope(user), context)
    else:
        put_history(
            bound_state(context),
            private_scope(user),
            [_user("刚看到", time.time() + 1, user_id=user)],
        )


@pytest.mark.parametrize("change", ["ledger_off", "reset", "friend_spoke"])
@pytest.mark.parametrize("moment", ["drafting", "previous_send", "awaiting_claim"])
async def test_a_private_message_is_not_handed_to_the_transport_once_things_changed(
    mock_context, tmp_path, monkeypatch, moment, change
):
    """在起草、上一条发送或账本认领期间变更接收条件，确认回滚认领。"""

    companion = _friends(tmp_path, UID, 88)
    letter    = await companion.offer(private_scope(88), "导师回信了")

    async def reply(call: Any) -> str:
        if "我是88号" in call.text and moment == "drafting":
            await _change(change, mock_context, companion, 88)
        if "我是88号" in call.text:
            return '{"decision":"send","text":"导师回信了，还刷到个猫视频","life_ref":1,"offer_refs":[1]}'
        return SEND_DRAFT

    real_claim = companion_main.claim

    async def claim(payload: dict[str, Any], context: Any) -> dict[str, Any]:
        answer = await real_claim(payload, context)
        if payload["scope"] == private_scope(88) and moment == "awaiting_claim":
            await _change(change, mock_context, companion, 88)
        return answer

    monkeypatch.setattr(companion_main, "claim", claim)

    model = ScriptedChatModel(reply=reply)
    state      = _friends_scene(mock_context, tmp_path, model, companion, UID, 88)
    deliveries = await chat_main.scheduled_proactive(mock_context)
    assert [delivery.target.target_id for delivery in deliveries] == [str(UID), "88"]

    on_send = (
        (lambda: _change(change, mock_context, companion, 88))
        if moment == "previous_send"
        else None
    )
    sent = await deliver(mock_context, *deliveries, on_send=on_send)
    assert state.proactive_state.get(private_scope(UID)).count == 1
    record = state.proactive_state.get(private_scope(88))
    book   = companion.ledger(private_scope(88))
    assert book["claims"] == {}
    assert [action.target.user_id for action in sent] == [str(UID)]
    assert record.count == 0 and record.last_attempt_ts == 0
    assert [m for m in state.memory_store.get(private_scope(88)) if m.role == "assistant"] == []
    assert [offer["id"] for offer in book["inbox"]] == [letter]


async def test_a_reset_while_the_message_is_on_the_wire_leaves_the_new_session_empty(
    mock_context, tmp_path
):
    """已经交给传输的消息按它自己的回执结算：``/xc 重置``（``main.forget``）发生在发出之后、回执到达之前，
    回执什么也不写，素材也不报成说过。"""

    companion = CompanionHarness(tmp_path / "companion", private_scope(UID))
    letter    = await companion.offer(private_scope(UID), "导师回信了")
    run       = await private_run(
        mock_context,
        tmp_path,
        reply     = '{"decision":"send","text":"导师回信了哦","offer_refs":[1]}',
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )
    assert await deliver(
        mock_context,
        *run.deliveries,
        on_send=lambda: chat_main.forget(private_scope(UID), mock_context),
    )
    await settle_chat_background(mock_context, run.model)
    assert run.state.memory_store.get(private_scope(UID)) == []
    assert run.state.proactive_state.get(private_scope(UID)) == ProactiveRecord()
    assert [offer["id"] for offer in companion.inbox(private_scope(UID))] == [letter]


def test_a_confirmed_message_holds_the_budget_until_settlement(tmp_path):
    store = ProactiveStateStore()
    store.bind(tmp_path)
    assert store.reserve(private_scope(77), "first", now=NOW, day="d", limit=1)
    restored = ProactiveStateStore()
    restored.bind(tmp_path)
    assert not restored.reserve(private_scope(77), "second", now=NOW + HOUR, day="d", limit=1)
    restored.release(private_scope(77), "first")
    assert restored.reserve(private_scope(77), "second", now=NOW + HOUR, day="d", limit=1)


# ---- 高优素材唤醒 -----------------------------------------------------------------------------


async def test_urgent_wakeup_runs_private_contact_during_busy_slot_and_records_image(
    mock_context, tmp_path, clock
):
    clock.now = NOW + 65.5 * HOUR  # 周一 09:30：小青作息忙，普通私聊不会开口
    pic       = tmp_path / "apod.png"
    pic.write_bytes(b"png")
    companion = CompanionHarness(tmp_path / "companion", private_scope(7))
    await companion.offer(
        private_scope(7),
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
        companion = companion,
    )
    assert run.delivery is None, "普通定时检查在作息忙时不发起私聊"

    # 收到高优唤醒后，即使在作息忙时段也立刻处理，且送达后聊天记录保留图片段
    await chat_main.urgent_offer({"scope": private_scope(7), "offer_id": "x"}, mock_context)
    woken = await chat_main.scheduled_urgent_proactive(mock_context)
    assert len(woken) == 1
    assert await deliver(mock_context, woken[0])
    await settle_chat_background(mock_context, run.model)
    last = run.state.memory_store.get(private_scope(7))[-1]
    assert any(
        part.get("kind") == "image" and part.get("file_path") == str(pic) for part in last.parts
    )


# ---- 起草时她看到的全部材料 -------------------------------------------------------------------


async def test_group_draft_sees_everything_she_has_and_the_line_is_remembered(
    mock_context, tmp_path
):
    history = [
        *[_user(f"第{n}句群聊", NOW - 30 * HOUR + n) for n in range(30)],
        bot_message("昨天分享的歌单", NOW - 26 * HOUR),
        _user("NapCat 删库了", NOW - 5 * HOUR, name="鱼丸"),
        bot_message("APOD 开头…（内容较长，只记下开头）", NOW - 2 * HOUR, source="apod"),
    ]
    moment  = local_datetime(NOW)
    minute  = moment.hour * 60 + moment.minute
    harness = MemoryHarness(tmp_path / "memory")
    harness.store.put_notes(
        group_scope(42),
        [
            Note(
                id          = "ngroup",
                kind        = "group.fact",
                scope       = group_scope(42),
                subject     = group_subject(group_scope(42)),
                text        = "这个群常聊的：QQ 机器人、显卡",
                created_at  = NOW,
                observed_at = NOW,
            )
        ],
    )
    topics = [{"topic": "NapCat 删库", "keywords": ["NapCat"]}]
    harness.store.update_scope(
        group_scope(42), topics=[{**topic, "usage": "normal", "at": NOW} for topic in topics]
    )

    def seed(state: ChatRuntimeState) -> None:
        state.daily_life.save(
            DayRecord(
                day    = day_key(moment),
                events = (
                    DayEvent(
                        minute - 30,
                        "午饭打了糖醋里脊",
                        "排到我正好是最后一份",
                        pursuit  = "食堂的集章卡",
                        progress = "盖到第七格",
                    ),
                    DayEvent(minute + 60, "晚上去社团", "还没发生"),
                ),
            ),
            now=moment,
        )
        state.push_log.append(
            group_scope(42),
            Push(ts=NOW - 2 * HOUR, source="apod", local_id="m9", text="APOD 全文" + "x" * 500),
        )

    life = FakeLife(
        {
            "episode_id": "e7",
            "line"      : "今天 07:44 在B站搜东西，点开了「后路」（听群里在聊「NapCat 删库」才去搜的），评论区有一句：「给AI配刹车」",
            "topics"    : ["QQ机器人"],
        }
    )
    draft = "鱼丸 上次说的 NapCat，我搜到个留后路的 https://b23.tv/x"
    run   = await proactive_run(
        mock_context,
        tmp_path,
        history,
        reply   = '{"decision":"send","text":"' + draft + '","life_ref":1}',
        life    = life,
        harness = harness,
        seed    = seed,
        config  = {"life": {"enable_daily_life": True}},
    )
    assert run.delivery is not None
    assert life.requests[0]["topics"] == topics and life.requests[0]["is_private"] is False
    material = run.draft_material()
    assert "1. 今天 07:44 在B站搜东西" in material and "「给AI配刹车」" in material
    assert "午饭打了糖醋里脊（排到我正好是最后一份）" in material
    assert "晚上去社团" not in material
    assert "食堂的集章卡：盖到第七格" in material
    assert "这个群常聊的：QQ 机器人、显卡" in material
    assert "（apod 推送）APOD 全文xxxx" in material and material.count("只记下开头") == 1
    assert "昨天分享的歌单" in material
    assert "第0句群聊" in material, "最近群聊给到四十条，看得到更早聊过什么"
    await commit(run)
    record = run.state.proactive_state.get(group_scope(42))
    assert record.shared_life_ids == ("e7",)
    assert render_stored_message(run.state.memory_store.get(group_scope(42))[-1]) == draft


_CLOWN = {
    "name" : "熊猫头戴着小丑帽，文字内容是“小丑竟是我自己”",
    "tags" : ["尴尬", "自嘲"],
    "label": "小丑竟是我",
    "usage": "发现自己自作多情时",
}


def _draft_with(meme: str) -> str:
    return f'{{"decision":"send","text":"等了半天快递 是隔壁的","meme":"{meme}"}}'


@pytest.mark.parametrize("chat", [group_scope(42), private_scope(UID)])
async def test_a_proactive_sticker_is_picked_from_shown_candidates_and_remembered(
    mock_context, tmp_path, chat
):
    """主动开口配的表情包从写着画面的候选里点名，按表情包发出；送达后聊天记录看得出画面，这张图记一次使用，
    重复结算不多记，之后几条不再配图。"""

    history   = [_user("今天好累", NOW - 5 * HOUR)]
    companion = CompanionHarness(tmp_path / "companion", chat)
    harness   = MemoryHarness(tmp_path / "memory")
    _remember(harness, UID, "喜欢猫咪")
    run = await proactive_run(
        mock_context,
        tmp_path,
        history,
        scope     = chat,
        reply     = _draft_with("小丑竟是我"),
        life      = FakeLife(SHARE),
        companion = companion,
        harness   = harness,
        seed      = lambda _state: seed_stickers(mock_context, chat, _CLOWN),
    )
    assert "熊猫头戴着小丑帽" in run.model.calls_of("reply")[0].messages[0]["content"]
    assert [segment["type"] for segment in run.delivery.message] == ["text", "emoji"]

    await commit(run)
    await chat_main.settle_delivery(run.delivery.payload, True, [1001], None, mock_context)
    (spoken,) = [m for m in run.state.memory_store.get(chat) if m.role == "assistant"]
    index = json.loads((mock_context.data_dir / "media/library/index.json").read_bytes())
    (entry,) = index["entries"].values()
    sticker = spoken.parts[-1]
    assert {key: sticker[key] for key in ("kind", "media_hash", "marker", "emotion_tags")} == {
        "kind"        : "emoji",
        "media_hash"  : entry["media_hash"],
        "marker"      : entry["marker"],
        "emotion_tags": ["尴尬", "自嘲"],
    }
    assert "熊猫头戴着小丑帽" in render_stored_message(spoken)
    assert entry["usage_count"] == 1 and entry["last_used_ts"] > 0
    media = await offered_media(mock_context, load_runtime(mock_context), run.state, chat_id=chat)
    assert not media


@pytest.mark.parametrize(
    ("meme", "just_sent"), [("尴尬", False), ("小丑", False), ("小丑竟是我", True)]
)
async def test_a_proactive_message_goes_without_a_sticker_when_none_is_named_or_offered(
    mock_context, tmp_path, meme, just_sent
):
    """草稿只写了情绪、名字没写对，或者她刚发过图、这次没摆候选：只发文字。"""

    def seed(state: ChatRuntimeState) -> None:
        (clown,) = seed_stickers(mock_context, group_scope(42), _CLOWN)
        if just_sent:
            state.memory_store.append(
                group_scope(42),
                role  = "assistant",
                name  = "小青",
                parts = ({"kind": "emoji", "media_hash": clown},),
                ts    = NOW - 6 * HOUR,
            )
            put_history(state, group_scope(42), [_user("哈哈", NOW - 5 * HOUR)])

    run = await proactive_run(
        mock_context,
        tmp_path,
        [_user("今天好累", NOW - 7 * HOUR)],
        reply = _draft_with(meme),
        life  = FakeLife(SHARE),
        seed  = seed,
    )
    shown = "小丑竟是我" in run.model.calls_of("reply")[0].messages[0]["content"]
    assert shown is not just_sent
    assert [segment["type"] for segment in run.delivery.message] == ["text"]


async def test_the_same_line_is_not_repeated_even_if_it_went_out_with_a_picture(
    mock_context, tmp_path
):
    """最近说过的同一句话不再主动说一遍；那条带没带图不影响比对。"""

    def seed(state: ChatRuntimeState) -> None:
        picture = {"kind": "emoji", "emotion_tags": ["尴尬"], "description": "熊猫头" * 20}
        state.memory_store.append(
            group_scope(42),
            role  = "assistant",
            name  = "小青",
            parts = ({"kind": "text", "text": "等了半天快递 是隔壁的"}, picture),
            ts    = NOW - 6 * HOUR,
        )
        put_history(state, group_scope(42), [_user("哈哈", NOW - 5 * HOUR)])

    run = await proactive_run(
        mock_context, tmp_path, [], reply=_draft_with(""), life=FakeLife(SHARE), seed=seed
    )
    assert run.model.calls_of("reply") and run.delivery is None


async def test_how_long_a_group_must_be_quiet_drifts_around_the_configured_time(
    mock_context, tmp_path
):
    """群里要安静多久才开口在配置的基准上下浮动：同一天同一个群是同一个数，换个群就不一样；
    差一点没到就不开口，到了就开口。"""

    day    = day_key(local_datetime(NOW))
    needed = proactive.idle_needed(90.0, day, group_scope(42), 0)
    drawn  = {round(proactive.idle_needed(90.0, day, group_scope(n), 0)) for n in range(40, 52)}
    assert needed == proactive.idle_needed(90.0, day, group_scope(42), 0)
    assert len(drawn) > 6 and all(60 <= minutes <= 140 for minutes in drawn)
    for early, spoke in ((2, False), (-2, True)):
        history = [
            _user("昨晚群里聊过的话", NOW - 6 * HOUR),
            bot_message("今天的推送", NOW - (needed - early) * 60, source="apod"),
        ]
        run = await proactive_run(
            mock_context, tmp_path, history, reply=SEND_DRAFT, life=FakeLife(SHARE)
        )
        assert (run.delivery is not None) is spoke


async def test_the_first_word_of_the_day_does_not_land_on_the_same_minute_every_day(
    mock_context, tmp_path, clock
):
    """活跃时段的起点每天比配置的钟点晚一点：同一天同一个会话是同一个数，换一天、换个群就不一样；没到起点
    不开口，到了就开口。原本赶得上的早晨不因为起点晚了变成来不及；她这时在上课也照常开口。"""

    cfg = XiaoQingChatConfig().proactive
    # 固定的一天：周一，起点配置是 09:00。钟点直接按上海时区给，不看别的测试留下的时区设置
    nine = datetime(2027, 1, 18, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    def start(group: int, day: int = 0) -> int:
        """这个群在 ``day`` 天后的那一天从 9 点过几分起可以开口。"""

        opens = nine + timedelta(days=day, minutes=-30)
        return next(
            minute - 30
            for minute in range(120)
            if proactive.within_active_hours(
                cfg, group_scope(group), opens + timedelta(minutes=minute)
            )
        )

    by_group = {start(group) for group in range(40, 60)}
    by_day   = {start(42, day) for day in range(20)}
    assert start(42) == start(42) and len(by_group) > 4 and len(by_day) > 4
    assert all(0 <= minute <= 30 for minute in by_group | by_day)
    late = next(group for group in range(40, 60) if start(group) >= 15)
    # 上一句人话在前一晚 21:02：按配置的起点还在 12 小时以内，到浮动后的起点已经超过了。
    history = [_user("昨晚群里聊过的话", (nine - timedelta(minutes=718)).timestamp())]
    for offset, spoke in ((-2, False), (1, True)):
        clock.now = (nine + timedelta(minutes=start(late) + offset)).timestamp()
        run = await proactive_run(
            mock_context,
            tmp_path,
            history,
            scope = group_scope(late),
            reply = SEND_DRAFT,
            life  = FakeLife(SHARE),
        )
        assert (run.delivery is not None) is spoke


# ---- 群的账本里递来的素材 ---------------------------------------------------------------------


@pytest.mark.parametrize("offered", [True, False])
async def test_a_group_draft_made_with_ledger_material_is_dropped_when_the_ledger_goes_off(
    mock_context, tmp_path, offered
):
    """群里开口本身不看账本；交出之后、发出之前账本关了时，带着账本素材起草的这一稿不交给传输，也不算
    试过；起草材料里没有账本素材的照发。"""

    companion = CompanionHarness(tmp_path / "companion", group_scope(42))
    if offered:
        await companion.offer(group_scope(42), "组会改到周四")
    run = await proactive_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"组会改到周四了","offer_refs":[1]}',
        companion = companion,
    )
    assert run.delivery is not None and ("组会改到周四" in run.draft_material()) is offered
    companion.switch(group_scope(42), False)
    assert bool(await deliver(mock_context, run.delivery)) is not offered
    record = run.state.proactive_state.get(group_scope(42))
    assert record.last_attempt_ts == 0 and record.count == int(not offered)
    await settle_chat_background(mock_context, run.model)


class _ReportDown:
    """账本临时不可用时，结算调用抛出异常，其余调用转给真实账本。"""

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    async def report_outcome(self, payload: dict[str, Any]) -> Any:
        raise RuntimeError("companion is reloading")


async def test_a_spoken_report_that_failed_is_retried_and_the_offer_is_not_drafted_again(
    mock_context, tmp_path, clock
):
    companion = CompanionHarness(tmp_path / "companion", group_scope(42))
    meeting   = await companion.offer(group_scope(42), "组会改到周四")
    run       = await proactive_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"组会改到周四了","offer_refs":[1]}',
        companion = companion,
    )
    working = mock_context.capabilities.companion
    mock_context.capabilities = replace(mock_context.capabilities, companion=_ReportDown(working))
    await commit(run)
    assert [offer["id"] for offer in companion.ledger(group_scope(42))["inbox"]] == [meeting]

    # 账本里它还在收件箱，但这个会话记着已经说过：不再交给起草
    record = run.state.proactive_state.get(group_scope(42))
    assert await proactive.ledger_offers(mock_context, group_scope(42), record) == []

    # 下一次检查补报说过，之后再报也只算一次；窗口还开着，有人说了话也不问、结局还等着
    mock_context.capabilities = replace(mock_context.capabilities, companion=working)
    put_history(run.state, group_scope(42), [_user("收到", clock.now + 60)])
    for _ in range(2):
        clock.advance(20 * 60)
        await chat_main.scheduled_proactive(mock_context)
    book = companion.ledger(group_scope(42))
    assert book["inbox"] == [] and [said["id"] for said in book["spoken"]] == [meeting]
    assert book["outcomes"]["mail_demo"]["reply_needed"] == {
        "spoken"  : 1,
        "engaged" : 0,
        "declined": 0,
    }
    assert run.state.proactive_state.get(group_scope(42)).pending_spoken == ()
