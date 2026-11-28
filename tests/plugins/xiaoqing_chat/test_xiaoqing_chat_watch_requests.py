"""朋友发视频给她看（聊天侧）：认链接、只在对她说的话里交给网上生活、记下是谁请的、看完后她自己回去说。

回复准备走真实的 ``prepare_reply_generation``；回话走定时任务的处理函数 ``scheduled_life_followups`` 和真实的
投递回执；agent 的挂钩走 ``answer_with_agent_or_chat``。替身只在边界上：网上生活能力（插件之间的边界）、
agent 能力、模型（剧本模型）和时间。
"""

from __future__ import annotations

import itertools
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import tests.helpers.xiaoqing_chat_test_support as _fixture_support
from plugins.xiaoqing_chat import agent_bridge
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.chat_runtime import load_runtime
from plugins.xiaoqing_chat.handler_context import HandlerContext
from plugins.xiaoqing_chat.life import watch_requests
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.planning.planned_action import PlannedAction
from plugins.xiaoqing_chat.reply_plan import prepare_reply_generation
from plugins.xiaoqing_chat.smalltalk_models import PreparedSmalltalkTurn
from plugins.xiaoqing_chat.store_binding import bound_state
from tests.helpers.settings_snapshot import settings_snapshot
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness
from tests.helpers.xiaoqing_chat_test_support import (
    SCENE_IDS,
    Run,
    ScriptedChatModel,
    commit,
    deliver,
    proactive_model,
    scene,
    scripted_chat_context,
    settle_chat_background,
)

mock_context        = _fixture_support.mock_context
clock               = _fixture_support.clock
no_swallowed_errors = _fixture_support.no_swallowed_errors

LINK      = "https://www.bilibili.com/video/BV1Poyaz8Ep4/"
ASK       = f"你看一下{LINK}这个视频呗"
DRAFT     = '{"decision":"send","text":"看完了！那句说完了去吧，我真的绷不住"}'
SEND_OK   = '{"decision":"send","reason":"自然"}'
LINE      = "你答应看的那个视频看完了：- 今天 14:00 点开看了「大肥鱼」，跳着看了4段"
_REVISION = itertools.count(1)


def test_video_links_are_found_in_text_and_share_cards():
    shared = f"你看一下{LINK}?share_source=qq&p=2&vd_source=abc这个视频呗"
    assert watch_requests.video_links(shared, {}) == [
        "https://www.bilibili.com/video/BV1Poyaz8Ep4/?p=2"
    ]
    assert watch_requests.video_links("https://b23.tv/AbCd123 好看", {}) == [
        "https://b23.tv/AbCd123"
    ]
    assert watch_requests.video_links("BV1Poyaz8Ep4 看看", {}) == ["BV1Poyaz8Ep4"]
    assert watch_requests.video_links(f"{LINK} 就是 BV1Poyaz8Ep4", {}) == [LINK]
    card = {
        "type": "json",
        "data": {
            "data": json.dumps(
                {
                    "meta": {
                        "detail_1": {
                            "desc"    : "大肥鱼",
                            "qqdocurl": "https://b23.tv/XyZ987?share_medium=android",
                        }
                    }
                }
            )
        },
    }
    assert watch_requests.video_links("", {"message": [card]}) == ["https://b23.tv/XyZ987"]
    assert watch_requests.video_links("今天好冷 bvid", {"message": "[CQ:json,data=x]"}) == []


class Life:
    """记录请求的假网上生活：发来链接时登记成 ``w1``；``told`` 是她这一轮当场说了的请求。"""

    def __init__(self) -> None:
        self.told: list[str]                = []
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        watch = {"id": "w1", "status": "now"} if payload.get("video_links") else None
        return {"version": 1, "life_lines": "（网上生活）", "watch": watch, "watch_told": self.told}


def _reply_context(tmp_path: Path, life: Life) -> SimpleNamespace:
    config = {"bot_name": "小青", "plugins": {"xiaoqing_chat": {"life": {}}}}
    (tmp_path / "plugin").mkdir(exist_ok=True)
    revision = next(_REVISION)
    return SimpleNamespace(
        capabilities=SimpleNamespace(life_context=life),
        plugin_dir = tmp_path / "plugin",
        data_dir   = tmp_path / "data",
        request_id = "req-1",
        get_settings_snapshot=lambda: settings_snapshot(config=config, revision=revision),
    )


async def _reply(context: Any, text: str, *, forced: bool, private: bool = False) -> None:
    event = {"user_id": 7, "sender": {"card": "阿梨"}, **({} if private else {"group_id": 1})}
    await prepare_reply_generation(
        text    = text,
        event   = event,
        context = context,
        runtime = load_runtime(context),
        state   = bound_state(context),
        forced  = forced,
        action=PlannedAction(think_level=1, reasoning=""),
        plan_reasoning = "",
        bot_name       = "小青",
        secrets        = {"model": "m"},
        turn_note      = "",
        state_text     = "",
        is_brain_chat  = False,
    )


@pytest.mark.asyncio
async def test_links_go_to_life_only_when_said_to_her_and_the_asker_is_remembered(tmp_path):
    life    = Life()
    context = _reply_context(tmp_path, life)
    # 群里没叫她：链接不交过去，也不登记谁请的。
    await _reply(context, ASK, forced=False)
    assert "video_links" not in life.requests[-1]
    assert await watch_requests.pending_ids(context, "g1") == []
    # 叫了她：链接交过去，说好看完会回来说；网上生活给回的请求编号记在这个会话、这个人名下。
    await _reply(context, ASK, forced=True)
    request = life.requests[-1]
    assert request["video_links"] == [LINK] and request["followup"] is True
    # 请求里没有请她看的人是谁、在哪个群
    assert {"user_id", "group_id", "sender"}.isdisjoint(request) and 7 not in request.values()
    assert await watch_requests.pending_ids(context, "g1") == ["w1"]
    # 之后这个会话的每一轮都带上还没说完的请求编号；她当场说了的，这个会话标成已答（编号还在，
    # 这一轮回复被拦下重写时还要用），下一次取回话时直接回执。
    life.told = ["w1"]
    await _reply(context, "那个视频你看完了吗", forced=False)
    assert life.requests[-1]["watch_ids"] == ["w1"]
    assert await watch_requests.pending_ids(context, "g1") == ["w1"]
    # 私聊里任何一句都算对她说。
    life.told = []
    await _reply(context, LINK, forced=False, private=True)
    assert life.requests[-1]["video_links"] == [LINK]
    assert await watch_requests.pending_ids(context, "u7") == ["w1"]


class FollowupLife:
    """网上生活的回话一侧：取回话时给出 ``rows``，回执记在 ``told``。"""

    def __init__(self, *rows: dict[str, str]) -> None:
        self.rows                           = list(rows)
        self.told: list[list[str]]          = []
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        if payload["mode"] == "followups":
            return {"version": 1, "followups": self.rows} if self.rows else None
        if payload["mode"] == "told":
            self.told.append(list(payload["told_ids"]))
            return {"version": 1, "told": payload["told_ids"]}
        return None


async def _followups(
    context, tmp_path, life, model: ScriptedChatModel, *people: dict[str, Any]
) -> Run:
    harness = MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    state = scene(context, tmp_path, model, life=life, memory=harness.service(""))
    for person in people:
        await watch_requests.remember(context, "w1", person)
    deliveries = await chat_main.scheduled_life_followups(context)
    return Run(deliveries, model, state, life, context)


GROUP_ASKER = {"group_id": 42, "user_id": 7, "sender": {"card": "阿梨"}}


@pytest.mark.asyncio
async def test_finished_watch_is_told_to_the_asker_in_her_voice_and_acknowledged(
    mock_context, tmp_path
):
    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context, tmp_path, life, proactive_model(reply=DRAFT, checker=SEND_OK), GROUP_ASKER
    )
    delivery = run.delivery
    assert delivery.target.kind == "group" and delivery.target.target_id == 42
    assert delivery.message[0] == {"type": "at", "data": {"qq": "7"}}
    assert delivery.message[1]["data"]["text"] == " 看完了！那句说完了去吧，我真的绷不住"
    # 起草时看到的是网上生活给的回话材料，称呼是请她看的那个人。
    draft_call = run.model.calls_of("reply")[0]
    assert LINE in draft_call.messages[1]["content"] and "阿梨" in draft_call.messages[0]["content"]
    assert life.told == []  # 投递确认前不回执
    await commit(run)
    assert life.told == [["w1"]]
    assert await watch_requests.pending_ids(mock_context, "g42") == []
    spoken = run.state.memory_store.get("g42")[-1]
    assert spoken.role == "assistant" and "绷不住" in render_stored_message(spoken)


@pytest.mark.asyncio
async def test_a_video_two_friends_asked_for_is_acknowledged_once_both_are_told(
    mock_context, tmp_path
):
    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context,
        tmp_path,
        life,
        proactive_model(reply=DRAFT, checker=SEND_OK),
        GROUP_ASKER,
        {"user_id": 8, "sender": {"nickname": "阿禾"}},
    )
    group, private = run.deliveries
    assert group.target.kind == "group" and private.target.kind == "private"
    # 先说到的那个不回执：另一个人还在等，网上生活过一阵会再交回这条
    await deliver(run.context, group)
    await settle_chat_background(run.context, run.model)
    assert life.told == []
    await deliver(run.context, private)
    await settle_chat_background(run.context, run.model)
    assert life.told == [["w1"]]


@pytest.mark.asyncio
async def test_a_reply_drafted_across_a_reset_is_not_sent_into_the_new_session(
    mock_context, tmp_path
):
    """起草回话时这个会话被 ``/xc 重置``：交出的这条在交给传输之前被拦下，新会话的聊天记录里没有它，
    也不回执。"""

    async def reset_then_draft(_call: Any) -> str:
        await chat_main.forget("g42", mock_context)
        return DRAFT

    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context,
        tmp_path,
        life,
        proactive_model(reply=reset_then_draft, checker=SEND_OK),
        GROUP_ASKER,
    )
    assert run.delivery is not None
    assert await deliver(mock_context, run.delivery) == []
    assert life.told == [] and run.state.memory_store.get("g42") == []
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["reset", "answered"])
@pytest.mark.parametrize("moment", ["drafting_another", "handed_over"])
async def test_a_video_reply_goes_only_to_people_still_waiting_for_it(
    mock_context, tmp_path, moment, change
):
    """同一个视频两个人请她看：群里的阿梨和私聊的阿禾。批次开头读一次名单，再逐人起草；给阿梨起草时、或者
    两条都交出之后，阿禾 ``/xc 重置``（他的待看请求随之删掉），或者当场问起、她已经答了：阿禾这条不再起草，
    或者不交给传输，他的会话里没有这句旧回话；阿梨的照常送到。"""

    async def change_aho() -> None:
        if change == "reset":
            await chat_main.forget("u8", mock_context)
        else:
            await watch_requests.mark_answered(mock_context, ["w1"], "u8")

    async def reply(call: Any) -> str:
        if "阿梨" in call.messages[0]["content"] and moment == "drafting_another":
            await change_aho()
        return DRAFT

    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context,
        tmp_path,
        life,
        proactive_model(reply=reply, checker=SEND_OK),
        GROUP_ASKER,
        {"user_id": 8, "sender": {"nickname": "阿禾"}},
    )
    if moment == "handed_over":
        assert len(run.deliveries) == 2
        await change_aho()
    sent = await deliver(mock_context, *run.deliveries)
    assert [action["params"].get("group_id") for action in sent] == [42]
    assert [m for m in run.state.memory_store.get("u8") if m.role == "assistant"] == []
    drafted_for_aho = [c for c in run.model.calls_of("reply") if "阿禾" in c.messages[0]["content"]]
    assert len(drafted_for_aho) == (0 if moment == "drafting_another" else 1)
    await settle_chat_background(mock_context, run.model)


@pytest.mark.asyncio
async def test_already_answered_or_unknown_requests_are_acknowledged_without_a_message(
    mock_context, tmp_path
):
    life    = FollowupLife({"id": "w1", "line": LINE})
    harness = MemoryHarness(tmp_path / "memory")
    scene(mock_context, tmp_path, proactive_model(), life=life, memory=harness.service(""))
    await watch_requests.remember(mock_context, "w1", GROUP_ASKER)
    await watch_requests.mark_answered(mock_context, ["w1"], "g42")
    assert await chat_main.scheduled_life_followups(mock_context) == []
    assert life.told == [["w1"]]
    # 记不得是谁请的（比如过了三天）：同样回执，不再给。
    assert await chat_main.scheduled_life_followups(mock_context) == []
    assert life.told == [["w1"], ["w1"]]


@pytest.mark.asyncio
async def test_followups_wait_while_she_sleeps(mock_context, tmp_path, clock):
    life    = FollowupLife({"id": "w1", "line": LINE})
    harness = MemoryHarness(tmp_path / "memory")
    scene(mock_context, tmp_path, proactive_model(), life=life, memory=harness.service(""))
    clock.advance(11 * 3600)  # 周六凌晨 3 点：人设卡作息里她在睡觉
    assert await chat_main.scheduled_life_followups(mock_context) == []
    assert life.requests == []  # 睡着时不去取：取一次就记一次交付


@pytest.mark.asyncio
async def test_a_shared_video_stays_with_her_own_life_instead_of_the_agent(mock_context):
    agent = SimpleNamespace(handle_turn=AsyncMock())
    probe = SimpleNamespace(turn_context=AsyncMock(return_value={"online_life": True}))
    scripted_chat_context(mock_context, ScriptedChatModel())
    mock_context.capabilities = replace(
        mock_context.capabilities, agent_turn=agent, life_context=probe
    )
    event    = {"post_type": "message", "group_id": 67890, "user_id": 1, "message": []}
    hctx     = HandlerContext.from_event(event, mock_context)
    prepared = PreparedSmalltalkTurn(
        text              = ASK,
        mentioned         = True,
        is_private        = False,
        forced            = True,
        force_reason      = "mentioned",
        brain_chat_active = False,
        mood_text         = "",
    )
    chatted: list[Any] = []

    async def chat(deciding):
        chatted.append(deciding)
        return []

    await agent_bridge.answer_with_agent_or_chat(prepared, event, mock_context, hctx, chat)
    assert chatted == [None]
    agent.handle_turn.assert_not_awaited()
    # 网上生活不在（探针失败）时照常交给 agent 判断。
    probe.turn_context = AsyncMock(side_effect=RuntimeError("boom"))
    agent.handle_turn = AsyncMock(return_value=None)
    await agent_bridge.answer_with_agent_or_chat(prepared, event, mock_context, hctx, chat)
    agent.handle_turn.assert_awaited()
