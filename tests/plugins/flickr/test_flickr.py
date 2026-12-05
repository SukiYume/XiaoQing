"""Flickr 命令、会话、图片缓存与公开错误测试。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.bounded_http import BoundedHttpResponse
from core.message import PluginRequest
from plugins.flickr import main as flickr
from plugins.flickr.client import API_ENDPOINT
from tests.helpers.http import aiohttp_json_response
from tests.helpers.payloads import image_bytes
from tests.helpers.settings_snapshot import with_settings_reader

_OWNER_ID = "98765432@N01"


def _photo_item(number: int) -> dict[str, Any]:
    """Flickr 列表接口里的一张照片。"""

    return {
        "id"         : str(number),
        "owner"      : _OWNER_ID,
        "ownername"  : "Astro Photographer",
        "title"      : f"Night Sky {number}",
        "description": {"_content": f"Description {number}"},
        "license"    : "0",
        "datetaken"  : "2026-08-18 03:04:05",
        "tags"       : "night sky",
        "media"      : "photo",
        "url_c"      : f"https://live.staticflickr.com/66/{number}_abc_c.jpg",
    }


def _list_payload(count: int = 3, *, container: str = "photos") -> dict[str, Any]:
    return {
        "stat"   : "ok",
        container: {
            "page" : 1,
            "pages": 1,
            "total": count,
            "photo": [_photo_item(number) for number in range(1, count + 1)],
        },
    }


def _info_payload(number: int, *, license_id: str) -> dict[str, Any]:
    item = _photo_item(number)
    item.update(
        owner   = {"nsid": _OWNER_ID, "realname": "Astro Photographer"},
        title   = {"_content": item["title"]},
        license = license_id,
        tags    = {"tag": [{"raw": "night"}]},
    )
    return {"stat": "ok", "photo": item}


class _ApiSession:
    """Flickr REST 的 HTTP 会话替身：按请求参数里的 ``method`` 返回预置的 JSON。"""

    def __init__(self) -> None:
        self.routes: dict[str, Any] = {
            "flickr.interestingness.getList": _list_payload(),
            "flickr.photos.search"          : _list_payload(),
            "flickr.people.findByUsername"  : {"stat": "ok", "user": {"id": _OWNER_ID}},
            "flickr.urls.lookupUser"        : {"stat": "ok", "user": {"id": _OWNER_ID}},
            "flickr.people.getPublicPhotos" : _list_payload(),
            "flickr.photosets.getPhotos"    : _list_payload(container="photoset"),
            "flickr.photos.getInfo"         : _info_payload(9, license_id="4"),
        }
        self.calls: list[dict[str, Any]] = []

    def request(self, method: str, url: str, **kwargs: Any):
        assert (method, url) == ("GET", API_ENDPOINT)
        assert kwargs["allow_redirects"] is False
        assert kwargs["params"]["api_key"] == "test-api-key"
        params = dict(kwargs["params"])
        self.calls.append(params)
        payload = self.routes[params["method"]]
        if isinstance(payload, Exception):
            raise payload
        if callable(payload):
            payload = payload(params)
        return aiohttp_json_response(payload, url=url)

    def calls_to(self, method: str) -> list[dict[str, Any]]:
        return [params for params in self.calls if params["method"] == method]


@pytest.fixture
def context(tmp_path: Path) -> SimpleNamespace:
    return with_settings_reader(
        SimpleNamespace(
            data_dir     = tmp_path,
            config       = {},
            secrets      = {"plugins": {"flickr": {"api_key": "test-api-key"}}},
            http_session = None,
            state        = {},
            request_id   = "flickr-test-request",
        )
    )


@pytest.fixture
def api(context: SimpleNamespace) -> _ApiSession:
    session              = _ApiSession()
    context.http_session = session
    return session


@pytest.fixture(autouse=True)
def image_download(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """图片下载边界：``fetch_public_bytes`` 返回一张有效的小 PNG；真实的校验与缓存照常运行。"""

    data     = image_bytes("PNG")
    response = BoundedHttpResponse(
        url        = "https://live.staticflickr.com/66/1_abc_c.jpg",
        status     = 200,
        body       = data,
        charset    = None,
        headers    = {"Content-Type": "image/png"},
        media_type = "image/png",
        wire_bytes = len(data),
    )
    fetch = AsyncMock(return_value=response)
    monkeypatch.setattr(flickr, "fetch_public_bytes", fetch)
    return fetch


def _request(args: str, user: int = 123, group: int | None = 456) -> PluginRequest:
    event = {"user_id": user}
    if group is not None:
        event["group_id"] = group
    return PluginRequest(command="flickr", args=args, event=event)


def _reply_text(result: list[dict]) -> str:
    return "\n".join(
        segment.get("data", {}).get("text", "")
        for segment in result
        if segment.get("type") == "text"
    )


@pytest.mark.asyncio
async def test_help_is_compact_and_does_not_require_api_key(context: SimpleNamespace) -> None:
    context.secrets = {}

    result = await flickr.handle(_request("help"), context)

    message = _reply_text(result)
    assert "/flickr search" in message
    assert "/flickr more [1-5]" in message
    assert "license=any" in message


@pytest.mark.asyncio
async def test_search_defaults_to_all_licenses_and_parses_filters(
    context: SimpleNamespace,
    api: _ApiSession,
) -> None:
    await flickr.handle(
        _request("search Milky Way --tags night,sky --sort interesting --date 2026-08"),
        context,
    )

    (options,) = api.calls_to("flickr.photos.search")
    assert options["text"] == "Milky Way"
    assert options["tags"] == "night,sky"
    assert options["sort"] == "interestingness-desc"
    assert "license" not in options
    assert options["min_taken_date"] == "2026-08-01 00:00:00"
    assert options["max_taken_date"] == "2026-08-31 23:59:59"
    assert "is_commons" not in options


@pytest.mark.asyncio
async def test_cc_and_commons_filters_are_explicit(
    context: SimpleNamespace,
    api: _ApiSession,
) -> None:
    # 典藏结果可含一百条长说明。缺少图片 URL 时仍能从公共 CDN 取得首张有效照片。
    payload = _list_payload(100)
    photos  = payload["photos"]["photo"]
    for item in photos:
        item.pop("url_c")
        item.update(server="66", secret="abc", description={"_content": "月" * 500})
    photos.insert(0, dict(photos[0], id="bad/id", media="video"))
    api.routes["flickr.photos.search"] = payload
    result = await flickr.handle(_request("典藏 moon --license cc"), context)
    assert result[0]["type"] == "image" and "Night Sky 1" in _reply_text(result)

    (options,) = api.calls_to("flickr.photos.search")
    assert options["license"] == "1,2,3,4,5,6,9,10"
    assert options["is_commons"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("search", "请提供搜索关键词"),
        ("search moon --sort random", "--sort 可选"),
        ("search moon --license private", "--license 可选"),
        ("search moon --date 2026-02-30", "--date 需使用"),
        ("search moon --unknown value", "未知选项"),
        ("more 0", "1 到 5"),
        ("more 6", "1 到 5"),
        ("info one two", "用法"),
        ("unknown", "未知 Flickr 命令"),
    ],
)
async def test_invalid_inputs_return_actionable_errors(
    context: SimpleNamespace,
    api: _ApiSession,
    args: str,
    expected: str,
) -> None:
    result = await flickr.handle(_request(args), context)

    assert expected in _reply_text(result)
    assert api.calls == []


@pytest.mark.asyncio
async def test_user_and_album_commands_resolve_owner(
    context: SimpleNamespace,
    api: _ApiSession,
) -> None:
    await flickr.handle(_request("user Display Name"), context)
    assert [p["username"] for p in api.calls_to("flickr.people.findByUsername")] == ["Display Name"]
    assert [p["user_id"] for p in api.calls_to("flickr.people.getPublicPhotos")] == [_OWNER_ID]

    await flickr.handle(
        _request("album https://www.flickr.com/photos/example/albums/72100000000000000"),
        context,
    )
    assert [p["username"] for p in api.calls_to("flickr.people.findByUsername")] == [
        "Display Name",
        "example",
    ]
    (album_request,) = api.calls_to("flickr.photosets.getPhotos")
    assert album_request["user_id"] == _OWNER_ID
    assert album_request["photoset_id"] == "72100000000000000"


@pytest.mark.asyncio
async def test_browse_follows_pages_and_keeps_scope(context, api):
    method = "flickr.interestingness.getList"

    def listing(options):
        number = options["page"]
        return {
            "stat"  : "ok",
            "photos": {"page": number, "pages": 2, "total": 2, "photo": [_photo_item(number)]},
        }

    api.routes[method] = listing
    first              = await flickr.handle(_request(""), context)
    assert [part["type"] for part in first] == ["image", "text"]
    assert "Night Sky 1" in _reply_text(first) and "All Rights Reserved" in _reply_text(first)
    for request in (_request("more", group=999), _request("more", user=777)):
        assert "当前没有可继续" in _reply_text(await flickr.handle(request, context))
    second = _reply_text(await flickr.handle(_request("more"), context))
    assert "Night Sky 2" in second and "Night Sky 1" not in second
    assert "已经浏览完" in _reply_text(await flickr.handle(_request("more"), context))
    assert [call["page"] for call in api.calls_to(method)] == [1, 2]


@pytest.mark.asyncio
async def test_info_uses_current_or_explicit_photo(
    context: SimpleNamespace,
    api: _ApiSession,
) -> None:
    await flickr.handle(_request(""), context)

    current = await flickr.handle(_request("info"), context)
    assert "Description 1" in _reply_text(current)
    assert api.calls_to("flickr.photos.getInfo") == []

    for reference in (
        "123456789",
        "https://www.flickr.com/photos/example/123456789/",
        "https://flic.kr/p/2",
    ):
        explicit = await flickr.handle(_request(f"info {reference}"), context)
        assert "CC BY 2.0" in _reply_text(explicit)
    assert [p["photo_id"] for p in api.calls_to("flickr.photos.getInfo")] == [
        "123456789",
        "123456789",
        "1",
    ]


@pytest.mark.asyncio
async def test_configuration_and_api_errors_have_stable_messages(
    context: SimpleNamespace,
    api: _ApiSession,
) -> None:
    context.secrets = {}
    missing         = await flickr.handle(_request(""), context)
    assert "Flickr API Key 未配置" in _reply_text(missing)

    context.secrets = {"plugins": {"flickr": {"api_key": "test-api-key"}}}
    api.routes["flickr.interestingness.getList"] = {
        "stat"   : "fail",
        "code"   : 100,
        "message": "private upstream test-api-key",
    }
    invalid = await flickr.handle(_request(""), context)
    assert "API Key 无效" in _reply_text(invalid) and "test-api-key" not in _reply_text(invalid)

    api.routes["flickr.interestingness.getList"] = {"stat": "fail", "code": 105}
    unavailable                                  = await flickr.handle(_request(""), context)
    assert "暂时不可用" in _reply_text(unavailable)


@pytest.mark.asyncio
async def test_image_cache_uses_only_the_public_cdn(context, api, image_download):
    first = await flickr.handle(_request(""), context)
    assert first == await flickr.handle(_request(""), context)
    (cached,) = (context.data_dir / "images").glob("*.png")
    assert cached.read_bytes() == image_bytes("PNG") and image_download.await_count == 1
    (url,) = image_download.await_args.args
    options = image_download.await_args.kwargs
    assert url == "https://live.staticflickr.com/66/1_abc_c.jpg"
    assert options["allowed_hosts"] == {"live.staticflickr.com"}
    assert options["max_bytes"] == flickr._IMAGE_LIMITS.max_bytes
    assert "test-api-key" not in repr(image_download.await_args)
    assert {"auth", "cookies", "params", "session"}.isdisjoint(options)


@pytest.mark.asyncio
async def test_rejected_media_keeps_attribution_and_link(context, api, image_download):
    from dataclasses import replace

    image_download.return_value = replace(image_download.return_value, media_type="image/jpeg")
    result = await flickr.handle(_request(""), context)
    assert [part["type"] for part in result] == ["text"]
    message = _reply_text(result)
    assert "图片下载暂时失败" in message and "Astro Photographer" in message
    assert f"https://www.flickr.com/photos/{_OWNER_ID}/1/" in message
    assert not list((context.data_dir / "images").glob("*.png"))


@pytest.mark.asyncio
async def test_flickr_empty_queries_do_not_accumulate_locks(context: SimpleNamespace) -> None:
    for user in range(1, 1100):
        await flickr.handle(_request("more", user=user, group=None), context)
    runtime = context.state["flickr_runtime"]
    assert not runtime["sessions"]
    assert len(runtime["locks"]) <= 1
