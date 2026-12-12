"""闲聊链路的媒体桥接。

把入站媒体转成可持久化记录、把出站 parts 同步到媒体注册表，并在消息确认送达后登记媒体使用
次数。消息 parts 始终是结构事实来源，展示文本和 ``content + media_items`` 仅在边界处派生，
避免三套表示各自演化。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, cast

from core.shared.log import LogEvent

from .media.emoji_library import mark_emoji_used_by_hash
from .media.event_media import render_event_media, rendered_media_to_message_part
from .media.sticker_catalog import mark_sticker_used_by_id
from .media_registry import normalize_media_refs, upsert_registered_media_items
from .message_parts import is_media_part, normalize_message_parts, replace_message_media_parts
from .task_scheduler import schedule_media_registry_flush

if TYPE_CHECKING:
    from .runtime_state import ChatRuntime, ChatRuntimeState

log = logging.getLogger(__name__)


async def event_media_items_for_memory(
    event: dict[str, Any], *, context, runtime
) -> list[dict[str, Any]]:
    """这条消息里的媒体；解析失败时让文字照常进入记忆。"""

    try:
        rendered_items = await render_event_media(event, context=context, runtime=runtime)
    except Exception as exc:
        log.warning(LogEvent("media.bookkeeping.failed", operation="render_for_memory", error=exc))
        return []
    return [rendered_media_to_message_part(item) for item in rendered_items]


def sync_message_parts_to_registry(
    state: ChatRuntimeState,
    parts: tuple[dict[str, Any], ...] | list[dict[str, Any]] | None,
    *,
    context: Any,
    runtime: ChatRuntime,
) -> tuple[dict[str, Any], ...]:
    """登记 parts 中的媒体引用，并在注册表真正变脏时安排一次刷盘。"""

    normalized_parts = cast(tuple[dict[str, Any], ...], normalize_message_parts(parts))
    if not normalized_parts:
        return ()
    # 登记完整元数据，否则压缩后的引用会让注册表永远缺少画面描述。
    media_items = normalize_media_refs([part for part in normalized_parts if is_media_part(part)])
    media_store = state.media_store
    synced_media_items = cast(
        list[dict[str, Any]], upsert_registered_media_items(media_items, store=media_store)
    )
    if media_items and media_store.is_dirty():
        # 刷盘属于旁路维护；调度失败不能让已经生成的回复消失。
        try:
            schedule_media_registry_flush(context, runtime)
        except Exception as exc:
            log.warning(
                LogEvent("media.bookkeeping.failed", operation="schedule_registry_flush", error=exc)
            )
    return cast(
        tuple[dict[str, Any], ...],
        replace_message_media_parts(normalized_parts, synced_media_items, store=media_store),
    )


def mark_reply_media_used(context, reply_parts) -> None:
    """按结算后的结构化内容登记媒体使用次数。"""

    for part in normalize_message_parts(reply_parts):
        if part["kind"] == "emoji":
            try:
                mark_emoji_used_by_hash(context, part.get("media_hash", ""))
            except Exception as exc:
                log.warning(
                    LogEvent("media.bookkeeping.failed", operation="mark_emoji_hash", error=exc)
                )
        elif part["kind"] == "builtin_sticker":
            try:
                mark_sticker_used_by_id(context, part.get("face_id"), label=part.get("label", ""))
            except Exception as exc:
                log.warning(
                    LogEvent("media.bookkeeping.failed", operation="mark_sticker_id", error=exc)
                )
