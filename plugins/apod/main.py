"""安全抓取并展示 NASA Astronomy Picture of the Day 页面；每日定时任务抓到图片时，把这张图递进部署
配置列出的主动素材账本。"""

import hashlib
import logging
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from core.bounded_file_cache import BoundedFileCache, FileCacheLimits
from core.image_validation import (
    WEB_IMAGE_FORMAT_EXTENSIONS,
    WEB_IMAGE_MIME_FORMATS,
    ImageValidationLimits,
    validate_image_bytes,
)
from core.log import LogEvent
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
from core.public_errors import log_public_error, public_error_response
from core.safe_http import (
    BROWSER_USER_AGENT,
    SafeHttpError,
    UnsafeUrlError,
    fetch_public_bytes,
    fetch_public_html,
    split_https_url_on_hosts,
)

log = logging.getLogger(__name__)

HEADERS = {
    "user-agent": BROWSER_USER_AGENT,
    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.9",
}

DEFAULT_APOD_URL        = "https://science.nasa.gov/apod/"
DEFAULT_APOD_HOST       = "science.nasa.gov"
LEGACY_APOD_URL         = "https://apod.nasa.gov/apod/astropix.html"
NASA_APOD_HOSTS         = frozenset({DEFAULT_APOD_HOST, "assets.science.nasa.gov", "apod.nasa.gov"})
MAX_DISPLAY_IMAGE_WIDTH = 1600
HTML_TIMEOUT_SECONDS    = 15
IMAGE_TIMEOUT_SECONDS   = 20
MAX_IMAGE_BYTES         = 12 * 1024 * 1024
IMAGE_LIMITS            = ImageValidationLimits(
    max_bytes=MAX_IMAGE_BYTES, max_pixels=40_000_000, max_frames=120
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


def _cache_filename(url: str, extension: str) -> str:
    """Build a Windows-safe cache name from a content-verified extension."""
    return f"{hashlib.sha256(url.encode('utf-8')).hexdigest()}{extension}"


def _allowed_hosts(context: PluginContextProtocol) -> set[str]:
    """合并 NASA 默认域名与管理员显式允许的附加域名。"""

    configured = context.get_settings_snapshot().plugin_config("apod").get("allowed_hosts", [])
    hosts      = set(NASA_APOD_HOSTS)
    if isinstance(configured, Sequence) and not isinstance(configured, (str, bytes, bytearray)):
        hosts.update(
            host.strip().rstrip(".").lower()
            for host in configured
            if isinstance(host, str) and host.strip().rstrip(".")
        )
    return hosts


def _allow_transparent_proxy_fake_dns(url: str) -> bool:
    """仅为 NASA 固定 HTTPS 源启用透明代理 fake-IP 兼容。"""

    return split_https_url_on_hosts(url, NASA_APOD_HOSTS) is not None


def _require_allowed_url(url: str, allowed_hosts: set[str]) -> str:
    """只允许抓取 HTTPS 且主机在白名单内的地址。"""

    if split_https_url_on_hosts(url, allowed_hosts) is None:
        raise UnsafeUrlError("APOD URL host is not allowed")
    return url


def _require_https_display_url(url: str) -> str:
    """Validate a link that is displayed but never fetched by the bot."""
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise UnsafeUrlError("media link is not an absolute HTTPS URL")
    return url


async def _safe_download_image(
    url: str,
    images_dir: Path,
    context: PluginContextProtocol,
) -> Path | None:
    allowed_hosts = _allowed_hosts(context)
    _require_allowed_url(url, allowed_hosts)
    cache = BoundedFileCache(images_dir, IMAGE_CACHE_LIMITS)
    # 缓存按请求 URL 命名，写入前已完整校验；APOD 每天的图片使用带日期的独立 URL，
    # 命中即复用，内容随缓存 TTL（120 天）与容量淘汰刷新。
    cached = await run_sync(
        cache.get_any,
        tuple(
            _cache_filename(url, ext) for ext in dict.fromkeys(WEB_IMAGE_FORMAT_EXTENSIONS.values())
        ),
    )
    if cached is not None:
        # 命中前复核缓存文件本身：被截断或替换的文件不能直接发出，丢弃后重新下载。
        try:
            cached_bytes = await run_sync(cached.read_bytes)
            await run_sync(
                validate_image_bytes,
                cached_bytes,
                limits            = IMAGE_LIMITS,
                format_extensions = WEB_IMAGE_FORMAT_EXTENSIONS,
            )
        except (OSError, ValueError):
            await run_sync(cached.unlink, missing_ok=True)
        else:
            return cached
    fetched = await fetch_public_bytes(
        url,
        headers                          = {**HEADERS, "accept-encoding": "identity"},
        timeout_seconds                  = IMAGE_TIMEOUT_SECONDS,
        max_bytes                        = MAX_IMAGE_BYTES,
        allowed_content_type_prefixes    = ("image/",),
        allowed_hosts                    = allowed_hosts,
        allow_transparent_proxy_fake_dns = _allow_transparent_proxy_fake_dns(url),
    )
    if fetched is None:
        return None

    content_type = str(fetched.headers.get("Content-Type", "")).split(";", 1)[0].strip().casefold()
    expected_format = WEB_IMAGE_MIME_FORMATS.get(content_type)
    if expected_format is None:
        raise ValueError("APOD image Content-Type is not supported")
    validated = await run_sync(
        validate_image_bytes,
        fetched.body,
        limits            = IMAGE_LIMITS,
        format_extensions = WEB_IMAGE_FORMAT_EXTENSIONS,
        expected_format   = expected_format,
    )
    target = await run_sync(
        cache.put,
        _cache_filename(url, validated.extension),
        fetched.body,
    )
    if target is None:
        log.warning(LogEvent("image.cache_budget_exceeded"))
    return target


def _content_root(soup: BeautifulSoup | Tag) -> BeautifulSoup | Tag:
    """定位 NASA Science 的 APOD 主体；旧页面沿用传入范围。"""
    if "hds-media-detail-hero" in (soup.get("class") or ()):
        return soup
    return soup.select_one(".hds-media-detail-hero") or soup


def _image_sources(element: Tag) -> list[str]:
    """优先使用响应式图片中适合聊天展示的最大尺寸。"""
    responsive: list[tuple[int, str]] = []
    srcset                            = element.get("srcset")
    if isinstance(srcset, str):
        for entry in srcset.split(","):
            parts = entry.split()
            if len(parts) == 2 and parts[1].endswith("w") and parts[1][:-1].isdigit():
                width = int(parts[1][:-1])
                if 0 < width <= MAX_DISPLAY_IMAGE_WIDTH:
                    responsive.append((width, parts[0]))
    sources = [url for _, url in sorted(responsive, reverse=True)]
    for attribute in ("src", "data-src"):
        value = element.get(attribute)
        if isinstance(value, str) and value.strip():
            sources.append(value.strip())
    return sources


def _find_image_url(
    soup: BeautifulSoup | Tag, base_url: str, allowed_hosts: set[str]
) -> str | None:
    """Select an APOD image candidate without trusting document order."""

    root  = _content_root(soup)
    media = root.select_one(".media-detail-hero__media")
    # 新版页面的媒体范围同时排除导航、站点标识和相关新闻图片。
    scope                 = media if media is not None else root
    candidates: list[str] = []
    preferred : list[str] = []
    for element in scope.find_all("img"):
        candidate = None
        for source in _image_sources(element):
            resolved = urljoin(base_url, source)
            try:
                _require_allowed_url(resolved, allowed_hosts)
            except UnsafeUrlError:
                continue
            candidate = resolved
            break
        if candidate is None:
            continue
        if media is not None:
            return candidate
        candidates.append(candidate)
        path_parts = {part.casefold() for part in urlsplit(candidate).path.split("/") if part}
        if "image" in path_parts:
            preferred.append(candidate)
    if preferred:
        return preferred[0]
    return candidates[0] if len(candidates) == 1 else None


def _extract_title(soup: BeautifulSoup | Tag) -> str:
    """按 APOD 页面结构、通用 ``center``、HTML 标题依次提取标题。"""
    try:
        root = _content_root(soup)
        if root is not soup or "hds-media-detail-hero" in (root.get("class") or ()):
            heading = root.find(["h1", "h2"])
            if heading is not None and heading.get_text(" ", strip=True):
                return str(heading.get_text(" ", strip=True))
        # 策略1: 查找第二个 center 标签
        centers = soup.find_all("center")
        if len(centers) > 1 and centers[1].b:
            title_text = centers[1].b.string
            if title_text:
                return str(title_text).strip()

        # 策略2: 查找任何有内容的 center 标签中的 b 标签
        for center in centers:
            if center.b and center.b.string:
                return str(center.b.string).strip()

        # 策略3: 使用 title 标签
        if soup.title and soup.title.string:
            return str(soup.title.string).strip()

    except Exception as exc:
        log.debug(LogEvent("title.fallback", error=exc))

    return DEFAULT_FALLBACK_TITLE


def get_explanation(
    soup: BeautifulSoup | Tag | None,
    context: PluginContextProtocol,
) -> str:
    """从页面提取说明，并移除指向次日内容的页脚。"""
    if not soup:
        return NO_EXPLANATION_TEXT

    try:
        root        = _content_root(soup)
        description = root.select_one(".media-detail-hero__description")
        if description is not None:
            return _explanation_text(description)
        paragraphs = root.find_all("p")
        for paragraph in paragraphs:
            bold = paragraph.find(["b", "strong"])
            if bold and bold.get_text(" ", strip=True) == "Explanation:":
                return _explanation_text(paragraph)
        return NO_EXPLANATION_TEXT
    except (AttributeError, IndexError) as exc:
        log_public_error(context, exc, component="apod.parse_explanation")
        return EXPLANATION_UNAVAILABLE


def _explanation_text(paragraph: Tag) -> str:
    """整理正文空白并截断 APOD 公告和次日预告。"""
    explanation = " ".join(paragraph.get_text(" ", strip=True).split())
    for marker in ("Tomorrow's picture:", "APOD's email", "APOD's main NASA site"):
        explanation = explanation.split(marker, 1)[0].strip()
    return explanation or NO_EXPLANATION_TEXT


def _page_details(root: BeautifulSoup | Tag, page_url: str) -> str:
    """从 APOD 元数据表提取日期、署名，并附上实际页面链接。"""
    details = []
    for row in root.select(".media-detail-hero__meta-table tr"):
        label, value = row.find("th"), row.find("td")
        if label is None or value is None:
            continue
        key = label.get_text(" ", strip=True).rstrip(":").casefold()
        content = value.get_text(" ", strip=True)
        if content and key == "date":
            details.append(f"日期: {content}")
        elif content and key in {
            "credit",
            "credit & copyright",
            "image credit",
            "image credit & copyright",
        }:
            details.append(f"署名: {content}")
    details.append(f"原网址: {page_url}")
    return "\n".join(details)


def _tag_source(element: Tag | None) -> str | None:
    """读取媒体标签的字符串 ``src``；列表等畸形属性按缺失处理。"""

    if element is None:
        return None
    raw_source = element.attrs.get("src")
    if not isinstance(raw_source, str) or not raw_source.strip():
        return None
    return raw_source.strip()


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


async def _render_image(
    image_url: str,
    *,
    images_dir: Path,
    title: str,
    explanation: str,
    offer_scopes: Sequence[str],
    context: PluginContextProtocol,
) -> Segments:
    """下载并校验图片；图片增强失败时保留标题、说明和原链接。图片可用时递进 ``offer_scopes`` 的账本，
    账本关着、不在或没答复时什么都不变。"""

    log.info(LogEvent("image.found", url=image_url))
    await run_sync(images_dir.mkdir, parents=True, exist_ok=True)
    try:
        image_path = await _safe_download_image(image_url, images_dir, context)
    except (SafeHttpError, TimeoutError, OSError, ValueError) as exc:
        # APOD 正文已经可用时，图片只是可选增强，不能把整条命令升级为内部错误。
        log.warning(LogEvent("image.download_failed", error=exc))
        image_path = None
    if image_path is None:
        return segments(
            f"⚠️ 图片暂时下载失败，可稍后重试或直接查看：{image_url}\n\n{title}\n\n{explanation}"
        )
    for scope in offer_scopes:
        await offer_material(context, _picture_offer(scope, image_path, title, explanation))
    return [image(str(image_path)), text(f"{title}\n\n{explanation}")]


def _video_source(element: Tag) -> str | None:
    """iframe 取自身 src；video 优先取内部 <source> 的 src。"""

    if element.name == "video":
        nested = element.find("source")
        source = _tag_source(nested if isinstance(nested, Tag) else None)
        if source is not None:
            return source
    return _tag_source(element)


def _first_video(scope: BeautifulSoup | Tag) -> Tag | None:
    """在范围内取第一个 iframe，没有再取第一个 video。"""

    for tag_name in ("iframe", "video"):
        video = scope.find(tag_name)
        if isinstance(video, Tag):
            return video
    return None


def _render_video(
    element: Tag, *, base_url: str, page_url: str, title: str, explanation: str
) -> Segments:
    """视频只展示链接，不由机器人下载。"""

    source = _video_source(element)
    if source is None:
        return segments(f"[视频无法获取链接]\n\n{title}\n\n{explanation}\n\n原网址: {page_url}")
    video_url = _require_https_display_url(urljoin(base_url, source))
    log.info(LogEvent("video.found", tag=element.name, url=video_url))
    return segments(f"{video_url}\n\n{title}\n\n{explanation}")


async def _render_page(
    soup: BeautifulSoup,
    *,
    base_url: str,
    page_url: str,
    images_dir: Path,
    allowed_hosts: set[str],
    offer_scopes: Sequence[str],
    context: PluginContextProtocol,
) -> Segments:
    """按 APOD 主体结构把已验证页面转换为消息段；图片日把图片递进 ``offer_scopes`` 的账本。"""

    root = _content_root(soup)
    if root is soup and soup.find("main") is not None:
        return segments(f"今天的 APOD 内容格式不支持，请直接访问: {page_url}")
    title       = _extract_title(root)
    explanation = get_explanation(root, context) + "\n\n" + _page_details(root, page_url)
    media       = root.select_one(".media-detail-hero__media")
    if root is not soup and media is None:
        return segments(f"{title}\n\n{explanation}\n\nAPOD 媒体暂时无法解析")
    scope = media if media is not None else root

    # 新版媒体区的视频可能包含海报图片，所以先找视频；旧版页面先找图片，没有图片再找视频。
    video_first = media is not None
    video       = _first_video(scope) if video_first else None
    if video is None:
        image_url = _find_image_url(soup, base_url, allowed_hosts)
        if image_url is not None:
            return await _render_image(
                image_url,
                images_dir   = images_dir,
                title        = title,
                explanation  = explanation,
                offer_scopes = offer_scopes,
                context      = context,
            )
        if not video_first:
            video = _first_video(scope)
    if video is not None:
        return _render_video(
            video, base_url=base_url, page_url=page_url, title=title, explanation=explanation
        )

    return segments(f"今天的 APOD 内容格式不支持，请直接访问: {page_url}")


# ============================================================
# 主处理函数
# ============================================================


async def _fetch_today(context: PluginContextProtocol, offer_scopes: Sequence[str]) -> Segments:
    """抓取当前 APOD 页面并转换为消息段；图片日把图片递进 ``offer_scopes`` 的账本。"""

    try:
        log.debug(LogEvent("fetch.start"))

        # 配置只决定入口与额外域名；每次重定向仍由 safe_http 重新校验。
        configured_url = (
            context.get_settings_snapshot().plugin_config("apod").get("url", DEFAULT_APOD_URL)
        )
        url = configured_url if isinstance(configured_url, str) else DEFAULT_APOD_URL
        if url.rstrip("/") == LEGACY_APOD_URL:
            url = DEFAULT_APOD_URL
        allowed_hosts = _allowed_hosts(context)
        page_url      = _require_allowed_url(url, allowed_hosts)
        response      = await fetch_public_html(
            page_url,
            headers                          = {**HEADERS, "accept-encoding": "identity"},
            timeout_seconds                  = HTML_TIMEOUT_SECONDS,
            allowed_hosts                    = allowed_hosts,
            allow_transparent_proxy_fake_dns = _allow_transparent_proxy_fake_dns(page_url),
        )
        if response is None or not response.body:
            log.warning(LogEvent("page.fetch_failed"))
            return segments("❌ 获取失败: 网络错误")

        encoding = (
            {"from_encoding": getattr(response, "charset", None) or "utf-8"}
            if isinstance(response.body, bytes)
            else {}
        )
        soup = await run_sync(BeautifulSoup, response.body, "html.parser", **encoding)
        return await _render_page(
            soup,
            base_url      = response.url,
            page_url      = response.url,
            images_dir    = context.data_dir / "images",
            allowed_hosts = allowed_hosts,
            offer_scopes  = offer_scopes,
            context       = context,
        )

    except UnsafeUrlError as exc:
        log.warning(LogEvent("request.unsafe_url", error=exc))
        return segments("❌ APOD 网络安全检查失败，请检查 DNS、代理或 allowed_hosts 配置")
    except Exception as exc:
        return public_error_response(context, exc, component="apod.handle")


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> Segments:
    """处理手动 APOD 查询；只接受空参数或精确的 help 子命令。手动查询不递素材。"""
    del command, event
    raw_args = args.strip()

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


async def scheduled(context: PluginContextProtocol) -> Segments:
    """定时任务入口：每天 13:30 推送 APOD 到配置的群组；图片日还把图片递进部署配置
    ``plugins.apod.offer_scopes`` 列出的账本（``u<QQ号>`` / ``g<群号>``），每天一次、同一张图只递一次。"""

    listed = context.get_settings_snapshot().plugin_config("apod").get("offer_scopes", ())
    scopes = listed if isinstance(listed, (list, tuple)) else ()  # 配置快照里的列表是元组
    return await _fetch_today(context, offer_scopes=scopes)
