"""拟人智能对话的消息入口：收消息、决定是否回、交给生成与投递。"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import random
import re
import time
from typing import Any

from core.sdk.address import channel_name, scoped_owner
from core.sdk.delivery import DeliverySegments
from core.sdk.message import PluginRequest, extract_text
from core.sdk.plugin_base import Segments, segments
from core.sdk.public_errors import log_public_error
from core.shared.log import LogEvent

from .agent_bridge import AGENT_PLUGIN, MAX_AGENT_MEMORY_CHARS, answer_with_agent_or_chat
from .chat_event import (
    COMMAND_FORCED_EVENT_KEY,
    EVERYONE_MENTION_ID,
    EVERYONE_MENTION_LABEL,
    MENTION_LABELS_KEY,
    decide_attention,
    event_chat_id,
    event_plain_text,
    event_route,
    is_bot_mentioned,
    is_called_by_name,
    is_private_event,
    other_mentions,
    reply_message_ids,
    text_with_mentions,
)
from .chat_runtime import (
    HandlerContext,
    ai_route_context,
    chat_lock,
    configured_bot_name,
    is_ignored_text,
    llm_call_config,
    load_runtime,
    recent_scheduled_lines,
)
from .commands import reset_transient_conversation_state
from .constants import DEFAULT_BOT_NAME_ONLY_REPLIES, GENERATION_BUSY_REPLY, STALLED_REPLIES
from .expression.bw_expression_reflector import maybe_ask_for_reflection
from .expression.bw_reflect_tracker import tick_reflect_tracker
from .follow_ups import (
    BURST_TEXTS_KEY,
    carry_attention,
    carry_text,
    command_prefixes,
    sender_has_follow_up,
    take_carried_attention,
    take_carried_texts,
)
from .frequency_control import decide_reply
from .generation_limiter import CHAT_SUPERSEDED, GenerationLimitExceeded
from .life.closing_guard import should_stay_silent
from .life.daily_life import day_key, ensure_today
from .life.online import probe_online_life
from .life.push_log import Push, image_paths
from .life.schedule import local_datetime, routine_factor, routine_slot_now
from .life.schedule import state_text as routine_state_text
from .media.event_media import build_effective_user_text
from .memory.memory import idle_gap_before_turn, is_conversation_reply
from .message_parts import build_text_message_parts
from .persona import is_brain_chat_active
from .post_reply_tasks import spawn_life_extraction
from .reply_payload import PreparedSmalltalkTurn
from .runtime_state import SELF_MOOD_KEY, allocate_local_id, bound_state
from .task_scheduler import schedule_memory_persist, spawn_bg_task
from .turn_delivery import finalize_smalltalk_turn, spoken_line_receipt
from .turn_generation import ensure_user_message_recorded, generate_smalltalk_turn

log = logging.getLogger(__name__)

# 会话状态、重置与长空档判定


_SLEEPY_MOOD_RE = re.compile(r"困|睡|迷糊")
_QUIET_MOOD_RE  = re.compile(r"听|话少|轻一点|困")
# 上一次有任何会话来消息的时间（进程内）：心境全局一份，空档也按全局算。
_last_mood_check_at = 0.0


def _refresh_mood_state(runtime, state, *, availability: str = "free") -> str:
    """挑选或复用角色此刻的心境。

    规则：
    - 心境全局一份，不随会话变化；已有未过期的直接沿用，不再随机重摇。
    - 超过 state_force_refresh_after_idle_seconds 没有任何会话来过消息 → 视作"睡了一觉"，
      重新挑。
    - 作息是睡觉时换成犯困的心境（人设卡里有的话）；上课等忙碌时段偏向安静的心境。
    - 没有可用心境 → 按 state_probability 摇是否进入某个心境；命中后随机一个时长。
    """
    cfg               = runtime.cfg.personality
    states: list[str] = list(cfg.card.moods)
    if not states:
        return ""

    global _last_mood_check_at
    now                 = time.time()
    last_check          = _last_mood_check_at
    idle_threshold      = max(0.0, cfg.state_force_refresh_after_idle_seconds)
    _last_mood_check_at = now

    current_value = state.get_mood_state(SELF_MOOD_KEY)
    current       = current_value if isinstance(current_value, str) else ""
    if current and idle_threshold > 0 and last_check and (now - last_check) > idle_threshold:
        # 静默太久，强制让下面的逻辑走"重新决定"
        current = ""
    sleepy = [mood for mood in states if _SLEEPY_MOOD_RE.search(mood)]
    if availability == "asleep" and sleepy and current not in sleepy:
        current = ""

    if current:
        return current

    if availability == "asleep" and sleepy:
        candidates = sleepy
    else:
        if random.random() >= cfg.state_probability:
            return ""
        quiet      = [mood for mood in states if _QUIET_MOOD_RE.search(mood)]
        candidates = quiet if availability == "busy" and quiet and random.random() < 0.5 else states

    new_mood = random.choice(candidates)
    min_d    = max(60.0, cfg.state_min_duration_seconds)
    max_d    = max(min_d, cfg.state_max_duration_seconds)
    duration = random.uniform(min_d, max_d)
    state.set_mood_state(SELF_MOOD_KEY, new_mood, duration_seconds=duration)
    return new_mood


_SENSITIVE_EXTERNAL_TEXT_RE = re.compile(
    r"(?:"
    r"登录\s*token|web\s*token|api[_-]?key|secret|set[_-]?secret|password|密码|authkey|"
    r"eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{8,}"
    r")",
    re.IGNORECASE,
)

# 其他插件的长推送（APOD、arXiv）只记开头一段：知道群里刚推送过什么，又不让长篇正文刷满上下文。
_MAX_EXTERNAL_MEMORY_CHARS = 1000
_EXTERNAL_HEADLINE_CHARS   = 160

# 同一会话已有一轮在生成时，新一轮最多排队这么久；旧一轮看到新消息会在下一个检查点退出。
_CHAT_GENERATION_QUEUE_SECONDS = 20.0

# 被叫到却出了故障（模型全挂、内部异常）时说的话：像手机卡了，不许诺回头再说。

# 故障多半会持续一阵：同一会话这么久内只说一次，之后就当没接上。
_STALLED_NOTICE_GAP_SECONDS            = 600.0
_FORCED_EVENT_KEY                      = "_xc_forced"
_last_stalled_notice: dict[str, float] = {}


def _reply_after_failure(context, exc: Exception, event: dict[str, Any]) -> list[dict[str, Any]]:
    """闲聊这一轮出了故障：记 ``public_error`` 日志，聊天里不出现错误说明。

    她只是顺口接话时就当没接上；私聊或被点名时回一句“卡了”，同一会话十分钟内只说一次。
    """

    log_public_error(context, exc, component="xiaoqing_chat.smalltalk")
    if not (event.get(_FORCED_EVENT_KEY) or is_private_event(event)):
        return []
    chat_id = event_chat_id(event)
    now     = time.monotonic()
    if now - _last_stalled_notice.get(chat_id, -_STALLED_NOTICE_GAP_SECONDS) < (
        _STALLED_NOTICE_GAP_SECONDS
    ):
        return []
    for stale in [
        key for key, at in _last_stalled_notice.items() if now - at >= _STALLED_NOTICE_GAP_SECONDS
    ]:
        del _last_stalled_notice[stale]
    _last_stalled_notice[chat_id] = now
    return segments(random.choice(STALLED_REPLIES))


def _should_skip_external_bot_memory(text: str, source_plugin: str, cfg: Any) -> bool:
    source        = str(source_plugin or "").strip().lower()
    noisy_plugins = {
        str(item or "").strip().lower()
        for item in cfg.noisy_external_source_plugins
        if str(item or "").strip()
    }
    if source in noisy_plugins:
        return True
    compact = str(text or "").strip()
    if not compact:
        return True
    if len(compact) > _MAX_EXTERNAL_MEMORY_CHARS:
        return True
    return bool(_SENSITIVE_EXTERNAL_TEXT_RE.search(compact))


def _external_headline(text: str) -> str:
    """长推送的开头一段：标题加正文起头，够知道推送的是什么，后面的长篇不记。"""

    compact = " ".join(str(text or "").split())
    return compact[:_EXTERNAL_HEADLINE_CHARS].rstrip() + "…（内容较长，只记下开头）"


async def _maybe_reset_idle_conversation(
    event: dict[str, Any], runtime, state, *, chat_id: str
) -> float:
    """识别本轮前的长时间空档，并且每个事件最多重置一次。"""

    if event.get("_xc_idle_context_checked"):
        return 0.0
    event["_xc_idle_context_checked"] = True

    threshold = max(0.0, float(runtime.cfg.memory.conversation_idle_gap_seconds))
    if threshold <= 0:
        return 0.0

    history = await state.memory_store.get_recent_async(chat_id, max_items=2)
    idle_gap = float(
        idle_gap_before_turn(
            history, current_local_id=str(event.get("_xc_user_recorded_local_id") or "")
        )
    )
    if idle_gap <= threshold:
        return 0.0

    await reset_transient_conversation_state(state, chat_id)
    log.info(
        LogEvent(
            "smalltalk.context.reset_idle",
            chat_id           = chat_id,
            idle_seconds      = round(idle_gap, 3),
            threshold_seconds = round(threshold, 3),
        )
    )
    return idle_gap


# 入站聊天与外部出站动作观察


async def handle_smalltalk(request: PluginRequest, context: Any) -> Segments:
    try:
        hctx = HandlerContext.from_event(request.event, context, runtime=load_runtime(context))
        return await _maybe_reply_smalltalk(request.text, request.event, context, hctx=hctx)
    except Exception as exc:
        return _reply_after_failure(context, exc, request.event)


def _chat_text_with_addressee(clean_text: str, event: dict[str, Any], bot_name: str) -> str:
    """恢复 Core 为命令路由剥掉的句首称呼，聊天历史才能分清这句话是对谁说的。"""

    text = str(clean_text or "").strip()
    if event.get(MENTION_LABELS_KEY):
        text = text_with_mentions(event) or text
    if not text and bot_name and is_bot_mentioned(event):
        return f"@{bot_name}"
    if not text or not bot_name or text.startswith(bot_name):
        return text
    if event_plain_text(event).startswith(bot_name) or is_bot_mentioned(event):
        return f"{bot_name}，{text}"
    return text


async def _label_other_mentions(event: dict[str, Any], state, chat_id: str) -> None:
    """给本轮 @ 的其他成员取展示名：优先用段内名字，其次用群里最近的发言名。"""

    if MENTION_LABELS_KEY in event:
        return
    mentions = other_mentions(event)
    if not mentions:
        event[MENTION_LABELS_KEY] = {}
        return
    known: dict[str, str] = {}
    if any(not name and target != EVERYONE_MENTION_ID for target, name in mentions):
        for message in await state.memory_store.get_recent_async(chat_id, max_items=200):
            if message.role == "user" and message.user_id is not None and message.name:
                known[str(message.user_id)] = message.name
    labels: dict[str, str] = {}
    for target, name in mentions:
        if target == EVERYONE_MENTION_ID:
            labels[target] = EVERYONE_MENTION_LABEL
        else:
            labels[target] = f"@{name or known.get(target) or f'用户{target}'}"
    event[MENTION_LABELS_KEY] = labels


async def _chat_text_for_turn(
    clean_text: str, event: dict[str, Any], bot_name: str, state, chat_id: str
) -> str:
    await _label_other_mentions(event, state, chat_id)
    return _chat_text_with_addressee(clean_text, event, bot_name)


def _command_token(text: str) -> str:
    stripped = str(text or "").strip()
    return stripped.split(maxsplit=1)[0].lower() if stripped else ""


def _is_prefixed_xc_command_observation(clean_text: str, event: dict[str, Any], context) -> bool:
    if _command_token(clean_text) == "xc":
        return True

    raw_text = event_plain_text(event)
    if not raw_text:
        return False

    for prefix in command_prefixes(context):
        if raw_text.startswith(prefix) and _command_token(raw_text[len(prefix) :]) == "xc":
            return True
    return False


async def observe_message(request: PluginRequest, context: Any) -> Segments:
    try:
        runtime = load_runtime(context)
        if not runtime.cfg.enable_smalltalk:
            return []

        if _is_prefixed_xc_command_observation(request.text, request.event, context):
            return []

        chat_id = event_chat_id(request.event)
        state   = bound_state(context)
        text    = await build_effective_user_text(
            await _chat_text_for_turn(
                request.text, request.event, configured_bot_name(context), state, chat_id
            ),
            request.event,
            context = context,
            runtime = runtime,
        )
        if not text:
            return []
        if is_ignored_text(text, runtime):
            return []

        async with chat_lock(chat_id):
            await ensure_user_message_recorded(text, request.event, context, runtime, state=state)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.observe_message")
        return []
    return []


def _outgoing_action_chat_event(action: dict[str, Any]) -> dict[str, Any] | None:
    target = action.get("target")
    if action.get("kind") != "send_message" or not isinstance(target, dict):
        return None
    key = "group_id" if target["kind"] == "group" else "user_id"
    return {"channel_id": action["channel_id"], key: target["target_id"]}


async def observe_outgoing_action(payload: dict[str, Any], context) -> None:
    """把已投递的插件消息记入对应会话。"""
    action        = payload["action"]
    source_plugin = payload["source_plugin"]
    if action.get("sensitive"):
        return
    try:
        runtime = load_runtime(context)
        if not runtime.cfg.enable_smalltalk:
            return

        event = _outgoing_action_chat_event(action)
        if event is None:
            return
        if source_plugin == "xiaoqing_chat":
            # 聊天自己的回复在发送回执提交时已经连同消息 ID 记下；审查提示等其他外发不进对话。
            return

        text      = extract_text(action["segments"]).strip()
        full_text = text
        if source_plugin == AGENT_PLUGIN:
            # 群友常常只引用结果接着说；记不下这条，就认不出那是在跟小青说话。
            text = text[:MAX_AGENT_MEMORY_CHARS]
        elif len(
            text.strip()
        ) > _MAX_EXTERNAL_MEMORY_CHARS and not _SENSITIVE_EXTERNAL_TEXT_RE.search(text):
            text = _external_headline(text)
        if is_ignored_text(text, runtime):
            return
        if _should_skip_external_bot_memory(text, source_plugin, runtime.cfg):
            return

        chat_id = event_chat_id(event)
        state   = bound_state(context)
        async with chat_lock(chat_id):
            result_message_id = action.get("result_message_id")
            local_id          = allocate_local_id(chat_id)
            state.memory_store.append(
                chat_id,
                route         = event_route(event),
                role          = "assistant",
                name          = configured_bot_name(context),
                message_id    = result_message_id,
                local_id      = local_id,
                parts         = build_text_message_parts(text),
                source_plugin = source_plugin,
            )
            schedule_memory_persist(context, runtime, chat_id=chat_id)
            if source_plugin != AGENT_PLUGIN:
                # 对话里长推送只记开头；全文和配图另存一份，她想就这条推送说点什么时看得到。
                await asyncio.to_thread(
                    state.push_log.append,
                    chat_id,
                    Push(
                        ts       = time.time(),
                        source   = source_plugin,
                        local_id = local_id,
                        text     = full_text,
                        images   = image_paths(action["segments"]),
                    ),
                )
            log.info(
                LogEvent(
                    "smalltalk.memory.append_external_bot",
                    chat_id       = chat_id,
                    local_id      = local_id,
                    source_plugin = source_plugin,
                )
            )
            history = (
                list(await state.memory_store.get_recent_async(chat_id, max_items=12))
                if source_plugin == AGENT_PLUGIN
                else []
            )
        if history:
            # agent 的后台结果是小青自己交付的：答应过的事据此结掉，新的说法也记下来；
            # 有排上的定时任务撑着的承诺照样记（定时任务取这个会话最近一次的）。
            spawn_life_extraction(
                context,
                runtime,
                state,
                chat_id  = chat_id,
                bot_name = configured_bot_name(context),
                secrets=ai_route_context(context, chat_id=chat_id),
                history = history,
                source  = "agent",
                backing = recent_scheduled_lines(chat_id),
            )
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.observe_outgoing")
        return


# 单轮生成、记忆提交与投递编排


async def _resolve_attention(text: str, event: dict[str, Any], hctx: HandlerContext):
    """判断本轮是否在叫机器人、是否必须回复，并记录接收日志。"""

    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    brain_chat_enabled = runtime.cfg.brain_chat.enable_private_brain_chat
    direct_mentioned   = is_bot_mentioned(event)
    is_private         = is_private_event(event)
    command_forced     = bool(event.get(COMMAND_FORCED_EVENT_KEY))
    # @ 了别人、没 @ 她时，句子里的名字多半是在跟别人说她。
    called_by_name = (
        not is_private
        and (direct_mentioned or not other_mentions(event))
        and is_called_by_name(text, hctx.bot_name)
    )
    attention = await decide_attention(
        event                     = event,
        state                     = state,
        chat_id                   = chat_id,
        is_private                = is_private,
        command_forced            = command_forced,
        direct_mentioned          = direct_mentioned,
        enable_private_brain_chat = brain_chat_enabled,
        called_by_name            = called_by_name,
    )
    # 他上一条是在跟她说话、她等他说完没回：接着发的这一条也算在跟她说（@ 了别人的除外）。
    continued = take_carried_attention(event) and not other_mentions(event)
    if continued and not attention.forced:
        attention = dataclasses.replace(
            attention, mentioned=True, forced=True, force_reason="continued"
        )
    log.info(
        LogEvent(
            "smalltalk.recv",
            chat_id            = chat_id,
            is_private         = is_private,
            mentioned          = attention.mentioned,
            direct_mentioned   = direct_mentioned,
            called_by_name     = called_by_name,
            reply_to_bot       = attention.reply_to_bot,
            forced             = attention.forced,
            force_reason_code  = attention.force_reason,
            continued          = continued,
            brain_chat_enabled = brain_chat_enabled,
            msg_id             = event.get("message_id"),
            user_id            = event.get("user_id"),
            group_id           = event.get("group_id"),
            text               = text,
            new_emoji_count    = max(0, int(event.get("_xc_new_emoji_count", 0) or 0)),
        )
    )
    return attention, is_private


async def _log_reply_gate_skip(hctx: HandlerContext, text: str) -> None:
    decision = hctx.state.get_reply_gate_decision(hctx.chat_id)
    fields   = decision.as_log_fields() if decision is not None else {}
    fields.setdefault("reason_code", "reply_gate")
    fields["text"] = text
    log.info(LogEvent("smalltalk.no_reply", chat_id=hctx.chat_id, **fields))


def _spawn_expression_reflection(context, hctx: HandlerContext) -> None:
    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    reflection = runtime.cfg.reflection
    bg = llm_call_config(runtime.cfg, foreground=False)

    async def _run_reflection() -> None:
        await tick_reflect_tracker(
            operator_chat_id = chat_id,
            memory_store     = state.memory_store,
            expr_store       = state.bw_expr_store,
            tracker_store    = state.bw_tracker_store,
            secrets          = hctx.secrets,
            bot_name         = hctx.bot_name,
            **bg.request_controls(),
        )
        await maybe_ask_for_reflection(
            context              = context,
            expr_store           = state.bw_expr_store,
            tracker_store        = state.bw_tracker_store,
            operator_user_id     = reflection.operator_user_id,
            operator_group_id    = reflection.operator_group_id,
            min_interval_seconds = float(reflection.min_interval_seconds),
            ask_per_check        = int(reflection.ask_per_check),
        )

    spawn_bg_task(context, _run_reflection(), name=f"reflection:{chat_id}")
    log.info(LogEvent("smalltalk.reflection.spawn", chat_id=chat_id))


async def _private_closing_settled(text: str, event: dict[str, Any], hctx: HandlerContext) -> bool:
    """私聊里对方只回了句收尾，而角色已经收过尾：这一轮不接话，避免互道晚安停不下来。"""

    life = hctx.runtime.cfg.life
    if not life.enable_private_closing_guard or event.get(COMMAND_FORCED_EVENT_KEY):
        return False
    history = await hctx.state.memory_store.get_recent_async(hctx.chat_id, max_items=8)
    return should_stay_silent(
        text,
        history,
        now                = time.time(),
        window_seconds     = float(life.closing_guard_window_seconds),
        current_message_id = event.get("message_id"),
    )


def spawn_daily_life(context, runtime, state, secrets: dict[str, Any], *, bot_name: str) -> None:
    """今天的生活小事还没安排时在后台安排一次；早上的定时任务通常已经做过。"""

    if not runtime.cfg.life.enable_daily_life:
        return
    if state.daily_life.get(day_key(local_datetime())) is not None:
        return
    card = runtime.cfg.personality.card

    async def generate() -> None:
        await ensure_today(
            store   = state.daily_life,
            persona = card.facts(bot_name),
            routine = card.routine,
            secrets = secrets,
            llm=llm_call_config(runtime.cfg, foreground=False),
            online_life=await probe_online_life(context, runtime),
        )

    spawn_bg_task(context, generate(), name="daily_life:today")


# 她发言之后这么久以内紧跟着的那句话，才算在接她的话。
_FOLLOW_UP_WINDOW_SECONDS = 120.0


async def _group_audience(
    text: str, event: dict[str, Any], hctx: HandlerContext
) -> tuple[bool, bool]:
    """返回是否在叫别的群友、是否紧接着她的发言；已确认叫她的消息不经过这里。"""
    if other_mentions(event) or reply_message_ids(event):
        return True, False
    recent = await hctx.state.memory_store.get_recent_async(hctx.chat_id, max_items=30)
    sender = str(event.get("user_id") or "")
    if any(
        msg.role == "user" and str(msg.user_id) != sender and msg.name and text.startswith(msg.name)
        for msg in recent
    ):
        return True, False
    current = event.get("message_id")
    for msg in reversed(recent):
        if current is not None and msg.role == "user" and msg.message_id == current:
            continue
        return False, is_conversation_reply(msg) and time.time() - float(
            msg.ts or 0.0
        ) <= _FOLLOW_UP_WINDOW_SECONDS
    return False, False


def _apply_routine(event: dict[str, Any], hctx: HandlerContext) -> float:
    """按人设卡〔作息〕记下此刻的作息底色和延迟乘数，返回普通群聊插话概率的乘数。"""

    life = hctx.runtime.cfg.life
    if not life.enable_schedule_state:
        return 1.0
    try:
        slot = routine_slot_now(hctx.runtime.cfg.personality.card, local_datetime())
    except ValueError:
        return 1.0
    event["_xc_routine_text"]         = routine_state_text(slot)
    event["_xc_routine_availability"] = slot.availability if slot is not None else "free"
    if not life.schedule_affects_pacing:
        return 1.0
    event["_xc_delay_factor"] = routine_factor(
        slot, busy=life.busy_delay_factor, asleep=life.asleep_delay_factor
    )
    return routine_factor(
        slot, busy=life.busy_participation_factor, asleep=life.asleep_participation_factor
    )


async def _prepare_smalltalk_turn(
    clean_text: str, event: dict[str, Any], context, hctx: HandlerContext
) -> PreparedSmalltalkTurn | None:
    """重建有效输入并完成召唤判断与回复门控；本轮不该回复时返回 None。"""

    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    text = await build_effective_user_text(
        await _chat_text_for_turn(clean_text, event, hctx.bot_name, state, chat_id),
        event,
        context = context,
        runtime = runtime,
    )
    if is_ignored_text(text, runtime):
        log.info(LogEvent("smalltalk.ignore", chat_id=chat_id, text=text))
        return None

    async with chat_lock(chat_id):
        await _maybe_reset_idle_conversation(event, runtime, state, chat_id=chat_id)

    attention, is_private = await _resolve_attention(text, event, hctx)
    event[_FORCED_EVENT_KEY] = attention.forced
    if is_private and await _private_closing_settled(text, event, hctx):
        log.info(LogEvent("smalltalk.closing_silence", chat_id=chat_id, text=text))
        return None
    routine_factor = _apply_routine(event, hctx)
    spawn_daily_life(context, runtime, state, hctx.secrets, bot_name=hctx.bot_name)
    elsewhere, followup = (
        (False, False)
        if attention.forced or is_private
        else await _group_audience(text, event, hctx)
    )
    reply_gate_allowed = attention.forced or await decide_reply(
        runtime,
        state,
        chat_id,
        text,
        is_private,
        runtime.cfg.brain_chat.enable_private_brain_chat,
        routine_factor      = routine_factor,
        follows_own_reply   = followup,
        addressed_elsewhere = elsewhere,
    )
    if not reply_gate_allowed:
        await _log_reply_gate_skip(hctx, text)
        return None
    if runtime.cfg.reflection.enable_expression_reflection:
        _spawn_expression_reflection(context, hctx)

    return PreparedSmalltalkTurn(
        text              = text,
        mentioned         = attention.mentioned,
        is_private        = is_private,
        forced            = attention.forced,
        force_reason      = attention.force_reason,
        brain_chat_active = is_brain_chat_active(runtime, is_private),
        mood_text         = _refresh_mood_state(
            runtime, state, availability=str(event.get("_xc_routine_availability") or "free")
        ),
    )


async def _yields_to_follow_up(
    prepared: PreparedSmalltalkTurn, event: dict[str, Any], context, hctx: HandlerContext
) -> bool:
    """对方还在接着发消息：这一条记下不回，等排在后面的那一轮看着完整的几条一起回。

    显式命令（``/xc 内容``）照常回复。
    """

    if event.get(COMMAND_FORCED_EVENT_KEY) or not sender_has_follow_up(event, context):
        return False
    async with chat_lock(hctx.chat_id):
        await ensure_user_message_recorded(
            prepared.text, event, context, hctx.runtime, state=hctx.state
        )
    if prepared.forced:
        carry_attention(event)
    carry_text(event, prepared.text)
    log.info(
        LogEvent(
            "smalltalk.yield_to_follow_up",
            chat_id = hctx.chat_id,
            phase   = "before_generation",
            forced  = prepared.forced,
        )
    )
    return True


async def _maybe_reply_smalltalk(
    clean_text: str, event: dict[str, Any], context, *, hctx: HandlerContext | None = None
) -> list[dict[str, Any]]:
    """协调闲聊门控、限流、生成和投递确认。

    准备阶段先重建有效输入并完成 attention/频率门控；进入生成配额后才确保用户消息
    已记录，并在锁外生成回复。机器人状态只在外发成功后提交，摘要和表达
    学习等后台任务也只在投递确认后启动。
    """
    hctx    = hctx or HandlerContext.from_event(event, context)
    runtime = hctx.runtime

    if not runtime.cfg.enable_smalltalk:
        return []

    t0       = time.monotonic()
    prepared = await _prepare_smalltalk_turn(clean_text, event, context, hctx)
    # 前几条让出来的话先取走：没准备成（被门控挡下）的轮次也要取，不能留给更后面不相干的消息。
    event[BURST_TEXTS_KEY] = take_carried_texts(event)
    if prepared is None:
        return []
    if await _yields_to_follow_up(prepared, event, context, hctx):
        return []

    async def chat(deciding: asyncio.Task[Any] | None) -> list[dict[str, Any]]:
        return await _reply_with_chat(
            prepared, event, context, hctx, started_at=t0, deciding=deciding
        )

    return await answer_with_agent_or_chat(prepared, event, context, hctx, chat)


async def _reply_with_chat(
    prepared: PreparedSmalltalkTurn,
    event: dict[str, Any],
    context,
    hctx: HandlerContext,
    *,
    started_at: float,
    deciding: asyncio.Task[Any] | None,
) -> list[dict[str, Any]]:
    """在生成名额内生成并投递聊天回复；``deciding`` 是同时进行的 agent 判断。"""

    runtime    = hctx.runtime
    user_scope = scoped_owner(channel_name(), event["user_id"])
    try:
        async with hctx.state.generation_limiter.admit(
            chat_id                    = hctx.chat_id,
            user_id                    = user_scope,
            max_global                 = runtime.cfg.max_generation_inflight_global,
            max_per_chat               = runtime.cfg.max_generation_inflight_per_chat,
            max_per_user               = runtime.cfg.max_generation_inflight_per_user,
            max_calls_per_user_per_day = runtime.cfg.max_generation_calls_per_user_per_day,
            chat_wait_seconds          = _CHAT_GENERATION_QUEUE_SECONDS,
        ):
            generated = await generate_smalltalk_turn(prepared, event, context, hctx)
            if deciding is not None and await asyncio.shield(deciding) is not None:
                # 生成比 agent 的判断先完成，而 agent 要接手：这次的聊天回复不发。
                return []
            return await finalize_smalltalk_turn(
                prepared, generated, event, context, hctx, started_at=started_at
            )
    except GenerationLimitExceeded as exc:
        log.info(
            LogEvent(
                "smalltalk.generation_limited",
                chat_id = hctx.chat_id,
                limit   = str(exc),
                forced  = prepared.forced,
            )
        )
        # 被同会话更新的消息顶替时由新一轮接手，不再发忙碌提示。
        if not prepared.forced or str(exc) == CHAT_SUPERSEDED:
            return []
        return segments(GENERATION_BUSY_REPLY)


# 应完这一声，同一个人这么久以内说的下一句算在接着跟她说。
NAME_CALL_FOLLOW_SECONDS = 60.0

_last_reply: dict[str, str] = {}


def _pick(replies: list[str], chat_id: str) -> str:
    """随机挑一句；有得选时不和这个会话上一次用的那句重复。"""

    choices = [reply for reply in replies if reply != _last_reply.get(chat_id)] or replies
    text    = random.choice(choices)
    if len(_last_reply) > 512:
        _last_reply.clear()
    _last_reply[chat_id] = text
    return text


async def call_bot_name_only(request: PluginRequest, context: Any) -> Segments:
    """Core 在只喊名字、只 @ 她时调用：一句预设短应答，发出后记进聊天记录。"""

    event = request.event
    try:
        runtime = load_runtime(context)
        replies = [str(item).strip() for item in runtime.cfg.bot_name_only_replies]
        replies = [item for item in replies if item] or list(DEFAULT_BOT_NAME_ONLY_REPLIES)
        chat_id = event_chat_id(request.event)
        carry_attention(event, seconds=NAME_CALL_FOLLOW_SECONDS)
        if sender_has_follow_up(event, context):
            log.info(LogEvent("smalltalk.name_call.yield", chat_id=chat_id))
            return []
        async with chat_lock(chat_id):
            await ensure_user_message_recorded(
                request.text or f"@{configured_bot_name(context)}",
                event,
                context,
                runtime,
                state=bound_state(context),
            )
        text = _pick(replies, chat_id)
        log.info(LogEvent("smalltalk.name_call", chat_id=chat_id, text=text))
        receipt = spoken_line_receipt(context, runtime, chat_id, text)
        return DeliverySegments(segments(text), receipt)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.name_call")
        return []
