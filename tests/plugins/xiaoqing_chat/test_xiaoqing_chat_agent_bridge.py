"""xiaoqing_chat → xiaoqing_agent 的挂钩：只在 agent 接手时改变本轮，否则完全保持原聊天流程。

聊天插件用的是真实的运行时状态、门控、生成和投递代码；agent 是另一个插件，经
``agent.handle_turn`` 这条插件间的边界接入，测试里用替身；模型用剧本模型。
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from core.sdk.delivery import DeliverySegments
from core.sdk.message import PluginRequest
from plugins.xiaoqing_chat import agent_bridge, handlers
from plugins.xiaoqing_chat.chat_event import event_chat_id
from plugins.xiaoqing_chat.chat_runtime import HandlerContext
from plugins.xiaoqing_chat.generation_limiter import GenerationLimitExceeded
from plugins.xiaoqing_chat.media.sources import figures_inbox_dir
from plugins.xiaoqing_chat.reply_payload import PreparedSmalltalkTurn
from plugins.xiaoqing_chat.runtime_state import get_state
from plugins.xiaoqing_memory.model import Note
from tests.helpers import group_scope
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.xiaoqing_chat_memory_test_support import MemoryHarness
from tests.helpers.xiaoqing_chat_test_support import (
    ScriptedChatModel,
    ack_reply_delivery,
    chat_message_event,
    scripted_chat_context,
)

CHAT_ID = group_scope(67890)


def _prepared(
    *, forced: bool = True, is_private: bool = False, text: str = "小青，帮我画个 sin 图"
) -> PreparedSmalltalkTurn:
    return PreparedSmalltalkTurn(
        text              = text,
        mentioned         = forced,
        is_private        = is_private,
        forced            = forced,
        force_reason      = "mentioned" if forced else "",
        brain_chat_active = False,
        mood_text         = "",
    )


def _event() -> dict:
    return {
        "post_type"   : "message",
        "message_type": "group",
        "user_id"     : 12345,
        "group_id"    : 67890,
        "message_id"  : 99,
        "sender"      : {"user_id": 12345, "name": "主人"},
        "message"     : [
            {"type": "text", "data": {"text": "小青，帮我画个 sin 图"}},
            {"type": "image", "data": {"file": "abc.image", "url": "https://img.example/a.png"}},
            {"type": "image", "data": {"file": "local.png"}},
        ],
    }


async def _delegate(prepared, event, context, hctx):
    """走生产入口：agent 接手时返回本轮回复，否则是聊天那一路的结果（这里不生成，为 None）。"""

    async def no_chat(_deciding):
        return None

    return await agent_bridge.answer_with_agent_or_chat(prepared, event, context, hctx, no_chat)


def _seed_history(*, earlier: bool = True) -> None:
    """聊天记录：一条群友的话、她的回复、再加上此刻这条用户消息（已经记进聊天记录）。"""

    store = get_state().memory_store
    if earlier:
        store.append(
            CHAT_ID,
            role       = "user",
            name       = "甲",
            user_id    = 1,
            message_id = 97,
            local_id   = "m97",
            content    = "早",
            ts         = 1.0,
        )
        store.append(CHAT_ID, role="assistant", name="小青", local_id="m98", content="早呀", ts=2.0)
    store.append(
        CHAT_ID,
        role       = "user",
        name       = "主人",
        user_id    = 12345,
        message_id = 99,
        local_id   = "m99",
        content    = "当前",
        ts         = 3.0,
    )


def _hctx(context, agent, *config, seed: bool = True, model=None, **capabilities):
    """聊天插件的真实上下文：模型是剧本模型，agent 是替身（插件之间的边界）。"""

    model = model or ScriptedChatModel()
    scripted_chat_context(context, model, *config)
    context.capabilities = replace(
        context.capabilities,
        is_bot_admin = True,
        services     = {
            f"agent.{method}": getattr(agent, method)
            for method in ("handle_turn", "schedules", "report_delivery")
            if hasattr(agent, method)
        },
        **capabilities,
    )
    hctx = HandlerContext.from_event(_event(), context)
    if seed:
        _seed_history()
    return hctx


def _handled(text: str, task_id: str = "a1b2c3", **extra):
    return {
        "handled"   : True,
        "segments"  : [{"type": "text", "data": {"text": text}}],
        "reply_text": text,
        "task_id"   : task_id,
        **extra,
    }


def _bot_replies() -> list:
    """聊天记录里小青说过的话。"""

    return [m for m in get_state().memory_store.get(CHAT_ID) if m.role == "assistant"]


async def _chat_slot_is_free(chat_id: str = CHAT_ID, user_id: object = 12345) -> bool:
    """同会话的生成名额空着、也没有还没结算的回复在占用。"""

    try:
        async with asyncio.timeout(1):
            async with get_state().generation_limiter.admit(
                chat_id                    = chat_id,
                user_id                    = str(user_id),
                max_global                 = 0,
                max_per_chat               = 1,
                max_per_user               = 0,
                max_calls_per_user_per_day = 0,
            ):
                return True
    except GenerationLimitExceeded:
        return False


async def test_handled_turn_returns_agent_reply_and_records_both_sides(mock_context, tmp_path):
    agent = SimpleNamespace(handle_turn=AsyncMock(return_value=_handled("画好了")))
    # 近况来自统一记忆里的自我记录；回复送达后的生活记录抽取要调模型，剧本里答空。
    hctx = _hctx(
        mock_context,
        agent,
        {"life": {"enable_self_timeline": True}},
        model=ScriptedChatModel(reasoning="{}"),
        memory=MemoryHarness(tmp_path).service(CHAT_ID),
    )
    now = time.time()
    MemoryHarness(tmp_path).store.put_notes(
        CHAT_ID,
        [
            Note(
                id          = "n1",
                kind        = "self.promise",
                scope       = CHAT_ID,
                subject     = "self",
                text        = "弄完图告诉你",
                origin      = "self",
                created_at  = now,
                observed_at = now,
                expires_at  = now + 6 * 3600,
            )
        ],
    )

    result = await _delegate(_prepared(), _event(), mock_context, hctx)

    assert result == [{"type": "text", "data": {"text": "画好了"}}]
    assert isinstance(result, DeliverySegments)
    turn = agent.handle_turn.await_args.args[0]
    assert turn["text"] == "小青，帮我画个 sin 图"
    assert turn["sender_name"] == "主人" and turn["bot_name"] == "小青"
    assert turn["images"] == ["https://img.example/a.png"]
    assert turn["history"] == [
        {"role": "user", "name": "甲", "user_id": 1, "text": "早", "ts": 1.0},
        {"role": "assistant", "name": "小青", "user_id": None, "text": "早呀", "ts": 2.0},
    ]
    # 人设只在聊天插件里配置，随每轮交给 agent，agent 的回复和平时聊天是同一个人。
    # agent 拿人物事实和〔办事〕各节，闲聊示例留在聊天这边。
    card = hctx.runtime.cfg.personality.card
    assert turn["persona"] == card.for_agent("小青")
    assert turn["persona"].startswith("你的名字是小青。")
    # 近况每轮不同，单独交：人设卡在一个办事会话里保持不变。
    assert "弄完图告诉你" in turn["recent_self"] and "弄完图告诉你" not in turn["persona"]

    # 这句请求记进聊天记录（已有的那条，不重复）、行动历史记下 agent 接手；
    # 回复确认发出后才记成小青的发言。
    assert [m.content for m in get_state().memory_store.get(CHAT_ID)].count("当前") == 1
    assert _bot_replies()[-1].content == "早呀"
    await result.delivery_receipt.record(True)
    reply = _bot_replies()[-1]
    assert (reply.source_plugin, reply.content) == ("xiaoqing_agent", "画好了")


@pytest.mark.parametrize(("delivered", "recorded"), [(True, True), (False, False), (None, True)])
async def test_reply_receipt_reports_the_delivery_back_to_the_agent(
    mock_context, delivered, recorded
):
    agent = SimpleNamespace(
        handle_turn=AsyncMock(return_value=_handled("画好了")),
        report_delivery=AsyncMock(side_effect=RuntimeError("agent unloaded")),
    )
    hctx   = _hctx(mock_context, agent)
    result = await _delegate(_prepared(), _event(), mock_context, hctx)

    # 回报失败（比如 agent 刚被卸载）不影响聊天侧的收尾。
    await result.delivery_receipt.record(delivered)
    agent.report_delivery.assert_awaited_once_with({"task_id": "a1b2c3", "delivered": delivered})
    assert any(m.source_plugin == "xiaoqing_agent" for m in _bot_replies()) is recorded


async def test_wait_boundary_delivers_once_and_followup_uses_the_finished_task(
    mock_context, tmp_path
):
    from plugins.xiaoqing_agent import main as agent_main
    from tests.helpers.xiaoqing_agent_test_support import agent_context as make_agent_context
    from tests.helpers.xiaoqing_agent_test_support import ai_response, sent_texts, tool_call

    release = asyncio.Event()

    async def finish(_route, _messages, _kwargs):
        await release.wait()
        return ai_response("", [tool_call("final_answer", {"text": "记好了，98，走的支付宝"})])

    agent_context = make_agent_context(
        tmp_path / "agent",
        user_id      = 12345,
        group_id     = 67890,
        agent_config = {"inline_wait_seconds": 0.02},
    )
    agent_context.ai.script = [
        ai_response(json.dumps({"action": "task", "goal": "记录订阅费98元", "reply": "记了"})),
        finish,
    ]

    async def handle_turn(turn):
        return await agent_main.handle_turn(turn, agent_context)

    agent = SimpleNamespace(handle_turn=handle_turn, report_delivery=AsyncMock())
    hctx = _hctx(mock_context, agent)
    chat = AsyncMock(return_value=[{"type": "text", "data": {"text": "普通聊天回复"}}])
    prepared = _prepared(text="帮我记一下，订阅费98，支付宝")
    reply = await agent_bridge.answer_with_agent_or_chat(
        prepared, _event(), mock_context, hctx, chat
    )
    assert reply == [] and sent_texts(agent_context) == []
    assert chat.await_count <= 1
    assert _bot_replies()[-1].content == "早呀"

    runtime = agent_main.get_runtime(agent_context)
    task    = next(iter(runtime.running.values()))
    release.set()
    assert task.runner is not None
    await task.runner
    assert [text.strip() for text in sent_texts(agent_context)] == ["记好了，98，走的支付宝"]
    records = await runtime.store.recent(group_scope(67890), 5)
    assert len(records) == 1 and records[0]["delivery"] == "sent"

    agent_context.agent_config["inline_wait_seconds"] = 1
    agent_context.ai.script                           = [
        ai_response(json.dumps({"action": "task", "goal": "把刚才订阅费的账户改为微信"})),
        ai_response("", [tool_call("final_answer", {"text": "改好了，走的微信"})]),
    ]
    reply = await _delegate(_prepared(text="刚才那笔改成微信"), _event(), mock_context, hctx)
    assert isinstance(reply, DeliverySegments)
    assert reply[0]["data"]["text"] == "改好了，走的微信"
    # 接着说：前一轮的交付（final_answer 的调用）在同一份办事会话里。
    delivered = [
        json.loads(call["function"]["arguments"]).get("text")
        for message in agent_context.ai.calls[-1][1][:-1]
        for call in message.get("tool_calls") or ()
    ]
    assert "记好了，98，走的支付宝" in delivered
    await reply.delivery_receipt.record(True)
    assert [m.content for m in _bot_replies()][-1] == "改好了，走的微信"
    assert sum(m.source_plugin == "xiaoqing_agent" for m in _bot_replies()) == 1
    await agent_main.shutdown(agent_context)


async def test_agent_is_not_consulted_without_capability_or_explicit_address(mock_context):
    agent = SimpleNamespace(handle_turn=AsyncMock())
    hctx = _hctx(mock_context, agent)
    assert await _delegate(_prepared(forced=False), _event(), mock_context, hctx) is None
    agent.handle_turn.assert_not_awaited()

    hctx = _hctx(mock_context, None, seed=False, model=mock_context.capabilities.ai)
    assert await _delegate(_prepared(), _event(), mock_context, hctx) is None


async def test_private_turns_reach_the_agent_even_without_a_forced_summon(mock_context):
    agent = SimpleNamespace(handle_turn=AsyncMock(return_value=None))
    _hctx(mock_context, agent, seed=False)
    prepared = _prepared(forced=False, is_private=True, text="帮我算一下 3 的 50 次方")
    event = _private_event(prepared.text)
    hctx  = HandlerContext.from_event(event, mock_context)
    assert await _delegate(prepared, event, mock_context, hctx) is None
    agent.handle_turn.assert_awaited_once()
    assert agent.handle_turn.await_args.args[0]["text"] == prepared.text


async def test_private_followup_handled_by_agent_records_companion_feedback(mock_context, tmp_path):
    event     = _private_event("细说一下")
    chat_id   = event_chat_id(event)
    companion = CompanionHarness(tmp_path, chat_id)
    service   = companion.service()
    agent     = SimpleNamespace(
        handle_turn=AsyncMock(return_value=_handled("这篇论文讲的是快速射电暴。"))
    )
    _hctx(mock_context, agent, seed=False, companion=service)
    hctx    = HandlerContext.from_event(event, mock_context)
    said_at = time.time() - 45
    with patch("time.time", return_value=said_at):
        offer_id = await companion.offer(chat_id, "FRB 论文")
        await service.report_outcome({"scope": chat_id, "spoken": [offer_id]})
        hctx.state.proactive_state.record(
            chat_id, ts=said_at, day="2026-12-02", offers=[(offer_id, "FRB 论文")]
        )

    reply = await _delegate(
        _prepared(forced=False, is_private=True, text="细说一下"), event, mock_context, hctx
    )
    assert companion.ledger(chat_id)["spoken"][0]["engaged"] is True
    assert [m.source_plugin for m in hctx.state.memory_store.get(chat_id) if m.role == "user"] == [
        "xiaoqing_agent"
    ]
    await reply.delivery_receipt.record(True)


async def test_stuck_agent_is_abandoned_after_the_bridge_timeout(mock_context):
    async def never(_turn):
        await asyncio.Event().wait()

    hctx = _hctx(mock_context, SimpleNamespace(handle_turn=never))
    # 判断阶段和执行阶段各有自己的兜底时限（25 秒 / 50 秒，没有假时钟可推进，所以缩短它们）。
    with patch.object(agent_bridge, "_AGENT_DECIDE_TIMEOUT_SECONDS", 0.05):
        assert await _delegate(_prepared(), _event(), mock_context, hctx) is None

    calls: list[dict] = []

    async def decides_then_hangs(turn):
        calls.append(turn)
        if turn.get("phase") == "decide":
            return {"handled": True, "decision": {"action": "task", "goal": "g"}}
        await asyncio.Event().wait()

    hctx = _hctx(
        mock_context,
        SimpleNamespace(handle_turn=decides_then_hangs),
        seed  = False,
        model = mock_context.capabilities.ai,
    )
    with patch.object(agent_bridge, "_AGENT_TURN_TIMEOUT_SECONDS", 0.05):
        assert await _delegate(_prepared(), _event(), mock_context, hctx) is None
    assert [turn["phase"] for turn in calls] == ["decide", "act"]
    assert calls[1]["decision"] == {"action": "task", "goal": "g"}


def _private_event(text: str) -> dict:
    return chat_message_event(_event(), text, message_type="private", group_id=None)


async def test_agent_taking_over_cancels_the_chat_reply_generated_alongside(mock_context):
    started   = asyncio.Event()
    cancelled = []
    busy      = []
    phases    = []
    decisions = []
    reply     = [{"type": "text", "data": {"text": "交给 agent 了"}}]
    event     = _private_event("画图")
    chat_id   = event_chat_id(event)

    async def generate(_call):
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    async def handle_turn(turn):
        phases.append(turn["phase"])
        if turn["phase"] == "decide":
            # 生成和判断同时开始：判断出来时聊天回复正在生成，占着会话的生成名额。
            await started.wait()
            busy.append(not await _chat_slot_is_free(chat_id))
            return {"handled": True, "decision": {"action": "task"}}
        decisions.append(turn["decision"])
        return _handled("交给 agent 了", "t1")

    _hctx(
        mock_context,
        SimpleNamespace(handle_turn=handle_turn),
        seed=False,
        model=ScriptedChatModel(reply=generate),
    )

    result = await handlers.handle_smalltalk(PluginRequest(text="画图", event=event), mock_context)

    assert result == reply
    # 接手后生成被取消、名额立即让出，聊天回复没有发出。
    assert busy == [True] and cancelled == [True] and phases == ["decide", "act"]
    assert decisions == [{"action": "task"}]
    assert await _chat_slot_is_free(chat_id)
    await ack_reply_delivery(result)
    assert [
        m.source_plugin for m in get_state().memory_store.get(chat_id) if m.role == "assistant"
    ] == ["xiaoqing_agent"]


async def test_failed_agent_handoff_generates_one_chat_reply(mock_context):
    phases  = []
    event   = _private_event("画图")
    chat_id = event_chat_id(event)

    async def handle_turn(turn):
        phases.append(turn["phase"])
        if turn["phase"] == "decide":
            return {"handled": True, "decision": {"action": "task"}}
        return {"handled": False}

    _hctx(
        mock_context,
        SimpleNamespace(handle_turn=handle_turn),
        seed=False,
        model=ScriptedChatModel(reply="聊天回复"),
    )

    result = await handlers.handle_smalltalk(PluginRequest(text="画图", event=event), mock_context)

    assert phases == ["decide", "act"]
    assert [seg["data"]["text"] for seg in result] == ["聊天回复"]
    await ack_reply_delivery(result)
    assert [m.content for m in get_state().memory_store.get(chat_id) if m.role == "assistant"] == [
        "聊天回复"
    ]
    assert await _chat_slot_is_free(chat_id)


async def test_quoted_message_and_downloaded_images_reach_the_agent(mock_context, tmp_path):
    from plugins.xiaoqing_chat.media.models import RenderedMedia

    agent = SimpleNamespace(handle_turn=AsyncMock(return_value=None))
    media = SimpleNamespace(
        get_message=AsyncMock(
            return_value={
                "sender" : {"name": "甲"},
                "message": [
                    {"type": "text", "data": {"text": "这是上个月的数据表"}},
                    {"type": "image", "data": {"url": "https://img.example/quoted.png"}},
                ],
            }
        )
    )
    hctx = _hctx(mock_context, agent, channel_media=media)
    cached = tmp_path / "cached.png"
    cached.write_bytes(b"png")
    event = _event()
    event["message"].insert(0, {"type": "reply", "data": {"id": "555"}})
    event["_xc_rendered_media_items"] = [
        RenderedMedia("h1", "image", "图", (), "[图片]", cached_path=cached),
        RenderedMedia("h2", "image", "图", (), "[图片]", cached_path=tmp_path / "gone.png"),
    ]

    await _delegate(_prepared(), event, mock_context, hctx)

    media.get_message.assert_awaited_once_with("555")
    turn = agent.handle_turn.await_args.args[0]
    assert turn["quoted_text"] == "甲: 这是上个月的数据表"
    assert turn["images"] == ["https://img.example/a.png", "https://img.example/quoted.png"]
    assert turn["image_files"] == [str(cached)]


async def test_command_runner_events_never_reach_the_agent(mock_context):
    from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY

    agent = SimpleNamespace(handle_turn=AsyncMock())
    hctx  = _hctx(mock_context, agent)
    event = {**_event(), COMMAND_RUNNER_EVENT_KEY: "xiaoqing_agent"}
    assert await _delegate(_prepared(), event, mock_context, hctx) is None
    agent.handle_turn.assert_not_awaited()


async def test_xc_free_chat_refuses_command_runner_tool_calls(mock_context):
    from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY
    from plugins.xiaoqing_chat import main as chat_main

    model = ScriptedChatModel(reply="不该有这句")
    scripted_chat_context(mock_context, model)
    event = {"user_id": 12345, "group_id": None, COMMAND_RUNNER_EVENT_KEY: "xiaoqing_agent"}

    reply = await chat_main.handle(
        PluginRequest(command="xc", args="帮我画个图", event=event), mock_context
    )

    assert model.calls == []
    assert "不能作为工具调用" in reply[0]["data"]["text"]


async def test_concurrent_replies_keep_their_own_message_ids(mock_context):
    """两条回复几乎同时发出、回执先后顺序打乱，各自的记录仍对应各自的消息。"""

    answers = iter([("回复 A", "aaaaaa"), ("回复 B", "bbbbbb")])

    async def handle_turn(turn):
        if turn["phase"] == "decide":
            return {"handled": True, "decision": {"action": "task"}}
        text, task_id = next(answers)
        return _handled(text, task_id)

    agent = SimpleNamespace(handle_turn=handle_turn, report_delivery=AsyncMock())
    hctx = _hctx(mock_context, agent, seed=False)
    store = get_state().memory_store
    _seed_history(earlier=False)
    replies = [await _delegate(_prepared(), _event(), mock_context, hctx) for _ in range(2)]

    first, second = (reply.delivery_receipt for reply in replies)
    first.add_message_id(501)
    second.add_message_id(502)
    await second.record(True)
    await first.record(True)

    by_text = {
        message.content: message.remote_ids()
        for message in store.get(CHAT_ID)
        if message.role == "assistant"
    }
    assert by_text == {"回复 A": (501,), "回复 B": (502,)}


async def test_a_finished_result_is_sent_even_when_more_messages_are_waiting(mock_context):
    agent = SimpleNamespace(
        handle_turn=AsyncMock(
            side_effect=[
                {"handled": True, "decision": {"action": "task"}},
                _handled("记好了", "t1", status="done"),
            ]
        ),
        report_delivery=AsyncMock(),
    )
    waiting = ({"message_id": 100, "message": [{"type": "text", "data": {"text": "谢谢"}}]},)
    hctx = _hctx(mock_context, agent, inbound_backlog=lambda: waiting)

    result = await _delegate(_prepared(text="小青，记一笔 25 午饭"), _event(), mock_context, hctx)

    assert isinstance(result, DeliverySegments)


async def test_chat_history_service_filters_the_scoped_chat(mock_context):
    """chat.history 只读 Core 写入的会话；关键词、发言人、只看带图和 before 都在那个会话里筛。"""

    from plugins.xiaoqing_chat.chat_history import read_history
    from plugins.xiaoqing_chat.runtime_state import bound_state

    store = bound_state(mock_context).memory_store
    inbox = figures_inbox_dir(mock_context)
    inbox.mkdir(parents=True, exist_ok=True)
    shot = inbox / "shot.png"
    shot.write_bytes(b"fixture")
    outside = mock_context.data_dir / "elsewhere.png"
    outside.write_bytes(b"fixture")
    store.append(
        CHAT_ID,
        role       = "user",
        name       = "Mika",
        user_id    = 1,
        message_id = 11,
        ts         = 1.0,
        parts      = ({"kind": "image", "description": "漏洞公告截图", "file_path": str(shot)},),
    )
    store.append(
        CHAT_ID,
        role       = "user",
        name       = "乙",
        user_id    = 2,
        message_id = 12,
        ts         = 2.0,
        parts      = ({"kind": "image", "description": "别处的图", "file_path": str(outside)},),
    )
    for index in range(3):
        store.append(
            CHAT_ID,
            role       = "user",
            name       = "乙",
            user_id    = 2,
            message_id = 20 + index,
            content    = f"闲聊 {index}",
        )
    store.append(group_scope(11111), role="user", name="外人", user_id=9, content="漏洞 另一个群")

    result = await read_history({"chat": CHAT_ID, "query": "漏洞"}, mock_context)
    assert result["chat"] == CHAT_ID and result["total"] == 5 and result["matched"] == 1
    [found] = result["messages"]
    assert found["id"] == 11 and found["sender"] == "Mika(1)" and "漏洞公告截图" in found["text"]
    assert found["images"] == [{"path": str(shot), "description": "漏洞公告截图"}]

    # 原图缓存在收图目录外（或已清理）的那条照样算发过图，只是没有可打开的文件。
    images = await read_history({"chat": CHAT_ID, "images_only": True}, mock_context)
    assert [item["id"] for item in images["messages"]] == [11, 12]
    assert images["messages"][1]["images"] == [] and "别处的图" in images["messages"][1]["text"]
    page = await read_history({"chat": CHAT_ID, "sender": "乙", "count": 2}, mock_context)
    assert [item["id"] for item in page["messages"]] == [21, 22] and page["earlier"] is True
    older = await read_history(
        {"chat": CHAT_ID, "sender": "2", "before": page["before"]}, mock_context
    )
    assert [item["id"] for item in older["messages"]] == [12, 20] and older["before"] == ""
    by_id = await read_history({"chat": CHAT_ID, "sender": "2", "before": 21}, mock_context)
    assert [item["id"] for item in by_id["messages"]] == [12, 20]
    for stale in ("99@7.5", "abc", "404"):
        result = await read_history({"chat": CHAT_ID, "before": stale}, mock_context)
        assert result["messages"] == [] and result["error"]
    with pytest.raises(ValueError):
        await read_history({"query": "漏洞"}, mock_context)


async def test_quotes_reach_the_agent_from_the_whole_archive_with_both_images(mock_context):
    """引用的那条早于最近 100 条也能找到；引用旧图时又发了新图，两张都交给 agent。"""

    agent = SimpleNamespace(handle_turn=AsyncMock(return_value=None))
    hctx = _hctx(mock_context, agent, seed=False)
    store = get_state().memory_store
    inbox = figures_inbox_dir(mock_context)
    inbox.mkdir(parents=True, exist_ok=True)
    old_image, new_image = inbox / "old.png", inbox / "new.png"
    old_image.write_bytes(b"fixture")
    new_image.write_bytes(b"fixture")
    store.append(
        CHAT_ID,
        role       = "user",
        name       = "甲",
        user_id    = 1,
        message_id = 12,
        ts         = 1.0,
        parts      = ({"kind": "image", "description": "旧版公告", "file_path": str(old_image)},),
    )
    for index in range(150):
        store.append(CHAT_ID, role="user", name="乙", content=f"消息 {index}", ts=2.0 + index)
    event = {
        **_event(),
        "message": [
            {"type": "reply", "data": {"id": "12"}},
            {"type": "text", "data": {"text": "小青，对比一下这两张"}},
        ],
    }
    with patch.object(agent_bridge, "_image_files", return_value=[str(new_image)]):
        await _delegate(_prepared(text="小青，对比一下这两张"), event, mock_context, hctx)

    turn = agent.handle_turn.await_args.args[0]
    assert turn["image_files"] == [str(old_image), str(new_image)]
    assert any(item.get("referenced") for item in turn["history"])


def test_history_paging_visits_every_record_once_while_the_archive_rolls(tmp_path):
    """边翻页边有新消息、存档前端被裁剪、几条同一秒：每条记录恰好出现一次。"""

    from plugins.xiaoqing_chat.chat_history import _select
    from plugins.xiaoqing_chat.memory.memory import StoredMessage

    def record(index: int) -> StoredMessage:
        # 每三条同一秒，没有 QQ 消息 ID。
        return StoredMessage(role="user", name="乙", ts=float(index // 3), content=f"第 {index} 条")

    history         = [record(index) for index in range(30)]
    wanted          = {f"第 {index} 条" for index in range(4, 30)}
    seen: list[str] = []
    before          = ""
    newest          = 30
    for _ in range(20):
        page = _select(history, {"count": 4, "before": before}, tmp_path)
        assert "error" not in page
        seen.extend(item["text"] for item in page["messages"])
        before = page["before"]
        # 翻页期间又来了两条新消息，存档前端滚掉两条（第 0–3 条在第一页之后被裁掉）。
        history = [*history[2:], record(newest), record(newest + 1)] if len(seen) <= 8 else history
        newest += 2
        if not before:
            break
    assert len(seen) == len(set(seen))
    assert wanted <= set(seen)
