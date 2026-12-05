"""私聊与群聊使用各自账本、配额、聊天记录与真实投递回执。"""

from __future__ import annotations

import itertools
import time
from collections.abc import Sequence
from typing import Any

import pytest

import tests.helpers.app_test_support as _app_support
import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.life.proactive_state import (
    ProactiveRecord,
    ProactiveStateStore,
)
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.runtime_state import (
    ChatRuntimeState,
    bound_state,
)
from plugins.xiaoqing_chat.utils.wall_clock import local_datetime
from plugins.xiaoqing_companion import ledger as companion_ledger
from plugins.xiaoqing_companion import main as companion_main
from plugins.xiaoqing_memory.model import Note
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness, put_history
from tests.helpers.xiaoqing_chat_test_support import (
    HOUR,
    NOW,
    SCENE_IDS,
    Run,
    ScriptedChatModel,
    bot_message,
    commit,
    deliver,
    proactive_run,
    scene,
    settle_chat_background,
)

mock_context        = _fixture_support.mock_context
clock               = _fixture_support.clock
no_swallowed_errors = _fixture_support.no_swallowed_errors
temp_app_root       = _app_support.temp_app_root
# 用例加载发行插件，结束时恢复进程原有的插件模块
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
SKIP       = '{"decision":"skip"}'


def _user(text: str, ts: float, uid: int = UID) -> StoredMessage:
    return StoredMessage(role="user", name="阿梨", ts=ts, user_id=uid, content=text)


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
    companion = companion or CompanionHarness(tmp_path / f"companion{next(SCENE_IDS)}", f"u{user}")
    _remember(harness, user, facts)
    return await proactive_run(
        context,
        tmp_path,
        history,
        scope     = f"u{user}",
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


@pytest.mark.asyncio
async def test_private_sends_shared_discovery_and_records_under_private_key(
    mock_context, tmp_path
) -> None:
    run = await private_run(
        mock_context,
        tmp_path,
        [_user("今天好累", NOW - 5 * HOUR), bot_message("早点休息", NOW - 5 * HOUR + 30)],
        reply = SEND_DRAFT,
        life  = FakeLife(SHARE, SHARE2),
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
    assert len(run.model.calls) == 1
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
            reply = SEND_DRAFT,
            seed  = sent_minutes_ago(minutes),
            **overrides,
        )
        assert ok.delivery is not None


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


# ---- 私聊：账本递来的素材 ----------------------------------------------------------------------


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
    context, tmp_path, *, reply: Any, memory: Any = None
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
    assert run.state.proactive_state.get(f"private:{UID}").pending_spoken == ()
    assert harness.store.note(f"u{UID}", "nloop").data["loop"] == "open"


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


_REVISIONS = itertools.count(1)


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

    group = await proactive_run(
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
@pytest.mark.parametrize("moment", ["drafting", "previous_send", "awaiting_claim"])
async def test_a_private_message_is_not_handed_to_the_transport_once_things_changed(
    mock_context, tmp_path, monkeypatch, moment, change
) -> None:
    """在起草、上一条发送或账本认领期间变更接收条件，确认回滚认领。"""

    companion = _friends(tmp_path, UID, 88)
    letter    = await companion.offer("u88", "导师回信了")

    async def reply(call: Any) -> str:
        if "我是88号" in call.text and moment == "drafting":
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

    model = ScriptedChatModel(reply=reply)
    state      = _friends_scene(mock_context, tmp_path, model, companion, UID, 88)
    deliveries = await chat_main.scheduled_proactive(mock_context)
    assert [delivery.target.target_id for delivery in deliveries] == [UID, 88]

    on_send = (
        (lambda: _change(change, mock_context, companion, 88))
        if moment == "previous_send"
        else None
    )
    sent = await deliver(mock_context, *deliveries, on_send=on_send)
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
        life      = _NoLife(),
        facts     = "",
        companion = companion,
    )
    assert await deliver(
        mock_context, *run.deliveries, on_send=lambda: chat_main.forget(f"u{UID}", mock_context)
    )
    await settle_chat_background(mock_context, run.model)
    assert run.state.memory_store.get(f"u{UID}") == []
    assert run.state.proactive_state.get(f"private:{UID}") == ProactiveRecord()
    assert [offer["id"] for offer in companion.inbox(f"u{UID}")] == [letter]


# ---- 高优素材唤醒 -----------------------------------------------------------------------------


def test_a_confirmed_message_holds_the_budget_until_settlement(tmp_path) -> None:
    store = ProactiveStateStore()
    store.bind(tmp_path)
    assert store.reserve("private:77", "first", now=NOW, day="d", limit=1)
    restored = ProactiveStateStore()
    restored.bind(tmp_path)
    assert not restored.reserve("private:77", "second", now=NOW + HOUR, day="d", limit=1)
    restored.release("private:77", "first")
    assert restored.reserve("private:77", "second", now=NOW + HOUR, day="d", limit=1)


# ---- 定时任务入口：账本开关、作息、活跃时段 -----------------------------------------------------


# ---- 群聊 -------------------------------------------------------------------------------------


# ---- daily_life 探针 --------------------------------------------------------------------------


# ---- 梗图字节二次校验 -------------------------------------------------------------------------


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
