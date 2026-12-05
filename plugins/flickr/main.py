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
from typing import Any, cast
from weakref import WeakValueDictionary

from core.args import FLAG_VALUE, ParsedArgs, parse, parse_int
from core.atomic_store import BoundedFileCache, FileCacheLimits
from core.bounded_http import SafeHttpError, UnsafeUrlError, fetch_public_bytes
from core.image_validation import (
    WEB_IMAGE_FORMAT_EXTENSIONS,
    WEB_IMAGE_MIME_FORMATS,
    ImageValidationLimits,
    validate_image_bytes,
)
from core.log import LogEvent
from core.message import PluginRequest
from core.plugin_base import (
    PluginContextProtocol,
    Segments,
    bounded_external_text,
    image,
    run_sync,
    text,
)

from .client import (
    FLICKR_PAGE_HOSTS,
    STATIC_IMAGE_HOST,
    FlickrApiError,
    FlickrClient,
    FlickrConfigurationError,
    FlickrError,
    FlickrPage,
    FlickrPhoto,
    FlickrProtocolError,
    safe_id,
    split_web_url,
)

log = logging.getLogger(__name__)

SESSION_TTL_SECONDS = 15 * 60
MAX_SESSIONS        = 512
MAX_MORE_COUNT      = 5
_IMAGE_LIMITS       = ImageValidationLimits(
    max_bytes     = 12 * 1024 * 1024,
    max_pixels    = 40_000_000,
    max_dimension = 12_000,
    max_frames    = 1,
)
_IMAGE_CACHE_LIMITS = FileCacheLimits(
    max_entries = 256,
    max_bytes   = 256 * 1024 * 1024,
    ttl_seconds = 60 * 60,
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

_COMMAND_ALIASES = {
    "搜索"  : "search",
    "典藏"  : "commons",
    "公共典藏": "commons",
    "作者"  : "user",
    "用户"  : "user",
    "相册"  : "album",
    "更多"  : "more",
    "下一张" : "more",
    "详情"  : "info",
    "信息"  : "info",
    "帮助"  : "help",
    "?"   : "help",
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
    fetch_page: Callable[[int], Awaitable[FlickrPage]] | None = None
    page      : int                                           = 1
    pages     : int                                           = 1
    total     : int                                           = 0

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


def _runtime(context: PluginContextProtocol) -> dict[str, Any]:
    runtime = context.state.get("flickr_runtime")
    if runtime is None:
        runtime = context.state["flickr_runtime"] = {"sessions": {}, "locks": WeakValueDictionary()}
    return cast(dict[str, Any], runtime)


def _prune_runtime(runtime: dict[str, Any], *, now: float) -> None:
    sessions = runtime["sessions"]
    locks    = runtime["locks"]
    for key, session in tuple(sessions.items()):
        if session.expires_at <= now and key not in locks:
            del sessions[key]
    if len(sessions) <= MAX_SESSIONS:
        return
    excess = len(sessions) - MAX_SESSIONS
    oldest = sorted(sessions.items(), key=lambda item: item[1].expires_at)
    for key, _session in oldest:
        if excess <= 0:
            break
        if key in locks:
            continue
        sessions.pop(key, None)
        excess -= 1


def _session_lock(runtime: dict[str, Any], key: object) -> asyncio.Lock:
    locks: WeakValueDictionary[object, asyncio.Lock] = runtime["locks"]
    lock                                             = locks.get(key)
    if lock is None:
        lock       = asyncio.Lock()
        locks[key] = lock
    return lock


def _session_scope(
    request: PluginRequest,
    context: PluginContextProtocol,
) -> tuple[dict[str, Any], float, tuple[str, int, int] | tuple[str, int], asyncio.Lock]:
    """回收过期会话，并返回运行时、当前时刻、会话键和该键的锁。"""

    runtime = _runtime(context)
    now     = time.monotonic()
    _prune_runtime(runtime, now=now)
    if request.user_id is None:
        raise FlickrUsageError("无法识别当前用户，不能保存 Flickr 翻页状态")
    key = (
        ("group", request.group_id, request.user_id)
        if request.group_id is not None
        else ("private", request.user_id)
    )
    return runtime, now, key, _session_lock(runtime, key)


def _normalize_action(value: str) -> str:
    stripped = value.strip()
    return _COMMAND_ALIASES.get(stripped, stripped.casefold())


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
    except (ValueError, OverflowError) as exc:
        raise FlickrUsageError("--date 需使用有效的 YYYY-MM 或 YYYY-MM-DD") from exc
    rendered = day.isoformat()
    return f"{rendered} 00:00:00", f"{rendered} 23:59:59"


def _parse_search(parsed: ParsedArgs) -> _SearchRequest:
    _require_option_values(parsed, {"tags", "sort", "license", "date"})
    query = bounded_external_text(
        " ".join(parsed.tokens[1:]),
        max_chars = 300,
        truncate  = False,
    )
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
    photo: FlickrPhoto,
    *,
    index: int | None,
    total: int | None,
    detailed: bool,
) -> str:
    title_value = bounded_external_text(
        photo.title,
        max_chars = 180,
        default   = "无标题",
    )
    owner = bounded_external_text(
        photo.owner_name,
        max_chars = 100,
        default   = photo.owner_id,
    )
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
        description = bounded_external_text(
            photo.description,
            max_chars=700,
        )
        lines.extend(("", description))
    lines.extend(("", f"🔗 {photo.page_url}"))
    if index is not None and total is not None:
        lines.append(f"第 {index + 1}/{total} 张 · /flickr more [1-5]")
    return "\n".join(lines)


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

    def store() -> Path | None:
        info = validate_image_bytes(
            response.body,
            limits            = _IMAGE_LIMITS,
            format_extensions = WEB_IMAGE_FORMAT_EXTENSIONS,
            expected_format   = WEB_IMAGE_MIME_FORMATS[response.media_type or ""],
            allow_animation   = False,
        )
        return cache.put(f"{digest}{info.extension}", response.body)

    stored = await run_sync(store)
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
    page: FlickrPage,
    *,
    summary: str,
    request: PluginRequest,
    context: PluginContextProtocol,
    fetch_page: Callable[[int], Awaitable[FlickrPage]] | None = None,
) -> Segments:
    if not page.photos:
        return [text("🔍 没有找到可发送的 Flickr 公共照片")]
    runtime, now, key, lock = _session_scope(request, context)
    async with lock:
        session = runtime["sessions"][key] = _BrowseSession(
            photos  = page.photos,
            shown   = 1,
            summary = bounded_external_text(
                summary,
                max_chars = 100,
                default   = "当前 Flickr 结果",
            ),
            expires_at = now + SESSION_TTL_SECONDS,
            fetch_page = fetch_page,
            page       = page.page,
            pages      = page.pages,
            total      = page.total,
        )
        return await _render_photo(
            page.photos[0],
            context,
            index = 0,
            total = session.display_total,
        )


async def _more(
    count: int,
    *,
    request: PluginRequest,
    context: PluginContextProtocol,
) -> Segments:
    runtime, now, key, lock = _session_scope(request, context)
    async with lock:
        session = runtime["sessions"].get(key)
        if not isinstance(session, _BrowseSession) or session.expires_at <= now:
            runtime["sessions"].pop(key, None)
            return [text("⏳ 当前没有可继续的 Flickr 结果，请先搜索或浏览精选")]
        while (
            count >= len(session.photos)
            and session.fetch_page is not None
            and session.page < session.pages
        ):
            following = await session.fetch_page(session.page + 1)
            if following.page != session.page + 1:
                raise FlickrProtocolError("Flickr returned an unexpected page number")
            session.page   = following.page
            session.pages  = following.pages
            session.photos = (*session.photos, *following.photos)
            if not following.photos:
                break
        if len(session.photos) == 1:
            if session.page < session.pages and session.fetch_page is not None:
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


async def _last_photo(
    *,
    request: PluginRequest,
    context: PluginContextProtocol,
) -> FlickrPhoto | None:
    runtime, now, key, lock = _session_scope(request, context)
    async with lock:
        session = runtime["sessions"].get(key)
        if not isinstance(session, _BrowseSession) or session.expires_at <= now:
            return None
        return session.photos[0]


async def _dispatch(
    parsed: ParsedArgs,
    request: PluginRequest,
    context: PluginContextProtocol,
) -> Segments:
    action = _normalize_action(parsed.first) if parsed.first else "interesting"
    if action == "help":
        if len(parsed.tokens) != 1 or parsed.options:
            raise FlickrUsageError("用法：/flickr help")
        return [text(HELP_TEXT)]

    if action == "interesting":
        if parsed.tokens or parsed.options:
            raise FlickrUsageError("用法：/flickr")
        client = FlickrClient(context)
        page   = await client.interesting()
        return await _open_page(
            page,
            summary = "今日精选",
            request = request,
            context = context,
            fetch_page=lambda number: client.interesting(page=number),
        )

    if action in {"search", "commons"}:
        query  = _parse_search(parsed)
        client = FlickrClient(context)
        search = partial(
            client.search,
            query          = query.query,
            tags           = query.tags,
            sort           = query.sort,
            license_ids    = query.license_ids,
            min_taken_date = query.min_taken_date,
            max_taken_date = query.max_taken_date,
            commons_only   = action == "commons",
        )
        page    = await search()
        summary = "Flickr Commons" if action == "commons" else "Flickr 搜索"
        return await _open_page(
            page,
            summary = summary,
            request = request,
            context = context,
            fetch_page=lambda number: search(page=number),
        )

    if action == "user":
        _require_option_values(parsed, set())
        reference = " ".join(parsed.tokens[1:]).strip()
        if not reference:
            raise FlickrUsageError("用法：/flickr user <用户名或个人页 URL>")
        client  = FlickrClient(context)
        user_id = await client.resolve_user(reference)
        page    = await client.public_photos(user_id)
        return await _open_page(
            page,
            summary = f"用户 {reference}",
            request = request,
            context = context,
            fetch_page=lambda number: client.public_photos(user_id, page=number),
        )

    if action == "album":
        _require_option_values(parsed, set())
        owner_reference, album_id = _parse_album_reference(parsed.tokens[1:])
        client  = FlickrClient(context)
        user_id = await client.resolve_user(owner_reference)
        page = await client.album_photos(user_id=user_id, album_id=album_id)
        return await _open_page(
            page,
            summary    = f"相册 {album_id}",
            request    = request,
            context    = context,
            fetch_page = lambda number: client.album_photos(
                user_id=user_id, album_id=album_id, page=number
            ),
        )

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
            client = FlickrClient(context)
            photo  = await client.photo_info(_parse_photo_reference(parsed.tokens[1]))
        else:
            photo = await _last_photo(request=request, context=context)
        if photo is None:
            return [text("⏳ 当前没有 Flickr 照片，请先搜索或提供照片 ID")]
        return await _render_photo(photo, context, index=None, total=None, detailed=True)

    raise FlickrUsageError("未知 Flickr 命令，请使用 /flickr help")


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
