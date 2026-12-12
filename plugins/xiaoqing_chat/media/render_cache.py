"""按媒体哈希缓存渲染结果，带容量上限、按时间淘汰与提示词版本校验。"""

from __future__ import annotations

import json
import math
import time
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

from core.sdk.plugin_base import load_json, write_json
from core.shared.atomic_store import keyed_path_lock

from .markers import build_marker, normalize_emotion_tags
from .models import MEDIA_ANALYSIS_PROMPT_VERSION, RenderedMedia, ResolvedMedia

_RENDER_CACHE_MAX_ENTRIES = 1_000


_RENDER_CACHE_MAX_BYTES = 4 * 1024 * 1024


def _render_cache_path(data_dir: Path) -> Path:
    return data_dir / "media" / "render_cache.json"


def load_render_cache(data_dir: Path) -> dict[str, Any]:
    cache_path = _render_cache_path(data_dir)
    for candidate in (cache_path, cache_path.with_name(f"{cache_path.name}.bak")):
        try:
            if candidate.stat().st_size > _RENDER_CACHE_MAX_BYTES:
                return {"items": {}}
        except FileNotFoundError:
            continue
        except OSError:
            return {"items": {}}
    loaded: object = load_json(cache_path, default={"items": {}})
    if not isinstance(loaded, dict):
        return {"items": {}}
    payload = loaded
    items   = payload.get("items")
    if not isinstance(items, dict):
        payload["items"] = {}
    return payload


def render_cache_lock(data_dir: Path) -> AbstractContextManager[None]:
    return keyed_path_lock(_render_cache_path(data_dir))


def _render_cache_entry_timestamp(item: tuple[str, Any]) -> tuple[float, str]:
    key, payload = item
    try:
        timestamp = float(payload.get("updated_at", 0.0)) if isinstance(payload, dict) else 0.0
    except (TypeError, ValueError):
        timestamp = 0.0
    if not math.isfinite(timestamp):
        timestamp = 0.0
    return timestamp, key


def _serialized_render_cache_size(cache: dict[str, Any]) -> int:
    return len(json.dumps(cache, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))


def _prune_render_cache(cache: dict[str, Any]) -> None:
    """按条数和序列化后的字节数两个上限，从最旧的开始淘汰。"""

    items = cache["items"]
    newest_first = sorted(items.items(), key=_render_cache_entry_timestamp, reverse=True)
    while newest_first and (
        len(items) > _RENDER_CACHE_MAX_ENTRIES
        or _serialized_render_cache_size(cache) > _RENDER_CACHE_MAX_BYTES
    ):
        key, _payload = newest_first.pop()
        del items[key]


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
        "cultural_hint"          : rendered.cultural_hint.strip(),
        "updated_at"             : time.time(),
    }
    with render_cache_lock(data_dir):
        cache                               = load_render_cache(data_dir)
        cache["items"][resolved.media_hash] = cache_payload
        _prune_render_cache(cache)
        write_json(_render_cache_path(data_dir), cache)


def rendered_media_from_cache(cached: dict[str, Any], *, resolved: ResolvedMedia) -> RenderedMedia:
    kind         = str(cached.get("kind", "") or "").strip() or "image"
    description  = str(cached.get("description", "") or "").strip()
    emotion_tags = normalize_emotion_tags(cached.get("emotion_tags"))
    marker       = str(cached.get("marker", "") or "").strip() or build_marker(
        kind, description, emotion_tags
    )
    cultural_hint = str(cached.get("cultural_hint", "") or "").strip()
    return RenderedMedia(
        media_hash    = resolved.media_hash,
        kind          = kind,
        description   = description,
        emotion_tags  = emotion_tags,
        marker        = marker,
        cached_path   = resolved.cached_path,
        cultural_hint = cultural_hint,
    )
