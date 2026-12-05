"""从指定 X/Twitter 账号抓取图片，并从本地缓存随机发送。

API 身份信息只从当前原子 settings 快照的 ``plugins.twitter`` 秘密命名空间读取；媒体文件则始终以
不含认证信息的公共请求下载。抓取结果使用内容哈希命名，并受数量、容量和 TTL
共同约束，避免远端文件名、异常响应或长期运行无限占用本地资源。一轮抓取有新图时，把其中一张递进
部署配置列出的主动素材账本，每本账每天至多一张。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
from collections.abc import Mapping
from itertools import islice
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import aiohttp

from core.args import parse
from core.atomic_store import BoundedFileCache, FileCacheLimits, atomic_write_text
from core.bounded_http import (
    BROWSER_USER_AGENT,
    JSON_MIME_POLICY,
    BodyLimits,
    BoundedHttpError,
    HttpStatusError,
    JsonLimits,
    MimePolicy,
    RedirectPolicy,
    ResponseFormatError,
    SafeHttpError,
    UnsafeUrlError,
    aiohttp_request_bounded,
    fetch_public_bytes,
    parse_bounded_json,
    split_https_url_on_hosts,
    validated_proxy_url,
)
from core.constants import now_in_configured_timezone
from core.delivery import CommandOutcome, DeliveryReceipt, DeliverySegments, ScheduledDelivery
from core.image_validation import (
    ImageValidationError,
    ImageValidationLimits,
    validate_image_bytes,
    validate_image_path,
)
from core.interfaces import PluginContextProtocol
from core.log import LogEvent
from core.message import PluginRequest
from core.plugin_base import Segments, build_action, gather_bounded, image, offer_material, segments
from core.plugin_base import has_control_characters as _has_control_chars
from core.public_errors import log_public_error, public_error_message

TimelineEntry = dict[str, Any]


class TwitterFetchError(RuntimeError):
    """远端时间线请求失败；只保留可安全展示的 HTTP 状态。"""

    def __init__(self, *, status: int | None = None) -> None:
        self.status = status
        message     = (
            f"Twitter API returned HTTP {status}"
            if status is not None
            else "Twitter API request failed"
        )
        super().__init__(message)

    def user_message(self) -> str:
        if self.status is not None:
            return f"❌ Twitter 图片抓取失败：远端接口返回 HTTP {self.status}"
        return "❌ Twitter 图片抓取失败：远端接口暂时不可用，请稍后重试"


class TwitterConfigurationError(RuntimeError):
    """抓取目标缺少有效用户 ID。"""

    def __init__(self) -> None:
        super().__init__("Twitter user_id is missing or invalid")

    def user_message(self) -> str:
        return "❌ Twitter 图片抓取失败：请先在 config/secrets.json 配置目标 user_id"


class TwitterMediaFetchError(RuntimeError):
    """时间线已读取，但本轮所有媒体下载均失败。"""

    def __init__(self) -> None:
        super().__init__("all Twitter media downloads failed")

    def user_message(self) -> str:
        return "❌ Twitter 图片抓取失败：时间线读取成功，但图片下载全部失败，请检查代理或稍后重试"


log = logging.getLogger(__name__)

# 接口或媒体源不可达、超时、跳转到白名单外，或返回的内容不合格：属于上游故障，记 WARNING。
_UPSTREAM_ERRORS = (
    aiohttp.ClientError,
    TimeoutError,
    BoundedHttpError,
    SafeHttpError,
    UnsafeUrlError,
    ImageValidationError,
)

MAX_PAGES_WITHOUT_NEW_IMAGES   = 2
MAX_PAGES_TO_CHECK             = 50
MAX_CONCURRENT_IMAGE_DOWNLOADS = 4
REQUEST_TIMEOUT_SECONDS        = 30
MAX_API_BYTES                  = 5 * 1024 * 1024
MAX_IMAGE_BYTES                = 10 * 1024 * 1024
MAX_IMAGE_PIXELS               = 40_000_000
MAX_IMAGE_FRAMES               = 120
_IMAGE_LIMITS                  = ImageValidationLimits(
    max_bytes=MAX_IMAGE_BYTES, max_pixels=MAX_IMAGE_PIXELS, max_frames=MAX_IMAGE_FRAMES
)
MAX_IMAGE_CACHE_BYTES    = 2 * 1024 * 1024 * 1024
MAX_POSTED_STATE_BYTES   = 1024 * 1024
MAX_MEDIA_URL_CHARS      = 4096
MAX_USER_ID_CHARS        = 128
MAX_CURSOR_CHARS         = 4096
MEME_OFFER_IMPORTANCE    = 0.4  # 递进账本的趣图重要度，低于日程和论文（账本默认的 0.5）
MEME_OFFER_FRESH_SECONDS = 3 * 24 * 3600  # 递出去的趣图过了这么久（秒）还没说就不再说

IMAGE_CACHE_LIMITS = FileCacheLimits(
    max_entries = 5_000,
    max_bytes   = MAX_IMAGE_CACHE_BYTES,
    ttl_seconds = 90 * 24 * 60 * 60,
)

_TIMELINE_URL                 = "https://x.com/i/api/graphql/mF05yo9gtSsl1tFPPHNEgQ/UserTweets"
_ALLOWED_TWITTER_MEDIA_HOSTS  = frozenset({"pbs.twimg.com", "ton.twitter.com", "video.twimg.com"})
_IMAGE_FORMAT_EXTENSIONS      = {"JPEG": ".jpg", "PNG": ".png", "WEBP": ".webp"}
_ALLOWED_LOCAL_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
_HEADER_NAME_PATTERN          = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_CACHE_FILENAME_PATTERN       = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_TRANSPORT_MANAGED_HEADERS    = frozenset(
    {"connection", "content-length", "host", "proxy-authorization", "transfer-encoding"}
)
_HELP_ALIASES = frozenset({"help", "帮助", "?"})
_TWIMG_HELP   = (
    "🎨 推特图片命令\n"
    "• /twimg\n"
    "  只读取本地缓存并随机发送一张图\n"
    "• /twitter、/推特\n"
    "  /twimg 的别名\n"
    "• /twimg help\n"
    "随机发送不会临时联网抓取；缓存为空时请由管理员执行 /tw_fetch，"
    "新图片也会由每日定时任务补充。"
)
_TW_FETCH_HELP = (
    "🔄 抓取推特图片\n"
    "• /tw_fetch\n"
    "  后台抓取配置账号的新图片\n"
    "• /抓取推特\n"
    "  /tw_fetch 的别名\n"
    "• /tw_fetch help\n"
    "此命令仅限管理员，提交后会立即返回，完成时另行通知；"
    "每轮从最近一页开始，达到配置页数上限或"
    "连续两页无新增即停止；插件也会在每天 03:00 自动后台抓取。"
)

_API_BODY_LIMITS = BodyLimits(
    max_wire_bytes          = MAX_API_BYTES,
    max_decoded_bytes       = MAX_API_BYTES,
    max_decompression_ratio = 20,
)
_API_JSON_LIMITS = JsonLimits(
    max_bytes        = MAX_API_BYTES,
    max_depth        = 48,
    max_nodes        = 100_000,
    max_string_chars = 2 * 1024 * 1024,
)
_MEDIA_BODY_LIMITS = BodyLimits(
    max_wire_bytes          = MAX_IMAGE_BYTES,
    max_decoded_bytes       = MAX_IMAGE_BYTES,
    max_decompression_ratio = 2,
    ratio_grace_bytes       = 64 * 1024,
    chunk_bytes             = 64 * 1024,
)
_MEDIA_MIME_POLICY = MimePolicy(type_prefixes=frozenset({"image/"}))
_MEDIA_REDIRECT_POLICY = RedirectPolicy(
    max_hops         = 3,
    allowed_schemes  = frozenset({"https"}),
    allowed_origins  = frozenset(f"https://{host}" for host in _ALLOWED_TWITTER_MEDIA_HOSTS),
    same_origin_only = False,
)
_TIMELINE_FEATURES = {
    "responsive_web_enhance_cards_enabled"                                   : True,
    "rweb_video_screen_enabled"                                              : False,
    "profile_label_improvements_pcf_label_in_post_enabled"                   : False,
    "rweb_tipjar_consumption_enabled"                                        : False,
    "verified_phone_label_enabled"                                           : False,
    "creator_subscriptions_tweet_preview_api_enabled"                        : False,
    "responsive_web_graphql_timeline_navigation_enabled"                     : False,
    "responsive_web_graphql_skip_user_profile_image_extensions_enabled"      : False,
    "premium_content_api_read_enabled"                                       : False,
    "communities_web_enable_tweet_community_results_fetch"                   : False,
    "c9s_tweet_anatomy_moderator_badge_enabled"                              : False,
    "responsive_web_grok_analyze_button_fetch_trends_enabled"                : False,
    "responsive_web_grok_analyze_post_followups_enabled"                     : False,
    "responsive_web_jetfuel_frame"                                           : False,
    "responsive_web_grok_share_attachment_enabled"                           : False,
    "articles_preview_enabled"                                               : True,
    "responsive_web_edit_tweet_api_enabled"                                  : True,
    "graphql_is_translatable_rweb_tweet_is_translatable_enabled"             : True,
    "view_counts_everywhere_api_enabled"                                     : True,
    "longform_notetweets_consumption_enabled"                                : True,
    "responsive_web_twitter_article_tweet_consumption_enabled"               : True,
    "tweet_awards_web_tipping_enabled"                                       : False,
    "responsive_web_grok_show_grok_translated_post"                          : False,
    "responsive_web_grok_analysis_button_from_backend"                       : False,
    "creator_subscriptions_quote_tweet_preview_enabled"                      : False,
    "freedom_of_speech_not_reach_fetch_enabled"                              : True,
    "standardized_nudges_misinfo"                                            : True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": True,
    "longform_notetweets_rich_text_read_enabled"                             : True,
    "longform_notetweets_inline_media_enabled"                               : True,
    "responsive_web_grok_image_annotation_enabled"                           : False,
}
_TIMELINE_FIELD_TOGGLES = {"withArticlePlainText": False}

# 发送状态与整轮抓取分别串行化；普通随机取图仍可与抓取并行。
_POSTED_LOCK = asyncio.Lock()
# 同一轮抓取和结果通知共用一个任务。每个会话保留自己的发送上下文。
_FETCH_TASK        : asyncio.Task[str] | None                                   = None
_MANUAL_SUBSCRIBERS: dict[tuple[int | None, int | None], PluginContextProtocol] = {}
_CLOSING                                                                        = False
_POSTED_RESERVATIONS: dict[str, set[str]]                                       = {}


# ──────────────────── 生命周期与配置 ────────────────────


async def shutdown(context: PluginContextProtocol) -> None:
    """关闭时取消并等待插件拥有的后台抓取。"""

    global _FETCH_TASK, _CLOSING
    _CLOSING = True
    try:
        if _FETCH_TASK is not None:
            _FETCH_TASK.cancel()
            await asyncio.gather(_FETCH_TASK, return_exceptions=True)
        async with _POSTED_LOCK:
            _POSTED_RESERVATIONS.clear()
    finally:
        _MANUAL_SUBSCRIBERS.clear()
        _FETCH_TASK = None
        _CLOSING    = False


def _image_dir(context: PluginContextProtocol) -> Path:
    """图片缓存目录；返回前确保它存在。"""

    save_dir = context.data_dir / "images"
    save_dir.mkdir(parents=True, exist_ok=True)
    return save_dir


def _get_config(context: PluginContextProtocol) -> Mapping[str, object]:
    """读取当前原子设置代中的插件密钥配置。"""

    return context.get_settings_snapshot().plugin_secrets("twitter")


def _config_strings(
    context: PluginContextProtocol, key: str, count: int, name_limit: int, value_limit: int
) -> dict[str, str]:
    configured             = _get_config(context).get(key)
    result: dict[str, str] = {}
    if isinstance(configured, Mapping):
        for name, value in islice(configured.items(), count):
            if not isinstance(name, str) or not isinstance(value, str):
                continue
            if _has_control_chars(name) or _has_control_chars(value):
                continue
            name, value = name.strip(), value.strip()
            if 0 < len(name) <= name_limit and 0 < len(value) <= value_limit:
                result[name] = value
    return result


def _get_headers(context: PluginContextProtocol) -> dict[str, str]:
    """API 凭据仅用于固定的时间线地址。"""
    headers = {"accept": "application/json", "user-agent": BROWSER_USER_AGENT}
    for name, value in _config_strings(context, "headers", 64, 128, 8192).items():
        folded = name.casefold()
        if _HEADER_NAME_PATTERN.fullmatch(name) and folded not in _TRANSPORT_MANAGED_HEADERS:
            headers[folded] = value
    return headers


def _get_proxy(context: PluginContextProtocol) -> str | None:
    """读取显式配置的 HTTP(S) 代理；非法值不传给客户端。"""

    value = _get_config(context).get("proxy")
    if not isinstance(value, str) or _has_control_chars(value):
        return None
    try:
        return validated_proxy_url(value.strip(), allow_path=True)
    except ValueError:
        return None


def _get_user_id(context: PluginContextProtocol) -> str:
    """读取显式配置的目标用户 ID，并兼容正整数。"""

    value = _get_config(context).get("user_id")
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return str(value)
    if isinstance(value, str):
        user_id = value.strip()
        if user_id and len(user_id) <= MAX_USER_ID_CHARS and not _has_control_chars(user_id):
            return user_id
    raise TwitterConfigurationError


def _get_cookies(context: PluginContextProtocol) -> dict[str, str]:
    return _config_strings(context, "cookies", 100, 256, 4096)


def _get_max_pages(context: PluginContextProtocol) -> int:
    """读取 1 到 50 之间的整数页数；其他类型使用默认值。"""

    value = _get_config(context).get("max_pages", MAX_PAGES_TO_CHECK)
    if not isinstance(value, int) or isinstance(value, bool):
        return MAX_PAGES_TO_CHECK
    return max(1, min(value, MAX_PAGES_TO_CHECK))


# ──────────────────── 时间线与媒体下载 ────────────────────


def _is_allowed_media_url(url: str) -> bool:
    """仅允许无用户信息、标准端口的 Twitter HTTPS 媒体地址。"""

    if not isinstance(url, str) or not url or len(url) > MAX_MEDIA_URL_CHARS:
        return False
    if _has_control_chars(url):
        return False
    parsed = split_https_url_on_hosts(url, _ALLOWED_TWITTER_MEDIA_HOSTS)
    return parsed is not None and bool(parsed.path)


def _original_media_url(url: str) -> str:
    """把 pbs.twimg.com 的常见带扩展名地址规范化为受控尺寸图请求。"""

    parsed = urlsplit(url)
    path   = parsed.path
    suffix = Path(path).suffix.casefold()
    if parsed.hostname == "pbs.twimg.com" and suffix in {".jpg", ".jpeg"}:
        path  = path[: -len(suffix)]
        query = urlencode({"format": "jpg", "name": "large"})
    else:
        query = parsed.query
    return urlunsplit(("https", parsed.netloc, path, query, ""))


def _json_path(value: object, *keys: str) -> Any:
    for key in keys:
        if not isinstance(value, Mapping):
            return None
        value = value.get(key)
    return value


def _timeline_cursor(value: object) -> str | None:
    if (
        isinstance(value, str)
        and 0 < len(value) <= MAX_CURSOR_CHARS
        and not _has_control_chars(value)
    ):
        return value
    return None


async def _fetch_timeline(
    context: PluginContextProtocol,
    cursor: str | None = None,
) -> tuple[list[TimelineEntry], str | None]:
    """获取一页用户时间线，并从不稳定的 GraphQL 结构中提取推文和游标。"""

    variables: dict[str, object] = {
        "userId"                        : _get_user_id(context),
        "count"                         : 100,
        "includePromotedContent"        : False,
        "withCommunity"                 : False,
        "withVoice"                     : False,
        "include_entities"              : True,
        "include_user_entities"         : True,
        "include_ext_media_availability": True,
        "include_ext_alt_text"          : True,
        "include_cards"                 : True,
        "tweet_mode"                    : "extended",
    }
    if token := _timeline_cursor(cursor):
        variables["cursor"] = token

    params = {
        "variables"   : json.dumps(variables, ensure_ascii=False, separators=(",", ":")),
        "features"    : json.dumps(_TIMELINE_FEATURES, separators=(",", ":")),
        "fieldToggles": json.dumps(_TIMELINE_FIELD_TOGGLES, separators=(",", ":")),
    }

    try:
        response = await aiohttp_request_bounded(
            context.http_session,
            "GET",
            _TIMELINE_URL,
            limits         = _API_BODY_LIMITS,
            mime_policy    = JSON_MIME_POLICY,
            headers        = _get_headers(context),
            request_kwargs = {
                "params" : params,
                "cookies": _get_cookies(context),
                "proxy"  : _get_proxy(context),
                "timeout": REQUEST_TIMEOUT_SECONDS,
            },
        )
        data: object = parse_bounded_json(response, limits=_API_JSON_LIMITS)
        if _json_path(data, "errors"):
            raise ResponseFormatError("Twitter API returned GraphQL errors")
        # 两层 timeline 都是 GraphQL 协议字段，缺少时间线时向抓取者报告接口错误。
        instructions = _json_path(
            data, "data", "user", "result", "timeline", "timeline", "instructions"
        )
        if not isinstance(instructions, list):
            raise ResponseFormatError("Twitter timeline instructions must be a list")
        entries: object = next(
            (
                item.get("entries")
                for item in instructions
                if isinstance(item, dict) and item.get("type") == "TimelineAddEntries"
            ),
            [],
        )
        if not isinstance(entries, list):
            raise ResponseFormatError("Twitter timeline entries must be a list")
        tweets: list[TimelineEntry] = []
        next_cursor                 = None
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry_id := entry.get("entryId"), str):
                continue
            if entry_id.startswith("tweet-"):
                tweets.append(entry)
            elif next_cursor is None and entry_id.startswith("cursor-bottom-"):
                next_cursor = _timeline_cursor(_json_path(entry, "content", "value"))
        return tweets, next_cursor
    except HttpStatusError as exc:
        log.warning(LogEvent("api.http_error", status=exc.status))
        raise TwitterFetchError(status=exc.status) from exc
    except Exception as exc:
        raise TwitterFetchError() from exc


def _extract_image_urls(tweet: Mapping[str, Any]) -> list[str]:
    """逐项提取照片 URL；单个畸形媒体项不会丢弃同一推文中的其他图片。"""

    media = _json_path(
        tweet,
        "content",
        "itemContent",
        "tweet_results",
        "result",
        "legacy",
        "extended_entities",
        "media",
    )
    if not isinstance(media, list):
        return []
    urls: list[str] = []
    for item in media:
        if not isinstance(item, Mapping) or item.get("type") != "photo":
            continue
        url = item.get("media_url_https")
        if isinstance(url, str) and url.strip():
            urls.append(url.strip())
    return urls


async def _fetch_media_bytes(url: str, context: PluginContextProtocol) -> bytes | None:
    """获取受信媒体字节；显式代理与时间线请求使用同一配置。"""

    if not _is_allowed_media_url(url):
        return None
    # 公共媒体请求只携带以下固定头部，代理和直接连接均不带 API 凭据。
    headers = {"Accept": "image/*", "Accept-Encoding": "identity", "User-Agent": BROWSER_USER_AGENT}
    proxy   = _get_proxy(context)
    if proxy is None:
        fetched = await fetch_public_bytes(
            url,
            headers                       = headers,
            timeout_seconds               = REQUEST_TIMEOUT_SECONDS,
            max_bytes                     = MAX_IMAGE_BYTES,
            allowed_content_type_prefixes = ("image/",),
            allowed_hosts                 = _ALLOWED_TWITTER_MEDIA_HOSTS,
            allowed_schemes               = ("https",),
        )
        return None if fetched is None else fetched.body

    # URL 在进入此函数前已经限制为 Twitter 的三个 HTTPS 媒体源。代理路径仍使用
    # 有界读取和显式跳转白名单，同时不携带 GraphQL 的认证头或 Cookie。
    response = await aiohttp_request_bounded(
        context.http_session,
        "GET",
        url,
        limits          = _MEDIA_BODY_LIMITS,
        mime_policy     = _MEDIA_MIME_POLICY,
        redirect_policy = _MEDIA_REDIRECT_POLICY,
        headers         = headers,
        request_kwargs  = {
            "proxy"  : proxy,
            "timeout": REQUEST_TIMEOUT_SECONDS,
        },
        accept_encoding="identity",
    )
    return response.body


async def _download_image(
    url: str, save_dir: Path, context: PluginContextProtocol
) -> Path | bool | None:
    """下载并原子写入图片；新增时返回缓存路径，已存在返回假，失败返回空。"""

    if not _is_allowed_media_url(url):
        log.warning(LogEvent("media.url_rejected"))
        return None

    def store(content: bytes) -> Path | bool:
        suffix = validate_image_bytes(
            content, limits=_IMAGE_LIMITS, format_extensions=_IMAGE_FORMAT_EXTENSIONS
        ).extension
        filename = hashlib.sha256(content).hexdigest() + suffix
        path, created = BoundedFileCache(save_dir, IMAGE_CACHE_LIMITS).put_if_absent(
            filename, content
        )
        if path is None or not created:
            return False
        log.info(LogEvent("image.downloaded", filename=filename))
        return path

    try:
        content = await _fetch_media_bytes(_original_media_url(url), context)
        if content is None:
            log.warning(LogEvent("media.fetch_failed"))
            return None
        return await asyncio.to_thread(store, content)
    except _UPSTREAM_ERRORS as exc:
        log.warning(LogEvent("media.fetch_failed", error=exc))
        return None
    except Exception as exc:
        log_public_error(
            context,
            exc,
            component="twitter.download_image",
        )
        return None


async def _offer_meme(context: PluginContextProtocol, image_path: Path) -> None:
    """按部署配置把新图递进各会话账本，同日同一会话只收一张。"""
    listed = context.get_settings_snapshot().plugin_config("twitter").get("offer_scopes", ())
    scopes = listed if isinstance(listed, (list, tuple)) else ()  # 配置快照里的列表是元组
    now    = now_in_configured_timezone(context)
    for scope in scopes:
        payload = {
            "scope"     : scope,
            "kind"      : "meme_pic",
            "title"     : "推特上新存的一张趣图",
            "dedupe_key": f"meme_pic:{now:%Y-%m-%d}",
            "media"     : {"path": str(image_path), "caption": "推特上的一张趣图"},
            "tags"      : ["meme", "fun"],
            "importance": MEME_OFFER_IMPORTANCE,
            "expires_at": now.timestamp() + MEME_OFFER_FRESH_SECONDS,
        }
        await offer_material(context, payload)


async def _fetch_twitter_images(context: PluginContextProtocol) -> int:
    """从近期时间线下载新图，并将最新的一张交给表情服务。"""

    save_dir = _image_dir(context)
    await asyncio.to_thread(BoundedFileCache(save_dir, IMAGE_CACHE_LIMITS).prune)
    cursor      : str | None  = None
    seen_cursors: set[str]    = set()
    seen_urls   : set[str]    = set()
    newest      : Path | None = None  # 时间线上最新的一张新图
    total_new                 = 0
    total_attempted           = 0
    total_failed              = 0
    consecutive_empty         = 0

    for page_number in range(1, _get_max_pages(context) + 1):
        log.info(LogEvent("fetch.page", page=page_number))
        tweets, next_cursor = await _fetch_timeline(context, cursor)
        if not tweets:
            break

        page_urls = dict.fromkeys(
            url for tweet in tweets for url in _extract_image_urls(tweet) if url not in seen_urls
        )
        seen_urls.update(page_urls)
        outcomes = await gather_bounded(
            (_download_image(url, save_dir, context) for url in page_urls),
            limit=MAX_CONCURRENT_IMAGE_DOWNLOADS,
        )
        total_attempted += len(outcomes)
        failed_count = sum(outcome is None for outcome in outcomes)
        total_failed += failed_count
        new_paths = [outcome for outcome in outcomes if isinstance(outcome, Path)]
        new_count = len(new_paths)
        total_new += new_count
        if newest is None and new_paths:
            newest = new_paths[0]
        # 只有确认本页没有新图片（全部已缓存）才推进停止计数；下载失败的页还不知道有没有新图。
        if new_count:
            consecutive_empty = 0
        elif not failed_count:
            consecutive_empty += 1

        if consecutive_empty >= MAX_PAGES_WITHOUT_NEW_IMAGES:
            log.info(LogEvent("fetch.stop", reason_code="no_new_images", pages=consecutive_empty))
            break
        if not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor

    if total_attempted and total_failed == total_attempted:
        raise TwitterMediaFetchError()
    if total_failed:
        log.warning(
            LogEvent("media.download_failed", failed=total_failed, attempted=total_attempted)
        )
    log.info(LogEvent("fetch.done", new_images=total_new))
    if newest is not None:
        await _offer_meme(context, newest)
    return total_new


# ──────────────────── 后台抓取任务 ────────────────────


async def _run_background_fetch(context: PluginContextProtocol) -> str:
    """执行一轮抓取并把异常转换成可安全通知的结果。"""

    try:
        count = await _fetch_twitter_images(context)
        log.info(LogEvent("background_fetch.done", new_images=count))
        if not count and not await asyncio.to_thread(_list_cached_image_names, _image_dir(context)):
            return "⚠️ Twitter 抓取已完成，但本地图片缓存仍为空；请检查目标账号是否有可抓取图片"
        return f"✅ Twitter 图片抓取完成，新下载 {count} 张图片"
    except asyncio.CancelledError:
        raise
    except (TwitterConfigurationError, TwitterFetchError, TwitterMediaFetchError) as exc:
        if isinstance(exc, TwitterFetchError) and not isinstance(exc.__cause__, _UPSTREAM_ERRORS):
            # 时间线处理本身出错，不是上游故障：按意外错误记录清洗后的诊断。
            log_public_error(context, exc, component="twitter.fetch_timeline")
        else:
            # 配置缺失和上游故障都是已处理的降级，用户收到对应的提示。
            log.warning(LogEvent("fetch.failed", error=exc, cause=exc.__cause__))
        return exc.user_message()
    except Exception as exc:
        return public_error_message(context, exc, component="twitter.background_fetch")


async def _fetch_and_notify(context: PluginContextProtocol) -> str:
    """抓取一次，把结果交给本轮订阅的所有会话，含发送期间加入的会话。"""
    global _FETCH_TASK
    try:
        message = await _run_background_fetch(context)
        while _MANUAL_SUBSCRIBERS:
            target = next(iter(_MANUAL_SUBSCRIBERS))
            await _send_manual_result(_MANUAL_SUBSCRIBERS[target], message, *target)
            del _MANUAL_SUBSCRIBERS[target]
        return message
    finally:
        _MANUAL_SUBSCRIBERS.clear()
        _FETCH_TASK = None


def _start_fetch(context: PluginContextProtocol) -> bool:
    global _FETCH_TASK
    if _FETCH_TASK is not None or _CLOSING:
        return False
    _FETCH_TASK = asyncio.create_task(_fetch_and_notify(context), name="twitter-background-fetch")
    return True


async def _send_manual_result(
    context: PluginContextProtocol,
    message: str,
    user_id: int | None,
    group_id: int | None,
) -> None:
    action = build_action(segments(message), user_id, group_id)
    if action is None:
        return
    try:
        delivered = await context.send_action(action)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log_public_error(
            context,
            exc,
            component="twitter.manual_fetch_delivery",
        )
        return
    if delivered is False:
        log.warning(LogEvent("manual_result.not_acknowledged"))
    elif delivered is None:
        log.warning(LogEvent("manual_result.receipt_unknown"))


# ──────────────────── 本地缓存与发送回执 ────────────────────


def _list_cached_image_names(save_dir: Path) -> list[str]:
    """修剪缓存后列出可发送的普通图片文件，忽略符号链接和内部锁文件。"""

    BoundedFileCache(save_dir, IMAGE_CACHE_LIMITS).prune()
    names: list[str] = []
    for path in list(save_dir.iterdir()):
        try:
            if (
                _CACHE_FILENAME_PATTERN.fullmatch(path.name) is not None
                and path.suffix.casefold() in _ALLOWED_LOCAL_IMAGE_SUFFIXES
                and not path.is_symlink()
                and path.is_file()
            ):
                names.append(path.name)
        except OSError:
            continue
    return sorted(names)


def _read_posted_names(posted_file: Path, local_names: set[str]) -> set[str]:
    """有限读取发送状态，只保留仍存在于缓存中的安全文件名。"""

    try:
        if posted_file.is_symlink() or not posted_file.is_file():
            return set()
        with posted_file.open("rb") as stream:
            payload = stream.read(MAX_POSTED_STATE_BYTES + 1)
        if len(payload) > MAX_POSTED_STATE_BYTES:
            return set()
        lines = payload.decode("utf-8").splitlines()
    except (OSError, UnicodeError):
        return set()
    return {line.strip() for line in lines if line.strip() in local_names}


async def _get_random_image(context: PluginContextProtocol) -> DeliverySegments | None:
    """在回执到达前预留本轮选中的图片，未知发送结果按已发处理。"""

    save_dir    = _image_dir(context)
    posted_file = context.data_dir / "posted.txt"
    key = str(posted_file.resolve(strict=False))
    cache = BoundedFileCache(save_dir, IMAGE_CACHE_LIMITS)
    async with _POSTED_LOCK:
        names = set(await asyncio.to_thread(_list_cached_image_names, save_dir))
        if not names:
            return None
        posted   = await asyncio.to_thread(_read_posted_names, posted_file, names)
        reserved = _POSTED_RESERVATIONS.setdefault(key, set())
        reserved.intersection_update(names)
        reset_round = posted == names and not reserved
        available   = sorted(names if reset_round else names - posted - reserved)
        random.shuffle(available)
        for name in available:
            path = await asyncio.to_thread(cache.get_any, (name,))
            if path is None:
                continue
            try:
                await asyncio.to_thread(
                    validate_image_path,
                    path,
                    limits            = _IMAGE_LIMITS,
                    format_extensions = _IMAGE_FORMAT_EXTENSIONS,
                )
            except (ImageValidationError, OSError):
                try:
                    await asyncio.to_thread(path.unlink, missing_ok=True)
                except OSError as exc:
                    log.error(LogEvent("cache.corrupt_unlink_failed", error=exc))
                continue
            reserved.add(name)
            break
        else:
            if not reserved:
                _POSTED_RESERVATIONS.pop(key, None)
            return None

    async def settle(delivered: bool) -> None:
        async with _POSTED_LOCK:
            try:
                if delivered:
                    current = set(await asyncio.to_thread(_list_cached_image_names, save_dir))
                    if name in current:
                        sent = (
                            set()
                            if reset_round
                            else await asyncio.to_thread(_read_posted_names, posted_file, current)
                        )
                        sent.add(name)
                        await asyncio.to_thread(
                            atomic_write_text,
                            posted_file,
                            "".join(f"{item}\n" for item in sorted(sent)),
                        )
            finally:
                reserved.discard(name)
                if not reserved and _POSTED_RESERVATIONS.get(key) is reserved:
                    _POSTED_RESERVATIONS.pop(key, None)

    receipt = DeliveryReceipt(
        expected_actions = 1,
        commit           = lambda: settle(True),
        rollback         = lambda: settle(False),
        unknown          = lambda: settle(True),
    )
    return DeliverySegments([image(str(path))], receipt)


# ──────────────────── 命令与调度入口 ────────────────────


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """处理清单规范化后的 ``twimg`` 与 ``tw_fetch`` 命令。"""

    parsed        = parse(request.args)
    asks_for_help = bool(parsed and parsed.first.casefold() in _HELP_ALIASES)
    if parsed and (len(parsed) != 1 or parsed.options or not asks_for_help):
        usage = "/tw_fetch [help]" if request.command == "tw_fetch" else "/twimg [help]"
        return segments(f"❌ 用法: {usage}")

    if request.command == "tw_fetch":
        if asks_for_help:
            return segments(_TW_FETCH_HELP)
        user_id  = context.current_user_id
        group_id = context.current_group_id
        if user_id is None and group_id is None:
            return segments("❌ 无法确定抓取结果的通知目标")
        if _CLOSING:
            return segments("Twitter 插件正在关闭，请稍后重试")
        target     = (None if group_id is not None else user_id, group_id)
        subscribed = target in _MANUAL_SUBSCRIBERS
        _MANUAL_SUBSCRIBERS.setdefault(target, context)
        if _start_fetch(context):
            status = "🔄 已开始后台抓取 Twitter 图片"
        elif subscribed:
            status = "⏳ Twitter 图片正在后台抓取"
        else:
            status = "🔄 已加入正在进行的 Twitter 抓取"
        return DeliverySegments(
            segments(f"{status}，完成后会通知你"), outcome=CommandOutcome("accepted")
        )

    if request.command == "twimg":
        if asks_for_help:
            return segments(_TWIMG_HELP)
        image_result = await _get_random_image(context)
        if image_result is not None:
            return image_result
        return segments("📭 Twitter 本地图片缓存为空，请由管理员执行 /tw_fetch，等待抓取完成后再试")

    return segments(f"❓ 未知 Twitter 命令: {request.command}")


async def scheduled_fetch(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """启动每日后台抓取；定时回调立即返回，也不主动向群聊发消息。"""

    if _start_fetch(context):
        log.info(LogEvent("scheduled_fetch.started"))
    else:
        log.info(LogEvent("scheduled_fetch.skipped", reason_code="already_running"))
    return []
