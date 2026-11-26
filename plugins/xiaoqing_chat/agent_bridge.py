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

from core.delivery import DeliveryReceipt, DeliverySegments
from core.interfaces import COMMAND_RUNNER_EVENT_KEY
from core.log import LogEvent
from core.message import extract_text, sender_display_name

from .attention_gate import reply_message_ids
from .chat_event import event_sender_name
from .chat_history import image_parts as stored_image_parts
from .chat_runtime import chat_lock, optional_capability, scheduled_lines
from .follow_ups import burst_text, carry_attention, sender_has_follow_up
from .handler_context import HandlerContext
from .life import watch_requests
from .life.online import probe_online_life
from .life.self_timeline import self_timeline_block
from .llm.decorations import tame_decorations
from .llm.media_evidence import media_part_is_readable
from .media.marker_resolver import COMMON_QQ_FACE_LABELS
from .media.settings import figures_inbox_dir, media_config
from .memory import client as memory_client
from .memory.local_ids import allocate_local_id
from .memory.memory import StoredMessage
from .message_parts import build_text_message_parts, normalize_message_parts, render_stored_message
from .planning.action_history import ActionRecord
from .post_reply_tasks import spawn_life_extraction
from .smalltalk_models import PreparedSmalltalkTurn
from .task_scheduler import schedule_action_history_flush, schedule_memory_persist
from .turn_generation import ensure_user_message_recorded

log = logging.getLogger(__name__)

AGENT_PLUGIN = "xiaoqing_agent"
# agent 交付的结果就是小青说的话：写进聊天记录时太长就截短，不像其他插件的长输出那样整条跳过。
MAX_AGENT_MEMORY_CHARS = 1000
# agent 自己会把判断和当轮等待控制在这之内；这里再兜一层，防止拖住整条会话。
_AGENT_DECIDE_TIMEOUT_SECONDS = 25.0
_AGENT_TURN_TIMEOUT_SECONDS   = 50.0
_HISTORY_ITEMS                = 12
_HISTORY_LOOKBACK_ITEMS       = 100
_QUOTE_TIMEOUT_SECONDS        = 5.0
_FACE_MARKER_RE               = re.compile(r" ?\[想发QQ表情:[^\[\]]{1,24}\]$")
_MAX_QUOTED_CHARS             = 2000


def _image_urls(message: Any) -> list[str]:
    if not isinstance(message, list):
        return []
    urls: list[str] = []
    for segment in message:
        if not isinstance(segment, dict) or segment.get("type") != "image":
            continue
        raw  = segment.get("data")
        data = raw if isinstance(raw, dict) else {}
        url  = str(data.get("url") or data.get("file") or "")
        if url.startswith(("http://", "https://")):
            urls.append(url)
    return urls


async def _quoted_message(event: dict[str, Any], context: Any) -> tuple[str, list[str]]:
    """取回被引用消息的文字与图片；“把这张图……”这类要求常常指向引用的消息。"""

    reply_ids = reply_message_ids(event)
    media     = optional_capability(context, "onebot_media")
    if not reply_ids or media is None:
        return "", []
    try:
        data = await asyncio.wait_for(media.get_message(reply_ids[0]), _QUOTE_TIMEOUT_SECONDS)
    except Exception:
        return "", []
    message = data.get("message")
    name    = sender_display_name(data.get("sender"))
    text    = extract_text(message).strip()[:_MAX_QUOTED_CHARS]
    if text and name:
        text = f"{name}: {text}"
    return text, _image_urls(message)


def _image_files(event: dict[str, Any]) -> list[str]:
    """xiaoqing_chat 已经下载并校验过的本轮图片，agent 可以直接打开本地文件。"""

    items = event.get("_xc_rendered_media_items")
    paths = [getattr(item, "cached_path", None) for item in items or ()]
    return [str(path) for path in paths if path is not None and path.is_file()]


async def _recent_history(
    hctx: HandlerContext, event: dict[str, Any]
) -> tuple[list[dict[str, Any]], StoredMessage | None]:
    """最近的聊天（图片带识图描述），以及发起人用 QQ 回复引用的那条记录。

    更早的、没有明确引用的内容由 agent 需要时用 chat_history 自己查，这里不猜指代。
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
        if not (item.role == "user" and current is not None and item.message_id == current)
    ]
    referenced = None
    if reply_ids:
        referenced = next(
            (
                item
                for item in reversed(history)
                if any(str(remote_id) == reply_ids[0] for remote_id in item.remote_ids())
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
    ], referenced


async def _record_agent_request(
    text: str,
    task_id: str,
    event: dict[str, Any],
    context: Any,
    hctx: HandlerContext,
) -> None:
    """agent 接手的一轮同样写进聊天记录，之后的闲聊能接上这件事。"""

    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    async with chat_lock(chat_id):
        user_local_id = await ensure_user_message_recorded(
            text,
            event,
            context,
            runtime,
            state=state,
        )
        state.action_history.append(
            chat_id,
            ActionRecord(
                ts           = time.time(),
                local_target = user_local_id,
                action       = "agent_task",
                reasoning    = "handled_by=xiaoqing_agent",
                detail       = {"task_id": task_id},
                executed     = True,
            ),
        )
        schedule_action_history_flush(context, runtime, chat_id=chat_id)


async def _record_agent_reply(
    reply_text: str,
    context: Any,
    hctx: HandlerContext,
    message_ids: tuple[Any, ...],
) -> None:
    """回复确认发出后才记成小青的发言，连同发出的全部消息 ID 一起写入；
    群友引用其中任何一条接着说时，都能认出是在跟小青说。
    """

    runtime, state, chat_id = hctx.runtime, hctx.state, hctx.chat_id
    history: list[Any] = []
    async with chat_lock(chat_id):
        if reply_text:
            state.memory_store.append(
                chat_id,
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
    backing = await scheduled_lines(context, hctx.chat_id)
    spawn_life_extraction(
        context,
        runtime,
        state,
        chat_id  = chat_id,
        bot_name = hctx.bot_name,
        secrets  = hctx.secrets,
        history  = history,
        source   = "agent",
        backing  = backing,
    )


async def _report_delivery(context: Any, task_id: str, delivered: bool | None) -> None:
    """把当轮回复发没发出去告诉 agent，任务记录据此标出没送达的结果。"""

    agent = optional_capability(context, "agent_turn")
    if agent is None or not task_id:
        return
    try:
        await agent.report_delivery(task_id, delivered)
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.delivery_report_failed", error=exc))


def _agent_reply_receipt(
    reply_text: str,
    task_id: str,
    context: Any,
    hctx: HandlerContext,
) -> DeliveryReceipt:
    async def commit() -> None:
        await _record_agent_reply(reply_text, context, hctx, receipt.message_ids)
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
        await _record_agent_reply(reply_text, context, hctx, receipt.message_ids)
        await _report_delivery(context, task_id, None)

    receipt = DeliveryReceipt(expected_actions=1, commit=commit, rollback=rollback, unknown=unknown)
    return receipt


def _agent_may_take_over(
    prepared: PreparedSmalltalkTurn, event: dict[str, Any], context: Any
) -> bool:
    """这一轮能不能交给 agent：装了 agent、话是对她说的（私聊或群里明确跟她说），且不是 agent 自己发起的命令。"""

    agent = optional_capability(context, "agent_turn")
    # 私聊里每句话都是对角色说的；开启私聊脑内对话时私聊不算强制召唤，但同样要交给 agent。
    return (
        agent is not None
        and bool(prepared.mentioned or prepared.is_private)
        and not event.get(COMMAND_RUNNER_EVENT_KEY)
    )


async def _shares_video(
    prepared: PreparedSmalltalkTurn, event: dict[str, Any], hctx: HandlerContext
) -> bool:
    """朋友发 B站 视频给她看、她的网上生活开着：她自己会去看，这一轮照常聊天，不当成交给 agent 的任务。"""

    if not hctx.runtime.cfg.life.enable_watch_requests:
        return False
    if not watch_requests.video_links(prepared.text, event):
        return False
    return await probe_online_life(hctx.context, hctx.runtime)


@dataclass(frozen=True)
class _AgentPlan:
    """agent 判断要接手的一轮：交给它的材料、它的判断，以及开始判断的时刻。"""

    turn    : dict[str, Any]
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
        self_limit = int(life.self_timeline_max_injected),
    )
    block: str = self_timeline_block(recalled.self_entries)
    return block


async def _decide(
    prepared: PreparedSmalltalkTurn,
    event: dict[str, Any],
    context: Any,
    hctx: HandlerContext,
) -> _AgentPlan | None:
    """只让 agent 判断这一轮要不要接手（通常 1–2 秒）；不接手或出错时返回 ``None``。

    调用方先确认过 ``_agent_may_take_over``。
    """

    agent   = context.capabilities.agent_turn
    started = time.monotonic()
    try:
        text = burst_text(event, prepared.text)
        # 取引用、读历史和近况互不相干，一起等，判断能早点开始。
        (quoted_text, quoted_images), (history, referenced), recent_self = await asyncio.gather(
            _quoted_message(event, context),
            _recent_history(hctx, event),
            _agent_recent_self(hctx),
        )
        image_files = _image_files(event)
        parts       = normalize_message_parts(event.get("_xc_effective_user_parts"))
        image_parts = [part for part in parts if part.get("file_path") in image_files]
        if referenced is not None and media_config(hctx.runtime).enable_inbound_media_context:
            # 引用的那条带图时，图片跟着这一轮交给 agent，和直接发图一样；这条也带图时两边都给（拿来对照）。
            quoted_parts = [
                part
                for part in stored_image_parts(referenced, figures_inbox_dir(context).resolve())
                if str(part["file_path"]) not in image_files
            ]
            image_parts = [*quoted_parts, *image_parts]
            image_files = [*(str(part["file_path"]) for part in quoted_parts), *image_files]
        turn = {
            # 他一件事分几条说时，前几条和这一条连起来才是完整的请求。
            "text"                       : text,
            "user_id"                    : event.get("user_id"),
            "group_id"                   : event.get("group_id"),
            "message_id"                 : event.get("message_id"),
            "is_private"                 : prepared.is_private,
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
            agent.handle_turn({**turn, "phase": "decide"}),
            timeout=_AGENT_DECIDE_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.fallback_to_chat", error=exc))
        return None
    elapsed_ms = round((time.monotonic() - started) * 1000)
    if not isinstance(result, dict) or not result.get("handled"):
        log.info(LogEvent("smalltalk.agent.declined", chat_id=hctx.chat_id, elapsed_ms=elapsed_ms))
        return None
    log.info(LogEvent("smalltalk.agent.decided", chat_id=hctx.chat_id, elapsed_ms=elapsed_ms))
    return _AgentPlan(turn, result.get("decision"), started)


def _tamed_segments(message: list[Any], history: Any) -> list[Any]:
    """办事的短回复和聊天一样收拾装饰：她最近几条用过波浪号或 emoji，这条就不带。

    agent 这边没有表情素材，句尾当文字打出来的表情名直接去掉。
    """

    recent = [
        str(item.get("text") or "")
        for item in history
        if isinstance(item, dict) and item.get("role") == "assistant"
    ]
    tamed: list[Any] = []
    for segment in message:
        data = segment.get("data") if isinstance(segment, dict) else None
        if isinstance(segment, dict) and segment.get("type") == "text" and isinstance(data, dict):
            text    = tame_decorations(str(data.get("text") or ""), recent, COMMON_QQ_FACE_LABELS)
            text    = _FACE_MARKER_RE.sub("", text).rstrip() or str(data.get("text") or "")
            segment = {**segment, "data": {**data, "text": text}}
        tamed.append(segment)
    return tamed


async def _act(
    plan: _AgentPlan,
    prepared: PreparedSmalltalkTurn,
    event: dict[str, Any],
    context: Any,
    hctx: HandlerContext,
) -> list[dict[str, Any]] | None:
    """让 agent 按判断执行并取回本轮回复；失败时返回 ``None`` 回到普通聊天。"""

    try:
        result = await asyncio.wait_for(
            context.capabilities.agent_turn.handle_turn(
                {**plan.turn, "phase": "act", "decision": plan.decision}
            ),
            timeout=_AGENT_TURN_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        log.warning(LogEvent("smalltalk.agent.fallback_to_chat", error=exc))
        return None
    message = result.get("segments") if isinstance(result, dict) else None
    if not isinstance(result, dict) or not result.get("handled") or not isinstance(message, list):
        return None
    message    = _tamed_segments(message, plan.turn.get("history") or ())
    reply_text = "".join(
        str(segment.get("data", {}).get("text", ""))
        for segment in message
        if isinstance(segment, dict) and segment.get("type") == "text"
    ).strip()
    task_id = str(result.get("task_id") or "")
    await _record_agent_request(prepared.text, task_id, event, context, hctx)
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
    return DeliverySegments(message, _agent_reply_receipt(reply_text, task_id, context, hctx))


async def _discard(task: asyncio.Task[Any]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


async def answer_with_agent_or_chat(
    prepared: PreparedSmalltalkTurn,
    event: dict[str, Any],
    context: Any,
    hctx: HandlerContext,
    chat: Callable[[asyncio.Task[Any] | None], Coroutine[Any, Any, list[dict[str, Any]]]],
) -> list[dict[str, Any]]:
    """agent 的判断和聊天生成同时开始，闲聊不用先等判断。

    只有私聊和群里明确跟她说的话才请 agent 判断（``_agent_may_take_over``）；没人叫她的群消息
    只走聊天，由 PFC 决定参与。判断为闲聊时直接用已经在生成的回复；agent 接手时立刻放弃这次
    生成（让出会话的生成名额），聊天回复不会发出。``chat`` 收到判断任务：生成比判断先完成时，
    要等判断出来再决定发不发。办事时白丢的是一次生成调用，换来每句闲聊少等一次判断。
    """

    if not _agent_may_take_over(prepared, event, context) or await _shares_video(
        prepared, event, hctx
    ):
        return await chat(None)
    deciding = asyncio.create_task(_decide(prepared, event, context, hctx))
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
    reply = await _act(plan, prepared, event, context, hctx)
    if reply is not None:
        return reply
    # 判断要接手、执行时却出了问题：这一轮照常聊天。
    return await chat(None)
