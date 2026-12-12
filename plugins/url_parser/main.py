"""为完整的单 URL 消息生成有限、无凭据的网页预览。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, run_sync, segments
from core.sdk.plugin_base import image as image_segment
from core.sdk.public_errors import log_public_error
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits
from core.shared.bounded_http import (
    BROWSER_USER_AGENT,
    SafeHttpError,
    UnsafeUrlError,
    fetch_public_bytes,
    fetch_public_html,
    validate_public_fetch_target,
)
from core.shared.image_validation import (
    ImageValidationError,
    ImageValidationLimits,
    validate_image_bytes,
    validate_image_path,
)
from core.shared.log import LogEvent

log = logging.getLogger(__name__)

# ──────────────────── 资源上限 ────────────────────

MAX_INPUT_URL_LENGTH    = 2048
MAX_TITLE_LENGTH        = 200
MAX_DESC_LENGTH         = 100
MAX_IMAGE_URL_LENGTH    = 4096
MAX_IMAGE_BYTES         = 5 * 1024 * 1024
MAX_CONCURRENT_PREVIEWS = 4
REQUEST_TIMEOUT         = 10

PREVIEW_CACHE_LIMITS = FileCacheLimits(
    max_entries=128, max_bytes=128 * 1024 * 1024, ttl_seconds=7 * 24 * 60 * 60
)

_IMAGE_LIMITS = ImageValidationLimits(
    max_bytes=MAX_IMAGE_BYTES, max_pixels=20_000_000, max_frames=120
)
_IMAGE_FORMAT_EXTENSIONS = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
_PREVIEW_SEMAPHORE       = asyncio.Semaphore(MAX_CONCURRENT_PREVIEWS)


# ──────────────────── HTML 元数据解析 ────────────────────


def _compact_text(value: str, max_chars: int) -> str:
    """折叠网页元数据中的空白，并把最终文本限制在消息预算内。"""

    compact = " ".join(value.split())
    if len(compact) <= max_chars:
        return compact
    return f"{compact[: max_chars - 3].rstrip()}..."


def _meta_content(soup: BeautifulSoup, selectors: tuple[tuple[str, str], ...]) -> str:
    """按优先级读取第一个字符串类型的 ``meta content``。"""

    for attribute, value in selectors:
        tag = soup.find("meta", attrs={attribute: value})
        if tag is None:
            continue
        content = tag.get("content")
        if isinstance(content, str):
            return content
    return ""


def _parse_preview_html(html: str) -> tuple[str, str, str]:
    """提取并收窄标题、描述和预览图片引用。"""

    soup = BeautifulSoup(html, "html.parser")
    raw_title = soup.title.get_text(" ", strip=True) if soup.title is not None else ""
    title       = _compact_text(raw_title, MAX_TITLE_LENGTH)
    description = _compact_text(
        _meta_content(
            soup,
            (
                ("name", "description"),
                ("property", "og:description"),
                ("name", "twitter:description"),
            ),
        ),
        MAX_DESC_LENGTH,
    )
    image_reference = _meta_content(
        soup, (("property", "og:image"), ("name", "twitter:image"))
    ).strip()
    if len(image_reference) > MAX_IMAGE_URL_LENGTH:
        image_reference = ""
    return title, description, image_reference


def _decode_html(body: bytes, charset: str | None) -> str:
    """使用响应字符集解码，未知字符集回退 UTF-8。"""

    try:
        return body.decode((charset or "").strip() or "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


# ──────────────────── 预览图校验与缓存 ────────────────────


def _validated_cached_preview(cache: BoundedFileCache, names: tuple[str, ...]) -> Path | None:
    """只返回内容与扩展名均有效的旧缓存，并清除历史损坏项。"""

    for name in names:
        path = cache.get_any((name,))
        if path is None:
            continue
        try:
            validate_image_path(
                path, limits=_IMAGE_LIMITS, format_extensions=_IMAGE_FORMAT_EXTENSIONS
            )
            return path
        except (ImageValidationError, OSError):
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                log.error(LogEvent("cache.corrupt_unlink_failed", error=exc))
    return None


async def _cache_preview_image(
    page_url: str, image_reference: str, context: PluginContextProtocol
) -> str | None:
    """验证、下载并缓存可选预览图；失败时保留文字预览。"""

    image_url = urljoin(page_url, image_reference)
    if not image_url or len(image_url) > MAX_IMAGE_URL_LENGTH:
        return None

    try:
        # 缓存命中前仍重新验证目标，避免旧缓存绕过当前 URL/DNS 安全策略。
        await validate_public_fetch_target(image_url)
        cache  = BoundedFileCache(context.data_dir / "url_previews", PREVIEW_CACHE_LIMITS)
        digest = hashlib.sha256(image_url.encode("utf-8")).hexdigest()
        cached = await run_sync(
            _validated_cached_preview,
            cache,
            tuple(f"{digest}{extension}" for extension in _IMAGE_FORMAT_EXTENSIONS.values()),
        )
        if cached is not None:
            return str(cached)

        fetched = await fetch_public_bytes(
            image_url,
            headers                       = {"User-Agent": BROWSER_USER_AGENT},
            timeout_seconds               = REQUEST_TIMEOUT,
            max_bytes                     = MAX_IMAGE_BYTES,
            allowed_content_type_prefixes = ("image/",),
            allowed_schemes               = ("http", "https"),
        )
        if fetched is None or not fetched.body:
            return None

        validated = await run_sync(
            validate_image_bytes,
            fetched.body,
            limits            = _IMAGE_LIMITS,
            format_extensions = _IMAGE_FORMAT_EXTENSIONS,
        )
        image_path = await run_sync(cache.put, f"{digest}{validated.extension}", fetched.body)
        return str(image_path) if image_path is not None else None
    except (SafeHttpError, UnsafeUrlError, ValueError) as exc:
        log.debug(LogEvent("image.rejected", error=exc))
        return None
    except Exception as exc:
        log_public_error(context, exc, component="url_parser.preview_image")
        return None


async def _build_preview(url: str, context: PluginContextProtocol) -> Segments:
    """获取页面并组装文字与可选图片消息段。"""

    fetched = await fetch_public_html(
        url, headers={"User-Agent": BROWSER_USER_AGENT}, timeout_seconds=REQUEST_TIMEOUT
    )
    if fetched is None:
        return []

    html = _decode_html(fetched.body, fetched.charset)
    title, description, image_reference = await run_sync(_parse_preview_html, html)
    image_path = (
        await _cache_preview_image(fetched.url, image_reference, context)
        if image_reference
        else None
    )
    if not title and not description and image_path is None:
        log.debug(LogEvent("preview.empty", host=urlsplit(url).hostname))
        return []

    lines = [f"🔗 {title or '网页预览'}"]
    if description:
        lines.append(description)
    lines.extend(("", f"链接: {url}"))
    response: Segments = segments("\n".join(lines))
    if image_path is not None:
        response.append(image_segment(image_path))

    log.info(LogEvent("preview.done", host=urlsplit(url).hostname, title_length=len(title)))
    return response


# ──────────────────── Dispatcher 与插件入口 ────────────────────


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理 dispatcher 筛选后的完整单 URL 消息。"""

    if len(request.text) > MAX_INPUT_URL_LENGTH:
        return []
    try:
        async with _PREVIEW_SEMAPHORE:
            return await _build_preview(request.text, context)
    except (SafeHttpError, UnsafeUrlError) as exc:
        log.debug(LogEvent("page.rejected", error=exc))
        return []
    except Exception as exc:
        log_public_error(context, exc, component="url_parser.handle")
        return []
