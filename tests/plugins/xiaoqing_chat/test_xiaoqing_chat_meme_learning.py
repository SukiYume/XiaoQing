"""Verify scoped meme learning, corrections, contextual use and reset races."""

import asyncio
import json
import time
from unittest.mock import AsyncMock, patch

import pytest

from plugins.xiaoqing_chat.commands import reset_chat_session as _reset_chat_session
from plugins.xiaoqing_chat.config.config import XiaoQingChatConfig
from plugins.xiaoqing_chat.context_builder import expression_context, jargon_block
from plugins.xiaoqing_chat.expression.bw_expression_learner import LearnedExpression, upsert_learned
from plugins.xiaoqing_chat.expression.bw_expression_store import ExpressionRecord
from plugins.xiaoqing_chat.expression.bw_jargon_miner import mine_jargon
from plugins.xiaoqing_chat.expression.bw_jargon_store import JargonRecord
from plugins.xiaoqing_chat.llm.llm_config import LLMCallConfig
from plugins.xiaoqing_chat.memory.memory import StoredMessage
from plugins.xiaoqing_chat.runtime_state import ChatRuntime, ChatRuntimeState, bind_all_stores

MODEL = {
    "secrets": {},
    "llm"    : LLMCallConfig(
        temperature            = 0,
        top_p                  = 1,
        max_tokens             = 512,
        timeout_seconds        = 1,
        max_retry              = 0,
        retry_interval_seconds = 0,
    ),
}


@pytest.fixture
def state(tmp_path):
    value = ChatRuntimeState()
    bind_all_stores(value, tmp_path)
    return value


def test_expression_selection_uses_current_context_and_approval(state, tmp_path):
    state.bw_expr_store.save(
        [
            ExpressionRecord(
                "popular", "g1", "饭菜难吃", "食堂又刷出隐藏副本", count=99, checked=True
            ),
            ExpressionRecord("relevant", "g1", "赶作业熬夜", "作业最终章", count=1, checked=True),
            ExpressionRecord("unchecked", "g1", "赶作业熬夜", "未审核风格", count=999),
            ExpressionRecord("other", "g2", "赶作业熬夜", "另一个群的表达", checked=True),
        ]
    )
    runtime = ChatRuntime(XiaoQingChatConfig(), [])
    block   = expression_context(runtime, state, tmp_path, "g1", "又要熬夜赶作业了")
    assert "作业最终章" in block
    assert "隐藏副本" not in block and "未审核" not in block and "另一个群" not in block
    state.memory_store.append("g1", role="assistant", name="小青", content="作业最终章")
    assert expression_context(runtime, state, tmp_path, "g1", "又要熬夜赶作业了") == ""


def test_local_meme_definition_and_transfer_candidates_are_scoped(state, tmp_path):
    state.bw_jargon_store.save(
        [
            JargonRecord(
                "电子烧水",
                scope_chat_id = "g1",
                meaning       = "动静很大，实际没有进展",
                usage         = "无效会议和无效忙碌",
                tone          = "轻松自嘲",
                confirmed     = True,
            ),
            JargonRecord("电子烧水", scope_chat_id="g2", meaning="另一个群的私有定义"),
            JargonRecord("电子烧水", meaning="没有会话的旧词条含义"),
        ]
    )
    block = jargon_block(state, tmp_path, "g1", "电子烧水是什么意思")[0]
    assert "动静很大" in block and "轻松自嘲" in block
    assert "私有定义" not in block and "旧含义" not in block
    transfer = jargon_block(state, tmp_path, "g1", "会议开了三小时还没决定")[0]
    assert "无效会议" in transfer
    state.memory_store.append("g1", role="assistant", name="小青", content="又在电子烧水了")
    assert jargon_block(state, tmp_path, "g1", "今天又开会")[0] == ""


@pytest.mark.asyncio
async def test_meme_extraction_accepts_supported_correction(state):
    text = "纠正一下，本群的空转指忙半天没有进展，适合轻松自嘲。"
    state.bw_jargon_store.save(
        [JargonRecord("空转", scope_chat_id="g1", meaning="旧含义", confirmed=True)]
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
    response = {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}
    with patch(
        "plugins.xiaoqing_chat.expression.bw_jargon_miner.chat_completions_raw_with_profile",
        new=AsyncMock(return_value=(response, "test")),
    ):
        await mine_jargon(
            store    = state.bw_jargon_store,
            chat_id  = "g1",
            bot_name = "小青",
            messages=[StoredMessage(role="user", name="用户", content=text, ts=time.time())],
            **MODEL,
        )
    records = state.bw_jargon_store.load()
    record  = records[state.bw_jargon_store.key_for("空转", "g1")]
    assert record.meaning == "忙碌却没有进展" and record.source == text
    assert record.usage == "无效忙碌" and record.tone == "轻松自嘲"
    assert record.confirmed is True
    assert len(records) == 1


async def _mine(state, text: str, items: list[dict]) -> None:
    response = {"choices": [{"message": {"content": json.dumps(items, ensure_ascii=False)}}]}
    with patch(
        "plugins.xiaoqing_chat.expression.bw_jargon_miner.chat_completions_raw_with_profile",
        new=AsyncMock(return_value=(response, "test")),
    ):
        await mine_jargon(
            store    = state.bw_jargon_store,
            chat_id  = "g1",
            bot_name = "小青",
            messages=[StoredMessage(role="user", name="用户", content=text, ts=time.time())],
            **MODEL,
        )


def _gateway_response(payload) -> dict:
    return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}


def _record(state, term: str) -> JargonRecord:
    return state.bw_jargon_store.load()[state.bw_jargon_store.key_for(term, "g1")]


@pytest.mark.asyncio
async def test_candidate_never_overwrites_a_confirmed_meaning(state):
    state.bw_jargon_store.save(
        [JargonRecord("空转", scope_chat_id="g1", meaning="已确认的含义", confirmed=True)]
    )
    text = "今天又空转了一天"
    await _mine(
        state,
        text,
        [{"term": "空转", "is_jargon": True, "meaning": "新猜测", "evidence": text}],
    )
    record = _record(state, "空转")
    assert record.meaning == "已确认的含义" and record.confirmed is True


_TWO_USES = ["对方(甲)：来杯快乐水", "对方(乙)：今天又喝了两瓶快乐水"]


async def _infer(db: dict, verdict: dict) -> tuple[int, AsyncMock]:
    from plugins.xiaoqing_chat.expression.bw_jargon_miner import _infer_pending_meanings

    response = {"choices": [{"message": {"content": json.dumps(verdict, ensure_ascii=False)}}]}
    with patch(
        "plugins.xiaoqing_chat.expression.bw_jargon_miner.chat_completions_raw_with_profile",
        new=AsyncMock(return_value=(response, "test")),
    ) as call:
        changed = await _infer_pending_meanings(
            {}, db, MODEL["llm"], chat_id="g1", infer_threshold=3
        )
    return changed, call


@pytest.mark.asyncio
async def test_inference_confirms_only_with_stated_and_cited_evidence(state):
    db = {
        "a": JargonRecord("快乐水", scope_chat_id="g1", count=3, raw_content=list(_TWO_USES)),
        "b": JargonRecord("乙", scope_chat_id="g1", meaning="定论", count=3, confirmed=True),
    }
    changed, call = await _infer(db, {"meaning": "碳酸饮料", "sufficient": True, "support": [1, 2]})
    assert changed == 1 and call.await_count == 1
    assert (db["a"].meaning, db["a"].confirmed) == ("碳酸饮料", True)
    assert db["b"].meaning == "定论"
    prompt = call.await_args.kwargs["messages"][0]["content"]
    assert "[1]\n对方(甲)：来杯快乐水" in prompt and "[2]\n对方(乙)" in prompt


@pytest.mark.asyncio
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
    db = {"a": JargonRecord("快乐水", scope_chat_id="g1", count=3, raw_content=list(_TWO_USES))}
    changed, call = await _infer(db, verdict)
    assert changed == 1 and call.await_count == 1
    assert db["a"].confirmed is False and db["a"].meaning == verdict["meaning"]
    assert db["a"].last_inference_count == 3  # 等出现更多用法再推断
    assert (await _infer(db, verdict))[1].await_count == 0


def test_unconfirmed_meaning_is_a_marked_guess_and_never_a_transfer_candidate(state, tmp_path):
    state.bw_jargon_store.save(
        [
            JargonRecord(
                "空转",
                scope_chat_id = "g1",
                meaning       = "忙碌却没有进展",
                usage         = "无效忙碌",
                tone          = "轻松自嘲",
            )
        ]
    )
    mentioned = jargon_block(state, tmp_path, "g1", "空转是什么意思")[0]
    assert "空转：忙碌却没有进展" in mentioned and "未经本群确认的猜测" in mentioned
    assert "无效忙碌" not in mentioned and "轻松自嘲" not in mentioned
    assert jargon_block(state, tmp_path, "g1", "今天忙了一天没进展")[0] == ""


@pytest.mark.asyncio
async def test_reset_during_expression_review_drops_new_learned_record(state, tmp_path):
    started, release = asyncio.Event(), asyncio.Event()
    approved = _gateway_response({"checked": True, "rejected": False, "reason": "approved"})

    async def review(**kwargs):
        started.set()
        await release.wait()
        return approved, "test"

    # 屏障放在审核表达的那次模型调用上：重置发生在审核进行当中。
    with patch(
        "plugins.xiaoqing_chat.expression.bw_expression_learner.chat_completions_raw_with_profile",
        side_effect=review,
    ):
        task = asyncio.create_task(
            upsert_learned(
                store        = state.bw_expr_store,
                chat_id      = "g1",
                learned      = [LearnedExpression("作业太多", "用副本比喻作业", "m1")],
                self_reflect = True,
                max_store    = 2000,
                bot_name     = "小青",
                personality  = XiaoQingChatConfig().personality,
                **MODEL,
            )
        )
        try:
            await asyncio.wait_for(started.wait(), 1)
            await _reset_chat_session(state, "g1", tmp_path)
            release.set()
            assert await task == 0
            assert state.bw_expr_store.load() == []
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
