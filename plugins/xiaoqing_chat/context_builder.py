"""为回复生成组装表达、黑话和工具上下文；记忆和人物资料由统一记忆的取用给出。"""

from __future__ import annotations

import re
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime, ChatRuntimeState

from .constants import REPLY_RATE_WINDOW_SECONDS, UNKNOWN_WORDS_MAX
from .life.schedule import describe_now
from .memory.memory import is_conversation_reply
from .message_parts import render_stored_message


def _context_overlap(query: str, description: str) -> int:
    """用词组和汉字二元组筛选候选，最终语义适配由回复模型判断。"""

    def tokens(value: str) -> set[str]:
        words = set(re.findall(r"[a-z0-9_]{2,}", value.casefold()))
        for phrase in re.findall(r"[\u4e00-\u9fff]+", value):
            words.update(phrase[i : i + 2] for i in range(len(phrase) - 1))
        return words - {"自己", "这个", "一个", "时候", "可以", "就是", "什么", "我们"}

    return len(tokens(query) & tokens(description))


def _recent_bot_text(state: ChatRuntimeState, chat_id: str) -> str:
    """她在最近几条消息里说过的话，用来避开刚用过的说法和梗。"""

    return "\n".join(
        render_stored_message(message)
        for message in state.memory_store.get(chat_id)[-8:]
        if is_conversation_reply(message)
    )


def expression_context(
    runtime: ChatRuntime, state: ChatRuntimeState, chat_id: str, text: str
) -> str:
    """本群学到的表达里最贴合这句话的一条；没有贴合的时为空。"""

    if not runtime.cfg.expression.enable_expression_selector:
        return ""
    recent_bot = _recent_bot_text(state, chat_id)
    candidates = [
        (relevance, ex)
        for ex in state.bw_expr_store.load()
        # 只用通过了自动审核的表达，使用次数多不等于合适。
        if ex.chat_id == chat_id
        and ex.checked
        and ex.style not in recent_bot
        and (relevance := _context_overlap(text, ex.situation))
    ]
    if not candidates:
        return ""
    _, ex = max(candidates, key=lambda item: (item[0], item[1].last_active_time, item[1].count))
    prefix = "" if ex.situation.startswith("当") else "当"
    return f"表达习惯（可参考，别生硬照抄）：\n- {prefix}{ex.situation}：{ex.style}"


def jargon_block(state: ChatRuntimeState, chat_id: str, text: str) -> tuple[str, tuple[str, ...]]:
    """（本群黑话块, 块里按本群已确认的释义解释了的说法）。

    优先读取本群释义，并提供少量可迁移的表达候选。解释了的说法交给网上生活，同一个词不再解释
    第二遍；本群只有猜测的不算，网上生活查实的意思照常给。
    """
    recent_bot = _recent_bot_text(state, chat_id)
    visible    = [
        rec
        for rec in state.bw_jargon_store.load().values()
        if rec.meaning and rec.visible_to(chat_id)
    ]
    # 主动活用的候选只取释义有依据的；近期用过的梗仅在本轮明确提及时重现。
    scoped = [
        rec
        for rec in visible
        if rec.confirmed and (rec.content in text or rec.content not in recent_bot)
    ]
    scoped.sort(
        key=lambda rec: (
            rec.content in text,
            _context_overlap(text, rec.meaning + " " + rec.usage),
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
    group_id = event.get("group_id")
    channel  = "私聊" if group_id is None else f"群聊({group_id})"
    lines    = [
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
