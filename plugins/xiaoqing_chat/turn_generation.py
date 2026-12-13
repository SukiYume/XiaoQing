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
from .life.schedule import local_datetime
from .message_parts import build_message_parts, build_text_message_parts, normalize_message_parts
from .reply_generator import generate_reply_draft
from .reply_media import (
    event_media_items_for_memory,
    sync_message_parts_to_registry,
)
from .runtime_state import allocate_local_id
from .store_base import get_profile_generation
from .task_scheduler import schedule_memory_persist, schedule_proactive_state_flush

if TYPE_CHECKING:
    from .reply_payload import SmalltalkTurn

log = logging.getLogger(__name__)


def accumulate_timing(timings: dict[str, Any], key: str, seconds: float) -> None:
    """把一段耗时累加到本轮耗时记录。"""
    timings[key] = round(timings.get(key, 0.0) + seconds, 3)


async def generate_smalltalk_turn(turn: SmalltalkTurn) -> tuple[dict[str, Any], ...]:
    """参与决定已在入站时完成。锁内登记用户消息，锁外生成这一轮回复；没有可发的回复时返回空。"""

    hctx = turn.hctx
    async with chat_lock(hctx.chat_id):
        turn.session_generation              = get_profile_generation(hctx.data_dir, hctx.chat_id)
        turn.event["_xc_session_generation"] = turn.session_generation
        turn.local_id                        = await ensure_user_message_recorded(
            turn.text, turn.event, hctx.context, hctx.runtime, state=hctx.state
        )
    draft = await generate_reply_draft(turn)
    if draft is not None:
        return draft.parts
    if turn.forced:
        return build_text_message_parts(random.choice(hctx.runtime.cfg.fallback_idle_replies))
    return ()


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
    chat_id                = event_chat_id(event)
    route                  = event_route(event)
    msg_id                 = event.get("message_id")
    history                = await state.memory_store.get_async(chat_id)
    existing_local_id: str = event.get("_xc_user_recorded_local_id", "")

    if not existing_local_id and msg_id is not None:
        for msg in reversed(history[-40:]):
            if msg.role == "user" and msg.message_id == msg_id and msg.from_route(route):
                existing_local_id = msg.local_id
                if existing_local_id:
                    break

    if existing_local_id:
        if source_plugin:
            state.memory_store.mark_source(chat_id, existing_local_id, source_plugin)
            schedule_memory_persist(context, runtime, chat_id=chat_id)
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
    event["_xc_user_recorded_local_id"] = local_id
    return local_id
