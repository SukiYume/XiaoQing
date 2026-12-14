"""URL 预览插件的元数据、网络边界、图片缓存与调度契约测试。"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

from core.sdk.message import PluginRequest
from core.shared.bounded_http import BoundedHttpResponse, SafeHttpError, UnsafeUrlError
from plugins.url_parser import main as url_parser
from tests.helpers.app_test_support import LoggedLines
from tests.helpers.assertions import CANARY, SENSITIVE_ERROR
from tests.helpers.http import image_bytes as _image_bytes


def _html_response(
    html: str | bytes, *, url: str = "https://example.com/page", charset: str | None = "utf-8"
) -> BoundedHttpResponse:
    body = html.encode("utf-8") if isinstance(html, str) else html
    return BoundedHttpResponse(
        url=url, status=200, body=body, charset=charset, headers={"Content-Type": "text/html"}
    )


def _image_response(payload: bytes, *, content_type: str = "image/png") -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url     = "https://example.com/assets/final",
        status  = 200,
        body    = payload,
        charset = None,
        headers = {"Content-Type": content_type},
    )


@pytest.fixture
def context(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        data_dir     = tmp_path,
        http_session = None,
        request_id   = "req-url-preview",
        secrets      = {"plugins": {"url_parser": {}}},
    )


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    page = AsyncMock(return_value=None)
    image = AsyncMock(return_value=None)

    async def validate(url: str):
        return urlsplit(url), ("93.184.216.34",)

    validator = AsyncMock(side_effect=validate)
    monkeypatch.setattr(url_parser, "fetch_public_html", page)
    monkeypatch.setattr(url_parser, "fetch_public_bytes", image)
    monkeypatch.setattr(url_parser, "validate_public_fetch_target", validator)
    return SimpleNamespace(page=page, image=image, validator=validator)


async def test_html_parser_uses_metadata_priority_and_real_text_bounds(context, network):
    html = f"""
    <html><head>
      <title>  Nested page title  </title>
      <meta name="description" content="{"d" * 150}">
      <meta property="og:description" content="lower priority">
      <meta name="twitter:description" content="lowest priority">
      <meta property="og:image" content=" /assets/cover.png ">
      <meta name="twitter:image" content="/fallback.png">
    </head></html>
    """
    network.page.return_value  = _html_response(html)
    network.image.return_value = _image_response(_image_bytes("PNG"))

    result = await url_parser.handle(PluginRequest(text="https://example.com/input"), context)

    title_line, description, *_ = result[0]["data"]["text"].splitlines()
    assert title_line == "🔗 Nested page title"
    assert len(description) == url_parser.MAX_DESC_LENGTH
    assert description.startswith("d") and description.endswith("...")
    assert network.validator.await_args.args[0] == "https://example.com/assets/cover.png"


@pytest.mark.parametrize(
    "encoding,charset", [("gbk", "gbk"), ("utf-8", "unknown-charset"), ("utf-8", None)]
)
async def test_preview_title_uses_declared_charset_or_utf8(context, network, encoding, charset):
    network.page.return_value = _html_response(
        "<title>中文</title>".encode(encoding), charset=charset
    )
    result = await url_parser.handle(PluginRequest(text="https://example.com/input"), context)
    assert "中文" in result[0]["data"]["text"]


async def test_relative_preview_image_is_cached_and_reused(context, network):
    page_url                  = "https://example.com/posts/1"
    image_url                 = "https://example.com/assets/cover.jpg"
    network.page.return_value = _html_response(
        '<title>With image</title><meta property="og:image" content="/assets/cover.jpg">',
        url=page_url,
    )
    payload = _image_bytes("PNG")
    network.image.return_value = _image_response(payload, content_type="image/jpeg")
    digest = hashlib.sha256(image_url.encode()).hexdigest()

    first = await url_parser.handle(PluginRequest(text="https://example.com/input"), context)
    second = await url_parser.handle(PluginRequest(text="https://example.com/input"), context)

    expected_name = f"{digest}.png"
    expected_path = context.data_dir / "url_previews" / expected_name
    assert expected_path.read_bytes() == payload
    assert first[1]["type"] == "image"
    assert first[1]["data"]["file"].startswith("file:")
    assert second[1] == first[1]
    assert network.validator.await_count == 2
    assert [call.args[0] for call in network.validator.await_args_list] == [image_url, image_url]
    network.image.assert_awaited_once()
    options = network.image.await_args.kwargs
    assert options["max_bytes"] == url_parser.MAX_IMAGE_BYTES
    assert options["allowed_content_type_prefixes"] == ("image/",)
    assert options["allowed_schemes"] == ("http", "https")


async def test_pages_without_metadata_return_no_preview(context, network):
    network.page.return_value = None
    assert await url_parser.handle(PluginRequest(text="https://example.com"), context) == []

    network.page.return_value = _html_response("<html><body>no metadata</body></html>")
    assert await url_parser.handle(PluginRequest(text="https://example.com"), context) == []


async def test_unsafe_or_failed_optional_image_keeps_text_preview(context, network):
    network.page.return_value = _html_response(
        '<title>Safe text</title><meta property="og:image" content="http://127.0.0.1/a.png">'
    )
    network.validator.side_effect = UnsafeUrlError("private image")
    result = await url_parser.handle(PluginRequest(text="https://example.com"), context)
    assert len(result) == 1 and result[0]["type"] == "text"
    network.image.assert_not_awaited()

    network.validator.side_effect  = None
    network.validator.return_value = (urlsplit("https://example.com/a.png"), ("93.184.216.34",))
    network.image.side_effect      = SafeHttpError("bad image")
    result = await url_parser.handle(PluginRequest(text="https://example.com"), context)
    assert len(result) == 1 and result[0]["type"] == "text"


@pytest.mark.parametrize(
    "url",
    [pytest.param("https://example.test/" + "x" * url_parser.MAX_INPUT_URL_LENGTH, id="overlong")],
)
async def test_invalid_input_url_is_rejected_before_network(context, network, url: object):
    assert await url_parser.handle(PluginRequest(text=url), context) == []
    network.page.assert_not_awaited()


async def test_largest_accepted_url_stays_within_message_budget(context, network):
    prefix                    = "https://example.com/"
    url                       = prefix + "x" * (url_parser.MAX_INPUT_URL_LENGTH - len(prefix))
    title                     = "t" * 300
    description               = "d" * 200
    network.page.return_value = _html_response(
        f'<title>{title}</title><meta name="description" content="{description}">'
    )

    result = await url_parser.handle(PluginRequest(text=url), context)

    assert len(result[0]["data"]["text"]) <= 3000


async def test_preview_concurrency_is_bounded(context, network, monkeypatch):
    active = 0
    peak   = 0

    async def slow_page(url: str, **_kwargs):
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return _html_response(f"<title>{url}</title>", url=url)

    network.page.side_effect = slow_page
    # 模块级信号量在争用时绑定当前事件循环，换一个新的以便测试可以重复运行。
    monkeypatch.setattr(url_parser, "_PREVIEW_SEMAPHORE", asyncio.Semaphore(2))
    results = await asyncio.gather(
        *(
            url_parser.handle(PluginRequest(text=f"https://example.com/{index}"), context)
            for index in range(6)
        )
    )
    assert all(result and result[0]["type"] == "text" for result in results)
    assert peak == 2


_FORBIDDEN = (CANARY, "Authorization", "Cookie", "user:password", "C:\\Users\\user", "/home/user")


async def test_url_parser_unexpected_error_is_redacted_even_without_a_reply(
    monkeypatch, tmp_path, logged_lines: LoggedLines
):
    request_id = "req-url-parser"
    context    = SimpleNamespace(
        request_id   = request_id,
        secrets      = {"plugins": {"url_parser": {"token": CANARY}}},
        data_dir     = tmp_path,
        http_session = object(),
    )
    monkeypatch.setattr(
        url_parser, "fetch_public_html", AsyncMock(side_effect=RuntimeError(SENSITIVE_ERROR))
    )

    response = await url_parser.handle(PluginRequest(text="https://example.test"), context)

    log_text = "\n".join(logged_lines.lines())
    assert response == []
    assert logged_lines.request_id_of("public_error") == request_id
    for forbidden in _FORBIDDEN:
        assert forbidden not in log_text
