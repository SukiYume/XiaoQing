"""构建、生成并审查一轮小青回复候选。"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.sdk.ai import ImageEvidence, load_image_evidence
from core.shared.log import LogEvent

from .llm.postprocess import join_reply
from .media.marker_resolver import ResolvedMarker, marker_media_part
from .message_parts import build_text_message_parts, is_media_part, merge_reply_media_parts

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime

from .chat_event import event_sender_name
from .constants import MISSING_EVIDENCE_REPLY
from .llm.communication_constraints import mentions_length, requested_char_count
from .llm.decorations import strip_junk_tail, tame_decorations
from .llm.gateway import chat_completions_with_profile
from .llm.media_evidence import event_has_current_image, media_part_is_readable
from .llm.postprocess import check_reply, process_llm_response
from .llm.prompt_builder import ChatMessage, build_earlier_context_block, build_prompt_messages
from .media.marker_resolver import (
    COMMON_BUILTIN_STICKER_LABELS,
    parse_marker,
    resolve_marker,
    strip_marker,
    strip_outbound_marker_residue,
)
from .media.stickers import supports_builtin
from .memory.memory import StoredMessage, is_conversation_reply
from .message_parts import normalize_message_parts, render_stored_message
from .reply_plan import ReplyGenerationPlan, prepare_reply_generation, with_requested_length_room
from .runtime_state import reply_is_stale
from .store_base import session_is_current

log = logging.getLogger(__name__)

_REASONING_TURN_RE = re.compile(
    r"(?:\d(?:[\d.,]*\d)?\s*(?:公斤|千克|克|厘米|毫米|米|公里|立方|每立方|%|％|kg|km|cm))"
    r"|(?:密度|半径|直径|重力|加速度|公式|计算|数量级|等于|换算)"
)


# 分段、篇幅与路由判断


def append_timing(timings: dict[str, Any], key: str, value: Any) -> None:
    """逐次记录：按 1、2、3… 编号存进子字典，每一次都能单独看到。"""
    bucket                       = timings.setdefault(key, {})
    bucket[str(len(bucket) + 1)] = value


def _allows_clause_bubbles(text: str) -> bool:
    """对方提到了几句话或多少字时按原句分段，分句气泡会让句数和篇幅看起来不对。"""

    return not mentions_length(text)


# 对方要的篇幅到这个字数，要的就是一篇成品。
_DOCUMENT_CHARS = 100


def _wants_whole_document(text: str) -> bool:
    """对方要一篇有篇幅的成品（“写个800字的检讨”）：整篇一条发出，段落和标点照原样。"""

    length = requested_char_count(text)
    return length is not None and length.mode != "at_most" and length.count >= _DOCUMENT_CHARS


def _split_reply_text(plan: ReplyGenerationPlan, text: str) -> list[str]:
    """按这一轮对篇幅和分段的要求，把候选文本整理成出站气泡。"""

    return process_llm_response(
        text,
        plan.runtime.cfg.postprocess,
        bot_name        = plan.bot_name,
        enable_splitter = not _wants_whole_document(plan.text),
        clause_split    = _allows_clause_bubbles(plan.text),
    )


def _needs_reasoning_route(text: str) -> bool:
    """数值、单位和科学关系优先交给推理模型，普通闲聊继续使用低延迟 route。"""

    return _REASONING_TURN_RE.search(str(text or "")) is not None


def _is_turn_stale(chat_id: str, event: dict[str, Any]) -> bool:
    """回复目标超出历史保留范围时提前结束生成与审查；消息语义在投递前复核。"""

    local_id = str(event.get("_xc_user_recorded_local_id") or "").strip()
    if not local_id:
        return False
    return reply_is_stale(chat_id, local_id)


# 提示词审计日志与生成


def _log_prompt_audit_metadata(messages: list[ChatMessage]) -> None:
    """调试级：每条提示词消息只记角色、长度和指纹，不写入提示词正文。"""

    if not log.isEnabledFor(logging.DEBUG):
        return
    for index, message in enumerate(messages):
        role = (
            message.role if message.role in {"system", "user", "assistant", "tool"} else "unknown"
        )
        content = message.content if isinstance(message.content, str) else ""
        log.debug(LogEvent("reply.prompt", role=role, role_index=index, content=content))


# 上下文准备与单次候选请求


def _strip_sender_vocative(text: str, sender: str) -> str:
    """回复本来就接着对方的话，句首再喊一次对方名字显得生硬；只去掉明确的称呼。"""

    name = str(sender or "").strip()
    if len(name) < 2:
        return text
    stripped = re.sub(rf"^\s*{re.escape(name)}\s*[，,、:：]\s*", "", text, count=1)
    return stripped if stripped.strip() else text


def _recent_reply_texts(plan: ReplyGenerationPlan) -> list[str]:
    """她在这段对话里已经发出的聊天回复（旧→新），用来看装饰是不是刚用过。"""

    return [
        render_stored_message(message) for message in plan.history if is_conversation_reply(message)
    ]


def _load_attempt_memory(plan: ReplyGenerationPlan) -> str:
    """这一轮交给生成的低信任参考：知识库、复盘策略、说话人页面、群页和相关旧事。"""

    parts = (plan.knowledge_block.strip(), plan.profile_block.strip(), plan.memory_block.strip())
    block = "\n\n".join(part for part in parts if part)
    return block + "\n" if block else ""


def _build_attempt_messages(
    plan: ReplyGenerationPlan,
    attempt: ReplyAttemptState,
    trimmed_history: Sequence[StoredMessage],
    memory_block: str,
) -> list[dict[str, str]]:
    messages = build_prompt_messages(
        is_private=plan.is_private,
        bot_name=plan.bot_name,
        sender_name=event_sender_name(plan.event),
        think_level=plan.think_level,
        history=trimmed_history,
        current_text=plan.text,
        personality=plan.runtime.cfg.personality,
        keyword_rules=plan.keyword_rules,
        regex_rules=plan.regex_rules,
        current_parts=normalize_message_parts(plan.event.get("_xc_effective_user_parts")),
        current_image_attached=event_has_current_image(plan.event),
        memory_block=memory_block,
        expression_habits_block=plan.expression_block,
        jargon_explanation=plan.jargon_explanation,
        tool_info_block=plan.tool_info_block,
        persona_facts=plan.effective_identity,
        persona_style=plan.effective_style,
        turn_note=plan.turn_note,
        state_override=plan.state_text,
        request_id=plan.request_id,
        earlier_context=build_earlier_context_block(plan.earlier_history, bot_name=plan.bot_name),
        earlier_history  = plan.earlier_history,
        media_candidates = plan.media_candidates,
        life_block       = plan.life_block,
        open_loop_block  = plan.open_loop_block,
    )
    if attempt.extra_check_hint:
        messages.append(ChatMessage(role="user", content=attempt.extra_check_hint))
    _log_prompt_audit_metadata(messages)
    plan.state.inc_stats(plan.chat_id, "calls")
    return [{"role": message.role, "content": message.content} for message in messages]


async def _turn_images(plan: ReplyGenerationPlan) -> ImageEvidence | None:
    """本轮消息里还在本机的图片；入站识图已经描述了全部图片时，纯文本模型不必再转写。"""

    ai = plan.secrets.get("_ai")
    if ai is None or not event_has_current_image(plan.event):
        return None
    items = plan.event.get("_xc_rendered_media_items") or ()
    paths = [item.cached_path for item in items if item.cached_path is not None]
    if not paths:
        return None
    parts     = normalize_message_parts(plan.event.get("_xc_effective_user_parts"))
    available = {part.get("file_path") for part in parts if media_part_is_readable(part)}
    return await load_image_evidence(
        ai, paths, description_available=all(str(path) in available for path in paths)
    )


async def _request_reply_candidate(
    plan: ReplyGenerationPlan, payload_messages: list[dict[str, str]], attempt: ReplyAttemptState
) -> str | None:
    foreground      = plan.foreground
    request_secrets = plan.secrets
    route_name      = str(plan.secrets.get("_route") or "chat")
    # 计划里的输出预算会为明确要求的长文放宽（见 reply_plan），不低于配置值。
    request_max_tokens = foreground.max_tokens
    if (
        plan.secrets.get("_ai") is not None
        and not plan.secrets.get("_pinned_model")
        and _needs_reasoning_route(plan.text)
    ):
        request_secrets = dict(plan.secrets)
        request_secrets["_route"] = "reasoning"
        request_secrets["_pinned_model"] = None
        route_name = "reasoning"
        foreground = with_requested_length_room(plan.runtime.cfg.llm_config("reasoning"), plan.text)
        request_max_tokens = foreground.max_tokens
    log.info(
        LogEvent(
            "reply.llm.start",
            chat_id    = plan.chat_id,
            model      = plan.model,
            route      = route_name,
            messages   = len(payload_messages),
            timeout_s  = foreground.timeout_seconds,
            max_retry  = foreground.max_retry,
            max_tokens = request_max_tokens,
        )
    )
    started_at = time.monotonic()
    # 本轮的话在第一条用户消息里；附图跟着它，按实际命中的模型给原图或视觉转写。
    adapt_messages = (
        attempt.images.adapter(
            next(message for message in payload_messages if message["role"] == "user")
        )
        if attempt.images is not None
        else None
    )
    raw, used_profile = await chat_completions_with_profile(
        secrets        = request_secrets,
        messages       = payload_messages,
        temperature    = foreground.temperature,
        top_p          = foreground.top_p,
        max_tokens     = request_max_tokens,
        adapt_messages = adapt_messages,
        **foreground.request_controls(),
    )
    attempt.images_seen = adapt_messages.mode if adapt_messages is not None else ""
    raw                 = _strip_sender_vocative(raw, event_sender_name(plan.event))
    raw                 = strip_junk_tail(
        raw, plan.text + "".join(render_stored_message(message) for message in plan.history)
    )
    raw = tame_decorations(
        raw,
        _recent_reply_texts(plan),
        COMMON_BUILTIN_STICKER_LABELS if supports_builtin(plan.context) else (),
    )
    if _is_turn_stale(plan.chat_id, plan.event):
        log.info(LogEvent("reply.stale.abort", chat_id=plan.chat_id))
        return None
    log.info(
        LogEvent(
            "reply.llm.ok",
            chat_id      = plan.chat_id,
            elapsed_s    = round(time.monotonic() - started_at, 3),
            used_profile = used_profile,
            raw_chars    = len(raw or ""),
        )
    )
    return raw


def _link_sources(
    plan: ReplyGenerationPlan, trimmed_history: Sequence[StoredMessage], memory_block: str
) -> list[str]:
    """她能转述的网址和邮箱出自哪里：别人发的消息和插件通知、读图结果、生活记录、工具信息和记忆。

    她自己之前的聊天回复不算：上一条凭空带出的链接不能给下一条当依据。
    """

    said = [
        render_stored_message(message)
        for message in trimmed_history
        if not is_conversation_reply(message)
    ]
    return [
        *said,
        plan.text,
        plan.life_block,
        plan.tool_info_block,
        plan.effective_identity,
        plan.open_loop_block,
        plan.jargon_explanation,
        memory_block,
    ]


async def _resolve_candidate_draft(
    plan: ReplyGenerationPlan, raw: str, trimmed_history: Sequence[StoredMessage]
) -> ReplyDraft | None:
    parsed                                 = parse_marker(raw)
    resolved_marker: ResolvedMarker | None = None
    marker_text                            = strip_outbound_marker_residue(
        strip_marker(raw, parsed.raw_span) if parsed else raw
    )
    if parsed is not None:
        try:
            resolved_marker = await resolve_marker(
                parsed,
                context     = plan.context,
                runtime     = plan.runtime,
                history     = trimmed_history,
                chat_id     = plan.chat_id,
                media_store = plan.state.media_store,
            )
        except Exception as exc:
            log.warning(LogEvent("reply.marker.miss", chat_id=plan.chat_id, error=exc))
    parts = _split_reply_text(plan, marker_text)
    draft = build_reply_draft(parts)
    return attach_reply_media_marker(draft, context=plan.context, resolved_marker=resolved_marker)


async def generate_reply_draft(
    *,
    text: str,
    event: dict[str, Any],
    context: Any,
    runtime: ChatRuntime,
    state: Any,
    forced: bool,
    bot_name: str                  = "",
    secrets: dict[str, Any] | None = None,
    turn_note: str                 = "",
    state_text: str                = "",
    is_brain_chat: bool            = False,
    timings: dict[str, Any] | None = None,
) -> ReplyDraft | None:
    plan = await prepare_reply_generation(
        text          = text,
        event         = event,
        context       = context,
        runtime       = runtime,
        state         = state,
        forced        = forced,
        bot_name      = bot_name,
        secrets       = secrets,
        turn_note     = turn_note,
        state_text    = state_text,
        is_brain_chat = is_brain_chat,
    )
    if plan is None:
        return None

    def stale() -> bool:
        return not session_is_current(
            context.data_dir, plan.chat_id, event.get("_xc_session_generation")
        ) or _is_turn_stale(plan.chat_id, event)

    attempt = ReplyAttemptState(timings={} if timings is None else timings)
    if stale():
        return None
    attempt.images = await _turn_images(plan)
    history = plan.history[-plan.max_context_size :] if plan.max_context_size > 0 else []
    memory = _load_attempt_memory(plan)
    sources = _link_sources(plan, [*plan.earlier_history, *history], memory)
    media = normalize_message_parts(plan.event.get("_xc_effective_user_parts"))
    readable = [str(part.get("description", "")) for part in media if media_part_is_readable(part)]
    sources.extend(readable)
    unreadable = event_has_current_image(plan.event) and not readable

    def rejection(draft: ReplyDraft) -> str:
        evidence = list(sources)
        if attempt.images and attempt.images.transcription:
            evidence.append(attempt.images.transcription)
        return check_reply(
            reply                    = "\n".join(draft.text_parts),
            current_text             = plan.text,
            sources                  = evidence,
            current_media_unreadable = unreadable,
            images_seen              = bool(attempt.images_seen),
            has_outbound_media       = draft.media_marker is not None,
        )

    for generation in range(2):
        if stale():
            return None
        messages = _build_attempt_messages(plan, attempt, history, memory)
        started  = time.monotonic()
        raw      = await _request_reply_candidate(plan, messages, attempt)
        append_timing(attempt.timings, "gen_s", round(time.monotonic() - started, 3))
        if raw is None or stale():
            return None
        draft = await _resolve_candidate_draft(plan, raw, history)
        if stale():
            return None
        reason = "请给出可以直接发送的内容。"
        if draft is not None:
            reason = rejection(draft)
            if (
                reason
                and attempt.images_seen == "pixels"
                and attempt.images
                and attempt.images.transcription is None
            ):
                # 原图中可见的地址与引文也可作为出处，同一轮只转写一次。
                await attempt.images.text(fresh=True)
                if stale():
                    return None
                reason = rejection(draft)
            if not reason:
                event["_xc_watch_told"] = plan.watch_told
                return draft
        if generation == 0:
            attempt.extra_check_hint  = reason
            attempt.timings["regens"] = int(attempt.timings.get("regens", 0)) + 1
        elif draft is not None and plan.forced:
            return build_reply_draft((MISSING_EVIDENCE_REPLY,))
    return None


if TYPE_CHECKING:
    from core.sdk.ai import ImageEvidence


@dataclass(frozen=True)
class ReplyDraft:
    """规范化后的文字和实际可发送的媒体。"""

    text        : str
    text_parts  : tuple[str, ...]
    parts       : tuple[dict[str, Any], ...]
    media_marker: ResolvedMarker | None = None


def _normalize_reply_text_parts(values: Any) -> tuple[str, ...]:
    if not isinstance(values, (list, tuple)):
        return ()
    return tuple(item.strip() for item in values if isinstance(item, str) and item.strip())


def build_reply_draft(text_parts: Any) -> ReplyDraft | None:
    normalized_text_parts = _normalize_reply_text_parts(text_parts)
    reply_text            = join_reply(normalized_text_parts)
    if not reply_text:
        return None
    return ReplyDraft(
        text       = reply_text,
        text_parts = normalized_text_parts,
        parts      = build_text_message_parts(reply_text),
    )


def attach_reply_media_marker(
    draft: ReplyDraft | None, *, context: Any, resolved_marker: ResolvedMarker | None = None
) -> ReplyDraft | None:
    if resolved_marker is None:
        return draft
    media_part = marker_media_part(context, resolved_marker)
    if media_part is None:
        return draft
    parts = merge_reply_media_parts(draft.parts if draft else (), (media_part,))
    if not any(is_media_part(part) for part in parts):
        return draft
    return ReplyDraft(
        text         = draft.text if draft else resolved_marker.marker,
        text_parts   = draft.text_parts if draft else (),
        parts        = parts,
        media_marker = resolved_marker,
    )


@dataclass
class ReplyAttemptState:
    timings         : dict[str, Any] = field(default_factory=dict)
    extra_check_hint: str                  = ""
    images          : ImageEvidence | None = None
    images_seen     : str                  = ""
