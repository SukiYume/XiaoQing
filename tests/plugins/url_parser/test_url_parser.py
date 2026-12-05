"""URL 预览插件的元数据、网络边界、图片缓存与调度契约测试。"""

from __future__ import annotations

import asyncio
import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

import tests.helpers.app_test_support as _fixture_support
from core.atomic_store import BoundedFileCache
from core.bounded_http import BoundedHttpResponse, SafeHttpError, UnsafeUrlError
from core.message import PluginRequest
from plugins.url_parser import main as url_parser
from tests.helpers.app_test_support import LoggedLines
from tests.helpers.payloads import image_bytes as _image_bytes


def _html_response(
    html: str | bytes,
    *,
    url: str            = "https://example.com/page",
    charset: str | None = "utf-8",
) -> BoundedHttpResponse:
    body = html.encode("utf-8") if isinstance(html, str) else html
    return BoundedHttpResponse(
        url     = url,
        status  = 200,
        body    = body,
        charset = charset,
        headers = {"Content-Type": "text/html"},
    )


def _image_response(
    payload: bytes,
    *,
    content_type: str = "image/png",
) -> BoundedHttpResponse:
    return BoundedHttpResponse(
        url     = "https://example.com/assets/final",
        status  = 200,
        body    = payload,
        charset = None,
        headers = {"Content-Type": content_type},
    )


def _png_larger_than(limit: int) -> bytes:
    """一个能正常解码、字节数超过 ``limit`` 的 PNG（靠多个文本块撑大）。"""

    from PIL import Image, PngImagePlugin

    info  = PngImagePlugin.PngInfo()
    total = 0
    index = 0
    while total <= limit:
        info.add_text(f"padding{index}", "a" * 900_000)
        total += 900_000
        index += 1
    output = io.BytesIO()
    Image.new("RGB", (2, 2), (1, 2, 3)).save(output, format="PNG", pnginfo=info)
    return output.getvalue()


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


def test_html_parser_uses_metadata_priority_and_real_text_bounds() -> None:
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

    title, description, image_reference = url_parser._parse_preview_html(html)

    assert title == "Nested page title"
    assert len(description) == url_parser.MAX_DESC_LENGTH
    assert description.endswith("...")
    assert image_reference == "/assets/cover.png"


def test_html_decoder_uses_declared_charset_and_utf8_fallback() -> None:
    assert url_parser._decode_html("中文".encode("gbk"), "gbk") == "中文"
    assert url_parser._decode_html(b"<title>ok</title>", "unknown-charset") == ("<title>ok</title>")
    assert "�" in url_parser._decode_html(b"\xff", None)


def test_cached_preview_rejects_mismatched_and_oversized_files(
    context: SimpleNamespace,
) -> None:
    cache = BoundedFileCache(context.data_dir / "url_previews", url_parser.PREVIEW_CACHE_LIMITS)
    cache.directory.mkdir()
    mismatched = cache.directory / "mismatch.jpg"
    mismatched.write_bytes(_image_bytes("PNG"))
    assert url_parser._validated_cached_preview(cache, (mismatched.name,)) is None
    assert not mismatched.exists()

    oversized = cache.directory / "oversized.png"
    oversized.write_bytes(_png_larger_than(url_parser.MAX_IMAGE_BYTES))
    assert url_parser._validated_cached_preview(cache, (oversized.name,)) is None
    assert not oversized.exists()


@pytest.mark.asyncio
async def test_relative_preview_image_is_validated_cached_and_reused(
    context: SimpleNamespace,
    network: SimpleNamespace,
) -> None:
    page_url                  = "https://example.com/posts/1"
    image_url                 = "https://example.com/assets/cover.jpg"
    network.page.return_value = _html_response(
        '<title>With image</title><meta property="og:image" content="/assets/cover.jpg">',
        url=page_url,
    )
    payload = _image_bytes("PNG")
    network.image.return_value = _image_response(payload, content_type="image/jpeg")
    digest    = hashlib.sha256(image_url.encode()).hexdigest()
    cache_dir = context.data_dir / "url_previews"
    cache_dir.mkdir()
    stale_path = cache_dir / f"{digest}.jpg"
    stale_path.write_bytes(b"invalid cached image")

    first = await url_parser.handle(
        PluginRequest(text="https://example.com/input", event={}), context
    )
    second = await url_parser.handle(
        PluginRequest(text="https://example.com/input", event={}), context
    )

    expected_name = f"{digest}.png"
    expected_path = context.data_dir / "url_previews" / expected_name
    assert expected_path.read_bytes() == payload
    assert not stale_path.exists()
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


@pytest.mark.asyncio
async def test_empty_and_oversized_pages_return_no_preview(
    context: SimpleNamespace,
    network: SimpleNamespace,
) -> None:
    network.page.return_value = None
    assert (
        await url_parser.handle(PluginRequest(text="https://example.com", event={}), context) == []
    )

    network.page.return_value = _html_response("<html><body>no metadata</body></html>")
    assert (
        await url_parser.handle(PluginRequest(text="https://example.com", event={}), context) == []
    )

    network.page.return_value = _html_response(
        "<title>Valid preview</title>" + " " * url_parser.MAX_HTML_BYTES
    )
    assert (
        await url_parser.handle(PluginRequest(text="https://example.com", event={}), context) == []
    )


@pytest.mark.asyncio
async def test_unsafe_or_failed_optional_image_keeps_text_preview(
    context: SimpleNamespace,
    network: SimpleNamespace,
) -> None:
    network.page.return_value = _html_response(
        '<title>Safe text</title><meta property="og:image" content="http://127.0.0.1/a.png">'
    )
    network.validator.side_effect = UnsafeUrlError("private image")
    result = await url_parser.handle(PluginRequest(text="https://example.com", event={}), context)
    assert len(result) == 1 and result[0]["type"] == "text"
    network.image.assert_not_awaited()

    network.validator.side_effect  = None
    network.validator.return_value = (urlsplit("https://example.com/a.png"), ("93.184.216.34",))
    network.image.side_effect      = SafeHttpError("bad image")
    result = await url_parser.handle(PluginRequest(text="https://example.com", event={}), context)
    assert len(result) == 1 and result[0]["type"] == "text"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [pytest.param("https://example.test/" + "x" * url_parser.MAX_INPUT_URL_LENGTH, id="overlong")],
)
async def test_invalid_input_url_is_rejected_before_network(
    context: SimpleNamespace,
    network: SimpleNamespace,
    url: object,
) -> None:
    assert await url_parser.handle(PluginRequest(text=url, event={}), context) == []
    network.page.assert_not_awaited()


@pytest.mark.asyncio
async def test_largest_accepted_url_stays_within_message_budget(
    context: SimpleNamespace,
    network: SimpleNamespace,
) -> None:
    prefix                    = "https://example.com/"
    url                       = prefix + "x" * (url_parser.MAX_INPUT_URL_LENGTH - len(prefix))
    title                     = "t" * 300
    description               = "d" * 200
    network.page.return_value = _html_response(
        f'<title>{title}</title><meta name="description" content="{description}">'
    )

    result = await url_parser.handle(PluginRequest(text=url, event={}), context)

    assert len(result[0]["data"]["text"]) <= 3000


@pytest.mark.asyncio
async def test_preview_concurrency_is_bounded(
    context: SimpleNamespace,
    network: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
    monkeypatch.setattr(url_parser, "_PREVIEW_SEMAPHORE", asyncio.Semaphore(2))
    results = await asyncio.gather(
        *(
            url_parser.handle(PluginRequest(text=f"https://example.com/{index}", event={}), context)
            for index in range(6)
        )
    )
    assert all(result and result[0]["type"] == "text" for result in results)
    assert peak == 2


restore_logging = _fixture_support.restore_logging


logged_lines = _fixture_support.logged_lines


CANARY = "SECRET_CANARY"


SENSITIVE_ERROR = (
    f"用户原话 {CANARY} "
    f"Authorization: Bearer {CANARY} token={CANARY} Cookie: session={CANARY} "
    f'{{"api_key": "{CANARY}"}} '
    f"https://user:password@example.test/api?token={CANARY} "
    rf"C:\Users\user\{CANARY}.txt /home/user/{CANARY}"
)


_FORBIDDEN = (CANARY, "Authorization", "Cookie", "user:password", "C:\\Users\\user", "/home/user")


@pytest.mark.asyncio
async def test_url_parser_unexpected_error_is_redacted_even_without_a_reply(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    logged_lines: LoggedLines,
) -> None:
    request_id = "req-url-parser"
    context    = SimpleNamespace(
        request_id   = request_id,
        secrets      = {"plugins": {"url_parser": {"token": CANARY}}},
        data_dir     = tmp_path,
        http_session = object(),
    )
    monkeypatch.setattr(
        url_parser,
        "fetch_public_html",
        AsyncMock(side_effect=RuntimeError(SENSITIVE_ERROR)),
    )

    response = await url_parser.handle(
        PluginRequest(text="https://example.test", event={}), context
    )

    log_text = "\n".join(logged_lines.lines())
    assert response == []
    assert logged_lines.request_id_of("public_error") == request_id
    for forbidden in _FORBIDDEN:
        assert forbidden not in log_text
