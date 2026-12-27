"""朋友发视频给她看（聊天侧）：认链接、只在对她说的话里交给网上生活、记下是谁请的、看完后她自己回去说。

回复准备走真实的 ``prepare_reply_generation``；回话走定时任务的处理函数 ``scheduled_life_followups`` 和真实的
投递回执；agent 的挂钩走 ``answer_with_agent_or_chat``。替身只在边界上：网上生活能力（插件之间的边界）、
agent 能力、模型（剧本模型）和时间。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.sdk.address import owner_context
from core.sdk.interfaces import PluginCapabilities
from plugins.xiaoqing_chat import agent_bridge
from plugins.xiaoqing_chat import main as chat_main
from plugins.xiaoqing_chat.chat_event import event_chat_id
from plugins.xiaoqing_chat.chat_runtime import HandlerContext, load_runtime
from plugins.xiaoqing_chat.life import watch_requests
from plugins.xiaoqing_chat.message_parts import render_stored_message
from plugins.xiaoqing_chat.reply_payload import SmalltalkTurn
from plugins.xiaoqing_chat.reply_plan import prepare_reply_generation
from plugins.xiaoqing_chat.runtime_state import bound_state
from plugins.xiaoqing_chat.store_base import reset_generation
from tests.helpers import group_scope, private_scope
from tests.helpers.app_test_support import deliver_schedule, identity_service, schedule_delivery_app
from tests.helpers.settings_snapshot import settings_snapshot
from tests.helpers.xiaoqing_chat_test_support import (
    SCENE_IDS,
    MemoryHarness,
    Run,
    ScriptedChatModel,
    commit,
    deliver,
    scene,
    scripted_chat_context,
    settle_chat_background,
)

pytestmark = pytest.mark.usefixtures("clock", "no_swallowed_errors")

LINK  = "https://www.bilibili.com/video/BV1Poyaz8Ep4/"
ASK   = f"你看一下{LINK}这个视频呗"
DRAFT = '{"decision":"send","text":"看完了！那句说完了去吧，我真的绷不住"}'
LINE  = "你答应看的那个视频看完了：- 今天 14:00 点开看了「大肥鱼」，跳着看了4段"


class Life:
    """记录请求的假网上生活：发来链接时登记成 ``w1``；``told`` 是她这一轮当场说了的请求。"""

    def __init__(self) -> None:
        self.told: list[str]                = []
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        watch = {"id": "w1", "status": "now"} if payload.get("video_links") else None
        return {"life_lines": "（网上生活）", "watch": watch, "watch_told": self.told}


def _reply_context(tmp_path: Path, life: Life) -> SimpleNamespace:
    config = {"bot_name": "小青", "plugins": {"xiaoqing_chat": {"life": {}}}}
    (tmp_path / "plugin").mkdir(exist_ok=True)
    revision = next(SCENE_IDS)
    return SimpleNamespace(
        capabilities=PluginCapabilities(life_context=life),
        plugin_dir = tmp_path / "plugin",
        data_dir   = tmp_path / "data",
        request_id = "req-1",
        get_settings_snapshot=lambda: settings_snapshot(config=config, revision=revision),
    )


def _turn(context: Any, event: dict, text: str, *, forced: bool) -> SmalltalkTurn:
    return SmalltalkTurn(
        hctx=HandlerContext(
            chat_id  = event_chat_id(event),
            runtime  = load_runtime(context),
            state    = bound_state(context),
            secrets  = {"model": "m"},
            data_dir = context.data_dir,
            bot_name = "小青",
            context  = context,
        ),
        event        = event,
        text         = text,
        forced       = forced,
        force_reason = "mentioned" if forced else "",
        mood_text    = "",
        started_at   = 0.0,
    )


async def _reply(context: Any, text: str, *, forced: bool, private: bool = False) -> None:
    event = {"user_id": 7, "sender": {"name": "阿梨"}, **({} if private else {"group_id": 1})}
    await prepare_reply_generation(_turn(context, event, text, forced=forced))


async def test_links_go_to_life_only_when_said_to_her_and_the_asker_is_remembered(tmp_path):
    life    = Life()
    context = _reply_context(tmp_path, life)
    # 群里没叫她：链接不交过去，也不登记谁请的。
    await _reply(context, ASK, forced=False)
    assert "video_links" not in life.requests[-1]
    assert await watch_requests.pending_ids(context, group_scope(1)) == []
    # 叫了她：链接交过去，说好看完会回来说；网上生活给回的请求编号记在这个会话、这个人名下。
    await _reply(context, ASK, forced=True)
    request = life.requests[-1]
    assert request["video_links"] == [LINK] and request["followup"] is True
    # 请求里没有请她看的人是谁、在哪个群
    assert {"user_id", "group_id", "sender"}.isdisjoint(request) and 7 not in request.values()
    assert await watch_requests.pending_ids(context, group_scope(1)) == ["w1"]
    # 起草回复期间保留等待者，收到送达回执时结算。
    life.told = ["w1"]
    await _reply(context, "那个视频你看完了吗", forced=False)
    assert life.requests[-1]["watch_ids"] == ["w1"]
    assert await watch_requests.waiting_for(context, "w1", group_scope(1))
    assert await watch_requests.pending_ids(context, group_scope(1)) == ["w1"]
    # 私聊里任何一句都算对她说。
    life.told = []
    await _reply(context, LINK, forced=False, private=True)
    assert life.requests[-1]["video_links"] == [LINK]
    assert await watch_requests.pending_ids(context, private_scope(7)) == ["w1"]


class FollowupLife:
    """网上生活的回话一侧：取回话时给出 ``rows``，回执记在 ``told``。"""

    def __init__(self, *rows: dict[str, str]) -> None:
        self.rows                           = list(rows)
        self.told: list[list[str]]          = []
        self.requests: list[dict[str, Any]] = []

    async def turn_context(self, payload: dict[str, Any]) -> Any:
        self.requests.append(payload)
        if payload["mode"] == "followups":
            return {"followups": self.rows} if self.rows else None
        if payload["mode"] == "told":
            self.told.append(list(payload["told_ids"]))
            return {"told": payload["told_ids"]}
        return None


async def _followups(
    context, tmp_path, life, model: ScriptedChatModel, *people: dict[str, Any]
) -> Run:
    harness = MemoryHarness(tmp_path / f"memory{next(SCENE_IDS)}")
    state = scene(context, tmp_path, model, life=life, memory=harness.service(""))
    for person in people:
        await watch_requests.remember(context, "w1", person, None)
    deliveries = await chat_main.scheduled_life_followups(context)
    return Run(deliveries, model, state, life, context)


GROUP_ASKER = {"group_id": 42, "user_id": 7, "sender": {"name": "阿梨"}}


async def test_finished_watch_is_told_to_the_asker_in_her_voice_and_acknowledged(
    mock_context, tmp_path
):
    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context, tmp_path, life, ScriptedChatModel(reply=DRAFT), GROUP_ASKER
    )
    delivery = run.delivery
    assert delivery.target.kind == "group" and delivery.target.target_id == "42"
    assert delivery.message[0] == {"type": "mention", "data": {"user_id": "7"}}
    assert delivery.message[1]["data"]["text"] == " 看完了！那句说完了去吧，我真的绷不住"
    # 起草时看到的是网上生活给的回话材料，称呼是请她看的那个人。
    draft_call = run.model.calls_of("reply")[0]
    assert LINE in draft_call.messages[1]["content"] and "阿梨" in draft_call.messages[0]["content"]
    assert life.told == []  # 投递确认前不回执
    await commit(run)
    assert life.told == [["w1"]]
    assert await watch_requests.pending_ids(mock_context, group_scope(42)) == []
    spoken = run.state.memory_store.get(group_scope(42))[-1]
    assert spoken.role == "assistant" and "绷不住" in render_stored_message(spoken)


async def test_a_video_two_friends_asked_for_is_acknowledged_once_both_are_told(
    mock_context, tmp_path
):
    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context,
        tmp_path,
        life,
        ScriptedChatModel(reply=DRAFT),
        GROUP_ASKER,
        {"user_id": 8, "sender": {"name": "阿禾"}},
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


async def test_a_reply_drafted_across_a_reset_is_not_sent_into_the_new_session(
    mock_context, tmp_path
):
    """起草回话时这个会话被 ``/xc 重置``：交出的这条在交给传输之前被拦下，新会话的聊天记录里没有它，
    也不回执。"""

    async def reset_then_draft(_call: Any) -> str:
        await chat_main.forget(group_scope(42), mock_context)
        return DRAFT

    life = FollowupLife({"id": "w1", "line": LINE})
    run  = await _followups(
        mock_context, tmp_path, life, ScriptedChatModel(reply=reset_then_draft), GROUP_ASKER
    )
    assert run.delivery is not None
    assert await deliver(mock_context, run.delivery) == []
    assert life.told == [] and run.state.memory_store.get(group_scope(42)) == []
    await settle_chat_background(mock_context, run.model)


async def test_followups_wait_while_she_sleeps(mock_context, tmp_path, clock):
    life    = FollowupLife({"id": "w1", "line": LINE})
    harness = MemoryHarness(tmp_path / "memory")
    scene(mock_context, tmp_path, ScriptedChatModel(), life=life, memory=harness.service(""))
    clock.advance(11 * 3600)  # 周六凌晨 3 点：人设卡作息里她在睡觉
    assert await chat_main.scheduled_life_followups(mock_context) == []
    assert life.requests == []  # 睡着时不去取：取一次就记一次交付


async def test_a_shared_video_stays_with_her_own_life_instead_of_the_agent(mock_context):
    agent = SimpleNamespace(handle_turn=AsyncMock())
    probe = SimpleNamespace(turn_context=AsyncMock(return_value={"online_life": True}))
    scripted_chat_context(mock_context, ScriptedChatModel())
    mock_context.capabilities = replace(
        mock_context.capabilities,
        services     = {"agent.handle_turn": agent.handle_turn},
        life_context = probe,
    )
    event = {"post_type": "message", "group_id": 67890, "user_id": 1, "message": []}
    turn = _turn(mock_context, event, ASK, forced=True)
    chatted: list[Any] = []

    async def chat(deciding):
        chatted.append(deciding)
        return []

    await agent_bridge.answer_with_agent_or_chat(turn, chat)
    assert chatted == [None]
    agent.handle_turn.assert_not_awaited()
    # 网上生活不在（探针失败）时照常交给 agent 判断。
    probe.turn_context = AsyncMock(side_effect=RuntimeError("boom"))
    agent.handle_turn.return_value = None
    await agent_bridge.answer_with_agent_or_chat(turn, chat)
    agent.handle_turn.assert_awaited()


async def test_queued_watch_registration_cannot_repopulate_a_reset_chat(mock_context):
    # 登记排在进程级的锁后面：持锁时重置会话，才能确定重置发生在登记之前。
    async with watch_requests._LOCK:
        pending = asyncio.create_task(watch_requests.remember(mock_context, "old", GROUP_ASKER, ""))
        await asyncio.sleep(0)
        reset_generation(mock_context.data_dir, group_scope(42))
    await pending
    assert await watch_requests.pending_ids(mock_context, group_scope(42)) == []


@pytest.mark.parametrize("unlink", ["before_draft", "after_draft", "confirm", None])
async def test_watch_replies_require_the_original_requester(
    mock_context, tmp_path, monkeypatch, unlink
):
    model = ScriptedChatModel(reply=DRAFT)
    life = FollowupLife({"id": "w1", "line": LINE})
    scene(
        mock_context,
        tmp_path,
        model,
        life   = life,
        memory = MemoryHarness(tmp_path / "memory").service(""),
    )
    send = AsyncMock(return_value=True)
    app = schedule_delivery_app(chat_main, mock_context, send)
    identity = app.identity_service = identity_service(path=tmp_path / "identity.sqlite3")
    _, code = identity.registry.command("qq:7", "link", "", {}, None)
    identity.registry.command("tg:42", "link", code, {}, None)
    detach = partial(identity.registry.command, "tg:42", "unlink", "", {}, None)
    with owner_context(identity.resolve):
        await watch_requests.remember(
            mock_context, "w1", {"channel_id": "tg", "user_id": "42"}, None
        )
        if unlink == "before_draft":
            detach()
        items = await chat_main.scheduled_life_followups(mock_context)
        assert bool(items) == (unlink != "before_draft")
        if unlink == "after_draft":
            detach()
        if unlink == "confirm":
            confirm = chat_main.confirm_delivery

            async def revoke(*args, **kwargs):
                result = await confirm(*args, **kwargs)
                detach()
                return result

            # 解绑发生在聊天插件确认之后、Core 发送之前。
            monkeypatch.setattr(chat_main, "confirm_delivery", revoke)
        await deliver_schedule(
            app,
            "xiaoqing_chat",
            items,
            identity.issue(kind="scheduled_system", schedule_delivery="reply"),
        )
    if unlink is None:
        (action,) = send.await_args.args
        assert (action.channel_id, action.target.user_id) == ("tg", "42")
        await settle_chat_background(mock_context, model)
    else:
        send.assert_not_awaited()
    assert life.told == [["w1"]]
    assert await watch_requests.pending_ids(mock_context, private_scope(7)) == []
