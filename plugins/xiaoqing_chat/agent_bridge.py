"""把明确叫小青的一轮先交给 xiaoqing_agent 判断。

agent 能用哪些工具由发起人自己的权限决定。能力缺失或 agent 关闭时直接走聊天；判断是闲聊时
用同时在生成的那份聊天回复；判断或执行失败时回到聊天流程，对外表现与未安装 agent 时一致。

办事时说给对方的话和聊天回复是同一个人说的，发出前走聊天回复的收尾（``reply_generator.finish_reply_text``）：
当轮回复在这里收尾，agent 自己主动发出的话（后台任务的结果、定时任务的回报、进度）经 ``chat.finish_text``
服务收尾。当轮回复还和聊天回复共用可发素材：这一轮该摆素材时，写法和候选随口吻提醒交给 agent，她在一句
轻松的短回复里写了出站标记就换成真实的表情发出；其余办事的话只发文字。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from typing import Any

from core.sdk.capabilities import service_text
from core.sdk.delivery import DeliveryReceipt, DeliverySegments
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY
from core.sdk.message import extract_text, iter_message_segments, sender_display_name
from core.shared.log import LogEvent
from core.shared.text import MIN_REDACT_CHARS

from .chat_event import event_route, event_sender_name, reply_message_ids
from .chat_history import image_parts as stored_image_parts
from .chat_runtime import (
    HandlerContext,
    chat_lock,
    optional_capability,
    optional_service,
    scheduled_lines,
)
from .follow_ups import burst_text, carry_attention, sender_has_follow_up
from .life import watch_requests
from .life.daily_life import pursuits_block
from .life.extract import AGENT_SOURCE
from .life.online import probe_online_life
from .life.schedule import local_datetime
from .life.self_timeline import self_timeline_block
from .llm.decorations import MAX_CASUAL_CHARS
from .llm.media_evidence import media_part_is_readable
from .llm.postprocess import drop_lone_full_stops
from .llm.prompt_builder import outbound_media_prompt, recent_style_note
from .media.marker_resolver import ResolvedMarker, marker_media_part
from .media.sources import figures_inbox_dir
from .memory import client as memory_client
from .memory.memory import StoredMessage
from .message_parts import (
    build_text_message_parts,
    merge_reply_media_parts,
    normalize_message_parts,
    render_stored_message,
)
from .post_reply_tasks import spawn_life_extraction
from .reply_generator import finish_reply_text
from .reply_media import mark_reply_media_used, sync_message_parts_to_registry
from .reply_payload import SmalltalkTurn, build_reply_payload_from_parts
from .reply_plan import offered_media
from .runtime_state import allocate_local_id, bound_state
from .store_base import get_profile_generation, session_is_current
from .task_scheduler import schedule_memory_persist, spawn_bg_task
from .turn_generation import ensure_user_message_recorded

log = logging.getLogger(__name__)

AGENT_PLUGIN = "xiaoqing_agent"
# agent 交付的结果就是小青说的话：写进聊天记录时太长就截短，不像其他插件的长输出那样整条跳过。
MAX_AGENT_MEMORY_CHARS = 1000
# agent 自己会把判断和当轮等待控制在这之内；这里再兜一层，防止拖住整条会话。
_AGENT_DECIDE_TIMEOUT_SECONDS = 25.0
_AGENT_TURN_TIMEOUT_SECONDS   = 50.0
_HISTORY_ITEMS                = 12
# 收尾和口吻提醒要看她最近说过的话：比交给 agent 的聊天多取一些。
_STYLE_ITEMS           = 40
_QUOTE_TIMEOUT_SECONDS = 5.0
_MAX_QUOTED_CHARS      = 2000


def _image_urls(message: Any) -> list[str]:
    urls: list[str] = []
    for segment in iter_message_segments(message):
        if segment.get("type") != "image":
            continue
        data = segment.get("data") or {}
        url  = str(data.get("url") or data.get("file") or "")
        if url.startswith(("http://", "https://")):
            urls.append(url)
    return urls


async def _quoted_message(event: dict[str, Any], context: Any) -> tuple[str, list[str]]:
    """取回被引用消息的文字与图片；“把这张图……”这类要求常常指向引用的消息。"""

    reply_ids = reply_message_ids(event)
    media     = optional_capability(context, "channel_media")
    if not reply_ids or media is None:
        return "", []
    try:
        data = await asyncio.wait_for(media.get_message(reply_ids[0]), _QUOTE_TIMEOUT_SECONDS)
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.quote_failed", error=exc))
        return "", []
    message = data.get("message")
    name    = sender_display_name(data.get("sender"))
    text    = extract_text(message).strip()[:_MAX_QUOTED_CHARS]
    if text and name:
        text = f"{name}: {text}"
    return text, _image_urls(message)


def _image_files(event: dict[str, Any]) -> list[str]:
    """xiaoqing_chat 已经下载并校验过的本轮图片，agent 可以直接打开本地文件。"""

    paths = [item.cached_path for item in event.get("_xc_rendered_media_items") or ()]
    return [str(path) for path in paths if path is not None and path.is_file()]


async def _recent_history(
    hctx: HandlerContext, event: dict[str, Any]
) -> tuple[list[dict[str, Any]], StoredMessage | None, list[StoredMessage]]:
    """交给 agent 的最近聊天（图片带识图描述）、发起人引用的那条记录，以及这段聊天记录本身。

    办事回复已在 agent 自己的会话里。只有明确引用时才从聊天记录再带过去。
    更早的内容由 agent 按需用 chat_history 查。
    """

    current   = event.get("message_id")
    reply_ids = reply_message_ids(event)
    store     = hctx.state.memory_store
    # 引用的那条可能很早：整个本地存档里找；没有引用时只取最近几条。
    history = await (
        store.get_async(hctx.chat_id)
        if reply_ids
        else store.get_recent_async(hctx.chat_id, max_items=_STYLE_ITEMS + 1)
    )
    history = [
        item
        for item in history
        if not (
            item.role == "user"
            and current is not None
            and item.message_id == current
            and item.from_route(event_route(event))
        )
    ]
    referenced = None
    if reply_ids:
        referenced = next(
            (
                item
                for item in reversed(history)
                if item.from_route(event_route(event))
                and any(str(remote_id) == reply_ids[0] for remote_id in item.remote_ids())
            ),
            None,
        )
    recent = history[-_HISTORY_ITEMS:]
    if referenced is not None and not any(item is referenced for item in recent):
        recent = [referenced, *recent[1:]]
    return (
        [
            {
                "role"   : item.role,
                "name"   : item.name,
                "user_id": item.user_id,
                "text"   : render_stored_message(item),
                "ts"     : item.ts,
                **(
                    {"media": True}
                    if any(part["kind"] in {"image", "emoji"} for part in item.parts)
                    else {}
                ),
                **({"referenced": True} if item is referenced else {}),
            }
            for item in recent
            if item is referenced or item.role != "assistant" or item.source_plugin != AGENT_PLUGIN
        ],
        referenced,
        history[-_STYLE_ITEMS:],
    )


async def _record_agent_reply(
    reply_text: str,
    sticker: dict[str, Any] | None,
    hctx: HandlerContext,
    message_ids: tuple[Any, ...],
    generation: str,
) -> None:
    """回复确认发出后才记成小青的发言，连同发出的全部消息 ID 一起写入；
    群友引用其中任何一条接着说时，都能认出是在跟小青说。``sticker`` 是随这条回复发出的表情，
    和文字记在同一条里，并登记一次使用。
    """

    context, runtime, state, chat_id = hctx.context, hctx.runtime, hctx.state, hctx.chat_id
    history: list[Any] = []
    async with chat_lock(chat_id):
        if not session_is_current(context.data_dir, chat_id, generation):
            return
        if reply_text or sticker:
            parts = build_text_message_parts(reply_text[:MAX_AGENT_MEMORY_CHARS])
            if sticker is not None:
                parts = sync_message_parts_to_registry(
                    state,
                    merge_reply_media_parts(parts, (sticker,)),
                    context = context,
                    runtime = runtime,
                )
                spawn_bg_task(
                    context,
                    asyncio.to_thread(mark_reply_media_used, context, parts),
                    name=f"reply_media_used:{chat_id}",
                )
            state.memory_store.append(
                chat_id,
                route         = context.principal.conversation_scope,
                role          = "assistant",
                name          = hctx.bot_name,
                local_id      = allocate_local_id(chat_id),
                parts         = parts,
                source_plugin = AGENT_PLUGIN,
                message_ids   = message_ids,
            )
            schedule_memory_persist(context, runtime, chat_id=chat_id)
            history = list(
                await state.memory_store.get_recent_async(chat_id, max_items=_HISTORY_ITEMS)
            )
        state.set_last_reply_ts(chat_id, time.time())
    # 办事回复里答应以后再办的事，有排上的定时任务撑着才记成她的承诺（说好的时间照它），
    # 之后聊天和 agent 都知道自己还欠着什么；其余办事进度由工具兑现，不记。
    backing = await scheduled_lines(context, chat_id)
    spawn_life_extraction(
        context,
        runtime,
        state,
        chat_id  = chat_id,
        bot_name = hctx.bot_name,
        secrets  = hctx.secrets,
        history  = history,
        source   = AGENT_SOURCE,
        backing  = backing,
    )


async def _report_delivery(context: Any, task_id: str, delivered: bool | None) -> None:
    """把当轮回复发没发出去告诉 agent，任务记录据此标出没送达的结果。"""

    agent = optional_service(context, "agent.report_delivery")
    if agent is None or not task_id:
        return
    try:
        await agent({"task_id": task_id, "delivered": delivered})
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.delivery_report_failed", error=exc))


def _agent_reply_receipt(
    reply_text: str, sticker: dict[str, Any] | None, task_id: str, hctx: HandlerContext
) -> DeliveryReceipt:
    context    = hctx.context
    generation = get_profile_generation(context.data_dir, hctx.chat_id)

    async def commit() -> None:
        await _record_agent_reply(reply_text, sticker, hctx, receipt.message_ids, generation)
        await _report_delivery(context, task_id, True)

    async def rollback() -> None:
        log.info(
            LogEvent(
                "smalltalk.agent.delivery_failed", chat_id=hctx.chat_id, reply_chars=len(reply_text)
            )
        )
        await _report_delivery(context, task_id, False)

    async def unknown() -> None:
        # 回执丢失时按已发出记进聊天记录：对方可能已经看到了这条回复。
        await _record_agent_reply(reply_text, sticker, hctx, receipt.message_ids, generation)
        await _report_delivery(context, task_id, None)

    receipt = DeliveryReceipt(commit=commit, rollback=rollback, unknown=unknown)
    return receipt


async def _shares_video(turn: SmalltalkTurn) -> bool:
    """朋友发 B站 视频给她看、她的网上生活开着：她自己会去看，这一轮照常聊天，不当成交给 agent 的任务。"""

    hctx = turn.hctx
    if not hctx.runtime.cfg.life.enable_watch_requests:
        return False
    if not watch_requests.video_links(turn.text, turn.event):
        return False
    return await probe_online_life(hctx.context, hctx.runtime)


@dataclass(frozen=True)
class _AgentPlan:
    """agent 判断要接手的一轮：交给它的材料、它的判断、开始判断的时刻、判断时的聊天记录，
    以及这一轮有没有把可发素材摆给她。"""

    request      : dict[str, Any]
    decision     : Any
    started      : float
    history      : list[StoredMessage]
    media_offered: bool


async def _agent_recent_self(hctx: HandlerContext) -> str:
    """她手头的事此刻的进展，和她最近说过的近况、答应过的事；随每轮交给 agent，人设卡本身另交。"""

    life     = hctx.runtime.cfg.life
    pursuits = await asyncio.to_thread(
        hctx.state.daily_life.pursuits, hctx.runtime.cfg.personality.card.pursuits, local_datetime()
    )
    parts = [pursuits_block(pursuits)]
    if life.enable_self_timeline:
        recalled = await memory_client.recall(
            hctx.context,
            purpose    = "self",
            chat_id    = hctx.chat_id,
            self_limit = life.self_timeline_max_injected,
        )
        parts.append(self_timeline_block(recalled.self_entries))
    return "\n".join(part for part in parts if part)


async def _decide(turn: SmalltalkTurn) -> _AgentPlan | None:
    """只让 agent 判断这一轮要不要接手（通常 1–2 秒）；不接手或出错时返回 ``None``。"""

    hctx    = turn.hctx
    event   = turn.event
    context = hctx.context
    agent   = context.capabilities.services["agent.handle_turn"]
    started = time.monotonic()
    try:
        text = burst_text(event, turn.text)
        # 取引用、读历史和近况互不相干，一起等，判断能早点开始。
        (
            (quoted_text, quoted_images),
            (history, referenced, said),
            recent_self,
        ) = await asyncio.gather(
            _quoted_message(event, context), _recent_history(hctx, event), _agent_recent_self(hctx)
        )
        image_files = _image_files(event)
        parts       = normalize_message_parts(event.get("_xc_effective_user_parts"))
        image_parts = [part for part in parts if part.get("file_path") in image_files]
        if referenced is not None and hctx.runtime.cfg.media.enable_inbound_media_context:
            # 引用的那条带图时，图片跟着这一轮交给 agent，和直接发图一样；这条也带图时两边都给（拿来对照）。
            quoted_parts = [
                part
                for part in stored_image_parts(referenced, figures_inbox_dir(context).resolve())
                if str(part["file_path"]) not in image_files
            ]
            image_parts = [*quoted_parts, *image_parts]
            image_files = [*(str(part["file_path"]) for part in quoted_parts), *image_files]
        media = await offered_media(
            context, hctx.runtime, chat_id=hctx.chat_id, text=text, earlier=said
        )
        request = {
            # 他一件事分几条说时，前几条和这一条连起来才是完整的请求。
            "text"                       : text,
            "bot_name"                   : hctx.bot_name,
            "sender_name"                : event_sender_name(event),
            "history"                    : history,
            "images"                     : [*_image_urls(event.get("message")), *quoted_images],
            "image_files"                : image_files,
            "image_description_available": bool(image_parts)
            and all(media_part_is_readable(part) for part in image_parts),
            "quoted_text": quoted_text,
            # 人设只写在人设卡里：agent 拿人物事实和〔办事〕各节，和平时聊天是同一个人。
            # 人设卡在一个办事会话里不变；近况每轮不同，单独交。
            "persona"    : hctx.runtime.cfg.personality.card.for_agent(hctx.bot_name),
            "recent_self": recent_self,
            # 她最近几条（聊天和办事的都算）反复用的开头和口癖：这一条换着说。这一轮该摆可发素材时，
            # 配图的写法和候选跟在后面，和聊天回复看到的是同一段。
            "style_note": "\n\n".join(
                part
                for part in (recent_style_note(said), media and outbound_media_prompt(media))
                if part
            ),
        }
        result = await asyncio.wait_for(
            agent({**request, "phase": "decide"}), timeout=_AGENT_DECIDE_TIMEOUT_SECONDS
        )
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.fallback_to_chat", error=exc))
        return None
    elapsed_ms = round((time.monotonic() - started) * 1000)
    if not result or not result.get("handled"):
        log.info(LogEvent("smalltalk.agent.declined", chat_id=hctx.chat_id, elapsed_ms=elapsed_ms))
        return None
    log.info(LogEvent("smalltalk.agent.decided", chat_id=hctx.chat_id, elapsed_ms=elapsed_ms))
    return _AgentPlan(request, result.get("decision"), started, said, bool(media))


async def finish_agent_text(
    text: str,
    hctx: HandlerContext,
    history: Sequence[StoredMessage],
    current: str = "",
    *,
    offered: bool = False,
) -> tuple[str, ResolvedMarker | None]:
    """办事时说给对方的一段话走聊天回复的收尾（``finish_reply_text``）。这段话整段作为一条发出，行尾的
    单个句号按一个聊天气泡去掉。

    ``history`` 是这个会话最近的聊天记录，``current`` 是对方这一轮的话，``offered`` 是这一句能不能配表情。
    返回收尾后的文字和对上的素材；整句只有一个发不了的表情标记时文字是空的。
    """

    bubbles, resolved = await finish_reply_text(
        text, hctx, history=history, current=current, offered=offered
    )
    return drop_lone_full_stops("".join(bubbles)), resolved


async def finish_text(payload: dict[str, Any], context: Any) -> dict[str, str]:
    """``chat.finish_text`` 服务：agent 主动发到这个会话的一段话，发出前按聊天回复的收尾整理一遍，只留文字。"""

    hctx = HandlerContext.for_chat(context.principal.scope, context)
    history = await hctx.state.memory_store.get_recent_async(hctx.chat_id, max_items=_STYLE_ITEMS)
    text, _ = await finish_agent_text(service_text(payload, "text"), hctx, history)
    return {"text": text}


async def redact_messages(payload: dict[str, Any], context: Any) -> None:
    """``chat.redact`` 服务：agent 执行了带凭据的命令后，把这个会话聊天记录里出现的这些参数值隐去并落盘。"""

    values = payload["values"]
    if not isinstance(values, list) or not all(
        isinstance(value, str) and len(value) >= MIN_REDACT_CHARS for value in values
    ):
        raise ValueError(f"values must be a list of strings of at least {MIN_REDACT_CHARS} chars")
    chat_id = context.principal.scope
    state   = bound_state(context)
    outbox  = memory_client.outbox_for(context.data_dir)
    # 拿着推送锁改：正在推给统一记忆的那一批先推完，之后的推送取到的都是隐去后的内容；调用方随后再让记忆
    # 隐去已经收下的，就不会有带着原文的事件落在那之后。
    async with chat_lock(chat_id), memory_client.push_lock(chat_id):
        await state.memory_store.get_async(chat_id)
        if state.memory_store.redact(chat_id, values):
            await asyncio.to_thread(state.memory_store.persist, chat_id)
        await asyncio.to_thread(outbox.redact, chat_id, values)


async def _finished_reply(
    message: list[Any], plan: _AgentPlan, turn: SmalltalkTurn, *, offered: bool
) -> tuple[list[Any], dict[str, Any] | None]:
    """办事当轮回复的收尾：每段文字走 ``finish_agent_text``，收尾后没剩下字的段不发；``offered`` 时她写的
    出站标记换成真实素材，一条回复最多一张。

    返回收尾后的消息段和随这条回复发出的表情（没有时为 None）。
    """

    sticker : dict[str, Any] | None = None
    finished: list[Any]             = []
    for segment in message:
        if segment["type"] != "text":
            finished.append(segment)
            continue
        text, resolved = await finish_agent_text(
            segment["data"]["text"],
            turn.hctx,
            plan.history,
            turn.text,
            offered=offered and sticker is None,
        )
        if resolved is not None:
            sticker = marker_media_part(turn.hctx.context, resolved)
        if text:
            finished.append({**segment, "data": {**segment["data"], "text": text}})
    return finished, sticker


async def _act(plan: _AgentPlan, turn: SmalltalkTurn) -> list[dict[str, Any]] | None:
    """让 agent 按判断执行并取回本轮回复；失败时返回 ``None`` 回到普通聊天。"""

    hctx    = turn.hctx
    event   = turn.event
    context = hctx.context
    # agent 接手的一轮同样写进聊天记录，之后的闲聊能接上这件事。动手之前就记：办完时 agent 可能要把这句话里的
    # 凭据隐去（``chat.redact``），那时这句必须已经在记录里；同时在生成的聊天草稿可能还没轮到登记它。
    async with chat_lock(hctx.chat_id):
        await ensure_user_message_recorded(
            turn.text,
            event,
            context,
            hctx.runtime,
            state         = hctx.state,
            source_plugin = AGENT_PLUGIN,
        )
    try:
        result = await asyncio.wait_for(
            context.capabilities.services["agent.handle_turn"](
                {**plan.request, "phase": "act", "decision": plan.decision}
            ),
            timeout=_AGENT_TURN_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.fallback_to_chat", error=exc))
        return None
    if not result or not result.get("handled"):
        return None
    # 配表情只在一句轻松的短回复里：要对方回答或拍板的话、交代结果的长话都只发文字。
    offered = (
        plan.media_offered
        and result.get("status") != "needs_user"
        and len(extract_text(result["segments"]).strip()) <= MAX_CASUAL_CHARS
    )
    message, sticker = await _finished_reply(result["segments"], plan, turn, offered=offered)
    reply_text = extract_text(message).strip()
    task_id    = result.get("task_id", "")
    if sticker is not None:
        message = [
            *message,
            *(
                segment
                for batch in build_reply_payload_from_parts((sticker,)).outbound_batches
                for segment in batch
            ),
        ]
    if result.get("status") == "needs_user" and sender_has_follow_up(event, context):
        # 她要问的话对方已经在下一条里说了（“帮我记一笔”“18 块 麻辣烫”）：这句追问不发，
        # 下一条接在同一个办事会话后面，直接办完。
        carry_attention(event)
        log.info(
            LogEvent("smalltalk.agent.question_withheld", chat_id=hctx.chat_id, task_id=task_id)
        )
        await _report_delivery(context, task_id, None)
        return []
    log.info(
        LogEvent(
            "smalltalk.agent.handled",
            chat_id     = hctx.chat_id,
            task_id     = task_id,
            reply_chars = len(reply_text),
            elapsed_ms  = round((time.monotonic() - plan.started) * 1000),
        )
    )
    if not result["segments"]:
        # 任务转到后台：结果以后经 Core 的观察回调到达，那时取不了定时任务，这里先取一次留着。
        await scheduled_lines(context, hctx.chat_id)
        return []
    if not message:
        # 她这句只写了一个发不了的表情标记，收尾后没有可发的内容：这一轮不发，照没送达告诉 agent。
        await _report_delivery(context, task_id, False)
        return []
    return DeliverySegments(message, _agent_reply_receipt(reply_text, sticker, task_id, hctx))


async def _discard(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def answer_with_agent_or_chat(
    turn: SmalltalkTurn,
    chat: Callable[[asyncio.Task[Any] | None], Coroutine[Any, Any, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """agent 的判断和聊天生成同时开始，闲聊不用先等判断。

    只有装了 agent、私聊和群里明确跟她说、且不是 agent 自己发起命令的话才请 agent 判断；没人叫她的群消息
    只走聊天的参与判断。判断为闲聊时直接用已经在生成的回复；agent 接手时立刻放弃这次
    生成（让出会话的生成名额），聊天回复不会发出。``chat`` 收到判断任务：生成比判断先完成时，
    要等判断出来再决定发不发。办事时白丢的是一次生成调用，换来每句闲聊少等一次判断。
    """

    if (
        optional_service(turn.hctx.context, "agent.handle_turn") is None
        or not turn.forced
        or turn.event.get(COMMAND_RUNNER_EVENT_KEY)
        or await _shares_video(turn)
    ):
        return await chat(None)
    deciding                                     = asyncio.create_task(_decide(turn))
    chatting: asyncio.Task[list[dict[str, Any]]] = asyncio.create_task(chat(deciding))
    try:
        plan = await asyncio.shield(deciding)
    except BaseException:
        await _discard(deciding)
        await _discard(chatting)
        raise
    if plan is None:
        return await chatting
    await _discard(chatting)
    reply = await _act(plan, turn)
    if reply is not None:
        return reply
    # 判断要接手、执行时却出了问题：这一轮照常聊天。
    return await chat(None)
