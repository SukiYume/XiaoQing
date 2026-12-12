"""按媒体哈希串行化分析和缓存，供事件和本地表情库共用。"""

from __future__ import annotations

import asyncio
import logging
import weakref
from pathlib import Path
from typing import Any

from core.shared.log import LogEvent

from .event_media_analysis import (
    analyze_media_with_llm,
    schedule_background_emoji_refine,
    should_refresh_cached_render,
)
from .loading import (
    inspect_image_payload_details,
    read_file_bounded,
    run_media_blocking,
)
from .markers import (
    build_fallback_render,
    is_low_quality_rendered_media,
)
from .models import MediaPayloadTooLarge, RenderedMedia, ResolvedMedia
from .render_cache import (
    load_render_cache,
    render_cache_lock,
    rendered_media_from_cache,
    write_render_cache_entry,
)
from .sources import hash_media_bytes

log = logging.getLogger(__name__)

_MEDIA_RENDER_LOCKS_BY_LOOP: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


async def render_resolved_media(
    resolved: ResolvedMedia, *, context, runtime, prefer_emoji: bool, summary_hint: str
) -> RenderedMedia:
    """同一事件循环内合并相同媒体的并发渲染，并复用持久缓存。"""

    loop     = asyncio.get_running_loop()
    locks    = _MEDIA_RENDER_LOCKS_BY_LOOP.setdefault(loop, weakref.WeakValueDictionary())
    lock_key = f"{Path(context.data_dir).resolve()}::{resolved.media_hash}"
    lock     = locks.setdefault(lock_key, asyncio.Lock())
    async with lock:
        return await _render_resolved_media_locked(
            resolved,
            context      = context,
            runtime      = runtime,
            prefer_emoji = prefer_emoji,
            summary_hint = summary_hint,
        )


def _reusable_cached_render(
    cached: dict[str, Any],
    resolved: ResolvedMedia,
    *,
    context,
    prefer_emoji: bool,
    summary_hint: str,
) -> RenderedMedia | None:
    """缓存仍然新鲜且不比本地兜底差时直接复用；需要刷新时返回 None。"""
    cached_rendered = rendered_media_from_cache(cached, resolved=resolved)
    source         = str(cached.get("analysis_source", "") or "")
    quality        = str(cached.get("analysis_quality", "") or "")
    prompt_version = int(cached.get("analysis_prompt_version", 0) or 0)
    refresh        = should_refresh_cached_render(
        cached_rendered,
        cached_source         = source,
        cached_quality        = quality,
        cached_prompt_version = prompt_version,
        fallback_rendered     = build_fallback_render(
            resolved, summary_hint=summary_hint, prefer_emoji=prefer_emoji
        ),
        summary_hint = summary_hint,
        resolved     = resolved,
        context      = context,
    )
    if not refresh:
        log.info(
            LogEvent(
                "media.cache.hit",
                media_hash              = resolved.media_hash[:12],
                analysis_source         = source or "unknown",
                analysis_quality        = quality,
                analysis_prompt_version = prompt_version,
                marker                  = cached_rendered.marker,
            )
        )
        return cached_rendered
    log.info(
        LogEvent(
            "media.cache.refresh",
            media_hash            = resolved.media_hash[:12],
            cached_source         = source or "unknown",
            cached_quality        = quality,
            cached_prompt_version = prompt_version,
            cached_marker         = cached_rendered.marker,
            summary_hint          = summary_hint,
        )
    )
    return None


async def _render_resolved_media_locked(
    resolved: ResolvedMedia, *, context, runtime, prefer_emoji: bool, summary_hint: str
) -> RenderedMedia:
    """在缓存与视觉分析之间选择，同时禁止质量倒退。

    有效的新缓存优先；过期或泛化条目可以刷新，但模型失败时会确定性降级，后台优化
    也始终绑定媒体哈希。
    """

    cached = await run_media_blocking(
        _load_cached_render_entry, context.data_dir, resolved.media_hash
    )

    if cached is not None:
        reusable = _reusable_cached_render(
            cached, resolved, context=context, prefer_emoji=prefer_emoji, summary_hint=summary_hint
        )
        if reusable is not None:
            return reusable

    try:
        rendered = await analyze_media_with_llm(
            resolved, context=context, runtime=runtime, prefer_emoji=prefer_emoji
        )
    except Exception as exc:
        log.warning(LogEvent("media.analyze.failed", media_hash=resolved.media_hash, error=exc))
        rendered = None
    rendered_source = "fallback" if rendered is None else "llm"
    if rendered is None:
        rendered = build_fallback_render(
            resolved, summary_hint=summary_hint, prefer_emoji=prefer_emoji
        )
        log.warning(
            LogEvent(
                "media.render.fallback",
                media_hash   = resolved.media_hash[:12],
                segment_type = resolved.segment_type,
                summary_hint = summary_hint,
                marker       = rendered.marker,
            )
        )
    rendered_quality = (
        "generic"
        if is_low_quality_rendered_media(rendered, summary_hint=summary_hint, resolved=resolved)
        else "detailed"
    )

    await run_media_blocking(
        write_render_cache_entry,
        context.data_dir,
        resolved,
        rendered,
        source  = rendered_source,
        quality = rendered_quality,
    )
    if rendered_source == "llm" and rendered.kind == "emoji" and rendered_quality == "detailed":
        schedule_background_emoji_refine(rendered, resolved, context=context, runtime=runtime)
    return rendered


def _load_cached_render_entry(data_dir: Path, media_hash: str) -> dict[str, Any] | None:
    with render_cache_lock(data_dir):
        cached = load_render_cache(data_dir)["items"].get(media_hash)
        return dict(cached) if isinstance(cached, dict) else None


async def render_local_media_file(
    file_path: Path | str, *, context, runtime, prefer_emoji: bool = False
) -> RenderedMedia | None:
    """按相同字节、像素和帧数预算渲染调用方提供的可信文件。"""

    path      = Path(file_path)
    max_bytes = runtime.cfg.media.max_analyze_bytes
    try:
        resolved = await run_media_blocking(
            _resolved_local_media,
            path,
            max_bytes  = max_bytes,
            max_pixels = runtime.cfg.media.max_image_pixels,
            max_frames = runtime.cfg.media.max_animation_frames,
        )
    except (FileNotFoundError, MediaPayloadTooLarge, OSError, ValueError):
        return None
    return await render_resolved_media(
        resolved,
        context      = context,
        runtime      = runtime,
        prefer_emoji = prefer_emoji,
        summary_hint = path.stem,
    )


def _resolved_local_media(
    path: Path, *, max_bytes: int, max_pixels: int, max_frames: int
) -> ResolvedMedia:
    payload = read_file_bounded(path, max_bytes=max_bytes)
    info = inspect_image_payload_details(
        payload, fallback_suffix=path.suffix or ".png", max_pixels=max_pixels, max_frames=max_frames
    )
    return ResolvedMedia(
        media_hash   = hash_media_bytes(payload),
        segment_type = "image",
        source_name  = path.stem,
        mime_type    = info.mime_type,
        cached_path  = path,
        width        = info.width,
        height       = info.height,
        is_animated  = info.is_animated,
    )
