"""把规范化消息部件编排为展示文本和可投递批次。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from core.sdk.plugin_base import emoji, image, segments, sticker

from .llm.postprocess import LONG_BUBBLE_CHARS, split_chat_reply
from .media_registry import MEDIA_PLACEHOLDER_RE, rebuild_message_content
from .message_parts import parts_to_template_and_media, template_with_fallback_placeholders

# 聊天气泡行尾的单个句号像公文；省略号、连用标点和代码块保持原样。讲解、文稿这类长气泡的标点不动。
_LONE_FULL_STOP_RE = re.compile(r"(?<![。.…])。$", re.MULTILINE)


@dataclass(frozen=True)
class ReplyPayload:
    display_text    : str
    outbound_batches: list[list[dict[str, Any]]]
    batch_parts     : list[list[dict[str, object]]] = field(default_factory=list)


def _media_segment(spec: dict[str, Any]) -> dict[str, Any] | None:
    kind = str(spec.get("kind", "") or "").strip()
    if kind == "emoji":
        file_path = str(spec.get("file_path", "") or "").strip()
        if file_path:
            summary = str(spec.get("description", "") or spec.get("marker", "") or "").strip()
            return emoji(file_path, summary=summary)
        return None
    if kind == "image":
        file_path = str(spec.get("file_path", "") or "").strip()
        if file_path:
            return image(file_path)
        return None
    if kind == "builtin_sticker":
        face_id = str(spec.get("face_id", "") or "").strip()
        return sticker(face_id) if face_id else None
    return None


def _build_batch_segments(
    batch_text: str, media_sequence: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[int], list[dict[str, object]]]:
    batch = str(batch_text or "")
    if not batch:
        return [], [], []

    built           : list[dict[str, Any]]    = []
    consumed_indexes: list[int]               = []
    batch_parts     : list[dict[str, object]] = []
    cursor                                    = 0
    for match in MEDIA_PLACEHOLDER_RE.finditer(batch):
        text_prefix = batch[cursor : match.start()].strip("\r\n")
        if text_prefix.strip():
            built.extend(segments(text_prefix))
            batch_parts.append({"kind": "text", "text": text_prefix})
        media_index = int(match.group(1)) - 1
        if media_index < len(media_sequence):
            segment = _media_segment(media_sequence[media_index])
            if segment is not None:
                built.append(segment)
                consumed_indexes.append(media_index)
                batch_parts.append(dict(media_sequence[media_index]))
        cursor = match.end()
    suffix = batch[cursor:].lstrip("\r\n")
    if suffix.strip():
        built.extend(segments(suffix))
        batch_parts.append({"kind": "text", "text": suffix})
    return built, consumed_indexes, batch_parts


def build_reply_payload_from_parts(reply_parts, *, display_parts=None) -> ReplyPayload:
    reply_template, media_sequence = parts_to_template_and_media(reply_parts)
    display_template = (
        reply_template if display_parts is None else parts_to_template_and_media(display_parts)[0]
    )
    template = template_with_fallback_placeholders(reply_template, media_sequence)
    parts = split_chat_reply(template) if template else []
    outbound_batches: list[list[dict[str, Any]]] = []
    batch_parts     : list[list[dict[str, object]]] = []
    consumed_indexes: set[int] = set()
    for part in parts:
        if not part or not part.strip():
            continue
        if not part.lstrip().startswith("```") and len(part) <= LONG_BUBBLE_CHARS:
            part = _LONE_FULL_STOP_RE.sub("", part)
        batch_segments, batch_indexes, structured_parts = _build_batch_segments(
            part, media_sequence
        )
        if batch_segments:
            outbound_batches.append(batch_segments)
            batch_parts.append(structured_parts)
        consumed_indexes.update(batch_indexes)

    trailing_segments: list[dict[str, Any]]    = []
    trailing_parts   : list[dict[str, object]] = []
    for index, item in enumerate(media_sequence):
        if index in consumed_indexes:
            continue
        segment = _media_segment(item)
        if segment is not None:
            trailing_segments.append(segment)
            trailing_parts.append(dict(item))
    if trailing_segments:
        if outbound_batches:
            outbound_batches[-1] = [*outbound_batches[-1], *trailing_segments]
            batch_parts[-1].extend(trailing_parts)
        else:
            outbound_batches.append(trailing_segments)
            batch_parts.append(trailing_parts)

    visible_template = template_with_fallback_placeholders(display_template, media_sequence)
    visible_text     = rebuild_message_content(
        visible_template, media_sequence, resolved_items=media_sequence
    )

    return ReplyPayload(
        display_text=visible_text, outbound_batches=outbound_batches, batch_parts=batch_parts
    )


@dataclass(frozen=True)
class PreparedSmalltalkTurn:
    text             : str
    mentioned        : bool
    is_private       : bool
    forced           : bool
    force_reason     : str
    brain_chat_active: bool
    mood_text        : str


@dataclass
class GeneratedSmalltalkTurn:
    local_id          : str                        = ""
    session_generation: str | None                 = None
    reply             : str                        = ""
    reply_parts       : tuple[dict[str, Any], ...] = ()
    reply_payload     : ReplyPayload | None        = None
    media_marker      : Any                        = None
    # 本轮生成、修正与发送前等待的耗时，随 smalltalk.done 记录。
    timings: dict[str, Any] = field(default_factory=dict)
