"""Flickr REST API 的有界只读客户端与响应模型。"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from core.sdk.plugin_base import PluginContextProtocol
from core.shared.bounded_http import (
    BodyLimits,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
    split_https_url_on_hosts,
)
from core.shared.text import has_control_characters

API_ENDPOINT            = "https://api.flickr.com/services/rest"
API_TIMEOUT_SECONDS     = 15.0
MAX_API_RESPONSE_BYTES  = 2 * 1024 * 1024
MAX_RESULTS_PER_REQUEST = 100

PHOTO_EXTRAS    = "description,license,date_taken,owner_name,tags,media,url_c,url_l,url_z,url_m"
PHOTOSET_EXTRAS = "license,date_taken,owner_name,tags,media,url_m"

JSON_MIME_POLICY = MimePolicy(
    exact=frozenset({"application/json", "application/javascript", "text/json", "text/javascript"})
)
API_BODY_LIMITS = BodyLimits(
    max_wire_bytes=MAX_API_RESPONSE_BYTES, max_decoded_bytes=MAX_API_RESPONSE_BYTES
)
API_JSON_LIMITS = JsonLimits(
    max_bytes = MAX_API_RESPONSE_BYTES,
    max_depth = 24,
    # Flickr 列表会汇总照片标题、描述、标签和多种 URL；总字符串预算需覆盖
    # 合法的 100 项响应，最终内存与传输规模仍由 2 MiB 字节上限约束。
    max_string_chars = 1_000_000,
    max_number_chars = 128,
)

FLICKR_PAGE_HOSTS = frozenset({"flickr.com", "www.flickr.com", "m.flickr.com"})
STATIC_IMAGE_HOST = "live.staticflickr.com"
_SAFE_API_KEY     = re.compile(r"[A-Za-z0-9._-]{8,256}\Z")
_SAFE_OPAQUE_ID   = re.compile(r"[A-Za-z0-9@_-]{1,128}\Z")
_NSID             = re.compile(r"[A-Za-z0-9_-]+@N[A-Za-z0-9_-]+\Z", re.IGNORECASE)


class FlickrError(RuntimeError):
    """Flickr 插件可以转成稳定用户提示的基础异常。"""


class FlickrConfigurationError(FlickrError):
    """Flickr API Key 缺失或格式非法。"""


class FlickrTransportError(FlickrError):
    """远端传输失败。"""


class FlickrProtocolError(FlickrError):
    """远端响应不满足已声明的 JSON 契约。"""


class FlickrApiError(FlickrError):
    """Flickr 在 HTTP 200 响应中返回业务错误。"""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"Flickr API error {code}")


@dataclass(frozen=True, slots=True)
class FlickrPhoto:
    """一张可安全展示的 Flickr 公共照片。"""

    photo_id   : str
    owner_id   : str
    owner_name : str
    title      : str
    description: str
    license_id : str
    taken_at   : str
    tags       : tuple[str, ...]
    media_url  : str
    page_url   : str


@dataclass(frozen=True, slots=True)
class FlickrPage:
    """一个 Flickr 标准照片列表页面。"""

    photos: tuple[FlickrPhoto, ...]
    page  : int
    pages : int
    total : int


def safe_id(value: object) -> str | None:
    """返回去空白后符合 Flickr 不透明 ID 字符集与长度的文本；不符合返回 ``None``。"""

    if not isinstance(value, (str, int)) or isinstance(value, bool):
        return None
    candidate = str(value).strip()
    return candidate if _SAFE_OPAQUE_ID.fullmatch(candidate) else None


def _visible_text(value: object, *, limit: int, default: str = "") -> str:
    if not isinstance(value, str):
        return default
    normalized = " ".join(value.split())
    if not normalized or has_control_characters(normalized, include_c1=True):
        return default
    return normalized[:limit]


def _content_text(value: object, *, limit: int) -> str:
    if isinstance(value, Mapping):
        value = value.get("_content")
    return _visible_text(value, limit=limit)


def _nonnegative_int(value: object, *, default: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return default
    try:
        result = int(value)
    except (TypeError, ValueError):
        return default
    return result if result >= 0 else default


def _license_id(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return "0"
    candidate = str(value).strip()
    return candidate if re.fullmatch(r"[0-9]{1,4}", candidate) else "0"


def split_web_url(value: str) -> tuple[str, list[str]] | None:
    """拆分 http(s) 网页 URL，返回规范化主机名与非空路径段。

    协议不是 http/https、带用户信息或端口不是默认端口时返回 ``None``；URL 本身畸形时
    抛出 ``ValueError``。主机是否属于 Flickr 由调用方判断。
    """

    parsed = urlsplit(value)
    port   = parsed.port
    if (
        parsed.scheme.casefold() not in {"http", "https"}
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 80, 443}
    ):
        return None
    host  = (parsed.hostname or "").rstrip(".").casefold()
    parts = [part for part in parsed.path.split("/") if part]
    return host, parts


def _validated_image_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 2_048:
        return None
    parsed = split_https_url_on_hosts(value.strip(), (STATIC_IMAGE_HOST,))
    if parsed is None or parsed.query or parsed.fragment or not parsed.path.startswith("/"):
        return None
    return value.strip()


def _select_media_url(item: Mapping[str, Any], *, photo_id: str) -> str | None:
    for field in ("url_c", "url_l", "url_z", "url_m"):
        candidate = _validated_image_url(item.get(field))
        if candidate is not None:
            return candidate
    server = safe_id(item.get("server"))
    secret = safe_id(item.get("secret"))
    if server is None or secret is None:
        return None
    return f"https://{STATIC_IMAGE_HOST}/{quote(server, safe='')}/{quote(photo_id, safe='')}_{quote(secret, safe='')}_c.jpg"


def _parse_tags(value: object) -> tuple[str, ...]:
    if isinstance(value, Mapping):
        items = value.get("tag")
        raw   = items if isinstance(items, list) else []
    else:
        raw = value.split() if isinstance(value, str) else []
    tags: dict[str, str] = {}
    for item in raw:
        if isinstance(item, Mapping):
            item = item.get("raw", item.get("_content"))
        tag = _visible_text(item, limit=48)
        if tag:
            tags.setdefault(tag.casefold(), tag)
        if len(tags) >= 12:
            break
    return tuple(tags.values())


def _parse_photo(item: object, *, default_owner_id: str = "") -> FlickrPhoto | None:
    if not isinstance(item, Mapping) or item.get("media") not in (None, "photo"):
        return None
    photo_id = safe_id(item.get("id"))
    owner_id = safe_id(item.get("owner")) or safe_id(default_owner_id)
    if photo_id is None or owner_id is None:
        return None
    media_url = _select_media_url(item, photo_id=photo_id)
    if media_url is None:
        return None
    return FlickrPhoto(
        photo_id = photo_id,
        owner_id = owner_id,
        owner_name=_visible_text(item.get("ownername"), limit=160, default=owner_id),
        title=_content_text(item.get("title"), limit=300) or "无标题",
        description=_content_text(item.get("description"), limit=2_000),
        license_id=_license_id(item.get("license")),
        taken_at=_visible_text(item.get("datetaken"), limit=64),
        tags      = _parse_tags(item.get("tags")),
        media_url = media_url,
        page_url  = f"https://www.flickr.com/photos/{owner_id}/{photo_id}/",
    )


def _parse_photo_page(
    payload: Mapping[str, Any], *, container_name: str, default_owner_id: str = ""
) -> FlickrPage:
    container = payload.get(container_name)
    if not isinstance(container, Mapping):
        raise FlickrProtocolError("Flickr photo list container is missing")
    raw_photos = container.get("photo", [])
    if not isinstance(raw_photos, list):
        raise FlickrProtocolError("Flickr photo list has an invalid shape")
    photos = tuple(
        photo
        for item in raw_photos
        if (photo := _parse_photo(item, default_owner_id=default_owner_id)) is not None
    )
    return FlickrPage(
        photos=photos,
        page=_nonnegative_int(container.get("page"), default=1),
        pages=_nonnegative_int(container.get("pages"), default=1),
        total=_nonnegative_int(container.get("total"), default=len(photos)),
    )


class FlickrClient:
    """仅访问 Flickr 固定 REST 端点的公共只读客户端。"""

    def __init__(self, context: PluginContextProtocol) -> None:
        self.context = context
        value        = context.get_settings_snapshot().plugin_secrets("flickr").get("api_key")
        if not isinstance(value, str) or not _SAFE_API_KEY.fullmatch(value.strip()):
            raise FlickrConfigurationError("Flickr api_key is missing or invalid")
        self.api_key = value.strip()

    async def _call(self, method: str, **parameters: object) -> Mapping[str, Any]:
        session = self.context.http_session
        if session is None:
            raise FlickrTransportError("Flickr HTTP session is unavailable")
        query = {
            **parameters,
            "method"        : method,
            "api_key"       : self.api_key,
            "format"        : "json",
            "nojsoncallback": "1",
        }
        try:
            response = await aiohttp_request_bounded(
                session,
                "GET",
                API_ENDPOINT,
                limits         = API_BODY_LIMITS,
                mime_policy    = JSON_MIME_POLICY,
                request_kwargs = {"params": query, "timeout": API_TIMEOUT_SECONDS},
            )
            payload = parse_bounded_json(response, limits=API_JSON_LIMITS)
        except (OSError, TimeoutError, RuntimeError, ValueError) as exc:
            raise FlickrTransportError("Flickr request failed") from exc

        if not isinstance(payload, Mapping):
            raise FlickrProtocolError("Flickr response root is not an object")
        status = payload.get("stat")
        if status == "fail":
            code = str(payload.get("code", ""))
            raise FlickrApiError(code if re.fullmatch(r"[0-9]{1,16}", code) else "unknown")
        if status != "ok":
            raise FlickrProtocolError("Flickr response has no success status")
        return payload

    async def _page(self, method: str, page: int, /, **parameters: object) -> FlickrPage:
        album   = "photoset_id" in parameters
        payload = await self._call(
            method,
            page     = page,
            per_page = MAX_RESULTS_PER_REQUEST,
            extras   = PHOTOSET_EXTRAS if album else PHOTO_EXTRAS,
            **parameters,
        )
        return _parse_photo_page(
            payload,
            container_name   = "photoset" if album else "photos",
            default_owner_id = safe_id(parameters.get("user_id")) or "",
        )

    async def interesting(self, *, page: int = 1) -> FlickrPage:
        return await self._page("flickr.interestingness.getList", page)

    async def search(
        self,
        *,
        query: str,
        tags: str,
        sort: str,
        license_ids: str | None,
        min_taken_date: str | None,
        max_taken_date: str | None,
        commons_only: bool = False,
        page: int          = 1,
    ) -> FlickrPage:
        optional = {
            "license"       : license_ids,
            "min_taken_date": min_taken_date,
            "max_taken_date": max_taken_date,
            "is_commons"    : 1 if commons_only else None,
        }
        return await self._page(
            "flickr.photos.search",
            page,
            text        = query,
            tags        = tags,
            tag_mode    = "all",
            sort        = sort,
            safe_search = 1,
            media       = "photos",
            **{key: value for key, value in optional.items() if value is not None},
        )

    async def resolve_user(self, reference: str) -> str:
        candidate = reference.strip()
        if _NSID.fullmatch(candidate):
            return candidate
        if not candidate or len(candidate) > 512 or has_control_characters(candidate):
            raise FlickrProtocolError("Flickr user reference is invalid")

        if "://" in candidate:
            try:
                split = split_web_url(candidate)
            except ValueError as exc:
                raise FlickrProtocolError("Flickr user URL is invalid") from exc
            if split is None or split[0] not in FLICKR_PAGE_HOSTS:
                raise FlickrProtocolError("Flickr user URL is invalid")
            parts = split[1]
            if len(parts) < 2 or parts[0].casefold() not in {"photos", "people"}:
                raise FlickrProtocolError("Flickr user URL is invalid")
            slug = parts[1]
            if _NSID.fullmatch(slug):
                return slug
            lookup_url = f"https://www.flickr.com/photos/{quote(slug, safe='@_-')}/"
            payload = await self._call("flickr.urls.lookupUser", url=lookup_url)
        else:
            payload = await self._call("flickr.people.findByUsername", username=candidate)
        user    = payload.get("user")
        user_id = safe_id(user.get("id")) if isinstance(user, Mapping) else None
        if user_id is None:
            raise FlickrProtocolError("Flickr user response has no valid id")
        return user_id

    async def public_photos(self, user_id: str, *, page: int = 1) -> FlickrPage:
        return await self._page(
            "flickr.people.getPublicPhotos", page, user_id=user_id, safe_search=1
        )

    async def album_photos(self, *, user_id: str, album_id: str, page: int = 1) -> FlickrPage:
        return await self._page(
            "flickr.photosets.getPhotos",
            page,
            user_id     = user_id,
            photoset_id = album_id,
            media       = "photos",
        )

    async def photo_info(self, photo_id: str) -> FlickrPhoto:
        payload = await self._call("flickr.photos.getInfo", photo_id=photo_id)
        photo = payload.get("photo")
        if not isinstance(photo, Mapping) or not isinstance(owner := photo.get("owner"), Mapping):
            raise FlickrProtocolError("Flickr photo or owner is missing")
        dates = photo.get("dates")
        # 详情把作者和日期嵌入对象，映射到与列表相同的照片、媒体域名校验。
        item = {
            **photo,
            "owner"    : owner.get("nsid"),
            "ownername": owner.get("realname") or owner.get("username"),
            "datetaken": dates.get("taken") if isinstance(dates, Mapping) else "",
        }
        result = _parse_photo(item)
        if result is None:
            raise FlickrProtocolError("Flickr photo has invalid identifiers or media")
        return result


__all__ = [
    "API_ENDPOINT",
    "FlickrApiError",
    "FlickrClient",
    "FlickrConfigurationError",
    "FlickrError",
    "FlickrPage",
    "FlickrPhoto",
    "FlickrProtocolError",
    "FlickrTransportError",
]
