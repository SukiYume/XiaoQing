"""回复草稿的文本、可发送媒体和单轮生成状态。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .llm.postprocess import join_reply
from .media.marker_resolver import (
    ResolvedMarker,
    marker_media_part,
)
from .message_parts import (
    build_text_message_parts,
    is_media_part,
    merge_reply_media_parts,
)

if TYPE_CHECKING:
    from core.ai import ImageEvidence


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
    draft: ReplyDraft | None,
    *,
    context: Any,
    resolved_marker: ResolvedMarker | None = None,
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
