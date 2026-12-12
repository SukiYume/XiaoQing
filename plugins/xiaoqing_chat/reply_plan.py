"""回复生成计划：一次性收集上下文块、反应规则、规划目标与人设边界，供每次尝试复用。"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.shared.log import LogEvent

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime
from .chat_event import event_chat_id, event_sender_name, is_private_event
from .chat_runtime import (
    ai_route_context,
    configured_bot_name,
    llm_call_config,
    optional_capability,
    scheduled_lines,
)
from .context_builder import (
    expression_context,
    jargon_block,
    knowledge_context,
    tool_status_context,
)
from .life import watch_requests
from .life.daily_life import day_key, past_block, recent_days, refers_to_past, today_block
from .life.online import EMPTY_ONLINE_LIFE, OnlineLife, fetch_online_life
from .life.open_loops import open_loop_block
from .life.schedule import asks_about_routine, local_datetime, routine_block, routine_day_plan
from .life.self_timeline import self_timeline_block
from .llm.communication_constraints import requested_char_count
from .llm.decorations import RECENT_WINDOW, has_decoration
from .llm.gateway import LLMCallConfig
from .media.marker_resolver import build_media_candidates_block
from .memory import client as memory_client
from .memory.memory import StoredMessage, active_conversation_suffix, is_conversation_reply
from .message_parts import render_stored_message
from .persona import get_brain_chat_max_context, persona_reply_style
from .store_base import session_is_current

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ReplyGenerationPlan:
    text              : str
    event             : dict[str, Any]
    context           : Any
    runtime           : ChatRuntime
    state             : Any
    forced            : bool
    think_level       : int
    bot_name          : str
    chat_id           : str
    is_private        : bool
    history           : list[StoredMessage]
    earlier_history   : tuple[StoredMessage, ...]
    max_context_size  : int
    secrets           : dict[str, Any]
    model             : str
    foreground        : LLMCallConfig
    request_id        : str
    profile_block     : str
    knowledge_block   : str
    expression_block  : str
    jargon_explanation: str
    keyword_rules     : tuple[Any, ...]
    regex_rules       : tuple[Any, ...]
    tool_info_block   : str
    effective_identity: str
    effective_style   : str
    state_text        : str
    started_at        : float
    media_candidates  : str = ""
    # 只对这一条的额外要求（比如告别收尾），叠加在人设的说话方式之后。
    turn_note: str = ""
    # 作息底色与“你最近说过的关于自己的事”：属于角色自己的连续性，放进人物事实一节。
    life_block: str = ""
    # 当前说话人可以顺口关心的一件到期的事。
    open_loop_block: str = ""
    # 统一记忆里的群页和与这句话相关的旧事；说话人的页面在 ``profile_block``。
    memory_block: str             = ""
    watch_told  : tuple[str, ...] = ()


def _load_reply_context_blocks(
    *, runtime: ChatRuntime, state: Any, data_dir: Any, chat_id: str, text: str
) -> tuple[str, str, str, tuple[str, ...]]:
    """在事件循环外构建需要同步读取存储的提示词上下文块；最后一项是黑话块里解释了的说法。"""

    knowledge_block  = knowledge_context(runtime, state, text)
    expression_block = expression_context(runtime, state, data_dir, chat_id, text)
    jargon_explanation, explained = jargon_block(state, data_dir, chat_id, text)
    return knowledge_block, expression_block, jargon_explanation, explained


def _select_reaction_rules(
    runtime: ChatRuntime, text: str
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    keyword_rules = [
        rule
        for rule in runtime.cfg.keyword_reaction.keyword_rules
        if rule.keyword
        and rule.keyword in text
        and random.random() < max(0.0, min(1.0, rule.probability))
    ]
    regex_rules: list[Any] = []
    for rule in runtime.cfg.keyword_reaction.regex_rules:
        try:
            if (
                rule.pattern
                and re.search(rule.pattern, text)
                and random.random() < max(0.0, min(1.0, rule.probability))
            ):
                regex_rules.append(rule)
        except re.error:
            continue
    return tuple(keyword_rules), tuple(regex_rules)


def _load_life_blocks(
    *,
    runtime: ChatRuntime,
    state: Any,
    event: dict[str, Any],
    text: str,
    recalled: memory_client.Recalled,
    online_shown: Sequence[str] = (),
) -> tuple[str, str]:
    """作息底色、今天的生活、她自己的页面与近况，以及当前说话人可以顺口接的到期话头。

    对方问到过去的事时再加上前几天的生活和那几天说过的近况。话头会登记到事件上，投递后结算。
    ``online_shown`` 是网上生活这一轮已经给了细节的条目，自我页里只引用它们的行不再放。
    """

    life    = runtime.cfg.life
    parts   = []
    routine = str(event.get("_xc_routine_text") or "").strip()
    if routine:
        parts.append("作息底色：" + routine)
    moment = local_datetime()
    if life.enable_schedule_state:
        card = runtime.cfg.personality.card
        # 她当然知道自己的日程：被问到几点起、哪天有课时给整份作息，平时只给今天这一天的安排。
        asked = routine_block(card.routine) if asks_about_routine(text) else ""
        if block := asked or routine_day_plan(card, moment):
            parts.append(block)
    if life.enable_daily_life:
        if block := today_block(state.daily_life.get(day_key(moment)), moment):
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
        event["_xc_open_loop_surfaced"] = recalled.due
        loop_block                      = open_loop_block(*recalled.due)
    return "\n".join(parts), loop_block


# 这一轮的记忆取用挂在事件上，规划和生成共用。
RECALLED_KEY = "_xc_recalled"


async def recall_for_reply(
    context: Any,
    runtime: ChatRuntime,
    *,
    chat_id: str,
    event: dict[str, Any],
    text: str,
    history: Any,
) -> memory_client.Recalled:
    """这一轮从统一记忆取用的常驻块：纯内存读取，记忆不可用时是空的。

    同一轮只取用一次（取用会给用到的笔记记一次“用过”）。
    """

    cached = event.get(RECALLED_KEY)
    if isinstance(cached, memory_client.Recalled):
        return cached
    life     = runtime.cfg.life
    started  = time.monotonic()
    recalled = await memory_client.recall(
        context,
        purpose        = "reply",
        chat_id        = chat_id,
        speaker_id     = event.get("user_id"),
        speaker_name   = event_sender_name(event),
        text           = text,
        history        = list(history),
        past_days      = 4.0 if refers_to_past(text) else 0.0,
        followup_hours = float(life.open_loop_followup_hours),
        self_limit     = int(life.self_timeline_max_injected),
    )
    log.info(
        LogEvent(
            "reply.memory.recall",
            chat_id   = chat_id,
            elapsed_s = round(time.monotonic() - started, 3),
            available = recalled.available,
            chars     = {name: len(value) for name, value in recalled.blocks.items() if value},
            self      = len(recalled.self_entries) + len(recalled.stories),
            due       = recalled.due[1] if recalled.due else "",
        )
    )
    event[RECALLED_KEY] = recalled
    return recalled


async def _load_reply_history(
    runtime: ChatRuntime, state: Any, chat_id: str, max_items: int
) -> tuple[list[StoredMessage], tuple[StoredMessage, ...]]:
    """返回长空档之后的当前会话，以及空档前最后几条仅供回忆的旧消息。"""
    recent = await state.memory_store.get_recent_async(chat_id, max_items=max_items)
    active = active_conversation_suffix(
        recent, idle_gap_seconds=float(runtime.cfg.memory.conversation_idle_gap_seconds)
    )
    return active, tuple(recent[: len(recent) - len(active)][-6:])


# 对方点名要表情或图：这一轮一定给可发素材。
_ASKS_FOR_MEDIA_RE = re.compile(
    r"表情|狗头|斗图|贴图|(?:发|来|整|丢|甩)(?:一?[个张点])?(?:图|照片|梗)|(?:图|照片)(?:呢|发|来)"
)
# 平常的闲聊里，隔几条才有一条想到带表情。
_MEDIA_OFFER_PROBABILITY = 0.3


def offers_outbound_media(text: str, history: Any, *, roll: float | None = None) -> bool:
    """这一轮要不要把可发的表情和图片摆给她。

    每轮都摆着，她几乎句句想带一个表情（基线里三成的闲聊带了标记），发出前再靠代码去掉；被去掉时
    还会把表情的名字当字打在句尾。现在只在对方要表情、要图时一定给；平常她最近几条没带过装饰才有
    三成机会给，其余的轮次提示词里不出现表情这回事。
    """

    if _ASKS_FOR_MEDIA_RE.search(str(text or "")):
        return True
    recent = [
        render_stored_message(message) for message in history if is_conversation_reply(message)
    ][-RECENT_WINDOW:]
    if any(has_decoration(reply) for reply in recent):
        return False
    return (random.random() if roll is None else roll) < _MEDIA_OFFER_PROBABILITY


def with_requested_length_room(config: LLMCallConfig, text: str) -> LLMCallConfig:
    """对方明确要长文时（“写个800字的检讨”）按字数放宽输出预算和超时，否则原样返回。"""

    length = requested_char_count(text)
    if length is not None and length.mode != "at_most":
        return config.with_room_for(length.count)
    return config


def foreground_call_config(runtime: ChatRuntime, text: str) -> LLMCallConfig:
    """前台生成的调用参数，对方要长文时放宽预算。"""

    return with_requested_length_room(llm_call_config(runtime.cfg, foreground=True), text)


def _merge_online_life(
    online: OnlineLife, life_block: str, jargon_explanation: str, expression_block: str
) -> tuple[str, str, str]:
    """网上生活追加到已有块之后（心得在生活块里单独一段）；群里学到的表达优先，hint 只补空缺。空时原样返回。"""

    if online.empty:
        return life_block, jargon_explanation, expression_block
    life_block = "\n".join(
        part for part in (life_block, online.life_lines, online.heart_notes) if part
    )
    if online.slang_notes:
        jargon_explanation = "\n".join(
            part for part in (jargon_explanation, online.slang_notes) if part
        )
    if online.expression_hint and not expression_block:
        expression_block = online.expression_hint
    return life_block, jargon_explanation, expression_block


def _log_online_life(chat_id: str, online: OnlineLife) -> None:
    if online is EMPTY_ONLINE_LIFE or online.empty:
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

    companion = optional_capability(context, "companion")
    if companion is None:
        return []
    try:
        result = await asyncio.wait_for(
            companion.context({"scope": chat_id}), _COMPANION_TIMEOUT_SECONDS
        )
    except Exception as exc:
        log.info(LogEvent("reply.companion.unavailable", chat_id=chat_id, error=exc))
        return []
    if not isinstance(result, dict) or not result.get("enabled"):
        return []
    summary = str(result.get("summary") or "")
    return [line for line in summary.splitlines() if line.strip()][:_COMPANION_SUMMARY_LINES]


async def _online_context(
    context: Any,
    runtime: ChatRuntime,
    state: Any,
    event: dict[str, Any],
    text: str,
    history: list[StoredMessage],
    forced: bool,
    recalled: memory_client.Recalled,
    explained_terms: tuple[str, ...],
    current: Callable[[], bool],
) -> tuple[OnlineLife, str, str] | None:
    chat_id    = event_chat_id(event)
    is_private = is_private_event(event)
    # 朋友发视频给她看：只认私聊和明确对她说的话；这个会话之前请她看的一并带上，问起时她能照实说。
    watching = runtime.cfg.life.enable_watch_requests
    links = watch_requests.video_links(text, event) if watching and (is_private or forced) else []
    asked = await watch_requests.pending_ids(context, chat_id) if watching else []
    if not current():
        return None
    online = await fetch_online_life(
        context,
        runtime,
        text            = text,
        history         = history,
        is_private      = is_private,
        chat_id         = chat_id,
        state           = state,
        topics          = recalled.topics,
        explained_terms = explained_terms,
        video_links     = links,
        watch_ids       = asked,
    )
    if not current():
        return None
    if online.watch_id:
        await watch_requests.remember(context, online.watch_id, event)
    if not current():
        return None
    life_block, loop_block = await asyncio.to_thread(
        _load_life_blocks,
        runtime      = runtime,
        state        = state,
        event        = event,
        text         = text,
        recalled     = recalled,
        online_shown = online.shown_keys,
    )
    if not current():
        return None
    _log_online_life(chat_id, online)
    return online, life_block, loop_block


async def _private_context(
    context: Any, chat_id: str, life_block: str, current: Callable[[], bool]
) -> str:
    if scheduled := await scheduled_lines(context, chat_id):
        block      = "你替对方排好、到时候自己去办的事（定时任务，工具记录）：\n" + "\n".join(scheduled)
        life_block = f"{life_block}\n{block}" if life_block else block
    # 账本给的对方此刻状态（今天的日程与待办负荷）同样并进人物事实一节：她知道对方今天忙不忙。
    if not current():
        return life_block
    if status := await companion_lines(context, chat_id):
        block = (
            "你从别的插件知道的对方此刻的情况（工具记录；聊到相关的事时自然带一句，不用念给对方听）：\n"
            + "\n".join(status)
        )
        life_block = f"{life_block}\n{block}" if life_block else block
    return life_block


async def _media_for_reply(
    context: Any, runtime: ChatRuntime, chat_id: str, text: str, history: list[StoredMessage]
) -> str:
    if not offers_outbound_media(text, history):
        return ""
    try:
        return await build_media_candidates_block(context, runtime, chat_id=chat_id)
    except Exception:
        return ""


async def prepare_reply_generation(
    *,
    text: str,
    event: dict[str, Any],
    context: Any,
    runtime: ChatRuntime,
    state: Any,
    forced: bool,
    bot_name: str,
    secrets: dict[str, Any] | None,
    turn_note: str,
    state_text: str,
    is_brain_chat: bool,
) -> ReplyGenerationPlan | None:
    bot_name         = bot_name or configured_bot_name(context)
    chat_id          = event_chat_id(event)
    is_private       = is_private_event(event)
    max_context_size = get_brain_chat_max_context(runtime, is_brain_chat)

    def current() -> bool:
        return session_is_current(context.data_dir, chat_id, event.get("_xc_session_generation"))

    if not current():
        return None
    history, earlier_history = await _load_reply_history(runtime, state, chat_id, max_context_size)
    if not current():
        return None
    started_at = time.monotonic()
    log.info(
        LogEvent(
            "reply.generate.start",
            chat_id       = chat_id,
            forced        = forced,
            brain_chat    = is_brain_chat,
            history_items = len(history),
            text          = text,
        )
    )

    resolved_secrets = dict(secrets or ai_route_context(context, chat_id=chat_id))
    foreground = foreground_call_config(runtime, text)
    request_id = str(context.request_id or "")
    recalled   = await recall_for_reply(
        context, runtime, chat_id=chat_id, event=event, text=text, history=history
    )
    if not current():
        return None
    profile_block = "\n".join(
        part for part in (recalled.block("speaker"), recalled.block("agenda")) if part
    )
    memory_block = (
        "\n\n".join(part for part in (recalled.block("group"), recalled.block("hits")) if part)
        if runtime.cfg.memory.enable_memory_retrieval
        else ""
    )
    (
        knowledge_block,
        expression_block,
        jargon_explanation,
        explained_terms,
    ) = await asyncio.to_thread(
        _load_reply_context_blocks,
        runtime  = runtime,
        state    = state,
        data_dir = context.data_dir,
        chat_id  = chat_id,
        text     = text,
    )
    if not current():
        return None
    if knowledge_block:
        log.info(LogEvent("reply.knowledge.query", chat_id=chat_id, kb_hits=len(knowledge_block)))
    if expression_block:
        log.info(LogEvent("reply.expression.pick", chat_id=chat_id, picked=len(expression_block)))
    keyword_rules, regex_rules = _select_reaction_rules(runtime, text)
    life = await _online_context(
        context, runtime, state, event, text, history, forced, recalled, explained_terms, current
    )
    if life is None or not current():
        return None
    online, life_block, loop_block = life
    life_block, jargon_explanation, expression_block = _merge_online_life(
        online, life_block, jargon_explanation, expression_block
    )
    if is_private:
        life_block = await _private_context(context, chat_id, life_block, current)
        if not current():
            return None
    tool_info_block = tool_status_context(
        state=state, bot_name=bot_name, chat_id=chat_id, event=event
    )
    media_candidates = await _media_for_reply(context, runtime, chat_id, text, history)
    if not current():
        return None
    return ReplyGenerationPlan(
        text               = text,
        event              = event,
        context            = context,
        runtime            = runtime,
        state              = state,
        forced             = forced,
        think_level        = runtime.cfg.brain_chat.brain_think_level if is_brain_chat else 0,
        bot_name           = bot_name,
        chat_id            = chat_id,
        is_private         = is_private,
        history            = history,
        earlier_history    = earlier_history,
        max_context_size   = max_context_size,
        secrets            = resolved_secrets,
        model              = resolved_secrets.get("model", ""),
        foreground         = foreground,
        request_id         = request_id,
        profile_block      = profile_block,
        watch_told         = tuple(online.watch_told),
        knowledge_block    = knowledge_block,
        expression_block   = expression_block,
        jargon_explanation = jargon_explanation,
        keyword_rules      = keyword_rules,
        regex_rules        = regex_rules,
        tool_info_block    = tool_info_block,
        effective_identity = runtime.cfg.personality.card.facts(bot_name),
        effective_style    = persona_reply_style(runtime, is_brain_chat, bot_name),
        state_text         = state_text,
        started_at         = started_at,
        media_candidates   = media_candidates,
        turn_note          = turn_note.strip(),
        life_block         = life_block,
        open_loop_block    = loop_block,
        memory_block       = memory_block,
    )
