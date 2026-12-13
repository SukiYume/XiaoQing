"""带媒体回复和持久化。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.sdk.ai import AICompletionResult, AIModelInfo
from core.sdk.message import PluginRequest
from plugins.xiaoqing_chat.commands import reset_chat_session as _reset_chat_session
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.context_builder import expression_context, jargon_block, recent_bot_text
from plugins.xiaoqing_chat.expression.bw_expression_learner import LearnedExpression, upsert_learned
from plugins.xiaoqing_chat.expression.bw_expression_store import ExpressionRecord
from plugins.xiaoqing_chat.expression.bw_jargon_miner import mine_jargon
from plugins.xiaoqing_chat.expression.bw_jargon_store import JargonRecord
from plugins.xiaoqing_chat.handlers import handle_smalltalk
from plugins.xiaoqing_chat.llm.gateway import LLMCallConfig
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.message_parts import message_parts_to_content
from plugins.xiaoqing_chat.runtime_state import (
    ChatRuntime,
    ChatRuntimeState,
    bind_all_stores,
    bound_state,
)
from tests.helpers import group_scope, private_scope
from tests.helpers.xiaoqing_chat_test_support import (
    GROUP_GATE_CLOSED,
    ScriptedChatModel,
    ack_reply_delivery,
    animated_gif_bytes,
    chat_message_event,
    scripted_chat_context,
    serve_media,
    write_png,
)

_GROUP_CHAT   = group_scope(67890)
_PRIVATE_CHAT = private_scope(12345)
# 不额外起后台的识图精修和梗解读，这些轮次里模型只被问到剧本里写了的事。
_QUIET_MEDIA = {
    "media": {"enable_emoji_refine_background": False, "enable_meme_cultural_hint": False}
}


def _seed_emoji_library(context, chat_id: str, *, name: str, marker: str, tags: list[str]) -> str:
    """在表情库里放一张本会话可用的表情，返回它的哈希。"""

    library_dir = context.data_dir / "media" / "library"
    image_path  = write_png(library_dir / f"{name}.png")
    media_hash  = hashlib.sha256(image_path.read_bytes()).hexdigest()
    record      = {
        "media_hash"     : media_hash,
        "file_path"      : f"media/library/{image_path.name}",
        "description"    : name,
        "emotion_tags"   : tags,
        "usage_count"    : 0,
        "last_used_ts"   : 0.0,
        "marker"         : marker,
        "source"         : "manual",
        "source_chat_ids": [chat_id],
        "visibility"     : "chat",
        "global_approved": False,
        "owner_id"       : "",
    }
    (library_dir / "index.json").write_text(
        json.dumps({"entries": {media_hash: record}}, ensure_ascii=False), encoding="utf-8"
    )
    return media_hash


async def _take_turn(
    context,
    event,
    *,
    text: str         = "你好",
    reply: str | None = None,
    gate: dict | None = None,
    sticker: bool     = False,
) -> tuple[list[dict], ScriptedChatModel]:
    """走完整一轮闲聊：模型按剧本回答 ``reply``，发出了消息就确认送达。

    ``sticker`` 表示入站消息里带一张动画表情：下载返回一张动图，识图模型把它认作一张“开心”表情（和库里预置的“无语”表情不是同一张）；
    否则不分析入站媒体。返回发出的消息段和剧本模型，收尾由调用方负责。
    """

    script = {} if reply is None else {"reply": reply}
    if sticker:
        script["vision"] = (
            '{"kind":"emoji","description":"一只狗开心地跳起来","emotion_tags":["开心"]}'
        )
    model = ScriptedChatModel(**script)
    if sticker:
        model.models = (
            AIModelInfo("scripted-vision", "scripted", "scripted-vision", ("text", "image")),
        )
    config = [_QUIET_MEDIA, gate or {}]
    if not sticker:
        config.append({"media": {"enable_inbound_media_context": False}})
    scripted_chat_context(context, model, *config)
    with serve_media(animated_gif_bytes(), "image/gif"):
        result = await handle_smalltalk(PluginRequest(text=text, event=event), context)
    if result:
        await ack_reply_delivery(result)
    return result, model


async def _await_media_usage(context, kind: str, key: str) -> int:
    """送达确认后，媒体的使用次数在后台线程里登记到素材库；等它落盘后返回次数。"""

    media_dir = context.data_dir / "media"
    path      = media_dir / ("library/index.json" if kind == "emoji" else "stickers.qq.json")
    count     = 0
    for _ in range(500):
        try:
            entries = json.loads(path.read_text(encoding="utf-8")).get("entries", {})
        except (FileNotFoundError, PermissionError):
            # 还没落盘；或者后台线程正在替换这个文件，Windows 上这一刻打不开：下一轮再读
            entries = {}
        count = int(entries.get(key, {}).get("usage_count", 0))
        if count:
            break
        await asyncio.sleep(0.01)
    return count


async def _last_reply_parts(context, chat_id: str) -> tuple[dict, ...]:
    history = await bound_state(context).memory_store.get_async(chat_id)
    return history[-1].parts


async def test_smalltalk_emoji_reply_returns_mixed_text_and_image_and_persists_marker(
    mock_context, sample_group_event
):
    media_hash = _seed_emoji_library(
        mock_context, _GROUP_CHAT, name="无语猫猫", marker="[表情包：无语]", tags=["无语"]
    )
    event = chat_message_event(sample_group_event, "你好", _xc_command_forced=True)

    result, _ = await _take_turn(mock_context, event, reply="懂了[想发表情：无语]")

    assert mock_context.send_action.await_count == 0
    assert [segment["type"] for segment in result] == ["text", "emoji"]
    assert result[0]["data"]["text"] == "懂了"
    parts = await _last_reply_parts(mock_context, _GROUP_CHAT)
    content, media_items = message_parts_to_content(parts)
    assert content == "懂了[[xc_media_1]]"
    assert media_items[0]["kind"] == "emoji"
    assert media_items[0]["media_hash"] == media_hash
    assert media_items[0]["marker"] == "[表情包：无语]"
    assert await _await_media_usage(mock_context, "emoji", media_hash) == 1


async def test_smalltalk_emoji_only_reply_returns_single_image_and_marker_memory(
    mock_context, sample_group_event
):
    media_hash = _seed_emoji_library(
        mock_context, _GROUP_CHAT, name="无语猫猫", marker="[表情包：无语]", tags=["无语"]
    )
    event = chat_message_event(
        sample_group_event,
        "",
        message=[
            {
                "type": "image",
                "data": {"url": "https://example.com/sticker.png", "summary": "[动画表情]"},
            }
        ],
        _xc_command_forced=True,
    )

    result, _ = await _take_turn(
        mock_context, event, text="", reply="[想发表情：无语]", sticker=True
    )

    assert mock_context.send_action.await_count == 0
    assert [segment["type"] for segment in result] == ["emoji"]
    parts = await _last_reply_parts(mock_context, _GROUP_CHAT)
    content, media_items = message_parts_to_content(parts)
    assert content == "[[xc_media_1]]"
    assert media_items[0]["media_hash"] == media_hash
    assert media_items[0]["mode"] == "text_with_emoji"
    assert await _await_media_usage(mock_context, "emoji", media_hash) == 1


async def test_smalltalk_reply_applies_only_one_outbound_media_plan(
    mock_context, sample_group_event
):
    media_hash = _seed_emoji_library(
        mock_context, _GROUP_CHAT, name="无语猫猫", marker="[表情包：无语]", tags=["无语"]
    )
    event = chat_message_event(sample_group_event, "你好", _xc_command_forced=True)

    result, _ = await _take_turn(mock_context, event, reply="懂了\n你看这个\n再说[想发表情：无语]")

    assert mock_context.send_action.await_count == 0
    assert [segment["type"] for segment in result] == ["text", "emoji", "text"]
    assert result[0]["data"]["text"] == "懂了"
    assert result[2]["data"]["text"] == "你看这个\n再说"
    parts = await _last_reply_parts(mock_context, _GROUP_CHAT)
    content, media_items = message_parts_to_content(parts)
    assert content == "懂了[[xc_media_1]]\n你看这个\n再说"
    assert [item["kind"] for item in media_items] == ["emoji"]
    # 持久化的文本按行分段：中间那句“你看这个”和“再说”各占一段。
    assert [part["kind"] for part in parts] == ["text", "emoji", "text", "text"]
    assert media_items[0]["media_hash"] == media_hash
    assert await _await_media_usage(mock_context, "emoji", media_hash) == 1


async def test_smalltalk_does_not_force_reply_when_new_emoji_collected(
    mock_context, sample_group_event
):
    event = chat_message_event(
        sample_group_event,
        "",
        message=[
            {
                "type": "image",
                "data": {"url": "https://example.com/sticker.png", "summary": "[动画表情]"},
            }
        ],
    )

    result, model = await _take_turn(
        mock_context, event, text="", gate=GROUP_GATE_CLOSED, sticker=True
    )

    # 收到的表情被收进了候选库，但没人叫她，是否接话仍交给门控。
    assert event["_xc_new_emoji_count"] == 1
    assert result == []
    decision = bound_state(mock_context).get_reply_gate_decision(_GROUP_CHAT)
    assert decision is not None
    assert (decision.should_reply, decision.reason) == (False, "probability")
    assert model.calls_of("reply") == []


LLM = LLMCallConfig(
    temperature            = 0,
    top_p                  = 1,
    max_tokens             = 512,
    timeout_seconds        = 1,
    max_retry              = 0,
    retry_interval_seconds = 0,
)


@pytest.fixture
def state(tmp_path):
    value = ChatRuntimeState()
    bind_all_stores(value, tmp_path)
    return value


def _seed_expressions(state, records: list[ExpressionRecord]) -> None:
    snapshot = state.bw_expr_store.load()
    snapshot.extend(records)
    state.bw_expr_store.save(snapshot)


def _seed_jargon(state, records: list[JargonRecord]) -> None:
    store    = state.bw_jargon_store
    snapshot = store.load()
    snapshot.update({store.key_for(r.content, r.scope_chat_id): r for r in records})
    store.save(snapshot)


def test_expression_selection_uses_current_context_and_approval(state):
    _seed_expressions(
        state,
        [
            ExpressionRecord(
                "popular", group_scope(1), "饭菜难吃", "食堂又刷出隐藏副本", count=99, checked=True
            ),
            ExpressionRecord(
                "relevant", group_scope(1), "赶作业熬夜", "作业最终章", count=1, checked=True
            ),
            ExpressionRecord("unchecked", group_scope(1), "赶作业熬夜", "未审核风格", count=999),
            ExpressionRecord("other", group_scope(2), "赶作业熬夜", "另一个群的表达", checked=True),
        ],
    )
    runtime = ChatRuntime(XiaoQingChatConfig(), [])
    block   = expression_context(
        runtime, state, group_scope(1), "又要熬夜赶作业了", recent_bot_text(state, group_scope(1))
    )
    assert "作业最终章" in block
    assert "隐藏副本" not in block and "未审核" not in block and "另一个群" not in block
    state.memory_store.append(group_scope(1), role="assistant", name="小青", content="作业最终章")
    assert (
        expression_context(
            runtime,
            state,
            group_scope(1),
            "又要熬夜赶作业了",
            recent_bot_text(state, group_scope(1)),
        )
        == ""
    )


def test_local_meme_definition_and_transfer_candidates_are_scoped(state):
    _seed_jargon(
        state,
        [
            JargonRecord(
                "电子烧水",
                scope_chat_id = group_scope(1),
                meaning       = "动静很大，实际没有进展",
                usage         = "无效会议和无效忙碌",
                tone          = "轻松自嘲",
                confirmed     = True,
            ),
            JargonRecord("电子烧水", scope_chat_id=group_scope(2), meaning="另一个群的私有定义"),
            JargonRecord("电子烧水", meaning="没有会话的旧词条含义"),
        ],
    )
    block = jargon_block(
        state, group_scope(1), "电子烧水是什么意思", recent_bot_text(state, group_scope(1))
    )[0]
    assert "动静很大" in block and "轻松自嘲" in block
    assert "私有定义" not in block and "旧含义" not in block
    transfer = jargon_block(
        state, group_scope(1), "会议开了三小时还没决定", recent_bot_text(state, group_scope(1))
    )[0]
    assert "无效会议" in transfer
    state.memory_store.append(
        group_scope(1), role="assistant", name="小青", content="又在电子烧水了"
    )
    assert (
        jargon_block(state, group_scope(1), "今天又开会", recent_bot_text(state, group_scope(1)))[0]
        == ""
    )


def _ai_result(payload) -> AICompletionResult:
    content = json.dumps(payload, ensure_ascii=False)
    return AICompletionResult(
        response      = {"choices": [{"message": {"content": content}}]},
        profile       = "test",
        provider      = "test",
        model         = "test",
        finish_reason = "stop",
        attempts      = 1,
    )


def _ai_service(complete) -> SimpleNamespace:
    """替掉 AI 服务这个外部边界：``complete`` 是每次调用的结果或处理函数。"""

    return SimpleNamespace(complete=complete)


async def _mine(state, text: str, items: list[dict]) -> None:
    service = _ai_service(AsyncMock(return_value=_ai_result(items)))
    await mine_jargon(
        store               = state.bw_jargon_store,
        chat_id             = group_scope(1),
        bot_name            = "小青",
        expected_generation = "",
        messages=[StoredMessage(role="user", name="用户", content=text, ts=time.time())],
        secrets = {"_ai": service},
        llm     = LLM,
    )


async def test_meme_extraction_accepts_supported_correction(state):
    text = "纠正一下，本群的空转指忙半天没有进展，适合轻松自嘲。"
    _seed_jargon(
        state,
        [JargonRecord("空转", scope_chat_id=group_scope(1), meaning="旧含义", confirmed=True)],
    )
    payload = [
        {
            "term"     : "空转",
            "is_jargon": True,
            "meaning"  : "忙碌却没有进展",
            "usage"    : "无效忙碌",
            "tone"     : "轻松自嘲",
            "evidence" : text,
            "explained": True,
        },
        {"term": "凭空新词", "is_jargon": True, "meaning": "无来源"},
    ]
    await _mine(state, text, payload)
    records = state.bw_jargon_store.load()
    record  = records[state.bw_jargon_store.key_for("空转", group_scope(1))]
    assert record.meaning == "忙碌却没有进展"
    assert record.usage == "无效忙碌" and record.tone == "轻松自嘲"
    assert record.confirmed is True
    assert len(records) == 1


def _record(state, term: str) -> JargonRecord:
    return state.bw_jargon_store.load()[state.bw_jargon_store.key_for(term, group_scope(1))]


async def test_candidate_never_overwrites_a_confirmed_meaning(state):
    _seed_jargon(
        state,
        [
            JargonRecord(
                "空转", scope_chat_id=group_scope(1), meaning="已确认的含义", confirmed=True
            )
        ],
    )
    text = "今天又空转了一天"
    await _mine(
        state, text, [{"term": "空转", "is_jargon": True, "meaning": "新猜测", "evidence": text}]
    )
    record = _record(state, "空转")
    assert record.meaning == "已确认的含义" and record.confirmed is True


_TWO_USES = ["对方(甲)：来杯快乐水", "对方(乙)：今天又喝了两瓶快乐水"]


async def _infer(db: dict, verdict: dict) -> tuple[int, AsyncMock]:
    from plugins.xiaoqing_chat.expression.bw_jargon_miner import _infer_pending_meanings

    call = AsyncMock(return_value=_ai_result(verdict))
    secrets = {"_ai": _ai_service(call)}
    changed = await _infer_pending_meanings(secrets, db, LLM, chat_id=group_scope(1))
    return changed, call


async def test_inference_confirms_only_with_stated_and_cited_evidence(state):
    db = {
        "a": JargonRecord(
            "快乐水", scope_chat_id=group_scope(1), count=3, raw_content=list(_TWO_USES)
        ),
        "b": JargonRecord(
            "乙", scope_chat_id=group_scope(1), meaning="定论", count=3, confirmed=True
        ),
    }
    changed, call = await _infer(db, {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 2]})
    assert changed == 1 and call.await_count == 1
    assert (db["a"].meaning, db["a"].confirmed) == ("碳酸饮料", True)
    assert db["b"].meaning == "定论"
    prompt = call.await_args.args[1][0]["content"]
    assert "[1]\n对方(甲)：来杯快乐水" in prompt and "[2]\n对方(乙)" in prompt


@pytest.mark.parametrize(
    "verdict",
    [
        {"meaning": "可能指饮料，具体含义不明确", "sufficient": True, "support": [1, 2]},
        {"meaning": "碳酸饮料", "sufficient": False, "support": [1, 2]},
        {"meaning": "碳酸饮料", "sufficient": "true", "support": [1, 2]},
        {"meaning": "碳酸饮料", "sufficient": True, "support": [1]},
        {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 7]},
        {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 1]},
        {"meaning": "碳酸饮料", "sufficient": True},
    ],
)
async def test_unsupported_or_hedged_inference_stays_a_candidate(state, verdict):
    db = {
        "a": JargonRecord(
            "快乐水", scope_chat_id=group_scope(1), count=3, raw_content=list(_TWO_USES)
        )
    }
    changed, call = await _infer(db, verdict)
    assert changed == 1 and call.await_count == 1
    assert db["a"].confirmed is False and db["a"].meaning == verdict["meaning"]
    assert db["a"].last_inference_count == 3  # 等出现更多用法再推断
    assert (await _infer(db, verdict))[1].await_count == 0


def test_unconfirmed_meaning_is_a_marked_guess_and_never_a_transfer_candidate(state):
    _seed_jargon(
        state,
        [
            JargonRecord(
                "空转",
                scope_chat_id = group_scope(1),
                meaning       = "忙碌却没有进展",
                usage         = "无效忙碌",
                tone          = "轻松自嘲",
            )
        ],
    )
    mentioned = jargon_block(
        state, group_scope(1), "空转是什么意思", recent_bot_text(state, group_scope(1))
    )[0]
    assert "空转：忙碌却没有进展" in mentioned and "未经本群确认的猜测" in mentioned
    assert "无效忙碌" not in mentioned and "轻松自嘲" not in mentioned
    assert (
        jargon_block(
            state, group_scope(1), "今天忙了一天没进展", recent_bot_text(state, group_scope(1))
        )[0]
        == ""
    )


async def test_reset_during_expression_review_drops_new_learned_record(state, tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    approved = _ai_result({"checked": True, "rejected": False, "reason": "approved"})

    async def review(route, messages, **kwargs):
        started.set()
        await release.wait()
        return approved

    # 屏障放在审核表达的那次模型调用上：重置发生在审核进行当中。
    task = asyncio.create_task(
        upsert_learned(
            store               = state.bw_expr_store,
            chat_id             = group_scope(1),
            learned             = [LearnedExpression("作业太多", "用副本比喻作业", "m1")],
            max_store           = 2000,
            expected_generation = "",
            bot_name            = "小青",
            personality         = XiaoQingChatConfig().personality,
            secrets             = {"_ai": _ai_service(review)},
            llm                 = LLM,
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 1)
        await _reset_chat_session(state, group_scope(1), tmp_path)
        release.set()
        assert await task == 0
        assert state.bw_expr_store.load() == []
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
