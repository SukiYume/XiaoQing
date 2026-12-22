"""回复生成计划：一次性收集上下文块、反应规则和生成参数，供每次尝试复用。"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.sdk.persona import day_key
from core.shared.log import LogEvent

if TYPE_CHECKING:
    from .config.config import KeywordRule, RegexRule
    from .reply_payload import SmalltalkTurn
    from .runtime_state import ChatRuntime
from .chat_event import event_sender_name, is_private_event, other_mentions
from .chat_runtime import companion_call, scheduled_lines
from .context_builder import expression_context, jargon_block, recent_bot_text, tool_status_context
from .life import watch_requests
from .life.daily_life import (
    past_block,
    pursuits_block,
    recent_days,
    refers_to_past,
    today_block,
)
from .life.online import OnlineLife, fetch_online_life
from .life.open_loops import open_loop_block
from .life.schedule import asks_about_routine, local_datetime, routine_block, routine_day_plan
from .life.self_timeline import self_timeline_block
from .llm.communication_constraints import requested_char_count
from .llm.decorations import RECENT_WINDOW, has_decoration
from .llm.gateway import LLMCallConfig
from .media.marker_resolver import build_media_candidates_block
from .memory import client as memory_client
from .memory.memory import StoredMessage, active_conversation_suffix, is_own_reply
from .message_parts import render_stored_message

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReplyGenerationPlan:
    """这一轮回复要用的材料；轮次本身的信息（文字、事件、运行时）都在 ``turn`` 里。"""

    turn              : SmalltalkTurn
    history           : list[StoredMessage]
    earlier_history   : tuple[StoredMessage, ...]
    foreground        : LLMCallConfig
    expression_block  : str
    jargon_explanation: str
    keyword_rules     : tuple[KeywordRule, ...]
    regex_rules       : tuple[RegexRule, ...]
    tool_info_block   : str
    media_candidates  : str
    # 作息底色与“你最近说过的关于自己的事”：属于角色自己的连续性，放进人物事实一节。
    life_block: str
    # 当前说话人可以顺口关心的一件到期的事。
    open_loop_block: str
    # 统一记忆里说话人的页面、群页和与这句话相关的旧事，交给生成的低信任参考。
    memory_block: str
    watch_told  : tuple[str, ...]


def _select_reaction_rules(
    runtime: ChatRuntime, text: str
) -> tuple[tuple[KeywordRule, ...], tuple[RegexRule, ...]]:
    rules = runtime.cfg.keyword_reaction
    return (
        tuple(
            rule
            for rule in rules.keyword_rules
            if rule.keyword in text and random.random() < rule.probability
        ),
        tuple(
            rule
            for rule in rules.regex_rules
            if re.search(rule.pattern, text) and random.random() < rule.probability
        ),
    )


def _load_life_blocks(
    turn: SmalltalkTurn, recalled: memory_client.Recalled, online_shown: Sequence[str]
) -> tuple[str, str]:
    """作息底色、今天的生活、手头的事、她自己的页面与近况，以及当前说话人可以顺口接的到期话头。

    对方问到过去的事时再加上前几天的生活和那几天说过的近况。话头会登记到事件上，投递后结算。
    ``online_shown`` 是网上生活这一轮已经给了细节的条目，自我页里只引用它们的行不再放。
    """

    runtime, state, text = turn.hctx.runtime, turn.hctx.state, turn.text
    life  = runtime.cfg.life
    parts = []
    if routine := turn.event.get("_xc_routine_text"):
        parts.append("作息底色：" + routine)
    moment = local_datetime()
    card   = runtime.cfg.personality.card
    if life.enable_schedule_state:
        # 她当然知道自己的日程：被问到几点起、哪天有课时给整份作息，平时只给今天这一天的安排。
        asked = routine_block(card.slots) if asks_about_routine(text) else ""
        if block := asked or routine_day_plan(card, moment):
            parts.append(block)
    if life.enable_daily_life:
        if block := today_block(state.daily_life.get(day_key(moment)), moment):
            parts.append(block)
    # 手头的事每轮都带着：没开每天的小事时就是人设卡〔手头〕里写的起点
    if block := pursuits_block(state.daily_life.pursuits(card.pursuits, moment)):
        parts.append(block)
    if life.enable_self_timeline:
        if page := recalled.self_page(online_shown):
            parts.append(page)
        if block := self_timeline_block(recalled.self_entries, stories=recalled.stories):
            parts.append(block)
    if refers_to_past(text):
        days    = recent_days(state.daily_life, moment) if life.enable_daily_life else []
        earlier = list(recalled.self_history) if life.enable_self_timeline else []
        if block := past_block(days, earlier, moment):
            parts.append(block)
    loop_block = ""
    if life.enable_open_loops and recalled.due is not None:
        turn.open_loop = recalled.due
        loop_block     = open_loop_block(*recalled.due)
    return "\n".join(parts), loop_block


async def recall_for_reply(turn: SmalltalkTurn, history: Any) -> memory_client.Recalled:
    """这一轮从统一记忆取用的常驻块：纯内存读取，记忆不可用时是空的。

    用到的笔记登记在 ``turn.recalled_notes``，回复发出后才记一次使用。
    """

    hctx, event, text = turn.hctx, turn.event, turn.text
    chat_id = hctx.chat_id
    life    = hctx.runtime.cfg.life
    started = time.monotonic()
    # 这段对话里的其他人：这句话 @ 到的排前，再是最近说过话的；同一个人只算一次、去掉说话人由记忆那边做。
    speakers = (
        (message.user_id, message.name)
        for message in reversed(history)
        if message.role == "user" and message.user_id
    )
    recalled = await memory_client.recall(
        hctx.context,
        purpose        = "reply",
        chat_id        = chat_id,
        speaker_id     = event.get("user_id"),
        speaker_name   = event_sender_name(event),
        others         = (*other_mentions(event), *speakers),
        text           = text,
        history        = list(history),
        past_days      = 4.0 if refers_to_past(text) else 0.0,
        followup_hours = life.open_loop_followup_hours,
        self_limit     = life.self_timeline_max_injected,
    )
    log.info(
        LogEvent(
            "reply.memory.recall",
            chat_id   = chat_id,
            elapsed_s = round(time.monotonic() - started, 3),
            available = recalled.available,
            chars     = {name: len(value) for name, value in recalled.blocks.items() if value},
            self      = len(recalled.self_entries) + len(recalled.stories),
            mode      = recalled.due[1] if recalled.due else "",
        )
    )
    turn.recalled_notes = recalled.note_ids
    return recalled


async def _load_reply_history(
    runtime: ChatRuntime, state: Any, chat_id: str
) -> tuple[list[StoredMessage], tuple[StoredMessage, ...]]:
    """返回长空档之后的当前会话，以及空档前最后几条仅供回忆的旧消息。"""
    recent = await state.memory_store.get_recent_async(
        chat_id, max_items=runtime.cfg.max_context_size
    )
    active = active_conversation_suffix(
        recent, idle_gap_seconds=float(runtime.cfg.memory.conversation_idle_gap_seconds)
    )
    return active, tuple(recent[: len(recent) - len(active)][-6:])


# 给群友说法和表情候选排先后时，连同这一句一起看的前面几句别人的话。
_NEARBY_LINES = 3
# 聊天记录里读图得到的画面摘要：说的是图里有什么，不参与排先后。
_IMAGE_SUMMARY_RE = re.compile(r"\[图片[：:][^\]]*\]")
# 对方点名要表情或图，或者自己发了表情：这一轮一定给可发素材。
_ASKS_FOR_MEDIA_RE = re.compile(
    r"表情|狗头|斗图|贴图|(?:发|来|整|丢|甩)(?:一?[个张点])?(?:图|照片|梗)|(?:图|照片)(?:呢|发|来)"
)


def nearby_text(text: str, earlier: Sequence[StoredMessage]) -> str:
    """眼前这几句话：这一句连同它前面（``earlier``）最近几句别人说的，图片的画面摘要去掉。"""

    said = [render_stored_message(message) for message in earlier if message.role == "user"]
    return _IMAGE_SUMMARY_RE.sub("", "\n".join([*said[-_NEARBY_LINES:], text]))


async def offered_media(
    context: Any, runtime: ChatRuntime, *, chat_id: str, text: str, earlier: Sequence[StoredMessage]
) -> str:
    """这一轮摆给她的可发素材；为空就是这一轮不提表情这回事，她写了出站标记也不发。

    对方要表情、要图时一定摆。平常只看她最近 ``RECENT_WINDOW`` 条发言（聊天和办事的都算）：带过表情、
    emoji 或波浪号这类装饰的就不摆，都没带过才摆，所以她配过一次图以后要隔这么多条才有下一次。
    ``earlier`` 是这一句之前的聊天记录。
    """

    recent = [render_stored_message(message) for message in earlier if is_own_reply(message)]
    if not _ASKS_FOR_MEDIA_RE.search(text) and any(map(has_decoration, recent[-RECENT_WINDOW:])):
        return ""
    return await build_media_candidates_block(
        context, runtime, chat_id=chat_id, nearby=nearby_text(text, earlier)
    )


def with_requested_length_room(config: LLMCallConfig, text: str) -> LLMCallConfig:
    """对方明确要长文时（“写个800字的检讨”）按字数放宽输出预算和超时，否则原样返回。"""

    length = requested_char_count(text)
    if length is not None and length.mode != "at_most":
        return config.with_room_for(length.count)
    return config


def _merge_online_life(
    online: OnlineLife, life_block: str, jargon_explanation: str, expression_block: str
) -> tuple[str, str, str]:
    """网上生活追加到已有块之后（心得在生活块里单独一段，网上看来的说法排在群友的说法后面）。空时原样返回。"""

    if online.empty:
        return life_block, jargon_explanation, expression_block
    life_block = "\n".join(
        part for part in (life_block, online.life_lines, online.heart_notes) if part
    )
    if online.slang_notes:
        jargon_explanation = "\n".join(
            part for part in (jargon_explanation, online.slang_notes) if part
        )
    if online.expression_hint:
        hint             = "网上看来的说法：" + online.expression_hint
        expression_block = f"{expression_block}\n{hint}" if expression_block else hint
    return life_block, jargon_explanation, expression_block


def _log_online_life(chat_id: str, online: OnlineLife) -> None:
    if online.empty:
        return
    log.info(
        LogEvent(
            "reply.online_life",
            chat_id          = chat_id,
            life_chars       = len(online.life_lines),
            heart_chars      = len(online.heart_notes),
            slang_chars      = len(online.slang_notes),
            expression_chars = len(online.expression_hint),
            episodes         = online.episode_count,
            term_hits        = online.term_count,
        )
    )


# 私聊回复前向 xiaoqing_companion 要对方此刻状态最多等多久（秒）：等不到就当没有，不拖慢回复
_COMPANION_TIMEOUT_SECONDS = 0.8
# 并进人物事实一节的状态摘要至多几行（排在最前的是今天的日程与待办负荷）
_COMPANION_SUMMARY_LINES = 3


async def companion_lines(context: Any, chat_id: str) -> list[str]:
    """私聊对象此刻的跨插件状态：xiaoqing_companion 的 ``companion.context`` 给的 ``summary`` 前几行。

    账本关着、插件不在、能力没签发、超时或出错时为空，回复照常进行。
    """

    result = await companion_call(
        context, "context", {"scope": chat_id}, timeout=_COMPANION_TIMEOUT_SECONDS
    )
    if result is None or not result.get("enabled"):
        return []
    summary = str(result.get("summary") or "")
    return [line for line in summary.splitlines() if line.strip()][:_COMPANION_SUMMARY_LINES]


async def _online_context(
    turn: SmalltalkTurn,
    history: list[StoredMessage],
    recalled: memory_client.Recalled,
    explained_terms: tuple[str, ...],
) -> tuple[OnlineLife, str, str]:
    hctx, event, text = turn.hctx, turn.event, turn.text
    is_private = is_private_event(event)
    # 朋友发视频给她看：只认私聊和明确对她说的话；这个会话之前请她看的一并带上，问起时她能照实说。
    watching = hctx.runtime.cfg.life.enable_watch_requests
    links    = (
        watch_requests.video_links(text, event) if watching and (is_private or turn.forced) else []
    )
    asked  = await watch_requests.pending_ids(hctx.context, hctx.chat_id) if watching else []
    online = await fetch_online_life(
        hctx.context,
        hctx.runtime,
        text            = text,
        history         = history,
        is_private      = is_private,
        chat_id         = hctx.chat_id,
        state           = hctx.state,
        topics          = recalled.topics,
        explained_terms = explained_terms,
        video_links     = links,
        watch_ids       = asked,
    )
    if online.watch_id:
        await watch_requests.remember(hctx.context, online.watch_id, event, turn.session_generation)
    life_block, loop_block = await asyncio.to_thread(
        _load_life_blocks, turn, recalled, online.shown_keys
    )
    _log_online_life(hctx.chat_id, online)
    return online, life_block, loop_block


async def _private_context(context: Any, chat_id: str, life_block: str) -> str:
    if scheduled := await scheduled_lines(context, chat_id):
        block      = "你替对方排好、到时候自己去办的事（定时任务，工具记录）：\n" + "\n".join(scheduled)
        life_block = f"{life_block}\n{block}" if life_block else block
    # 账本给的对方此刻状态（今天的日程与待办负荷）同样并进人物事实一节：她知道对方今天忙不忙。
    if status := await companion_lines(context, chat_id):
        block = (
            "你从别的插件知道的对方此刻的情况（工具记录；聊到相关的事时自然带一句，不用念给对方听）：\n"
            + "\n".join(status)
        )
        life_block = f"{life_block}\n{block}" if life_block else block
    return life_block


async def prepare_reply_generation(turn: SmalltalkTurn) -> ReplyGenerationPlan | None:
    """收集这一轮回复要用的材料；准备期间会话被重置、要接的那句已经滚出记录时返回 ``None``。"""

    hctx, event, text = turn.hctx, turn.event, turn.text
    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    history, earlier_history = await _load_reply_history(runtime, state, chat_id)
    log.info(
        LogEvent(
            "reply.generate.start",
            chat_id       = chat_id,
            forced        = turn.forced,
            history_items = len(history),
            text          = text,
        )
    )

    foreground = with_requested_length_room(runtime.cfg.llm_config("chat"), text)
    recent_bot = recent_bot_text(state, chat_id)
    # 挑群友说法要等对方这句话的向量：先发出请求，和下面的准备同时进行。
    expressions = asyncio.create_task(
        expression_context(
            runtime,
            state,
            hctx.secrets,
            chat_id,
            _IMAGE_SUMMARY_RE.sub("", text).strip(),
            recent_bot,
        )
    )
    recalled      = await recall_for_reply(turn, history)
    profile_block = "\n".join(
        part for part in (recalled.block("speaker"), recalled.block("agenda")) if part
    )
    retrieved = (
        "\n\n".join(
            part
            for part in (recalled.block("group"), recalled.block("others"), recalled.block("hits"))
            if part
        )
        if runtime.cfg.memory.enable_memory_retrieval
        else ""
    )
    memory_block = "\n\n".join(part for part in (profile_block, retrieved) if part)
    if memory_block:
        memory_block += "\n"
    earlier = [message for message in history if message.local_id != turn.local_id]
    jargon_explanation, explained_terms = await asyncio.to_thread(
        jargon_block, state, chat_id, text, recent_bot
    )
    keyword_rules, regex_rules = _select_reaction_rules(runtime, text)
    online, life_block, loop_block = await _online_context(turn, history, recalled, explained_terms)
    expression_block = await expressions
    if expression_block:
        log.info(LogEvent("reply.expression.pick", chat_id=chat_id, picked=len(expression_block)))
    life_block, jargon_explanation, expression_block = _merge_online_life(
        online, life_block, jargon_explanation, expression_block
    )
    if is_private_event(event):
        life_block = await _private_context(hctx.context, chat_id, life_block)
    tool_info_block = tool_status_context(
        state=state, bot_name=hctx.bot_name, chat_id=chat_id, event=event
    )
    media_candidates = await offered_media(
        hctx.context, runtime, chat_id=chat_id, text=text, earlier=earlier
    )
    if turn.stale_reason():
        return None
    return ReplyGenerationPlan(
        turn               = turn,
        history            = history,
        earlier_history    = earlier_history,
        foreground         = foreground,
        watch_told         = tuple(online.watch_told),
        expression_block   = expression_block,
        jargon_explanation = jargon_explanation,
        keyword_rules      = keyword_rules,
        regex_rules        = regex_rules,
        tool_info_block    = tool_info_block,
        media_candidates   = media_candidates,
        life_block         = life_block,
        open_loop_block    = loop_block,
        memory_block       = memory_block,
    )
