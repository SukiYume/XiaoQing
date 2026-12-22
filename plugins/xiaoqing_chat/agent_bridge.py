"""把明确叫小青的一轮先交给 xiaoqing_agent 判断。

agent 能用哪些工具由发起人自己的权限决定。能力缺失或 agent 关闭时直接走聊天；判断是闲聊时
用同时在生成的那份聊天回复；判断或执行失败时回到聊天流程，对外表现与未安装 agent 时一致。
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from core.sdk.delivery import DeliveryReceipt, DeliverySegments
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY
from core.sdk.message import extract_text, iter_message_segments, sender_display_name
from core.shared.log import LogEvent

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
from .life.extract import AGENT_SOURCE
from .life.online import probe_online_life
from .life.self_timeline import self_timeline_block
from .llm.decorations import tame_decorations
from .llm.media_evidence import media_part_is_readable
from .media.marker_resolver import COMMON_BUILTIN_STICKER_LABELS
from .media.sources import figures_inbox_dir
from .memory import client as memory_client
from .memory.memory import StoredMessage
from .message_parts import build_text_message_parts, normalize_message_parts, render_stored_message
from .post_reply_tasks import spawn_life_extraction
from .reply_payload import SmalltalkTurn
from .runtime_state import allocate_local_id
from .store_base import get_profile_generation, session_is_current
from .task_scheduler import schedule_memory_persist
from .turn_generation import ensure_user_message_recorded

log = logging.getLogger(__name__)

AGENT_PLUGIN = "xiaoqing_agent"
# agent 交付的结果就是小青说的话：写进聊天记录时太长就截短，不像其他插件的长输出那样整条跳过。
MAX_AGENT_MEMORY_CHARS = 1000
# agent 自己会把判断和当轮等待控制在这之内；这里再兜一层，防止拖住整条会话。
_AGENT_DECIDE_TIMEOUT_SECONDS = 25.0
_AGENT_TURN_TIMEOUT_SECONDS   = 50.0
_HISTORY_ITEMS                = 12
_QUOTE_TIMEOUT_SECONDS        = 5.0
_FACE_MARKER_RE               = re.compile(r" ?\[(?:想发)?内置表情[:：][^\[\]]{1,24}\]")
_MAX_QUOTED_CHARS             = 2000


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
) -> tuple[list[dict[str, Any]], StoredMessage | None]:
    """最近的聊天（图片带识图描述），以及发起人引用的那条记录。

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
        else store.get_recent_async(hctx.chat_id, max_items=_HISTORY_ITEMS + 1)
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
    return [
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
    ], referenced


async def _record_agent_reply(
    reply_text: str, hctx: HandlerContext, message_ids: tuple[Any, ...], generation: str
) -> None:
    """回复确认发出后才记成小青的发言，连同发出的全部消息 ID 一起写入；
    群友引用其中任何一条接着说时，都能认出是在跟小青说。
    """

    context, runtime, state, chat_id = hctx.context, hctx.runtime, hctx.state, hctx.chat_id
    history: list[Any] = []
    async with chat_lock(chat_id):
        if not session_is_current(context.data_dir, chat_id, generation):
            return
        if reply_text:
            state.memory_store.append(
                chat_id,
                route         = context.principal.conversation_scope,
                role          = "assistant",
                name          = hctx.bot_name,
                local_id      = allocate_local_id(chat_id),
                parts         = build_text_message_parts(reply_text[:MAX_AGENT_MEMORY_CHARS]),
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


def _agent_reply_receipt(reply_text: str, task_id: str, hctx: HandlerContext) -> DeliveryReceipt:
    context    = hctx.context
    generation = get_profile_generation(context.data_dir, hctx.chat_id)

    async def commit() -> None:
        await _record_agent_reply(reply_text, hctx, receipt.message_ids, generation)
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
        await _record_agent_reply(reply_text, hctx, receipt.message_ids, generation)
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
    """agent 判断要接手的一轮：交给它的材料、它的判断，以及开始判断的时刻。"""

    request : dict[str, Any]
    decision: Any
    started : float


async def _agent_recent_self(hctx: HandlerContext) -> str:
    """她最近说过的近况和答应过的事；随每轮交给 agent，人设卡本身另交。"""

    life = hctx.runtime.cfg.life
    if not life.enable_self_timeline:
        return ""
    recalled = await memory_client.recall(
        hctx.context,
        purpose    = "self",
        chat_id    = hctx.chat_id,
        self_limit = life.self_timeline_max_injected,
    )
    return self_timeline_block(recalled.self_entries)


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
        (quoted_text, quoted_images), (history, referenced), recent_self = await asyncio.gather(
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
    return _AgentPlan(request, result.get("decision"), started)


def _tamed_segments(message: list[Any], history: Any) -> list[Any]:
    """办事的短回复和聊天一样收拾装饰：她最近几条用过波浪号或 emoji，这条就不带。

    agent 这边没有表情素材，句尾当文字打出来的表情名直接去掉。
    """

    recent           = [item["text"] for item in history if item["role"] == "assistant"]
    tamed: list[Any] = []
    for segment in message:
        if segment["type"] == "text":
            data    = segment["data"]
            text    = tame_decorations(data["text"], recent, COMMON_BUILTIN_STICKER_LABELS)
            text    = _FACE_MARKER_RE.sub("", text).rstrip()
            segment = {**segment, "data": {**data, "text": text}}
        tamed.append(segment)
    return tamed


async def _act(plan: _AgentPlan, turn: SmalltalkTurn) -> list[dict[str, Any]] | None:
    """让 agent 按判断执行并取回本轮回复；失败时返回 ``None`` 回到普通聊天。"""

    hctx    = turn.hctx
    event   = turn.event
    context = hctx.context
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
    message    = _tamed_segments(result["segments"], plan.request["history"])
    reply_text = extract_text(message).strip()
    task_id    = result.get("task_id", "")
    # agent 接手的一轮同样写进聊天记录，之后的闲聊能接上这件事。
    async with chat_lock(hctx.chat_id):
        await ensure_user_message_recorded(
            turn.text,
            event,
            context,
            hctx.runtime,
            state         = hctx.state,
            source_plugin = AGENT_PLUGIN,
        )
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
    if not message:
        # 任务转到后台：结果以后经 Core 的观察回调到达，那时取不了定时任务，这里先取一次留着。
        await scheduled_lines(context, hctx.chat_id)
        return []
    return DeliverySegments(message, _agent_reply_receipt(reply_text, task_id, hctx))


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
