"""把规范化消息部件编排为展示文本和可投递批次，并保存一轮回复共用的现场。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from core.sdk.plugin_base import emoji, image, segments, sticker

from .llm.postprocess import LONG_BUBBLE_CHARS, split_chat_reply
from .media_registry import MEDIA_PLACEHOLDER_RE, rebuild_message_content
from .message_parts import parts_to_template_and_media, template_with_fallback_placeholders
from .runtime_state import reply_stale_reason
from .store_base import session_is_current

if TYPE_CHECKING:
    from .chat_runtime import HandlerContext

# 聊天气泡行尾的单个句号像公文；省略号、连用标点和代码块保持原样。讲解、文稿这类长气泡的标点不动。
_LONE_FULL_STOP_RE = re.compile(r"(?<![。.…])。$", re.MULTILINE)


@dataclass(frozen=True)
class ReplyPayload:
    display_text    : str
    outbound_batches: list[list[dict[str, Any]]]
    batch_parts     : list[list[dict[str, object]]]


def _media_segment(spec: dict[str, Any]) -> dict[str, Any] | None:
    kind = spec["kind"]
    if kind == "builtin_sticker":
        face_id = spec.get("face_id")
        return sticker(face_id) if face_id else None
    file_path = spec.get("file_path")
    if not file_path:
        return None
    if kind == "emoji":
        return emoji(file_path, summary=spec.get("description") or spec.get("marker") or "")
    return image(file_path)


def _build_batch_segments(
    batch_text: str, media_sequence: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[int], list[dict[str, object]]]:
    built           : list[dict[str, Any]]    = []
    consumed_indexes: list[int]               = []
    batch_parts     : list[dict[str, object]] = []
    cursor                                    = 0
    for match in MEDIA_PLACEHOLDER_RE.finditer(batch_text):
        text_prefix = batch_text[cursor : match.start()].strip("\r\n")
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
    suffix = batch_text[cursor:].lstrip("\r\n")
    if suffix.strip():
        built.extend(segments(suffix))
        batch_parts.append({"kind": "text", "text": suffix})
    return built, consumed_indexes, batch_parts


def build_reply_payload_from_parts(reply_parts) -> ReplyPayload:
    reply_template, media_sequence = parts_to_template_and_media(reply_parts)
    template = template_with_fallback_placeholders(reply_template, media_sequence)
    outbound_batches: list[list[dict[str, Any]]] = []
    batch_parts     : list[list[dict[str, object]]] = []
    consumed_indexes: set[int] = set()
    for part in split_chat_reply(template):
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

    visible_text = rebuild_message_content(template, media_sequence, resolved_items=media_sequence)

    return ReplyPayload(
        display_text=visible_text, outbound_batches=outbound_batches, batch_parts=batch_parts
    )


@dataclass
class SmalltalkTurn:
    """一轮闲聊回复从通过门控到投递结算共用的现场：入口给出的几项，加上生成、投递过程中补上的。"""

    hctx        : HandlerContext
    event       : dict[str, Any]
    text        : str
    forced      : bool
    force_reason: str
    mood_text   : str
    started_at  : float
    # 群里没叫她、但这句是她刚回的人紧接着在回她（``handlers._group_audience``）。
    follows_up: bool = False
    # 要接的那条用户消息在聊天记录里的本地 ID，生成开始时登记。
    local_id: str = ""
    # 生成开始时的会话代际；其间会话被重置就不再发出。
    session_generation: str | None = None
    # 回复里告诉了对方、投递成功后要结算的“看视频”请求。
    watch_told: tuple[str, ...] = ()
    # 这一轮提示过的未完话头 (话头, 模式)，投递后结算。
    open_loop: tuple[Any, str] | None = None
    # 本轮生成、修正与发送前等待的耗时，随 smalltalk.done 记录。
    timings: dict[str, Any] = field(default_factory=dict)

    def stale_reason(self) -> str:
        """这轮回复作废的原因：会话已被重置，或那句话已经不能再接；仍然有效时为空。"""

        chat_id = self.hctx.chat_id
        if not session_is_current(self.hctx.data_dir, chat_id, self.session_generation):
            return "session_reset"
        return reply_stale_reason(chat_id, self.local_id)
