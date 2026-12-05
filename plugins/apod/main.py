"""安全抓取并展示 NASA Astronomy Picture of the Day 页面；每日定时任务抓到图片时，把这张图递进部署
配置列出的主动素材账本。"""

import hashlib
import logging
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from aiohttp import ClientError
from bs4 import BeautifulSoup
from bs4.element import Tag

from core.atomic_store import BoundedFileCache, FileCacheLimits
from core.bounded_http import (
    BROWSER_USER_AGENT,
    SafeHttpError,
    UnsafeUrlError,
    fetch_public_bytes,
    fetch_public_html,
    split_https_url_on_hosts,
)
from core.delivery import ScheduledDelivery, scheduled_broadcast
from core.image_validation import (
    WEB_IMAGE_FORMAT_EXTENSIONS,
    WEB_IMAGE_MIME_FORMATS,
    ImageValidationLimits,
    validate_image_bytes,
    validate_image_path,
)
from core.log import LogEvent
from core.message import PluginRequest
from core.plugin_base import (
    PluginContextProtocol,
    Segments,
    bounded_external_text,
    image,
    offer_material,
    run_sync,
    segments,
    text,
)
from core.public_errors import log_public_error

log = logging.getLogger(__name__)

HEADERS = {
    "user-agent": BROWSER_USER_AGENT,
    "accept-encoding": "identity",
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
}

DEFAULT_APOD_URL = "https://science.nasa.gov/apod/"
LEGACY_APOD_URL = "https://apod.nasa.gov/apod/astropix.html"
NASA_APOD_HOSTS = frozenset({"science.nasa.gov", "assets.science.nasa.gov", "apod.nasa.gov"})
MAX_DISPLAY_IMAGE_WIDTH = 1600
HTML_TIMEOUT_SECONDS = 15
IMAGE_TIMEOUT_SECONDS = 20
IMAGE_LIMITS = ImageValidationLimits(
    max_bytes=12 * 1024 * 1024, max_pixels=40_000_000, max_frames=120
)
IMAGE_CACHE_LIMITS = FileCacheLimits(
    max_entries = 90,
    max_bytes   = 128 * 1024 * 1024,
    ttl_seconds = 120 * 24 * 60 * 60,
)
DEFAULT_FALLBACK_TITLE  = "Today's Astronomy Picture of the Day"
NO_EXPLANATION_TEXT     = "No explanation found."
EXPLANATION_UNAVAILABLE = "Explanation unavailable."
# 递进账本的图片：标题、说明和图片说明的字数上限（账本的约定），过了多久（秒）还没说就不再说
OFFER_TITLE_CHARS   = 200
OFFER_DETAIL_CHARS  = 2000
OFFER_CAPTION_CHARS = 200
OFFER_FRESH_SECONDS = 24 * 3600


def _require_allowed_url(url: str, allowed_hosts: set[str]) -> str:
    """只允许抓取 HTTPS 且主机在白名单内的地址。"""

    if split_https_url_on_hosts(url, allowed_hosts) is None:
        raise UnsafeUrlError("APOD URL host is not allowed")
    return url


def _require_https_display_url(url: str) -> str:
    """校验回复里展示的视频 HTTPS 链接。"""
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise UnsafeUrlError("media link is not an absolute HTTPS URL")
    return url


async def _safe_download_image(url: str, images_dir: Path, allowed_hosts: set[str]) -> Path | None:
    _require_allowed_url(url, allowed_hosts)
    cache = BoundedFileCache(images_dir, IMAGE_CACHE_LIMITS)
    stem  = hashlib.sha256(url.encode("utf-8")).hexdigest()

    def read_cached() -> Path | None:
        names = tuple(stem + ext for ext in WEB_IMAGE_FORMAT_EXTENSIONS.values())
        path  = cache.get_any(names)
        if path is not None:
            try:
                validate_image_path(
                    path, limits=IMAGE_LIMITS, format_extensions=WEB_IMAGE_FORMAT_EXTENSIONS
                )
            except (OSError, ValueError):
                path.unlink(missing_ok=True)
                return None
        return path

    cached = await run_sync(read_cached)
    if cached is not None:
        return cached
    fetched = await fetch_public_bytes(
        url,
        headers=HEADERS,
        timeout_seconds=IMAGE_TIMEOUT_SECONDS,
        max_bytes=IMAGE_LIMITS.max_bytes,
        allowed_content_types=WEB_IMAGE_MIME_FORMATS.keys(),
        allowed_hosts=allowed_hosts,
        allow_transparent_proxy_fake_dns=split_https_url_on_hosts(url, NASA_APOD_HOSTS) is not None,
    )
    if fetched is None:
        return None

    def save_image() -> Path | None:
        validated = validate_image_bytes(
            fetched.body,
            limits            = IMAGE_LIMITS,
            format_extensions = WEB_IMAGE_FORMAT_EXTENSIONS,
            expected_format   = WEB_IMAGE_MIME_FORMATS[fetched.media_type or ""],
        )
        return cache.put(stem + validated.extension, fetched.body)

    return await run_sync(save_image)


def _tag_source(element: Tag | None, attribute: str = "src") -> str | None:
    value = element.get(attribute) if element is not None else None
    return value.strip() or None if isinstance(value, str) else None


def _image_sources(element: Tag) -> list[str]:
    """先选适合聊天展示的响应式宽度，再尝试原图与延迟加载地址。"""
    responsive: list[tuple[int, str]] = []
    for entry in (_tag_source(element, "srcset") or "").split(","):
        parts = entry.split()
        if len(parts) == 2 and parts[1].endswith("w"):
            digits = parts[1][:-1].lstrip("0")
            if (
                0 < len(digits) <= len(str(MAX_DISPLAY_IMAGE_WIDTH))
                and digits.isascii()
                and digits.isdigit()
            ):
                width = int(digits)
                if width <= MAX_DISPLAY_IMAGE_WIDTH:
                    responsive.append((width, parts[0]))
    sources = [url for _, url in sorted(responsive, reverse=True)]
    sources.extend(source for attr in ("src", "data-src") if (source := _tag_source(element, attr)))
    return sources


def _find_image_url(
    scope: BeautifulSoup | Tag, base_url: str, allowed_hosts: set[str], *, media_only: bool = False
) -> str | None:
    """旧页优先选 image 目录，其余图片仅在唯一时可确认。"""
    candidates = []
    for element in scope.find_all("img"):
        for source in _image_sources(element):
            try:
                url = _require_allowed_url(urljoin(base_url, source), allowed_hosts)
            except (UnsafeUrlError, ValueError):
                continue
            if media_only or "image" in urlsplit(url).path.casefold().split("/"):
                return url
            candidates.append(url)
            break
    return candidates[0] if len(candidates) == 1 else None


def _extract_title(soup: BeautifulSoup | Tag) -> str:
    """新版页面使用主标题，旧版优先使用第二个居中段落的粗体标题。"""
    heading = (
        soup.find(["h1", "h2"]) if "hds-media-detail-hero" in (soup.get("class") or ()) else None
    )
    centers = soup.find_all("center")
    for tag in (heading, *(center.b for center in centers[1:2] + centers), soup.title):
        if isinstance(tag, Tag) and (title := tag.get_text(" ", strip=True)):
            return str(title)
    return DEFAULT_FALLBACK_TITLE


def get_explanation(soup: BeautifulSoup | Tag | None, context: PluginContextProtocol) -> str:
    """从新版说明块或旧版正文段落取出文字，截掉公告和次日预告。"""
    if soup is None:
        return NO_EXPLANATION_TEXT
    try:
        paragraph = soup.select_one(".media-detail-hero__description")
        if paragraph is None:
            paragraph = next(
                (
                    p
                    for p in soup.find_all("p")
                    if (label := p.find(["b", "strong"]))
                    and label.get_text(" ", strip=True) == "Explanation:"
                ),
                None,
            )
        if paragraph is None:
            return NO_EXPLANATION_TEXT
        text = " ".join(paragraph.get_text(" ", strip=True).split())
        for marker in ("Tomorrow's picture:", "APOD's email", "APOD's main NASA site"):
            text = text.partition(marker)[0].rstrip()
        return text or NO_EXPLANATION_TEXT
    except (AttributeError, IndexError) as exc:
        log_public_error(context, exc, component="apod.parse_explanation")
        return EXPLANATION_UNAVAILABLE


def _page_details(root: BeautifulSoup | Tag, page_url: str) -> str:
    details = []
    for row in root.select(".media-detail-hero__meta-table tr"):
        if row.th is None or row.td is None:
            continue
        key = row.th.get_text(" ", strip=True).rstrip(":").casefold()
        content = row.td.get_text(" ", strip=True)
        if content and key == "date":
            details.append(f"日期: {content}")
        elif content and key in {
            "credit",
            "credit & copyright",
            "image credit",
            "image credit & copyright",
        }:
            details.append(f"署名: {content}")
    return "\n".join([*details, f"原网址: {page_url}"])


def _picture_offer(scope: str, image_path: Path, title: str, explanation: str) -> dict[str, Any]:
    """一张 APOD 图片递进账本的载荷：去重键是图片的缓存名（按图片地址算），同一张图只递一次；
    ``media`` 带着本地缓存图和标题。"""

    return {
        "scope"     : scope,
        "kind"      : "apod",
        "title"     : f"NASA 每日天文图：{title}"[:OFFER_TITLE_CHARS],
        "dedupe_key": f"apod:{image_path.stem}",
        "detail"    : explanation[:OFFER_DETAIL_CHARS],
        "media"     : {"path": str(image_path), "caption": title[:OFFER_CAPTION_CHARS]},
        "tags"      : ["astronomy", "apod"],
        "expires_at": time.time() + OFFER_FRESH_SECONDS,
    }


async def _render_page(
    soup: BeautifulSoup,
    *,
    page_url: str,
    images_dir: Path,
    allowed_hosts: set[str],
    offer_scopes: Sequence[str],
    context: PluginContextProtocol,
) -> Segments:
    """新版媒体区优先视频，避免把海报当作当天图片；旧版页面优先图片。"""
    root        = soup.select_one(".hds-media-detail-hero") or soup
    unsupported = f"今天的 APOD 内容格式不支持，请直接访问: {page_url}"
    if root is soup and soup.find("main") is not None:
        return segments(unsupported)
    title       = _extract_title(root)
    explanation = get_explanation(root, context) + "\n\n" + _page_details(root, page_url)
    caption     = f"{title}\n\n{explanation}"
    media       = root.select_one(".media-detail-hero__media")
    if root is not soup and media is None:
        return segments(f"{caption}\n\nAPOD 媒体暂时无法解析")
    scope = media or root
    video = scope.find("iframe") or scope.find("video")
    if media is None or video is None:
        url = _find_image_url(scope, page_url, allowed_hosts, media_only=media is not None)
        if url is not None:
            try:
                path = await _safe_download_image(url, images_dir, allowed_hosts)
            except (ClientError, SafeHttpError, TimeoutError, OSError, ValueError) as exc:
                # 正文已经取得，图片暂时不可用时仍交付说明及链接。
                log.warning(LogEvent("image.download_failed", error=exc))
                path = None
            if path is None:
                return segments(f"⚠️ 图片暂时下载失败，可稍后重试或直接查看：{url}\n\n{caption}")
            for item in offer_scopes:
                await offer_material(context, _picture_offer(item, path, title, explanation))
            return [image(str(path)), text(caption)]
    if video is None:
        return segments(unsupported)
    nested = video.find("source") if video.name == "video" else None
    source = _tag_source(nested) or _tag_source(video)
    if source is None:
        return segments(f"[视频无法获取链接]\n\n{caption}")
    link = _require_https_display_url(urljoin(page_url, source))
    return segments(f"{link}\n\n{caption}")


# ============================================================
# 主处理函数
# ============================================================


async def _fetch_today(context: PluginContextProtocol, offer_scopes: Sequence[str]) -> Segments:
    """抓取当前 APOD 页面并转换为消息段；图片日把图片递进 ``offer_scopes`` 的账本。"""

    config = context.get_settings_snapshot().plugin_config("apod")
    url    = config.get("url", DEFAULT_APOD_URL)
    if not isinstance(url, str) or url.rstrip("/") == LEGACY_APOD_URL:
        url = DEFAULT_APOD_URL
    allowed_hosts = set(NASA_APOD_HOSTS)
    extra         = config.get("allowed_hosts")
    if isinstance(extra, Sequence) and not isinstance(extra, (str, bytes, bytearray)):
        allowed_hosts.update(
            host
            for item in extra
            if isinstance(item, str) and (host := item.strip().rstrip(".").lower())
        )
    try:
        _require_allowed_url(url, allowed_hosts)
        response = await fetch_public_html(
            url,
            headers                          = HEADERS,
            timeout_seconds                  = HTML_TIMEOUT_SECONDS,
            allowed_hosts                    = allowed_hosts,
            allow_transparent_proxy_fake_dns = split_https_url_on_hosts(url, NASA_APOD_HOSTS)
            is not None,
        )
        if response is None or not response.body:
            log.warning(LogEvent("page.fetch_failed"))
            return segments("❌ 获取失败: 网络错误")
        soup = await run_sync(
            BeautifulSoup, response.body, "html.parser", from_encoding=response.charset or "utf-8"
        )
        return await _render_page(
            soup,
            page_url      = response.url,
            images_dir    = context.data_dir / "images",
            allowed_hosts = allowed_hosts,
            offer_scopes  = offer_scopes,
            context       = context,
        )
    except UnsafeUrlError as exc:
        log.warning(LogEvent("request.unsafe_url", error=exc))
        return segments("❌ APOD 网络安全检查失败，请检查 DNS、代理或 allowed_hosts 配置")
    except (SafeHttpError, ClientError, TimeoutError, OSError) as exc:
        log.warning(LogEvent("page.fetch_failed", error=exc))
        return segments("❌ 获取失败: 网络错误")


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理手动 APOD 查询；只接受空参数或精确的 help 子命令。手动查询不递素材。"""
    raw_args = request.args.strip()

    # 只接受空参数或单独的 help；--date 这类未声明选项不能被当成空参数执行抓取。
    if raw_args:
        if raw_args.lower() in {"help", "帮助"}:
            return segments(_HELP_TEXT)
        visible_command = bounded_external_text(
            raw_args,
            max_chars = 32,
            default   = "未知",
        )
        return segments(f"未知命令: {visible_command}\n输入 /apod help 查看帮助")
    return await _fetch_today(context, offer_scopes=())


_HELP_TEXT = """
🌌 **每日一天文图 (APOD)**

**基本用法:**
• /apod - 获取今日天文图片
• /apod help - 显示帮助信息

**功能特点:**
✨ 自动获取 NASA 每日天文图片
📷 支持图片自动下载与缓存
📝 提供图片说明和描述
🎬 支持视频链接展示
🛡️ HTTPS、主机、响应字节、MIME 与图片像素受限校验

输入 /apod 获取今日天文美图
""".strip()


# ============================================================
# 定时任务
# ============================================================


async def scheduled(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """定时任务入口：每天 13:30 推送 APOD 到配置的群组；图片日还把图片递进部署配置
    ``plugins.apod.offer_scopes`` 列出的账本（``u<QQ号>`` / ``g<群号>``），每天一次、同一张图只递一次。"""

    listed = context.get_settings_snapshot().plugin_config("apod").get("offer_scopes", ())
    scopes = listed if isinstance(listed, (list, tuple)) else ()  # 配置快照里的列表是元组
    return await scheduled_broadcast(context, await _fetch_today(context, offer_scopes=scopes))
