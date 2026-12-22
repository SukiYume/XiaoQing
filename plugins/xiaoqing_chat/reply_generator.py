"""生成一轮小青回复候选，并在本地核对依据。"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from core.sdk.ai import ImageEvidence, load_image_evidence
from core.shared.log import LogEvent

from .chat_event import event_sender_name, is_private_event
from .constants import MISSING_EVIDENCE_REPLY
from .llm.communication_constraints import mentions_length, requested_char_count
from .llm.decorations import strip_junk_tail, tame_decorations
from .llm.gateway import complete_raw
from .llm.media_evidence import event_has_current_image, media_part_is_readable
from .llm.postprocess import check_reply, join_reply, process_llm_response
from .llm.prompt_builder import (
    SKIP_TURN_RE,
    build_prompt_messages,
)
from .media.marker_resolver import (
    COMMON_BUILTIN_STICKER_LABELS,
    ResolvedMarker,
    marker_media_part,
    resolve_outbound_marker,
)
from .memory.memory import StoredMessage, is_conversation_reply, is_own_reply
from .message_parts import (
    build_text_message_parts,
    merge_reply_media_parts,
    normalize_message_parts,
    render_stored_message,
)
from .reply_plan import ReplyGenerationPlan, prepare_reply_generation, with_requested_length_room

if TYPE_CHECKING:
    from .chat_runtime import HandlerContext
    from .reply_payload import SmalltalkTurn

log = logging.getLogger(__name__)

# 数值、单位和科学关系优先交给推理模型，普通闲聊继续使用低延迟 route。
_REASONING_TURN_RE = re.compile(
    r"(?:\d(?:[\d.,]*\d)?\s*(?:公斤|千克|克|厘米|毫米|米|公里|立方|每立方|%|％|kg|km|cm))"
    r"|(?:密度|半径|直径|重力|加速度|公式|计算|数量级|等于|换算)"
)


# 篇幅判断


# 对方要的篇幅到这个字数，要的就是一篇成品。
_DOCUMENT_CHARS = 100


def _wants_whole_document(text: str) -> bool:
    """对方要一篇有篇幅的成品（“写个800字的检讨”）：整篇一条发出，段落和标点照原样。"""

    length = requested_char_count(text)
    return length is not None and length.mode != "at_most" and length.count >= _DOCUMENT_CHARS


# 上下文准备与单次候选请求


def _strip_sender_vocative(text: str, sender: str) -> str:
    """回复本来就接着对方的话，句首再喊一次对方名字显得生硬；只去掉明确的称呼。"""

    if len(sender) < 2:
        return text
    stripped = re.sub(rf"^\s*{re.escape(sender)}\s*[，,、:：]\s*", "", text, count=1)
    return stripped if stripped.strip() else text


def _build_attempt_messages(
    plan: ReplyGenerationPlan,
    current_parts: tuple[dict[str, Any], ...],
    has_image: bool,
    check_hint: str,
) -> list[dict[str, str]]:
    turn     = plan.turn
    messages = build_prompt_messages(
        is_private              = is_private_event(turn.event),
        bot_name                = turn.hctx.bot_name,
        sender_name             = event_sender_name(turn.event),
        history                 = plan.history,
        current_text            = turn.text,
        personality             = turn.hctx.runtime.cfg.personality,
        keyword_rules           = plan.keyword_rules,
        regex_rules             = plan.regex_rules,
        current_parts           = current_parts,
        current_image_attached  = has_image,
        memory_block            = plan.memory_block,
        expression_habits_block = plan.expression_block,
        jargon_explanation      = plan.jargon_explanation,
        tool_info_block         = plan.tool_info_block,
        state_override          = turn.mood_text,
        request_id              = turn.hctx.context.request_id or "",
        earlier_history         = plan.earlier_history,
        media_candidates        = plan.media_candidates,
        life_block              = plan.life_block,
        open_loop_block         = plan.open_loop_block,
        addressed               = turn.forced or turn.follows_up,
    )
    if check_hint:
        messages.append({"role": "user", "content": check_hint})
    # 调试级：每条提示词消息只记角色和顺序，不写入提示词正文。
    if log.isEnabledFor(logging.DEBUG):
        for index, message in enumerate(messages):
            log.debug(LogEvent("reply.prompt", role=message["role"], role_index=index))
    return messages


async def _turn_images(
    turn: SmalltalkTurn, current_parts: tuple[dict[str, Any], ...], has_image: bool
) -> ImageEvidence | None:
    """本轮消息里还在本机的图片；入站识图已经描述了全部图片时，纯文本模型不必再转写。"""

    ai = turn.hctx.secrets.get("_ai")
    if ai is None or not has_image:
        return None
    items = turn.event.get("_xc_rendered_media_items") or ()
    paths = [item.cached_path for item in items if item.cached_path is not None]
    if not paths:
        return None
    available = {part.get("file_path") for part in current_parts if media_part_is_readable(part)}
    return await load_image_evidence(
        ai, paths, description_available=all(str(path) in available for path in paths)
    )


async def _request_reply_candidate(
    plan: ReplyGenerationPlan, messages: list[dict[str, str]], images: ImageEvidence | None
) -> tuple[str, str] | None:
    """请求一次候选；返回去掉了句首称呼的候选文本和模型实际看到图片的方式，请求期间轮次作废时返回 None。"""

    turn            = plan.turn
    hctx            = turn.hctx
    secrets         = hctx.secrets
    foreground      = plan.foreground
    request_secrets = secrets
    route_name      = "chat"
    if (
        secrets.get("_ai") is not None
        and not secrets.get("_pinned_model")
        and _REASONING_TURN_RE.search(turn.text)
    ):
        request_secrets = {**secrets, "_route": "reasoning", "_pinned_model": None}
        route_name = "reasoning"
        foreground = with_requested_length_room(hctx.runtime.cfg.llm_config("reasoning"), turn.text)
    log.info(
        LogEvent(
            "reply.llm.start",
            chat_id    = hctx.chat_id,
            model      = secrets.get("model", ""),
            route      = route_name,
            messages   = len(messages),
            timeout_s  = foreground.timeout_seconds,
            max_retry  = foreground.max_retry,
            max_tokens = foreground.max_tokens,
        )
    )
    started_at = time.monotonic()
    # 本轮的话在第一条用户消息里；附图跟着它，按实际命中的模型给原图或视觉转写。
    adapt_messages = (
        images.adapter(next(message for message in messages if message["role"] == "user"))
        if images is not None
        else None
    )
    result = await complete_raw(
        secrets        = request_secrets,
        messages       = messages,
        adapt_messages = adapt_messages,
        **foreground.as_kwargs(),
    )
    # 模型返回之后核对一次：期间会话被重置或要接的那句滚出了记录，这一轮不再继续。
    if turn.stale_reason():
        log.info(LogEvent("reply.stale.abort", chat_id=hctx.chat_id))
        return None
    raw = _strip_sender_vocative(result.content, event_sender_name(turn.event))
    log.info(
        LogEvent(
            "reply.llm.ok",
            chat_id      = hctx.chat_id,
            elapsed_s    = round(time.monotonic() - started_at, 3),
            used_profile = result.profile,
            raw_chars    = len(raw),
        )
    )
    return raw, adapt_messages.mode if adapt_messages is not None else ""


def _link_sources(plan: ReplyGenerationPlan) -> list[str]:
    """她能转述的网址和邮箱出自哪里：别人发的消息和插件通知、读图结果、生活记录、工具信息和记忆。

    她自己之前的聊天回复不算：上一条凭空带出的链接不能给下一条当依据。
    """

    said = [
        render_stored_message(message)
        for message in (*plan.earlier_history, *plan.history)
        if not is_conversation_reply(message)
    ]
    return [
        *said,
        plan.turn.text,
        plan.life_block,
        plan.tool_info_block,
        plan.turn.hctx.runtime.cfg.personality.card.facts(plan.turn.hctx.bot_name),
        plan.open_loop_block,
        plan.jargon_explanation,
        plan.memory_block,
    ]


async def finish_reply_text(
    text: str,
    hctx: HandlerContext,
    *,
    history: Sequence[StoredMessage],
    current: str,
    offered: bool,
    split: bool        = False,
    clause_split: bool = False,
) -> tuple[list[str], ResolvedMarker | None]:
    """她说出口的一段话发出前的收尾，聊天回复和办事时说的话共用。

    - 句尾带出来的垃圾词去掉；对话里（``history`` 和对方这一轮的话 ``current``）本来就在说的词不算。
    - 装饰按她最近的发言收拾，见 ``llm/decorations.py``。
    - 出站标记：这一轮把素材摆给了她（``offered``）就对上真实素材，没摆就只去掉。
    - 开头误带的“你：”或角色名、首尾引号、落单的【】和多余空白去掉；``split`` 打开时再分成气泡，
      ``clause_split`` 见 ``process_llm_response``。

    返回各个气泡的文字（不分气泡时至多一条）和对上的素材。
    """

    said = [render_stored_message(message) for message in history]
    recent = [line for message, line in zip(history, said, strict=True) if is_own_reply(message)]
    text = strip_junk_tail(text, current + "".join(said))
    # 表情名在哪个通道都收拾：通道发不了内置表情时，换成的标记由下一步去掉或对上同名的表情包。
    text = tame_decorations(text, recent, COMMON_BUILTIN_STICKER_LABELS, offered=offered)
    text, resolved = await resolve_outbound_marker(
        text,
        offered     = offered,
        context     = hctx.context,
        runtime     = hctx.runtime,
        chat_id     = hctx.chat_id,
        history     = history,
        media_store = hctx.state.media_store,
    )
    bubbles = process_llm_response(
        text,
        hctx.runtime.cfg.postprocess,
        bot_name        = hctx.bot_name,
        enable_splitter = split,
        clause_split    = clause_split,
    )
    return bubbles, resolved


async def _resolve_candidate_draft(plan: ReplyGenerationPlan, raw: str) -> ReplyDraft | None:
    """把候选文本收尾成可发的回复，她写的出站标记对上了真实素材时带上这份素材。"""

    turn = plan.turn
    hctx = turn.hctx
    bubbles, resolved_marker = await finish_reply_text(
        raw,
        hctx,
        history = plan.history,
        current = turn.text,
        # 发不发表情只有一个开关：这一轮有没有把素材摆给她。
        offered = bool(plan.media_candidates),
        split   = not _wants_whole_document(turn.text),
        # 对方提到了几句话或多少字时按原句分段，分句气泡会让句数和篇幅看起来不对。
        clause_split=not mentions_length(turn.text),
    )
    draft      = build_reply_draft(bubbles)
    media_part = marker_media_part(hctx.context, resolved_marker) if resolved_marker else None
    if media_part is None:
        return draft
    return ReplyDraft(
        text_parts   = draft.text_parts if draft else (),
        parts        = merge_reply_media_parts(draft.parts if draft else (), (media_part,)),
        media_marker = resolved_marker,
    )


async def generate_reply_draft(turn: SmalltalkTurn) -> ReplyDraft | None:
    """生成这一轮的回复候选；期间轮次作废、或两次都没通过核对时返回 ``None``（被叫到时改回说明）。"""

    plan = await prepare_reply_generation(turn)
    if plan is None:
        return None

    current_parts = normalize_message_parts(turn.event.get("_xc_effective_user_parts"))
    has_image     = event_has_current_image(turn.event)
    images        = await _turn_images(turn, current_parts, has_image)
    sources       = _link_sources(plan)
    readable      = [part["description"] for part in current_parts if media_part_is_readable(part)]
    sources.extend(readable)
    unreadable = has_image and not readable

    def rejection(draft: ReplyDraft, images_seen: str) -> str:
        evidence = list(sources)
        if images and images.transcription:
            evidence.append(images.transcription)
        return check_reply(
            reply                    = "\n".join(draft.text_parts),
            current_text             = turn.text,
            sources                  = evidence,
            current_media_unreadable = unreadable,
            images_seen              = bool(images_seen),
            has_outbound_media       = draft.media_marker is not None,
        )

    check_hint = ""
    for generation in range(2):
        messages = _build_attempt_messages(plan, current_parts, has_image, check_hint)
        started  = time.monotonic()
        result   = await _request_reply_candidate(plan, messages, images)
        # 逐次记录：按 1、2、3… 编号存进子字典，每一次都能单独看到。
        gen_s                      = turn.timings.setdefault("gen_s", {})
        gen_s[str(len(gen_s) + 1)] = round(time.monotonic() - started, 3)
        if result is None:
            return None
        raw, images_seen = result
        if not (turn.forced or turn.follows_up) and SKIP_TURN_RE.search(raw):
            # 群里没叫她的一句，她听完决定不接。
            log.info(LogEvent("reply.skip", chat_id=turn.hctx.chat_id))
            return None
        draft  = await _resolve_candidate_draft(plan, raw)
        reason = "请给出可以直接发送的内容。"
        if draft is not None:
            reason = rejection(draft, images_seen)
            if reason and images_seen == "pixels" and images and images.transcription is None:
                # 原图中可见的地址与引文也可作为出处，同一轮只转写一次。
                await images.text(fresh=True)
                reason = rejection(draft, images_seen)
            if not reason:
                turn.watch_told = plan.watch_told
                return draft
        if generation == 0:
            check_hint             = reason
            turn.timings["regens"] = turn.timings.get("regens", 0) + 1
        elif draft is not None and turn.forced:
            return build_reply_draft((MISSING_EVIDENCE_REPLY,))
    return None


@dataclass(frozen=True)
class ReplyDraft:
    """规范化后的文字和实际可发送的媒体。"""

    text_parts  : tuple[str, ...]
    parts       : tuple[dict[str, Any], ...]
    media_marker: ResolvedMarker | None = None


def build_reply_draft(text_parts: Sequence[str]) -> ReplyDraft | None:
    normalized = tuple(item.strip() for item in text_parts if item.strip())
    reply_text = join_reply(normalized)
    if not reply_text:
        return None
    return ReplyDraft(text_parts=normalized, parts=build_text_message_parts(reply_text))
