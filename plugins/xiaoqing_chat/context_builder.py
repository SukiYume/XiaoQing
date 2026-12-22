"""为回复生成组装群友说法、黑话和工具上下文；记忆和人物资料由统一记忆的取用给出。"""

from __future__ import annotations

import asyncio
import random
import re
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .expression.bw_expression_store import ExpressionRecord
    from .runtime_state import ChatRuntime, ChatRuntimeState

from .chat_event import is_private_event
from .constants import REPLY_RATE_WINDOW_SECONDS, UNKNOWN_WORDS_MAX
from .expression.bw_expression_vectors import embed_texts, similarity
from .life.schedule import describe_now
from .memory.memory import is_own_reply
from .message_parts import render_stored_message

# 太常见、不说明话题的相邻两字；“图片”“表情包”是聊天记录里媒体摘要自带的字。
_COMMON_BIGRAMS = frozenset(
    {"自己", "这个", "一个", "时候", "可以", "就是", "什么", "我们", "图片", "表情", "情包"}
)
# 每轮给她参考的群友说法条数。
_EXPRESSION_PICKS = 3
# 排说法时一处字面重合折算成多少语义相似度。在 215 个真实群聊时刻上比过：只按字面重合挑出的说法
# 不比随机挑的贴合，按语义挑的前三名相似度通常只差 0.04，所以字面重合只在语义相近的几句之间分先后。
_LEXICAL_WEIGHT = 0.02
# 每轮回复前最多等对方那句话的向量这么久（秒）：连接现成时一次请求约 0.4–0.7 秒，空闲久了要重新建
# 连接时约 1.0–1.4 秒；等不到就只按字面排，不拖住回复。
_VECTOR_WAIT_SECONDS = 1.5


def lexical_tokens(text: str) -> set[str]:
    """一段话的字面特征：英文和数字取整词，汉字取相邻两字。"""

    words = set(re.findall(r"[a-z0-9_]{2,}", text.casefold()))
    for phrase in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(phrase[i : i + 2] for i in range(len(phrase) - 1))
    return words - _COMMON_BIGRAMS


def lexical_overlap(query: set[str], text: str) -> int:
    """``text`` 和 ``query``（一段话的字面特征，见 ``lexical_tokens``）重合几处。

    只用来给群友说法、黑话和表情候选排先后，贴不贴合由回复模型判断。
    """

    return len(query & lexical_tokens(text))


def recent_bot_text(state: ChatRuntimeState, chat_id: str) -> str:
    """她在最近几条消息里说过的话，用来避开刚用过的说法和梗。"""

    return "\n".join(
        render_stored_message(message)
        for message in state.memory_store.get(chat_id)[-8:]
        if is_own_reply(message)
    )


def _closeness(ex: ExpressionRecord, vector: list[float] | None, query: set[str]) -> float:
    """一句说法和对方那句话有多贴近：两边都有向量时的语义相似度，加上折算过的字面重合。

    ``vector`` 是那句话的向量，``query`` 是它的字面特征。
    """

    semantic = similarity(vector, ex.vector) if vector and ex.vector else 0.0
    return semantic + _LEXICAL_WEIGHT * lexical_overlap(query, f"{ex.phrase} {ex.situation}")


async def expression_context(
    runtime: ChatRuntime,
    state: ChatRuntimeState,
    secrets: Mapping[str, Any],
    chat_id: str,
    said: str,
    recent_bot: str,
) -> str:
    """本群学到的群友说法里给她参考的几句；一句可给的都没有时为空。

    只给审核通过、她最近几条里没说过的。和对方这句话（``said``）语义相近的排前面，字面重合再加一点；
    拿不到这句话的向量（没配向量路由、超时、请求失败）或说法还没有向量时只看字面重合，其余随机轮换。
    ``recent_bot`` 见 ``recent_bot_text``。
    """

    if not runtime.cfg.expression.enable_expression_selector:
        return ""
    usable = [
        ex
        for ex in await asyncio.to_thread(state.bw_expr_store.load)
        if ex.chat_id == chat_id and ex.checked and ex.phrase not in recent_bot
    ]
    if not usable:
        return ""
    # 这句话的向量只在有说法带着向量时才去要
    vectors = None
    if said and any(ex.vector for ex in usable):
        vectors = await embed_texts(secrets, [said], wait_seconds=_VECTOR_WAIT_SECONDS)
    vector = vectors[0] if vectors else None
    query  = lexical_tokens(said)
    ranked = await asyncio.to_thread(
        sorted, usable, key=lambda ex: (-_closeness(ex, vector, query), random.random())
    )
    return "群友平时的说法（贴合这句话时可以顺嘴用一个，不贴合就照自己的话说）：\n" + "\n".join(
        f"- 「{ex.phrase}」：{ex.situation}" for ex in ranked[:_EXPRESSION_PICKS]
    )


def jargon_block(
    state: ChatRuntimeState, chat_id: str, text: str, recent_bot: str
) -> tuple[str, tuple[str, ...]]:
    """（本群黑话块, 块里按本群已确认的释义解释了的说法）。

    优先读取本群释义，并提供少量可迁移的表达候选。解释了的说法交给网上生活，同一个词不再解释
    第二遍；本群只有猜测的不算，网上生活查实的意思照常给。
    """
    visible = [
        rec
        for rec in state.bw_jargon_store.load().values()
        if rec.meaning and rec.scope_chat_id == chat_id
    ]
    # 释义有依据的词条本轮提到了就解释；没提到时，只有记下了适用场景的梗才拿来主动活用，
    # 近期用过的不再给。
    scoped = [
        rec
        for rec in visible
        if rec.confirmed and (rec.content in text or (rec.usage and rec.content not in recent_bot))
    ]
    query = lexical_tokens(text)
    scoped.sort(
        key=lambda rec: (
            rec.content in text,
            lexical_overlap(query, f"{rec.meaning} {rec.usage}"),
            rec.updated_at,
        ),
        reverse=True,
    )
    # 小批候选让模型判断场景迁移；没有依据的释义仅在本轮提到时作为猜测给出。
    guesses              = [rec for rec in visible if not rec.confirmed and rec.content in text]
    items    : list[str] = []
    explained: list[str] = []
    for rec in [*scoped[:3], *guesses][:UNKNOWN_WORDS_MAX]:
        details = f"{rec.content}：{rec.meaning}"
        if rec.confirmed:
            if rec.usage:
                details += f"；适用场景：{rec.usage}"
            if rec.tone:
                details += f"；情绪：{rec.tone}"
            explained.append(rec.content)
        else:
            details += "（未经本群确认的猜测，不当作共识，也不主动玩这个梗）"
        items.append(details)
    if not items:
        return "", ()
    return (
        "本群梗与缩写候选（先匹配含义和情绪，贴合时最多活用一个；自然回应优先，认真和难过时收住玩笑）：\n- "
        + "\n- ".join(items)
    ), tuple(explained)


def tool_status_context(state, bot_name: str, chat_id: str, event: dict[str, Any]) -> str:
    """读取当前会话的限频快照，供模型判断接话时机。"""
    now      = time.time()
    last     = state.get_last_reply_ts(chat_id)
    since    = max(0.0, now - last) if last else 0.0
    cooldown = max(0.0, state.get_continuous_cooldown_until(chat_id) - now)
    recent   = sum(
        now - stamp < REPLY_RATE_WINDOW_SECONDS for stamp in state.get_reply_timestamps(chat_id)
    )
    channel = "私聊" if is_private_event(event) else f"群聊({event['group_id']})"
    lines   = [
        "可用工具信息：",
        f"- 当前时间：{describe_now()}",
        f"- 场景：{channel}",
        f"- 会话：{chat_id}",
    ]
    if event.get("user_id") is not None:
        lines.append(f"- 说话人：{event['user_id']}")
    lines.append(f"- 机器人：{bot_name}")
    lines.append(
        f"- 频率：距上次回复{since:.0f}s，60秒内回复{recent}，连续回复{state.get_continuous_reply_count(chat_id)}，冷却剩余{cooldown:.0f}s"
    )
    return "\n".join(lines) + "\n"
