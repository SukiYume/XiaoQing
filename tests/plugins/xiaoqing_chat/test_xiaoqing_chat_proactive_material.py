"""从定时任务验证群聊材料的出处、图片证据及账本送达补报。"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import pytest

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.life import proactive
from plugins.xiaoqing_chat.life.daily_life import DayEvent, DayRecord, day_key
from plugins.xiaoqing_chat.life.push_log import Push
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.runtime_state import ChatRuntimeState
from plugins.xiaoqing_chat.utils.wall_clock import local_datetime
from plugins.xiaoqing_companion import ledger as companion_ledger
from plugins.xiaoqing_memory.model import Note
from plugins.xiaoqing_memory.scopes import group_subject
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness, put_history
from tests.helpers.xiaoqing_chat_test_support import (
    HOUR,
    NOW,
    bot_message,
    commit,
    deliver,
    proactive_run,
    settle_chat_background,
)

mock_context        = _fixture_support.mock_context
clock               = _fixture_support.clock
no_swallowed_errors = _fixture_support.no_swallowed_errors


def _user(text: str, ts: float, name: str = "阿梨") -> StoredMessage:
    return StoredMessage(role="user", name=name, ts=ts, user_id=77, content=text)


# ---- 推送记录 ---------------------------------------------------------------------------------


# ---- 前几次主动说的话 -------------------------------------------------------------------------


# ---- 候选 -------------------------------------------------------------------------------------


class _Life:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows                           = rows
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        return {"version": 1, "share_candidates": self.rows}


# ---- 起草时她看到的全部材料 -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_group_draft_sees_everything_she_has_and_the_line_is_remembered(
    mock_context, tmp_path
) -> None:
    history = [
        *[_user(f"第{n}句群聊", NOW - 30 * HOUR + n) for n in range(30)],
        bot_message("昨天分享的歌单", NOW - 26 * HOUR),
        _user("NapCat 删库了", NOW - 5 * HOUR, "鱼丸"),
        bot_message("APOD 开头…（内容较长，只记下开头）", NOW - 2 * HOUR, source="apod"),
    ]
    moment  = local_datetime(NOW)
    minute  = moment.hour * 60 + moment.minute
    harness = MemoryHarness(tmp_path / "memory")
    harness.store.put_notes(
        "g42",
        [
            Note(
                id          = "ngroup",
                kind        = "group.fact",
                scope       = "g42",
                subject     = group_subject("g42"),
                text        = "这个群常聊的：QQ 机器人、显卡",
                created_at  = NOW,
                observed_at = NOW,
            )
        ],
    )
    topics = [{"topic": "NapCat 删库", "keywords": ["NapCat"]}]
    harness.store.update_scope(
        "g42", topics=[{**topic, "usage": "normal", "at": NOW} for topic in topics]
    )

    def seed(state: ChatRuntimeState) -> None:
        state.daily_life.save(
            DayRecord(
                day    = day_key(moment),
                events = (
                    DayEvent(max(0, minute - 30), "午饭打了糖醋里脊", "排到我正好是最后一份"),
                    DayEvent(min(1439, minute + 60), "晚上去社团", "还没发生"),
                ),
            ),
            now=moment,
        )
        state.push_log.append(
            "g42",
            Push(ts=NOW - 2 * HOUR, source="apod", local_id="m9", text="APOD 全文" + "x" * 500),
        )

    life = _Life(
        [
            {
                "episode_id": "e7",
                "line"      : "今天 07:44 在B站搜东西，点开了「后路」（听群里在聊「NapCat 删库」才去搜的），评论区有一句：「给AI配刹车」",
                "topics"    : ["QQ机器人"],
                "heard_here": True,
            }
        ]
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
    assert "- " in material and "午饭打了糖醋里脊（排到我正好是最后一份）" in material
    assert "晚上去社团" not in material
    assert "这个群常聊的：QQ 机器人、显卡" in material
    assert "（apod 推送）APOD 全文xxxx" in material and material.count("只记下开头") == 1
    assert "昨天分享的歌单" in material
    assert "第0句群聊" in material, "最近群聊给到四十条，看得到更早聊过什么"
    await commit(run)
    record = run.state.proactive_state.get("g42")
    assert record.shared_life_ids == ("e7",)
    assert render_stored_message(run.state.memory_store.get("g42")[-1]) == draft


# ---- 群的账本里递来的素材 ---------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("offered", [True, False])
async def test_a_group_draft_made_with_ledger_material_is_dropped_when_the_ledger_goes_off(
    mock_context, tmp_path, offered
) -> None:
    """群里开口本身不看账本；交出之后、发出之前账本关了时，带着账本素材起草的这一稿不交给传输，也不算
    试过；起草材料里没有账本素材的照发。"""

    companion = CompanionHarness(tmp_path / "companion", "g42")
    if offered:
        await companion.offer("g42", "组会改到周四")
    run = await proactive_run(
        mock_context,
        tmp_path,
        [_user("晚上吃啥", NOW - 3 * HOUR)],
        reply     = '{"decision":"send","text":"组会改到周四了","offer_refs":[1]}',
        companion = companion,
    )
    assert run.delivery is not None and ("组会改到周四" in run.draft_material()) is offered
    companion_ledger.switch(companion.context.data_dir / "ledgers", "g42", False, time.time())
    assert bool(await deliver(mock_context, run.delivery)) is not offered
    record = run.state.proactive_state.get("g42")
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


@pytest.mark.asyncio
async def test_a_spoken_report_that_failed_is_retried_and_the_offer_is_not_drafted_again(
    mock_context, tmp_path, clock
) -> None:
    companion = CompanionHarness(tmp_path / "companion", "g42")
    meeting   = await companion.offer("g42", "组会改到周四")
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
    assert [offer["id"] for offer in companion.ledger("g42")["inbox"]] == [meeting]

    # 账本里它还在收件箱，但这个会话记着已经说过：不再交给起草
    record = run.state.proactive_state.get("g42")
    assert await proactive.ledger_offers(mock_context, "g42", record) == []

    # 下一次检查补报说过，之后再报也只算一次；窗口还开着，有人说了话也不问、结局还等着
    mock_context.capabilities = replace(mock_context.capabilities, companion=working)
    put_history(run.state, "g42", [_user("收到", clock.now + 60)])
    for _ in range(2):
        clock.advance(20 * 60)
        await chat_main.scheduled_proactive(mock_context)
    book = companion.ledger("g42")
    assert book["inbox"] == [] and [said["id"] for said in book["spoken"]] == [meeting]
    assert book["outcomes"]["mail_demo"]["reply_needed"] == {
        "spoken"  : 1,
        "engaged" : 0,
        "declined": 0,
    }
    assert run.state.proactive_state.get("g42").pending_spoken == ()
