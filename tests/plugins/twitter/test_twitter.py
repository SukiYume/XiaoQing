"""Twitter 图片插件的配置、传输、缓存与命令契约测试。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.sdk.interfaces import PluginCapabilities
from core.sdk.message import PluginRequest
from core.shared.atomic_store import FileCacheLimits
from core.shared.bounded_http import BoundedHttpResponse
from plugins.twitter import main as twitter
from tests.helpers import private_scope
from tests.helpers.app_test_support import app_with_plugin_commands
from tests.helpers.assertions import logged_events, message_parts
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.companion_test_support import CompanionHarness
from tests.helpers.http import (
    AiohttpResponse,
    QueuedAiohttpSession,
    aiohttp_json_response,
    bounded_json_response,
)
from tests.helpers.http import image_bytes as _image_bytes
from tests.helpers.settings_snapshot import settings_context


def _json_response(payload: object, *, status: int = 200) -> AiohttpResponse:
    return aiohttp_json_response(payload, status=status, url=twitter._TIMELINE_URL)


class _TwitterSession:
    """按地址应答的 aiohttp 会话替身：时间线按页排队，媒体按请求地址给字节。

    ``pages`` 的每一项是时间线 JSON 载荷（或现成的响应）；``media`` 把规范化后的媒体请求地址
    映射到图片字节，值为 ``None`` 表示远端返回 404。``gate`` 只在时间线请求上等待，
    用来在网络这条边界上停住一轮抓取。
    """

    def __init__(
        self,
        *pages: object,
        media: Mapping[str, bytes | None] | None   = None,
        gate: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self.pages                                      = list(pages)
        self.media                                      = dict(media or {})
        self.gate                                       = gate
        self.timeline_requests: list[dict[str, object]] = []
        self.media_urls: list[str]                      = []

    @asynccontextmanager
    async def request(self, method: str, url: str, **kwargs: object):
        assert method == "GET"
        if url == twitter._TIMELINE_URL:
            self.timeline_requests.append(kwargs)
            if self.gate:
                await self.gate()
            page = self.pages.pop(0)
            yield page if isinstance(page, AiohttpResponse) else _json_response(page)
        else:
            self.media_urls.append(url)
            body = self.media[url]
            yield AiohttpResponse(
                body or b"", status=404 if body is None else 200, url=url, media_type="image/png"
            )

    def timeline_variables(self, index: int) -> dict[str, object]:
        params = self.timeline_requests[index]["params"]
        assert isinstance(params, dict)
        variables: dict[str, object] = json.loads(params["variables"])
        return variables


def _photo_url(name: str) -> str:
    """时间线里一张照片的原始地址。"""

    return f"https://pbs.twimg.com/media/{name}.jpg"


def _large_photo_url(name: str) -> str:
    """插件下载这张照片时实际请求的地址（规范化成 large 尺寸）。"""

    return f"https://pbs.twimg.com/media/{name}?format=jpg&name=large"


def _cursor_entry(value: str) -> dict:
    return {"entryId": "cursor-bottom-next", "content": {"value": value}}


def _distinct_image(index: int) -> bytes:
    """第 ``index`` 张内容互不相同的小图。"""

    payload: bytes = _image_bytes("PNG", (index % 256, index // 256, 9))
    return payload


def _seed_cached_image(context: SimpleNamespace, payload: bytes) -> None:
    """把一张图按内容哈希命名放进缓存，让同样内容的下载被认作“已存在”。"""

    image_dir = context.data_dir / "images"
    image_dir.mkdir(exist_ok=True)
    (image_dir / f"{hashlib.sha256(payload).hexdigest()}.png").write_bytes(payload)


def _tweet(*urls: str) -> dict:
    return {
        "entryId": "tweet-1",
        "content": {
            "itemContent": {
                "tweet_results": {
                    "result": {
                        "legacy": {
                            "extended_entities": {
                                "media": [{"type": "photo", "media_url_https": url} for url in urls]
                            }
                        }
                    }
                }
            }
        },
    }


def _timeline_payload(entries: list[object]) -> dict:
    return {
        "data": {
            "user": {
                "result": {
                    "timeline": {
                        "timeline": {
                            "instructions": [{"type": "TimelineAddEntries", "entries": entries}]
                        }
                    }
                }
            }
        }
    }


@pytest.fixture
def context(tmp_path: Path) -> SimpleNamespace:
    return settings_context(
        data_dir = tmp_path,
        secrets  = {
            "plugins": {
                "twitter": {
                    "user_id"  : "123456789",
                    "headers"  : {"authorization": "Bearer test-token"},
                    "cookies"  : {"ct0": "csrf-token"},
                    "proxy"    : "http://proxy.example.com:8080",
                    "max_pages": 50,
                }
            }
        },
        http_session     = None,
        current_user_id  = 123,
        current_group_id = 456,
        send_action      = AsyncMock(),
    )


def test_api_headers_keep_only_safe_explicit_string_values(context):
    context.secrets["plugins"]["twitter"]["headers"] = {
        "Authorization": "  Bearer dummy-secret  ",
        "user-agent"   : "Custom Agent",
        "Host"         : "attacker.example",
        "Bad Header"   : "value",
        "X-Number"     : 7,
        "X-Newline"    : "first\r\nsecond",
        "X-Empty"      : "  ",
    }

    headers = twitter._get_headers(context)

    folded = {key.casefold(): value for key, value in headers.items()}
    assert folded == {
        "accept"       : "application/json",
        "user-agent"   : "Custom Agent",
        "authorization": "Bearer dummy-secret",
    }


async def test_timeline_request_uses_bounded_get_and_extracts_entries(context):
    entries = [
        None,
        _tweet("https://pbs.twimg.com/media/a.jpg"),
        {"entryId": "cursor-bottom-empty", "content": {"value": ""}},
        {"entryId": "cursor-bottom-invalid", "content": {"value": "bad\ncursor"}},
        {"entryId": "cursor-bottom-next", "content": {"value": "next-token"}},
        {"entryId": "cursor-bottom-later", "content": {"value": "ignored"}},
    ]
    session              = QueuedAiohttpSession(_json_response(_timeline_payload(entries)))
    context.http_session = session

    tweets, cursor = await twitter._fetch_timeline(context, 'cursor"\\value')

    assert tweets == [entries[1]]
    assert cursor == "next-token"
    method, url, kwargs = session.requests[0]
    assert (
        method == "GET"
        and url.startswith("https://x.com/i/api/graphql/")
        and url.endswith("/UserTweets")
    )
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
    variables = json.loads(kwargs["params"]["variables"])
    assert variables["userId"] == "123456789"
    assert variables["cursor"] == 'cursor"\\value'
    assert kwargs["cookies"] == {"ct0": "csrf-token"}
    assert kwargs["proxy"] == "http://proxy.example.com:8080"
    assert kwargs["headers"]["authorization"] == "Bearer test-token"


async def run_fetch(context):
    previous = context.send_action.await_count
    reply = await twitter.handle(PluginRequest(command="tw_fetch"), context)
    assert reply.command_outcome.state == "accepted"
    await wait_until(lambda: context.send_action.await_count > previous)
    return message_parts(context.send_action.await_args.args[0])[0]["data"]["text"]


@pytest.mark.parametrize("proxy", [True, False])
async def test_media_transport_excludes_credentials(context, monkeypatch, proxy):
    payload      = _image_bytes()
    media        = _large_photo_url("a")
    page         = _timeline_payload([_tweet(_photo_url("a"))])
    public_fetch = AsyncMock(
        return_value=BoundedHttpResponse(
            url=media, status=200, body=payload, charset=None, headers={"Content-Type": "image/png"}
        )
    )
    monkeypatch.setattr(twitter, "fetch_public_bytes", public_fetch)
    context.http_session = QueuedAiohttpSession(
        _json_response(page), AiohttpResponse(payload, media_type="image/png")
    )
    if not proxy:
        context.secrets["plugins"]["twitter"]["proxy"] = ""
    await run_fetch(context)
    (cached,) = (context.data_dir / "images").glob("*.png")
    assert cached.read_bytes() == payload
    if proxy:
        public_fetch.assert_not_awaited()
        method, url, options = context.http_session.requests[1]
        assert (method, url) == ("GET", media)
        assert options["proxy"] == "http://proxy.example.com:8080"
        assert options["timeout"] == twitter.REQUEST_TIMEOUT_SECONDS
        assert not options["allow_redirects"] and not options["auto_decompress"]
    else:
        options = public_fetch.await_args.kwargs
        assert options["allowed_hosts"] == {"pbs.twimg.com", "ton.twitter.com", "video.twimg.com"}
        assert options["allowed_schemes"] == ("https",)
        assert options["max_bytes"] == twitter.MAX_IMAGE_BYTES
    assert not options.get("cookies")
    headers = {key.casefold(): value for key, value in options["headers"].items()}
    assert {"authorization", "cookie"}.isdisjoint(headers)
    assert headers["accept-encoding"] == "identity"


@pytest.mark.parametrize(
    "url",
    [
        "http://pbs.twimg.com/media/a.jpg",
        "https://example.com/media/a.jpg",
        "https://user@pbs.twimg.com/media/a.jpg",
        "https://pbs.twimg.com:444/media/a.jpg",
    ],
)
async def test_download_rejects_untrusted_media_before_network(
    context, tmp_path, monkeypatch, url: str
):
    fetch = AsyncMock()
    monkeypatch.setattr(twitter, "_fetch_media_bytes", fetch)
    context.http_session = _TwitterSession(_timeline_payload([_tweet(url)]))
    await run_fetch(context)
    assert not list((tmp_path / "images").glob("*"))
    fetch.assert_not_awaited()


async def test_fetch_paginates_and_deduplicates_urls(context, monkeypatch):
    payload = _distinct_image(1)
    session = _TwitterSession(
        _timeline_payload([_tweet(_photo_url("a"), _photo_url("a")), _cursor_entry("cursor-1")]),
        _timeline_payload([_tweet(_photo_url("a"), _photo_url("b"))]),
        media={_large_photo_url("a"): payload, _large_photo_url("b"): payload},
    )
    context.http_session = session

    # 第二张图与第一张内容相同：按内容哈希认作已存在，不算新增。
    assert "新下载 1 张" in await run_fetch(context)
    assert session.media_urls == [_large_photo_url("a"), _large_photo_url("b")]
    assert "cursor" not in session.timeline_variables(0)
    assert session.timeline_variables(1)["cursor"] == "cursor-1"
    assert len(session.timeline_requests) == 2


OWNER = 10001  # 部署配置 offer_scopes 里写的人


def _offer_to_owner(context: SimpleNamespace, companion: object) -> None:
    """声明了账本服务，部署配置让 ``OWNER`` 的账本收趣图。"""

    context.config = {"plugins": {"twitter": {"offer_scopes": (private_scope(OWNER),)}}}
    context.capabilities = PluginCapabilities(is_system=True, companion=companion)


async def test_new_images_offer_one_meme_a_day(context, monkeypatch, tmp_path):
    harness = CompanionHarness(tmp_path / "companion", private_scope(OWNER))
    _offer_to_owner(context, harness.service("twitter"))
    newest               = _distinct_image(1)
    context.http_session = _TwitterSession(
        _timeline_payload([_tweet(_photo_url("a"), _photo_url("b"))]),
        media={_large_photo_url("a"): newest, _large_photo_url("b"): _distinct_image(2)},
    )

    assert "新下载 2 张" in await run_fetch(context)

    (offer,) = harness.inbox(private_scope(OWNER))
    assert (offer["source"], offer["kind"], offer["importance"]) == ("twitter", "meme_pic", 0.4)
    assert offer["tags"] == ["meme", "fun"]
    assert Path(offer["media"]["path"]).read_bytes() == newest, "递的是时间线上最新的那张"

    # 同一天又抓到新图：每本账每天至多收一张
    context.http_session = _TwitterSession(
        _timeline_payload([_tweet(_photo_url("c"))]),
        media={_large_photo_url("c"): _distinct_image(3)},
    )
    assert "新下载 1 张" in await run_fetch(context)
    assert len(harness.inbox(private_scope(OWNER))) == 1


async def test_fetch_stops_after_two_pages_without_new_images(context, monkeypatch):
    payload = _distinct_image(1)
    session = _TwitterSession(
        *(
            _timeline_payload([_tweet(_photo_url(str(index))), _cursor_entry(f"c{index}")])
            for index in (1, 2, 3)
        ),
        media={_large_photo_url(str(index)): payload for index in (1, 2, 3)},
    )
    context.http_session = session
    _seed_cached_image(context, payload)

    assert "新下载 0 张" in await run_fetch(context)
    assert len(session.timeline_requests) == 2
    assert session.timeline_variables(1)["cursor"] == "c1"


async def test_fetch_honors_one_page_limit_without_requiring_end_cursor(context, monkeypatch):
    context.secrets["plugins"]["twitter"]["max_pages"] = 1
    session                                            = _TwitterSession(
        _timeline_payload([_tweet(_photo_url("a")), _cursor_entry("next")]),
        media={_large_photo_url("a"): _distinct_image(1)},
    )
    context.http_session = session

    assert "新下载 1 张" in await run_fetch(context)
    assert len(session.timeline_requests) == 1
    assert "cursor" not in session.timeline_variables(0)


async def test_random_image_advances_posted_state_only_after_delivery_ack(context, monkeypatch):
    image_dir = context.data_dir / "images"
    image_dir.mkdir()
    (image_dir / "retry.jpg").write_bytes(_image_bytes("JPEG"))
    monkeypatch.setattr(twitter.random, "shuffle", lambda values: None)

    first = await twitter.handle(PluginRequest(command="twimg"), context)
    receipt = getattr(first, "delivery_receipt", None)

    assert receipt is not None
    assert not (context.data_dir / "posted.txt").exists()

    await receipt.record(False)
    retry = await twitter.handle(PluginRequest(command="twimg"), context)
    retry_receipt = getattr(retry, "delivery_receipt", None)

    assert retry_receipt is not None
    assert retry[0]["data"]["file"] == first[0]["data"]["file"]
    assert not (context.data_dir / "posted.txt").exists()

    await retry_receipt.record(True)
    assert (context.data_dir / "posted.txt").read_text(encoding="utf-8") == "retry.jpg\n"


async def test_pending_random_image_deliveries_reserve_distinct_files(context, monkeypatch):
    image_dir = context.data_dir / "images"
    image_dir.mkdir()
    (image_dir / "a.jpg").write_bytes(_image_bytes("JPEG"))
    (image_dir / "b.jpg").write_bytes(_image_bytes("JPEG"))
    monkeypatch.setattr(twitter.random, "shuffle", lambda values: None)

    first  = await twitter._get_random_image(context)
    second = await twitter._get_random_image(context)

    assert first is not None and second is not None
    assert first[0]["data"]["file"] != second[0]["data"]["file"]
    assert not (context.data_dir / "posted.txt").exists()

    await first.delivery_receipt.record(False)
    retry = await twitter._get_random_image(context)
    assert retry is not None
    assert retry[0]["data"]["file"] == first[0]["data"]["file"]

    await second.delivery_receipt.record(False)
    await retry.delivery_receipt.record(False)


@pytest.mark.parametrize("state", ["oversized", "invalid", "stale"])
async def test_random_image_repairs_oversized_and_stale_posted_state(context, state, monkeypatch):
    image_dir = context.data_dir / "images"
    image_dir.mkdir()
    (image_dir / "current.jpg").write_bytes(_image_bytes("JPEG"))
    posted_file = context.data_dir / "posted.txt"
    previous    = (
        b"x" * (twitter.MAX_POSTED_STATE_BYTES + 1)
        if state == "oversized"
        else (b"\xff" if state == "invalid" else b"current.jpg\nstale.png\n")
    )
    posted_file.write_bytes(previous)
    monkeypatch.setattr(twitter.random, "shuffle", lambda values: None)

    selected = await twitter._get_random_image(context)

    assert selected is not None
    assert Path(selected[0]["data"]["file"]).name == "current.jpg"
    assert posted_file.read_bytes() == previous
    await selected.delivery_receipt.record(True)
    assert posted_file.read_text(encoding="utf-8") == "current.jpg\n"


async def test_manual_requests_join_scheduled_fetch_and_notify_each_target_once(context):
    started = asyncio.Event()
    release = asyncio.Event()

    async def pause():
        started.set()
        await release.wait()

    session = _TwitterSession(
        _timeline_payload([_tweet(_photo_url("a"))]),
        media = {_large_photo_url("a"): _distinct_image(1)},
        gate  = pause,
    )
    context.http_session = session
    try:
        assert await twitter.scheduled_fetch(context) == []
        await asyncio.wait_for(started.wait(), 2)
        for group in (456, 456, 789):
            context.current_group_id = group
            result = await twitter.handle(PluginRequest(command="tw_fetch"), context)
            assert result.command_outcome.state == "accepted"
        assert len(session.timeline_requests) == 1
        context.send_action.assert_not_awaited()

        release.set()
        await wait_until(lambda: context.send_action.await_count >= 2)
        actions = [call.args[0] for call in context.send_action.await_args_list]
        assert sorted(action.target.group_id for action in actions) == ["456", "789"]
        assert all("新下载 1 张" in message_parts(action)[0]["data"]["text"] for action in actions)
        assert len(session.timeline_requests) == 1
    finally:
        release.set()
        await twitter.shutdown(context)


async def test_manual_fetch_reports_remote_http_failure(context, monkeypatch, caplog):
    context.http_session = _TwitterSession(
        _json_response({"private": "sensitive-response-data"}, status=403)
    )

    with caplog.at_level(logging.WARNING):
        result = await twitter.handle(PluginRequest(command="tw_fetch"), context)
        assert "已开始后台抓取" in result[0]["data"]["text"]

        await wait_until(lambda: context.send_action.await_count == 1)
    action  = context.send_action.await_args.args[0]
    message = message_parts(action)[0]["data"]["text"]

    assert "抓取失败" in message
    assert "HTTP 403" in message
    assert "抓取完成" not in message
    # 远端 HTTP 错误是上游故障：记 WARNING，不走 ERROR 级的 public_error。
    assert logged_events(caplog, "fetch.failed")
    assert all(
        value not in caplog.text + message
        for value in ("test-token", "csrf-token", "sensitive-response-data")
    )
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


async def test_background_fetch_reports_media_transport_failure(context, monkeypatch):
    names                = ["a", "b", "c"]
    context.http_session = _TwitterSession(
        _timeline_payload([_tweet(*(_photo_url(name) for name in names))]),
        media={_large_photo_url(name): None for name in names},
    )

    outcome = await twitter._run_background_fetch(context)

    assert "图片下载全部失败" in outcome
    assert "代理" in outcome


async def test_shutdown_cancels_scheduled_request_and_releases_pending_image(context):
    started   = asyncio.Event()
    cancelled = asyncio.Event()

    async def gate():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    context.http_session = _TwitterSession(_timeline_payload([]), gate=gate)
    image_dir = context.data_dir / "images"
    image_dir.mkdir()
    (image_dir / "image.jpg").write_bytes(_image_bytes("JPEG"))
    request = PluginRequest(command="twimg")
    pending = await twitter.handle(request, context)
    assert pending[0]["type"] == "image"
    try:
        assert await twitter.scheduled_fetch(context) == []
        await asyncio.wait_for(started.wait(), 2)
    finally:
        await twitter.shutdown(context)
    assert cancelled.is_set()
    context.send_action.assert_not_awaited()
    again = await twitter.handle(request, context)
    assert again[0]["data"]["file"] == pending[0]["data"]["file"]
    await again.delivery_receipt.record(False)


async def test_manual_fetch_requires_administrator_access(temp_app_root):
    handler = AsyncMock(return_value=[{"type": "text", "data": {"text": "accepted"}}])
    app = app_with_plugin_commands(temp_app_root, "twitter", handler)
    try:
        await app.dispatcher.run_command_text(
            "/tw_fetch", user_id=42, group_id=None, request_id="member-fetch"
        )
        handler.assert_not_awaited()
        for command, user in (("twimg", 42), ("tw_fetch", 12345)):
            reply = await app.dispatcher.run_command_text(
                f"/{command}", user_id=user, group_id=None, request_id=command
            )
            assert reply == handler.return_value
            assert handler.await_args.args[0].command == command
    finally:
        await app.scheduler.shutdown_async()


async def test_twitter_downloads_are_globally_bounded_and_cache_commit_is_atomic(
    monkeypatch, context
):
    payloads = [_distinct_image(index) for index in range(1, 10)]
    active   = 0
    peak     = 0

    async def fake_fetch(url: str, **_kwargs):
        nonlocal active, peak
        index = int(url.rsplit("img", 1)[1].split(".", 1)[0])
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return BoundedHttpResponse(
            url     = url,
            status  = 200,
            body    = payloads[index],
            charset = None,
            headers = {"Content-Type": "image/png"},
        )

    tweets = [
        _tweet(f"https://pbs.twimg.com/media/img{index}.png") for index in range(len(payloads))
    ]
    monkeypatch.setattr(twitter, "fetch_public_bytes", fake_fetch)
    monkeypatch.setattr(
        twitter,
        "aiohttp_request_bounded",
        AsyncMock(
            return_value=bounded_json_response(_timeline_payload(tweets), url=twitter._TIMELINE_URL)
        ),
    )
    monkeypatch.setattr(
        twitter,
        "IMAGE_CACHE_LIMITS",
        FileCacheLimits(max_entries=2, max_bytes=2 * max(map(len, payloads)), ttl_seconds=60),
    )
    context.secrets["plugins"]["twitter"].update(proxy="", max_pages=1)
    context.http_session = object()

    assert f"新下载 {len(payloads)} 张" in await run_fetch(context)
    files = list((context.data_dir / "images").glob("*.png"))
    assert peak <= twitter.MAX_CONCURRENT_IMAGE_DOWNLOADS
    assert len(files) == 2
    assert sum(path.stat().st_size for path in files) <= twitter.IMAGE_CACHE_LIMITS.max_bytes


async def test_twitter_uses_get_and_rejects_wrong_json_mime():
    response = aiohttp_json_response({"data": {}}, media_type="text/plain")
    session = QueuedAiohttpSession(response)
    context = settings_context(
        http_session=session, secrets={"plugins": {"twitter": {"user_id": "123456789"}}}
    )

    with pytest.raises(twitter.TwitterFetchError):
        await twitter._fetch_timeline(context)

    (request,) = session.requests
    method, _, guarded_kwargs = request
    assert method == "GET"
    assert guarded_kwargs["allow_redirects"] is False
    assert guarded_kwargs["auto_decompress"] is False
