"""Flickr 公共照片发现、搜索、用户与相册浏览命令。"""

from __future__ import annotations

import asyncio
import calendar
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any
from weakref import WeakValueDictionary

from core.sdk.address import channel_name, format_scope
from core.sdk.args import FLAG_VALUE, ParsedArgs, parse, parse_int
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import PluginContextProtocol, Segments, image, run_sync, text
from core.sdk.router import get_context_command_root
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits
from core.shared.bounded_http import (
    BoundedHttpResponse,
    SafeHttpError,
    UnsafeUrlError,
    fetch_public_bytes,
)
from core.shared.image_validation import (
    WEB_IMAGE_FORMAT_EXTENSIONS,
    WEB_IMAGE_MIME_FORMATS,
    ImageValidationLimits,
    validate_image_bytes,
)
from core.shared.log import LogEvent
from core.shared.text import bounded_external_text

from .client import (
    FLICKR_PAGE_HOSTS,
    STATIC_IMAGE_HOST,
    FlickrApiError,
    FlickrClient,
    FlickrConfigurationError,
    FlickrError,
    FlickrPage,
    FlickrPhoto,
    safe_id,
    split_web_url,
)

log = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 15 * 60
MAX_SESSIONS        = 512
MAX_MORE_COUNT      = 5
_IMAGE_LIMITS       = ImageValidationLimits(
    max_bytes=12 * 1024 * 1024, max_pixels=40_000_000, max_dimension=12_000, max_frames=1
)
_IMAGE_CACHE_LIMITS = FileCacheLimits(
    max_entries=256, max_bytes=256 * 1024 * 1024, ttl_seconds=60 * 60
)

_SORTS = {
    "relevance"  : "relevance",
    "interesting": "interestingness-desc",
    "new"        : "date-posted-desc",
    "old"        : "date-posted-asc",
}
_LICENSE_FILTERS: dict[str, str | None] = {
    "any"          : None,
    "cc"           : "1,2,3,4,5,6,9,10",
    "public-domain": "7,8,9,10",
}
_LICENSES: dict[str, tuple[str, str]] = {
    "0" : ("All Rights Reserved", ""),
    "1" : ("CC BY-NC-SA 2.0", "https://creativecommons.org/licenses/by-nc-sa/2.0/"),
    "2" : ("CC BY-NC 2.0", "https://creativecommons.org/licenses/by-nc/2.0/"),
    "3" : ("CC BY-NC-ND 2.0", "https://creativecommons.org/licenses/by-nc-nd/2.0/"),
    "4" : ("CC BY 2.0", "https://creativecommons.org/licenses/by/2.0/"),
    "5" : ("CC BY-SA 2.0", "https://creativecommons.org/licenses/by-sa/2.0/"),
    "6" : ("CC BY-ND 2.0", "https://creativecommons.org/licenses/by-nd/2.0/"),
    "7" : ("No known copyright restrictions", "https://www.flickr.com/commons/usage/"),
    "8" : ("United States Government Work", "https://www.usa.gov/government-copyright"),
    "9" : ("CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/"),
    "10": ("Public Domain Mark 1.0", "https://creativecommons.org/publicdomain/mark/1.0/"),
}

HELP_TEXT = """📷 Flickr 公共摄影

/flickr
  浏览今日精选
/flickr search <关键词> [--tags a,b] [--sort relevance|interesting|new|old]
  [--license any|cc|public-domain] [--date YYYY-MM|YYYY-MM-DD]
/flickr commons <关键词>
  搜索 Flickr Commons
/flickr user <用户名或个人页 URL>
  浏览用户公开照片
/flickr album <相册 URL>
/flickr album <用户> <相册ID>
  浏览公开相册
/flickr more [1-5]
  继续当前结果
/flickr info [照片ID或 URL]
  查看当前照片或指定照片详情

默认 license=any，覆盖全部公开许可类型；回复保留作者、许可和 Flickr 原图页。
结果会话保留 15 分钟。"""


class FlickrUsageError(ValueError):
    """命令参数不满足用户可见契约。"""


@dataclass(slots=True)
class _BrowseSession:
    photos    : tuple[FlickrPhoto, ...]
    shown     : int
    summary   : str
    expires_at: float
    # 远端分页状态：当前页耗尽后按需请求下一页，完成提示依据远端页数。
    fetch_page: Callable[..., Awaitable[FlickrPage]]
    page      : int
    pages     : int
    total     : int

    @property
    def display_total(self) -> int:
        """图注里的“共 N 张”：已取得的张数与远端报告的总数取较大者。"""

        return max(self.shown + len(self.photos) - 1, self.total)


@dataclass(frozen=True, slots=True)
class _SearchRequest:
    query         : str
    tags          : str
    sort          : str
    license_ids   : str | None
    min_taken_date: str | None
    max_taken_date: str | None


def _session_scope(
    request: PluginRequest, context: PluginContextProtocol
) -> tuple[dict[Any, _BrowseSession], Any, asyncio.Lock]:
    """回收过期和超出上限的会话，返回会话表、当前用户在当前范围的会话键和该键的锁。"""

    runtime: dict[str, Any] = context.state.setdefault(
        "flickr_runtime", {"sessions": {}, "locks": WeakValueDictionary()}
    )
    sessions = runtime["sessions"]
    now      = time.monotonic()
    for key in [key for key, session in sessions.items() if session.expires_at <= now]:
        del sessions[key]
    oldest = sorted(sessions, key=lambda key: sessions[key].expires_at)
    for key in oldest[: max(0, len(sessions) - MAX_SESSIONS)]:
        del sessions[key]
    if request.user_id is None:
        raise FlickrUsageError("无法识别当前用户，不能保存 Flickr 翻页状态")
    channel = channel_name()
    actor   = format_scope(channel, "private", request.user_id)
    key     = (
        format_scope(channel, "group", request.group_id) if request.group_id is not None else actor,
        actor,
    )
    return sessions, key, runtime["locks"].setdefault(key, asyncio.Lock())


def _require_option_values(parsed: ParsedArgs, names: set[str]) -> None:
    unknown = set(parsed.options) - names
    if unknown:
        first = sorted(unknown)[0]
        raise FlickrUsageError(f"未知选项 --{first}")
    for name in names & set(parsed.options):
        if parsed.opt(name) == FLAG_VALUE:
            raise FlickrUsageError(f"--{name} 需要一个值")


def _taken_date_range(value: str) -> tuple[str, str]:
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}", value):
            year, month = (int(part) for part in value.split("-"))
            date(year, month, 1)
            last_day = calendar.monthrange(year, month)[1]
            return f"{year:04d}-{month:02d}-01 00:00:00", (
                f"{year:04d}-{month:02d}-{last_day:02d} 23:59:59"
            )
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError("expected YYYY-MM-DD")
    except ValueError as exc:
        raise FlickrUsageError("--date 需使用有效的 YYYY-MM 或 YYYY-MM-DD") from exc
    rendered = day.isoformat()
    return f"{rendered} 00:00:00", f"{rendered} 23:59:59"


def _parse_search(parsed: ParsedArgs) -> _SearchRequest:
    _require_option_values(parsed, {"tags", "sort", "license", "date"})
    query = bounded_external_text(" ".join(parsed.tokens[1:]), max_chars=300, truncate=False)
    raw_tags = parsed.opt("tags")
    tags     = ",".join(
        tag
        for item in raw_tags.split(",")
        if (tag := bounded_external_text(item, max_chars=48, truncate=False))
    )
    if not query and not tags:
        raise FlickrUsageError("请提供搜索关键词或 --tags")
    sort_name = parsed.opt("sort", "relevance").casefold()
    if sort_name not in _SORTS:
        raise FlickrUsageError("--sort 可选 relevance、interesting、new、old")
    license_name = parsed.opt("license", "any").casefold()
    if license_name not in _LICENSE_FILTERS:
        raise FlickrUsageError("--license 可选 any、cc、public-domain")
    min_date = max_date = None
    if parsed.has("date"):
        min_date, max_date = _taken_date_range(parsed.opt("date"))
    return _SearchRequest(
        query          = query,
        tags           = tags,
        sort           = _SORTS[sort_name],
        license_ids    = _LICENSE_FILTERS[license_name],
        min_taken_date = min_date,
        max_taken_date = max_date,
    )


def _opaque_id(value: str, *, label: str) -> str:
    candidate = safe_id(value)
    if candidate is None:
        raise FlickrUsageError(f"{label} 格式无效")
    return candidate


def _web_reference(value: str) -> tuple[str, list[str]]:
    try:
        parts = split_web_url(value)
    except ValueError:
        parts = None
    if parts is None:
        raise FlickrUsageError("Flickr URL 格式无效")
    return parts


def _parse_album_reference(tokens: list[str]) -> tuple[str, str]:
    if len(tokens) == 2:
        return tokens[0], _opaque_id(tokens[1], label="相册 ID")
    if len(tokens) != 1:
        raise FlickrUsageError("用法：/flickr album <相册 URL> 或 <用户> <相册ID>")
    host, parts = _web_reference(tokens[0])
    if host not in FLICKR_PAGE_HOSTS:
        raise FlickrUsageError("请提供 Flickr 相册 URL")
    if (
        len(parts) < 4
        or parts[0].casefold() != "photos"
        or parts[2].casefold() not in {"albums", "sets"}
    ):
        raise FlickrUsageError("请提供形如 flickr.com/photos/用户/albums/相册ID 的 URL")
    return parts[1], _opaque_id(parts[3], label="相册 ID")


_FLICKR_BASE58 = "123456789abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ"


def _decode_short_photo_id(value: str) -> str:
    result = 0
    for character in value:
        try:
            digit = _FLICKR_BASE58.index(character)
        except ValueError as exc:
            raise FlickrUsageError("Flickr 短链接格式无效") from exc
        result = result * 58 + digit
        if result > 10**30:
            raise FlickrUsageError("Flickr 短链接超出支持范围")
    if result <= 0:
        raise FlickrUsageError("Flickr 短链接格式无效")
    return str(result)


def _parse_photo_reference(value: str) -> str:
    candidate = value.strip()
    if "://" not in candidate:
        return _opaque_id(candidate, label="照片 ID")
    host, parts = _web_reference(candidate)
    if host == "flic.kr" and len(parts) == 2 and parts[0] == "p":
        return _decode_short_photo_id(parts[1])
    if host in FLICKR_PAGE_HOSTS and len(parts) >= 3 and parts[0].casefold() == "photos":
        return _opaque_id(parts[2], label="照片 ID")
    raise FlickrUsageError("请提供 Flickr 照片 ID 或照片页 URL")


def _photo_caption(
    photo: FlickrPhoto, *, index: int | None, total: int | None, detailed: bool
) -> str:
    title_value = bounded_external_text(photo.title, max_chars=180, default="无标题")
    owner = bounded_external_text(photo.owner_name, max_chars=100, default=photo.owner_id)
    license_name, license_url = _LICENSES.get(
        photo.license_id, (f"Flickr License #{photo.license_id}", "")
    )
    lines = [f"📷 {title_value}", f"👤 {owner}", f"📜 {license_name}"]
    if license_url:
        lines.append(license_url)
    if photo.taken_at:
        lines.append(f"🗓️ {photo.taken_at}")
    if photo.tags:
        tags = " · ".join(f"#{tag}" for tag in photo.tags[:8])
        lines.append(f"🏷️ {tags}")
    if detailed and photo.description:
        description = bounded_external_text(photo.description, max_chars=700)
        lines.extend(("", description))
    lines.extend(("", f"🔗 {photo.page_url}"))
    if index is not None and total is not None:
        lines.append(f"第 {index + 1}/{total} 张 · /flickr more [1-5]")
    return "\n".join(lines)


def _store_photo(
    cache: BoundedFileCache, digest: str, response: BoundedHttpResponse
) -> Path | None:
    """校验下载到的静态图，按校验出的格式加扩展名存进缓存。"""

    info = validate_image_bytes(
        response.body,
        limits            = _IMAGE_LIMITS,
        format_extensions = WEB_IMAGE_FORMAT_EXTENSIONS,
        expected_format   = WEB_IMAGE_MIME_FORMATS[response.media_type or ""],
        allow_animation   = False,
    )
    return cache.put(f"{digest}{info.extension}", response.body)


async def _download_photo(photo: FlickrPhoto, context: PluginContextProtocol) -> Path:
    digest = hashlib.sha256(photo.media_url.encode("utf-8")).hexdigest()
    cache  = BoundedFileCache(context.data_dir / "images", _IMAGE_CACHE_LIMITS)
    cached = await run_sync(
        cache.get_any, tuple(f"{digest}{suffix}" for suffix in WEB_IMAGE_FORMAT_EXTENSIONS.values())
    )
    if cached is not None:
        return cached
    response = await fetch_public_bytes(
        photo.media_url,
        timeout_seconds                  = 15.0,
        max_bytes                        = _IMAGE_LIMITS.max_bytes,
        allowed_content_types            = WEB_IMAGE_MIME_FORMATS.keys(),
        allowed_content_type_prefixes    = (),
        allowed_hosts                    = frozenset({STATIC_IMAGE_HOST}),
        allowed_schemes                  = ("https",),
        allow_transparent_proxy_fake_dns = True,
    )
    if response is None:
        raise SafeHttpError("Flickr image download returned no response")
    stored = await run_sync(_store_photo, cache, digest, response)
    if stored is None:
        raise OSError("Flickr image cache rejected the payload")
    return stored


async def _render_photo(
    photo: FlickrPhoto,
    context: PluginContextProtocol,
    *,
    index: int | None,
    total: int | None,
    detailed: bool = False,
) -> Segments:
    caption = _photo_caption(photo, index=index, total=total, detailed=detailed)
    try:
        path = await _download_photo(photo, context)
    except (SafeHttpError, UnsafeUrlError, OSError, TimeoutError, ValueError) as exc:
        log.warning(LogEvent("image.fallback", error=exc))
        return [text(f"{caption}\n⚠️ 图片下载暂时失败，可打开原图页查看")]
    return [image(str(path)), text(caption)]


async def _open_page(
    request: PluginRequest,
    context: PluginContextProtocol,
    *,
    page: FlickrPage,
    summary: str,
    fetch_page: Callable[..., Awaitable[FlickrPage]],
) -> Segments:
    if not page.photos:
        return [text("🔍 没有找到可发送的 Flickr 公共照片")]
    sessions, key, lock = _session_scope(request, context)
    async with lock:
        session = sessions[key] = _BrowseSession(
            photos = page.photos,
            shown  = 1,
            summary=bounded_external_text(summary, max_chars=100, default="当前 Flickr 结果"),
            expires_at = time.monotonic() + SESSION_TTL_SECONDS,
            fetch_page = fetch_page,
            page       = page.page,
            pages      = page.pages,
            total      = page.total,
        )
        return await _render_photo(page.photos[0], context, index=0, total=session.display_total)


async def _more(count: int, *, request: PluginRequest, context: PluginContextProtocol) -> Segments:
    sessions, key, lock = _session_scope(request, context)
    async with lock:
        session = sessions.get(key)
        if session is None:
            return [text("⏳ 当前没有可继续的 Flickr 结果，请先搜索或浏览精选")]
        while count >= len(session.photos) and session.page < session.pages:
            following = await session.fetch_page(page=session.page + 1)
            if following.page != session.page + 1:
                raise FlickrError("Flickr returned an unexpected page number")
            session.page   = following.page
            session.pages  = following.pages
            session.photos = (*session.photos, *following.photos)
            if not following.photos:
                break
        if len(session.photos) == 1:
            if session.page < session.pages:
                return [text("当前页没有可发送的照片，可用 /flickr more 继续浏览")]
            return [text(f"✅ {session.summary}已经浏览完")]
        end             = min(count + 1, len(session.photos))
        reply: Segments = []
        for index in range(1, end):
            reply.extend(
                await _render_photo(
                    session.photos[index],
                    context,
                    index = session.shown + index - 1,
                    total = session.display_total,
                )
            )
        session.shown += end - 1
        session.photos     = session.photos[end - 1 :]
        session.expires_at = time.monotonic() + SESSION_TTL_SECONDS
        return reply


async def _dispatch(
    parsed: ParsedArgs, request: PluginRequest, context: PluginContextProtocol
) -> Segments:
    # 首词按 plugin.json 里的子命令和别名认；不带参数时浏览今日精选
    action = "interesting"
    if parsed.first:
        root   = get_context_command_root(context, "flickr.flickr")
        node   = root.resolve_child(parsed.first) if root is not None else None
        action = node.name if node is not None else "unknown"
    if action == "help":
        if len(parsed.tokens) != 1 or parsed.options:
            raise FlickrUsageError("用法：/flickr help")
        return [text(HELP_TEXT)]

    if action == "more":
        _require_option_values(parsed, set())
        if len(parsed.tokens) > 2:
            raise FlickrUsageError("用法：/flickr more [1-5]")
        count = (
            1
            if len(parsed.tokens) == 1
            else parse_int(parsed.tokens[1], minimum=1, maximum=MAX_MORE_COUNT)
        )
        if count is None:
            raise FlickrUsageError("more 数量需为 1 到 5 的整数")
        return await _more(count, request=request, context=context)

    if action == "info":
        _require_option_values(parsed, set())
        if len(parsed.tokens) > 2:
            raise FlickrUsageError("用法：/flickr info [照片ID或 URL]")
        photo: FlickrPhoto | None
        if len(parsed.tokens) == 2:
            photo = await FlickrClient(context).photo_info(_parse_photo_reference(parsed.tokens[1]))
        else:
            sessions, key, _lock = _session_scope(request, context)
            photo = sessions[key].photos[0] if key in sessions else None
        if photo is None:
            return [text("⏳ 当前没有 Flickr 照片，请先搜索或提供照片 ID")]
        return await _render_photo(photo, context, index=None, total=None, detailed=True)

    # 其余动作都是浏览：先得到“按 page 关键字取一页”的函数和结果名称，再取第一页并开始会话。
    fetch_page: Callable[..., Awaitable[FlickrPage]]
    if action == "interesting":
        if parsed.tokens or parsed.options:
            raise FlickrUsageError("用法：/flickr")
        client     = FlickrClient(context)
        summary    = "今日精选"
        fetch_page = client.interesting
    elif action in {"search", "commons"}:
        query      = _parse_search(parsed)
        client     = FlickrClient(context)
        summary    = "Flickr Commons" if action == "commons" else "Flickr 搜索"
        fetch_page = partial(
            client.search,
            query          = query.query,
            tags           = query.tags,
            sort           = query.sort,
            license_ids    = query.license_ids,
            min_taken_date = query.min_taken_date,
            max_taken_date = query.max_taken_date,
            commons_only   = action == "commons",
        )
    elif action == "user":
        _require_option_values(parsed, set())
        reference = " ".join(parsed.tokens[1:]).strip()
        if not reference:
            raise FlickrUsageError("用法：/flickr user <用户名或个人页 URL>")
        client     = FlickrClient(context)
        user_id    = await client.resolve_user(reference)
        summary    = f"用户 {reference}"
        fetch_page = partial(client.public_photos, user_id)
    elif action == "album":
        _require_option_values(parsed, set())
        owner_reference, album_id = _parse_album_reference(parsed.tokens[1:])
        client  = FlickrClient(context)
        user_id = await client.resolve_user(owner_reference)
        summary = f"相册 {album_id}"
        fetch_page = partial(client.album_photos, user_id=user_id, album_id=album_id)
    else:
        raise FlickrUsageError("未知 Flickr 命令，请使用 /flickr help")
    page = await fetch_page(page=1)
    return await _open_page(request, context, page=page, summary=summary, fetch_page=fetch_page)


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理 Flickr 公共只读命令。"""

    try:
        return await _dispatch(parse(request.args), request, context)
    except FlickrUsageError as exc:
        return [text(f"❌ {exc}")]
    except FlickrConfigurationError:
        return [
            text(
                "⚙️ Flickr API Key 未配置。请在 config/secrets.json 的 "
                "plugins.flickr.api_key 中填写新 Key"
            )
        ]
    except FlickrApiError as exc:
        if exc.code in {"1", "2"}:
            return [text("🔍 Flickr 未找到对应的公开内容")]
        if exc.code == "100":
            return [text("⚙️ Flickr API Key 无效或已失效，请更新配置")]
        return [text("❌ Flickr 暂时不可用，请稍后再试")]
    except FlickrError:
        return [text("❌ Flickr 暂时不可用，请稍后再试")]


async def shutdown(context: PluginContextProtocol) -> None:
    """关闭时释放内存中的浏览状态。"""

    context.state.pop("flickr_runtime", None)


__all__ = ["handle", "shutdown"]
