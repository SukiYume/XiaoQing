"""获取入站媒体字节：下载、通道补取、data URL/base64 解码、本地路径授权、落盘与资源上限。"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import unquote_to_bytes, urlparse

from core.sdk.plugin_base import atomic_write_bytes, file_uri_to_path
from core.shared.atomic_store import keyed_path_lock
from core.shared.bounded_http import fetch_public_bytes
from core.shared.log import LogEvent

from .loading import (
    inspect_image_payload_details,
    looks_like_base64_source,
    looks_like_data_url,
    looks_like_url,
    read_file_bounded,
    run_media_blocking,
    safe_source_name,
)
from .markers import segment_prefers_emoji, segment_summary_hint
from .models import SUPPORTED_MEDIA_TYPES, MediaPayloadTooLarge, ResolvedMedia

if TYPE_CHECKING:
    from ..config.config import MediaConfig

log = logging.getLogger(__name__)


def figures_inbox_dir(context) -> Path:
    return Path(context.data_dir) / "media" / "inbox"


async def _download_url_bytes(
    url: str, *, max_bytes: int, proxy_hosts: frozenset[str] = frozenset()
) -> bytes:
    """通过 SSRF 防护下载公开图片，并限制响应字节数。"""

    parsed   = urlparse(url)
    fake_dns = (
        parsed.scheme.casefold() == "https"
        and (parsed.hostname or "").rstrip(".").casefold() in proxy_hosts
    )
    response = await fetch_public_bytes(
        url,
        timeout_seconds                  = 20.0,
        max_bytes                        = max_bytes,
        allowed_content_type_prefixes    = ("image/", "application/octet-stream"),
        allowed_hosts                    = proxy_hosts if fake_dns else None,
        allowed_schemes                  = {"https"} if fake_dns else None,
        allow_transparent_proxy_fake_dns = fake_dns,
    )
    if response is None:
        raise FileNotFoundError("media download failed")
    return response.body


def _segment_identity_key(segment: dict[str, Any]) -> tuple[str, str, str]:
    data = segment.get("data", {}) or {}
    return (
        str(data.get("emoji_id", "") or "").strip(),
        str(data.get("key", "") or "").strip(),
        str(data.get("summary", "") or "").strip(),
    )


def _matching_segments_from_message(
    original_segment: dict[str, Any], message_segments: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    original_data  = original_segment.get("data", {}) or {}
    media_segments = [seg for seg in message_segments if seg.get("type") in SUPPORTED_MEDIA_TYPES]
    direct_matches = [
        seg
        for seg in media_segments
        if any(
            original_data.get(key)
            and original_data.get(key) == (seg.get("data", {}) or {}).get(key)
            for key in ("file_id", "file", "url", "emoji_id", "key")
        )
    ]
    if direct_matches:
        return direct_matches
    if not segment_prefers_emoji(original_segment):
        return media_segments if len(media_segments) == 1 else []
    original_key = _segment_identity_key(original_segment)
    if any(original_key):
        matches = [seg for seg in media_segments if _segment_identity_key(seg) == original_key]
        if matches:
            return matches
    return [seg for seg in media_segments if segment_prefers_emoji(seg)]


def _get_image_request_candidates(
    segment: dict[str, Any], *, allow_inference: bool
) -> list[dict[str, str]]:
    """构造去重后的适配器标识符；带路径、地址或换行的值是来源而不是标识符，不收。"""

    data  = segment.get("data", {}) or {}
    pairs = [("file_id", data.get("file_id")), ("file", data.get("file"))]
    if allow_inference:
        pairs += [("file_id", data.get("emoji_id")), ("file", data.get("key"))]
    candidates: list[dict[str, str]] = []
    for key, value in pairs:
        cleaned = str(value or "").strip()
        if not cleaned or any(char in cleaned for char in ("/", "\\", ":", "\n", "\r")):
            continue
        if {key: cleaned} not in candidates:
            candidates.append({key: cleaned})
    return candidates


async def _resolve_channel_image_result(
    data: dict[str, Any], *, summary_hint: str, context, max_bytes: int
) -> tuple[bytes, str] | None:
    """让适配器结果经过常规字节上限和来源策略门控后再解码。"""

    synthetic_data: dict[str, Any] = {
        "name"   : str(data.get("file_name", "") or summary_hint or "").strip(),
        "summary": summary_hint,
    }
    file_value   = str(data.get("file", "") or "").strip()
    url_value    = str(data.get("url", "") or "").strip()
    base64_value = str(data.get("base64", "") or "").strip()
    if base64_value:
        synthetic_data["file"] = f"base64://{base64_value}"
    elif file_value:
        synthetic_data["file"] = file_value
    if url_value:
        synthetic_data["url"] = url_value
    if not any(key in synthetic_data for key in ("file", "url")):
        return None

    try:
        return await _read_segment_bytes(
            {"type": "image", "data": synthetic_data}, context=context, max_bytes=max_bytes
        )
    except Exception as exc:
        log.debug(LogEvent("media.source.image_failed", error=exc))
        return None


async def _recover_media_via_channel(
    segment: dict[str, Any], *, event: dict[str, Any], context, max_bytes: int
) -> tuple[bytes, str] | None:
    """通过通道媒体能力恢复普通图片和表情的可用来源。

    适配器授权由该能力负责；候选响应仍受 ``max_bytes`` 约束，且绝不视为可信本地路径。
    """

    channel_media = context.capabilities.channel_media
    if channel_media is None:
        return None

    message_id                               = event.get("message_id")
    summary_hint                             = segment_summary_hint(segment)
    candidate_requests: list[dict[str, str]] = []
    if message_id is not None:
        try:
            detail_data = await channel_media.get_message(message_id)
        except Exception as exc:
            log.debug(LogEvent("media.source.message_failed", error=exc))
            detail_data = {}
        matched_segments = _matching_segments_from_message(
            segment, detail_data.get("message") or []
        )
        for detail_segment in matched_segments:
            try:
                return await _read_segment_bytes(
                    detail_segment, context=context, max_bytes=max_bytes
                )
            except Exception as exc:
                log.debug(LogEvent("media.source.segment_failed", error=exc))
        candidate_requests = [
            item
            for detail_segment in matched_segments
            for item in _get_image_request_candidates(detail_segment, allow_inference=False)
        ]

    # 详情消息和原片段给出的候选可能重复，同一个键值只请求一次。
    for item in _get_image_request_candidates(segment, allow_inference=True):
        if item not in candidate_requests:
            candidate_requests.append(item)

    for params in candidate_requests:
        try:
            image_data = await channel_media.get_image(
                file_id=params.get("file_id"), file=params.get("file")
            )
        except Exception as exc:
            log.debug(LogEvent("media.source.image_failed", error=exc))
            continue
        resolved = await _resolve_channel_image_result(
            image_data, summary_hint=summary_hint, context=context, max_bytes=max_bytes
        )
        if resolved is not None:
            return resolved

    return None


def _local_media_path(value: str, *, context: Any) -> Path | None:
    """只认解析后位于插件自有数据或代码根目录下的已存在本地文件。"""

    if looks_like_base64_source(value) or looks_like_data_url(value) or looks_like_url(value):
        return None
    path = file_uri_to_path(value) if value.startswith("file://") else Path(value)
    if path is None:
        return None
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return None
    roots = [
        Path(root).resolve()
        for root in (getattr(context, attr, None) for attr in ("data_dir", "plugin_dir"))
        if root
    ]
    return resolved if any(resolved.is_relative_to(root) for root in roots) else None


def _decode_base64_payload(payload: str, *, max_bytes: int) -> bytes:
    normalized = re.sub(r"\s+", "", payload)
    if not normalized:
        raise ValueError("empty base64 payload")
    if len(normalized) > ((max_bytes + 2) // 3) * 4 + 4:
        raise MediaPayloadTooLarge((len(normalized) * 3) // 4, max_bytes)
    try:
        decoded = base64.b64decode(normalized, validate=False)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("invalid base64 payload") from exc
    if len(decoded) > max_bytes:
        raise MediaPayloadTooLarge(len(decoded), max_bytes)
    return decoded


def _decode_data_url(value: str, *, max_bytes: int) -> bytes:
    """解码 data URL，并在展开前后都执行字节上限。"""

    header, sep, payload = value.partition(",")
    if not sep:
        raise ValueError("invalid data url")
    if any(token.strip().lower() == "base64" for token in header.split(";")):
        return _decode_base64_payload(payload, max_bytes=max_bytes)
    if len(payload) > max_bytes * 3:
        raise MediaPayloadTooLarge((len(payload) + 2) // 3, max_bytes)
    decoded = unquote_to_bytes(payload)
    if len(decoded) > max_bytes:
        raise MediaPayloadTooLarge(len(decoded), max_bytes)
    return decoded


def _media_sources(segment: dict[str, Any], *, context: Any) -> list[tuple[str, Path | None]]:
    """按信任顺序返回去重来源：授权的本地文件、内嵌数据、网络地址；其余写法不是可读来源。"""

    data   = segment.get("data", {}) or {}
    values = dict.fromkeys(
        value
        for value in (str(data.get(key, "") or "").strip() for key in ("path", "file", "url"))
        if value
    )
    local   : list[tuple[str, Path | None]] = []
    embedded: list[tuple[str, Path | None]] = []
    remote  : list[tuple[str, Path | None]] = []
    for value in values:
        path = _local_media_path(value, context=context)
        if path is not None:
            local.append((value, path))
        elif looks_like_base64_source(value) or looks_like_data_url(value):
            embedded.append((value, None))
        elif looks_like_url(value):
            remote.append((value, None))
    return local + embedded + remote


def hash_media_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


async def _read_segment_bytes(
    segment: dict[str, Any], *, context, max_bytes: int
) -> tuple[bytes, str]:
    """依次尝试片段自带的有界来源，全部失败时抛出最后一个错误；返回字节和来源名。"""

    sources = await run_media_blocking(_media_sources, segment, context=context)
    summary_hint          = segment_summary_hint(segment)
    last_error: Exception = FileNotFoundError("segment has no supported media source")

    for source_value, source_path in sources:
        embedded    = looks_like_base64_source(source_value) or looks_like_data_url(source_value)
        source_name = safe_source_name(summary_hint or ("image" if embedded else source_value))
        try:
            if source_path is not None:
                payload = await run_media_blocking(
                    read_file_bounded, source_path, max_bytes=max_bytes
                )
                return payload, source_name or source_path.stem

            if looks_like_base64_source(source_value):
                payload = await run_media_blocking(
                    _decode_base64_payload, source_value[len("base64://") :], max_bytes=max_bytes
                )
                return payload, source_name or "image"

            if looks_like_data_url(source_value):
                payload = await run_media_blocking(
                    _decode_data_url, source_value, max_bytes=max_bytes
                )
                return payload, source_name or "image"

            media                 = context.capabilities.channel_media
            hosts: frozenset[str] = getattr(media, "proxy_media_hosts", frozenset())
            payload               = await _download_url_bytes(
                source_value, max_bytes=max_bytes, proxy_hosts=hosts
            )
            return payload, source_name or Path(urlparse(source_value).path).stem

        except Exception as exc:
            last_error = exc
    raise last_error


async def _resolve_media_bytes(
    segment: dict[str, Any], *, context, max_bytes: int, event: dict[str, Any]
) -> tuple[bytes, str]:
    """先读片段自带的来源，读不到再向通道补取。"""

    try:
        return await _read_segment_bytes(segment, context=context, max_bytes=max_bytes)
    except Exception:
        recovered = await _recover_media_via_channel(
            segment, event=event, context=context, max_bytes=max_bytes
        )
        if recovered is None:
            raise
        return recovered


async def resolve_segment_media(
    segment: dict[str, Any], *, context, media: MediaConfig, event: dict[str, Any]
) -> ResolvedMedia:
    """解析单个片段，仅在全部资源限制通过后才落盘。"""

    payload, source_name = await _resolve_media_bytes(
        segment, context=context, max_bytes=media.max_analyze_bytes, event=event
    )
    resolved: ResolvedMedia = await run_media_blocking(
        _materialize_resolved_media,
        payload,
        segment_type = str(segment.get("type", "") or ""),
        source_name  = source_name,
        context      = context,
        media        = media,
    )
    return resolved


def _materialize_resolved_media(
    payload: bytes, *, segment_type: str, source_name: str, context, media: MediaConfig
) -> ResolvedMedia:
    """验证字节并原子写入按内容寻址的媒体收件箱。

    清理仅限收件箱根目录，并在原子写入前运行，使容量统计包含即将写入的对象；已有
    哈希则直接复用。
    """

    info        = inspect_image_payload_details(payload, media)
    media_hash  = hash_media_bytes(payload)
    cached_path = figures_inbox_dir(context) / f"{media_hash}{info.suffix}"
    cached_path.parent.mkdir(parents=True, exist_ok=True)
    with keyed_path_lock(cached_path.parent):
        already_cached = cached_path.exists()
        _prune_media_inbox(
            cached_path.parent,
            quota_bytes    = media.inbox_disk_quota_bytes,
            ttl_seconds    = media.inbox_ttl_seconds,
            incoming_bytes = 0 if already_cached else len(payload),
            protected_path = cached_path if already_cached else None,
        )
        if not already_cached:
            atomic_write_bytes(cached_path, payload)
    return ResolvedMedia(
        media_hash   = media_hash,
        segment_type = segment_type,
        source_name  = source_name,
        mime_type    = info.mime_type,
        cached_path  = cached_path,
        width        = info.width,
        height       = info.height,
        is_animated  = info.is_animated,
    )


def _prune_media_inbox(
    root: Path,
    *,
    quota_bytes: int,
    ttl_seconds: float,
    incoming_bytes: int,
    protected_path: Path | None = None,
) -> None:
    """只在专用收件箱内先按 TTL、再按最旧优先执行容量淘汰。"""

    now                                  = time.time()
    files: list[tuple[float, int, Path]] = []
    for path in root.glob("*"):
        try:
            if not path.is_file():
                continue
            stat         = path.stat()
            is_protected = protected_path is not None and path == protected_path
            if not is_protected and ttl_seconds > 0 and now - stat.st_mtime > ttl_seconds:
                path.unlink(missing_ok=True)
                continue
            files.append((stat.st_mtime, stat.st_size, path))
        except OSError:
            continue
    total = sum(size for _mtime, size, _path in files)
    for _mtime, size, path in sorted(files):
        if total + incoming_bytes <= quota_bytes:
            break
        if protected_path is not None and path == protected_path:
            continue
        try:
            path.unlink(missing_ok=True)
            total -= size
        except OSError:
            continue
    if total + incoming_bytes > quota_bytes:
        raise ValueError("media cache quota exceeded")
