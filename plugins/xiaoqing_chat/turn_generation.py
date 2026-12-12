"""单轮生成：在会话锁内记录用户消息，在锁外生成回复。"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from typing import TYPE_CHECKING, Any

from core.shared.log import LogEvent

from .chat_event import event_chat_id, event_route, event_sender_name
from .chat_runtime import chat_lock
from .constants import DEFAULT_FALLBACK_IDLE_REPLIES
from .life.schedule import local_datetime
from .message_parts import build_message_parts, build_text_message_parts, normalize_message_parts
from .reply_generator import generate_reply_draft
from .reply_media import (
    event_media_items_for_memory,
    normalize_generated_reply_state,
    sync_message_parts_to_registry,
)
from .reply_payload import GeneratedSmalltalkTurn
from .runtime_state import allocate_local_id
from .store_base import get_profile_generation
from .task_scheduler import schedule_memory_persist, schedule_proactive_state_flush

if TYPE_CHECKING:
    from .chat_runtime import HandlerContext
    from .reply_payload import PreparedSmalltalkTurn
    from .runtime_state import ChatRuntime

log = logging.getLogger(__name__)


def accumulate_timing(timings: dict[str, Any], key: str, seconds: float) -> None:
    """把一段耗时累加到本轮耗时记录。"""
    timings[key] = round(float(timings.get(key, 0.0)) + seconds, 3)


def _fallback_idle_reply(runtime: ChatRuntime) -> str:
    candidates = [
        str(item or "").strip()
        for item in runtime.cfg.fallback_idle_replies
        if str(item or "").strip()
    ]
    return random.choice(candidates or DEFAULT_FALLBACK_IDLE_REPLIES)


async def generate_smalltalk_turn(
    prepared: PreparedSmalltalkTurn, event: dict[str, Any], context: Any, hctx: HandlerContext
) -> GeneratedSmalltalkTurn:
    """参与决定已在入站时完成。锁内登记用户消息，锁外生成这一轮回复。"""
    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    generated = GeneratedSmalltalkTurn()
    async with chat_lock(chat_id):
        generated.session_generation    = get_profile_generation(context.data_dir, chat_id)
        event["_xc_session_generation"] = generated.session_generation
        generated.local_id              = await ensure_user_message_recorded(
            prepared.text, event, context, runtime, state=state
        )
    generated.reply, generated.reply_parts, generated.media_marker = await _generate_reply_result(
        text          = prepared.text,
        event         = event,
        context       = context,
        runtime       = runtime,
        state         = state,
        forced        = prepared.forced,
        bot_name      = hctx.bot_name,
        secrets       = hctx.secrets,
        state_text    = prepared.mood_text,
        is_brain_chat = prepared.brain_chat_active,
        timings       = generated.timings,
    )
    if (
        (prepared.forced or prepared.is_private)
        and not generated.reply
        and not generated.reply_parts
    ):
        generated.reply       = _fallback_idle_reply(runtime)
        generated.reply_parts = build_text_message_parts(generated.reply)
    normalize_generated_reply_state(
        generated, reply_text=generated.reply, reply_parts=generated.reply_parts
    )
    return generated


def _event_message_timestamp(event: dict[str, Any]) -> float | None:
    """采用可信通道秒级时间；明显无效或来自未来的值回退到本机时钟。"""

    raw = event.get("time")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        timestamp = float(raw)
    except (TypeError, ValueError):
        return None
    if timestamp <= 0 or timestamp > time.time() + 300.0:
        return None
    return timestamp


async def ensure_user_message_recorded(
    text: str, event: dict[str, Any], context, runtime, *, state, source_plugin: str = ""
) -> str:
    chat_id = event_chat_id(event)

    state.set_last_observe_ts(chat_id, time.time())

    route             = event_route(event)
    msg_id            = event.get("message_id")
    history           = await state.memory_store.get_async(chat_id)
    existing_local_id = str(event.get("_xc_user_recorded_local_id") or "").strip()

    if not existing_local_id and msg_id is not None:
        for msg in reversed(history[-40:]):
            if msg.role == "user" and msg.message_id == msg_id and msg.from_route(route):
                existing_local_id = (msg.local_id or "").strip()
                if existing_local_id:
                    break

    if existing_local_id:
        if source_plugin:
            state.memory_store.mark_source(chat_id, existing_local_id, source_plugin)
            schedule_memory_persist(context, runtime, chat_id=chat_id)
        event["_xc_user_recorded"]          = True
        event["_xc_user_recorded_local_id"] = existing_local_id
        return existing_local_id

    local_id               = allocate_local_id(chat_id)
    cached_effective_parts = normalize_message_parts(event.get("_xc_effective_user_parts"))
    if cached_effective_parts:
        message_parts = sync_message_parts_to_registry(
            state, cached_effective_parts, context=context, runtime=runtime
        )
    else:
        message_parts = sync_message_parts_to_registry(
            state,
            build_message_parts(
                text,
                await event_media_items_for_memory(event, context=context, runtime=runtime),
                store=state.media_store,
            ),
            context = context,
            runtime = runtime,
        )
    said_at = _event_message_timestamp(event)
    state.memory_store.append(
        chat_id,
        route         = route,
        role          = "user",
        name          = event_sender_name(event),
        user_id       = event.get("user_id"),
        message_id    = msg_id,
        local_id      = local_id,
        parts         = message_parts,
        ts            = said_at,
        source_plugin = source_plugin,
    )
    schedule_memory_persist(context, runtime, chat_id=chat_id)
    if state.proactive_state.get(chat_id).recent_offers:
        from .life.proactive import report_reactions

        await asyncio.to_thread(
            state.proactive_state.observe_response,
            chat_id,
            text,
            said_at or time.time(),
        )
        await report_reactions(context, state, chat_id)
    # 节律：这条消息落在星期几的几点（只记账本开着的会话），主动开口据此等到通常有人在的时候
    moment = local_datetime(said_at)
    if state.proactive_state.note_message(
        chat_id,
        weekday = moment.weekday(),
        hour    = moment.hour,
    ):
        schedule_proactive_state_flush(context, runtime)
    log.info(LogEvent("smalltalk.memory.append_user", chat_id=chat_id, local_id=local_id))
    event["_xc_user_recorded"]          = True
    event["_xc_user_recorded_local_id"] = local_id
    return local_id


async def _generate_reply_result(**kwargs) -> tuple[str, tuple[dict[str, Any], ...], Any]:
    draft = await generate_reply_draft(**kwargs)
    if draft is None:
        return "", (), None
    reply_text  = draft.text.strip()
    reply_parts = normalize_message_parts(draft.parts)
    if reply_text and not reply_parts:
        reply_parts = build_text_message_parts(reply_text)
    return reply_text, reply_parts, draft.media_marker
