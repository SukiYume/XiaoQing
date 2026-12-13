"""按媒体哈希缓存渲染结果，带条数上限、按时间淘汰与提示词版本记录。"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from core.sdk.plugin_base import load_json, write_json
from core.shared.atomic_store import keyed_path_lock

from .models import MEDIA_ANALYSIS_PROMPT_VERSION, RenderedMedia, ResolvedMedia

_RENDER_CACHE_MAX_ENTRIES = 1_000


def _render_cache_path(data_dir: Path) -> Path:
    return data_dir / "media" / "render_cache.json"


def read_render_cache_entry(data_dir: Path, media_hash: str) -> dict[str, Any] | None:
    cache: dict[str, Any] = load_json(_render_cache_path(data_dir), default={"items": {}})
    entry: dict[str, Any] | None = cache["items"].get(media_hash)
    return entry


def write_render_cache_entry(
    data_dir: Path,
    resolved: ResolvedMedia,
    rendered: RenderedMedia,
    *,
    source: str,
    quality: str,
) -> None:
    cache_payload = {
        "kind"                   : rendered.kind,
        "description"            : rendered.description,
        "emotion_tags"           : list(rendered.emotion_tags),
        "marker"                 : rendered.marker,
        "analysis_source"        : source,
        "analysis_quality"       : quality,
        "analysis_prompt_version": MEDIA_ANALYSIS_PROMPT_VERSION if source == "llm" else 0,
        "cultural_hint"          : rendered.cultural_hint,
        "updated_at"             : time.time(),
    }
    path = _render_cache_path(data_dir)
    with keyed_path_lock(path):
        cache: dict[str, Any] = load_json(path, default={"items": {}})
        items                      = cache["items"]
        items[resolved.media_hash] = cache_payload
        oldest_first = sorted(items, key=lambda key: items[key].get("updated_at", 0.0))
        for key in oldest_first[: max(0, len(items) - _RENDER_CACHE_MAX_ENTRIES)]:
            del items[key]
        write_json(path, cache)


def rendered_media_from_cache(cached: dict[str, Any], *, resolved: ResolvedMedia) -> RenderedMedia:
    return RenderedMedia(
        media_hash    = resolved.media_hash,
        kind          = cached["kind"],
        description   = cached["description"],
        emotion_tags  = tuple(cached["emotion_tags"]),
        marker        = cached["marker"],
        cached_path   = resolved.cached_path,
        cultural_hint = cached.get("cultural_hint", ""),
    )
