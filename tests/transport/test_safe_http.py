# 验证不可信 URL 的地址解析、重定向和内网访问限制。
from __future__ import annotations

import asyncio
import socket

import aiohttp
import pytest

from core import bounded_http


def test_split_https_url_on_hosts_accepts_only_plain_https_on_listed_hosts() -> None:
    hosts = frozenset({"img.example"})

    accepted = bounded_http.split_https_url_on_hosts("https://IMG.example.:443/a.jpg?x=1", hosts)
    assert accepted is not None
    assert (accepted.path, accepted.query) == ("/a.jpg", "x=1")
    for rejected in (
        "http://img.example/a.jpg",
        "https://img.example.evil.test/a.jpg",
        "https://user@img.example/a.jpg",
        "https://user:pw@img.example/a.jpg",
        "https://img.example:8443/a.jpg",
        "https://img.example:bad/a.jpg",
        "//img.example/a.jpg",
        "",
    ):
        assert bounded_http.split_https_url_on_hosts(rejected, hosts) is None, rejected


@pytest.mark.parametrize(
    "proxy",
    [
        "ftp://user:hunter2@proxy.example",
        "http://user:hunter2@proxy.example:bad",
        "http://user:hunter2@proxy.example:70000",
        "http://user:hunter2@proxy.example/path",
        "http://user:hunter2@proxy.example\x00",
    ],
)
def test_validated_proxy_url_errors_never_expose_the_credentials(proxy: str) -> None:
    with pytest.raises(ValueError) as caught:
        bounded_http.validated_proxy_url(proxy)

    error = caught.value
    assert "hunter2" not in str(error)
    assert error.__cause__ is None
    assert error.__suppress_context__ or error.__context__ is None


class _FakeDns:
    """DNS 边界：替换运行中事件循环的 `getaddrinfo`，产品的地址校验照常运行。

    没有单独指定的主机名都解析到 `default`（默认是一个公网地址）。
    """

    def __init__(
        self,
        monkeypatch,
        answers: dict[str, list[str]] | None = None,
        *,
        default: tuple[str, ...] = ("8.8.8.8",),
        delay: float             = 0.0,
        block: bool              = False,
    ) -> None:
        self.answers            = dict(answers or {})
        self.default            = default
        self.delay              = delay
        self.block              = block
        self.lookups: list[str] = []
        self.cancelled          = False
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", self._getaddrinfo)

    async def _getaddrinfo(self, host, _port, *, type, family):
        self.lookups.append(host)
        if self.block:
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        if self.delay:
            await asyncio.sleep(self.delay)
        addresses = self.answers.get(host, self.default)
        return [
            (socket.AF_INET6 if ":" in address else socket.AF_INET, type, 0, "", (address, 0))
            for address in addresses
        ]


class _Content:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks

    async def iter_chunked(self, _size):
        for chunk in self._chunks:
            yield chunk


class _Response:
    def __init__(self, status: int, *, headers=None, chunks=None) -> None:
        self.status         = status
        self.headers        = {"Content-Type": "text/html"} if headers is None else headers
        self.content        = _Content(chunks or [])
        self.content_length = sum(len(chunk) for chunk in (chunks or []))
        self.charset        = "utf-8"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _Session:
    def __init__(self, responses, requested_urls) -> None:
        self._responses      = responses
        self._requested_urls = requested_urls

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def get(self, url, **kwargs):
        assert kwargs["allow_redirects"] is False
        self._requested_urls.append(url)
        return self._responses.pop(0)


def _mock_session(monkeypatch, responses, requested_urls):
    monkeypatch.setattr(aiohttp, "ClientSession", lambda **_: _Session(responses, requested_urls))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "content_range,body,valid",
    [
        ("bytes 10-12/13", b"abc", True),
        ("bytes 10-15/20", b"abcdef", True),
        ("bytes 9-11/13", b"abc", False),
        ("bytes 10-11/13", b"abc", False),
        ("bytes 10-15/*", b"abcdef", False),
        ("bytes 10-12/11", b"abc", False),
    ],
)
async def test_bounded_byte_ranges_validate_position_size_and_total(
    monkeypatch, content_range, body, valid
):
    responses = [
        _Response(
            206,
            headers = {"Content-Type": "video/mp4", "Content-Range": content_range},
            chunks  = [body],
        )
    ]
    requested = []
    _FakeDns(monkeypatch)
    _mock_session(monkeypatch, responses, requested)
    request = bounded_http.fetch_public_bytes(
        "https://example.com/video",
        byte_range                    = (10, 15),
        max_bytes                     = 6,
        allowed_content_type_prefixes = ("video/",),
    )
    if valid:
        response = await request
        assert response.body == body and response.status == 206
    else:
        with pytest.raises(bounded_http.SafeHttpError, match="byte range"):
            await request


@pytest.mark.asyncio
async def test_byte_range_refuses_full_download_and_invalid_budget(monkeypatch):
    responses = [_Response(200, headers={"Content-Type": "video/mp4"}, chunks=[b"abcdef"])]
    _FakeDns(monkeypatch)
    _mock_session(monkeypatch, responses, [])
    assert (
        await bounded_http.fetch_public_bytes(
            "https://example.com/video", byte_range=(0, 2), max_bytes=3
        )
        is None
    )
    for span in ((-1, 0), (2, 1), (0, 4), (False, 1)):
        with pytest.raises(ValueError):
            await bounded_http.fetch_public_bytes(
                "https://example.com/video", byte_range=span, max_bytes=3
            )


def test_rejects_noncanonical_and_private_url_literals():
    for url in (
        "http://2130706433/",
        "http://0x7f000001/",
        "http://0177.0.0.1/",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://example.com:8080/",
    ):
        with pytest.raises(bounded_http.UnsafeUrlError):
            bounded_http.validate_public_url(url)

    assert bounded_http.validate_public_url("https://example.com/path").hostname == "example.com"


@pytest.mark.asyncio
async def test_rejects_dns_result_when_any_address_is_not_public(monkeypatch):
    _FakeDns(monkeypatch, default=("8.8.8.8", "127.0.0.1"))
    with pytest.raises(bounded_http.UnsafeUrlError, match="non-public DNS"):
        await bounded_http.resolve_public_host("rebind.example", 443)


@pytest.mark.asyncio
async def test_public_fetch_pins_each_hop_to_its_validated_dns_answers(monkeypatch):
    answers        = {"source.example": ["8.8.8.8"], "cdn.example": ["1.1.1.1"]}
    dns            = _FakeDns(monkeypatch, answers)
    connectors     = []
    real_connector = aiohttp.TCPConnector

    def connect(**kwargs):
        connectors.append(kwargs["resolver"])
        return real_connector(**kwargs)

    monkeypatch.setattr(aiohttp, "TCPConnector", connect)
    requests = []
    _mock_session(
        monkeypatch,
        [
            _Response(302, headers={"Location": "https://cdn.example/final"}),
            _Response(200, chunks=[b"<html/>"]),
        ],
        requests,
    )
    await bounded_http.fetch_public_html("https://source.example/start")
    assert requests == ["https://source.example/start", "https://cdn.example/final"]
    assert dns.lookups == list(answers)
    for (host, validated), resolver in zip(answers.items(), connectors, strict=True):
        dns.answers[host] = ["9.9.9.9"]
        assert [row["host"] for row in await resolver.resolve(host, 443)] == validated
        with pytest.raises(OSError):
            await resolver.resolve("other.example", 443)


@pytest.mark.asyncio
async def test_each_redirect_target_is_validated_before_a_connection(monkeypatch):
    responses = [
        _Response(302, headers={"Location": "https://127.0.0.1/internal"}),
    ]
    requested_urls: list[str] = []

    _FakeDns(monkeypatch)
    _mock_session(monkeypatch, responses, requested_urls)

    with pytest.raises(bounded_http.UnsafeUrlError, match="non-public IP address"):
        await bounded_http.fetch_public_html("https://example.com/redirect")
    assert requested_urls == ["https://example.com/redirect"]


@pytest.mark.asyncio
async def test_fake_dns_opt_in_does_not_follow_cross_host_redirect(monkeypatch):
    responses = [
        _Response(302, headers={"Location": "https://cdn.nasa.gov/apod.html"}),
        _Response(200, chunks=[b"<html/>\n"]),
    ]
    requested_urls: list[str] = []

    # 起始主机解析到透明代理的假 DNS 地址，跳转目标解析到公网地址。
    dns = _FakeDns(monkeypatch, {"apod.nasa.gov": ["198.18.0.68"]})
    _mock_session(monkeypatch, responses, requested_urls)
    fetch_kwargs = {
        "allowed_hosts"                   : {"apod.nasa.gov", "cdn.nasa.gov"},
        "allow_transparent_proxy_fake_dns": True,
    }

    response = await bounded_http.fetch_public_html(
        "https://apod.nasa.gov/apod/astropix.html", **fetch_kwargs
    )

    assert response is not None
    assert dns.lookups == ["apod.nasa.gov", "cdn.nasa.gov"]
    assert requested_urls == [
        "https://apod.nasa.gov/apod/astropix.html",
        "https://cdn.nasa.gov/apod.html",
    ]

    # 假 DNS 的许可只属于起始主机：跳转到别的主机后，它解析到假 DNS 地址就被拒。
    dns.answers["cdn.nasa.gov"] = ["198.18.0.68"]
    responses[:]                = [
        _Response(302, headers={"Location": "https://cdn.nasa.gov/apod.html"}),
        _Response(200, chunks=[b"<html/>\n"]),
    ]
    requested_urls.clear()
    with pytest.raises(bounded_http.UnsafeUrlError, match="non-public DNS"):
        await bounded_http.fetch_public_html(
            "https://apod.nasa.gov/apod/astropix.html", **fetch_kwargs
        )
    assert requested_urls == ["https://apod.nasa.gov/apod/astropix.html"]


@pytest.mark.asyncio
async def test_fake_dns_opt_in_rejects_same_host_https_downgrade(monkeypatch):
    responses = [_Response(302, headers={"Location": "http://apod.nasa.gov/plain"})]
    requested_urls: list[str] = []

    _FakeDns(monkeypatch, {"apod.nasa.gov": ["198.18.0.68"]})
    _mock_session(monkeypatch, responses, requested_urls)

    with pytest.raises(bounded_http.UnsafeUrlError, match="HTTPS"):
        await bounded_http.fetch_public_html(
            "https://apod.nasa.gov/apod/astropix.html",
            allowed_hosts                    = {"apod.nasa.gov"},
            allow_transparent_proxy_fake_dns = True,
        )
    assert requested_urls == ["https://apod.nasa.gov/apod/astropix.html"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fetcher",
    [bounded_http.fetch_public_html, bounded_http.fetch_public_bytes],
)
async def test_fake_dns_opt_in_requires_an_explicit_host_allowlist(fetcher):
    with pytest.raises(ValueError, match="explicit host allowlist"):
        await fetcher(
            "https://apod.nasa.gov/apod/astropix.html",
            allow_transparent_proxy_fake_dns=True,
        )


@pytest.mark.parametrize(
    "redirect_target",
    [
        "http://127.0.0.1/image.png",
        "http://10.0.0.1/image.png",
        "http://172.16.0.1/image.png",
        "http://192.168.1.1/image.png",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/image.png",
        "http://[fd00::1]/image.png",
        "http://[fe80::1]/image.png",
    ],
)
@pytest.mark.asyncio
async def test_binary_fetch_rejects_private_redirect_before_next_request(
    monkeypatch,
    redirect_target,
):
    responses = [_Response(302, headers={"Location": redirect_target})]
    requested_urls: list[str] = []

    _FakeDns(monkeypatch)
    _mock_session(monkeypatch, responses, requested_urls)

    with pytest.raises(bounded_http.UnsafeUrlError):
        await bounded_http.fetch_public_bytes("https://pbs.twimg.com/start")
    assert requested_urls == ["https://pbs.twimg.com/start"]


@pytest.mark.asyncio
async def test_binary_fetch_allows_only_declared_redirect_hosts(monkeypatch):
    responses = [
        _Response(302, headers={"Location": "https://ton.twitter.com/final.png"}),
        _Response(200, headers={"Content-Type": "image/png"}, chunks=[b"png"]),
    ]
    requested_urls: list[str] = []

    _FakeDns(monkeypatch)
    _mock_session(monkeypatch, responses, requested_urls)

    response = await bounded_http.fetch_public_bytes(
        "https://pbs.twimg.com/start",
        allowed_hosts   = {"pbs.twimg.com", "ton.twitter.com"},
        allowed_schemes = {"https"},
    )

    assert response is not None and response.body == b"png"
    assert requested_urls == [
        "https://pbs.twimg.com/start",
        "https://ton.twitter.com/final.png",
    ]


@pytest.mark.asyncio
async def test_binary_fetch_enforces_mime_encoding_and_actual_byte_limit(monkeypatch):
    requested_urls: list[str] = []

    _FakeDns(monkeypatch)

    responses = [_Response(200, headers={"Content-Type": "text/plain"}, chunks=[b"x"])]
    _mock_session(monkeypatch, responses, requested_urls)
    with pytest.raises(bounded_http.SafeHttpError, match="content type"):
        await bounded_http.fetch_public_bytes("https://example.com/image")

    encoded = _Response(
        200,
        headers = {"Content-Type": "image/png", "Content-Encoding": "gzip"},
        chunks  = [b"compressed"],
    )
    responses.append(encoded)
    with pytest.raises(bounded_http.SafeHttpError, match="encoded binary"):
        await bounded_http.fetch_public_bytes("https://example.com/image")

    oversized = _Response(200, headers={"Content-Type": "image/png"}, chunks=[b"1234"])
    oversized.content_length = 1
    responses.append(oversized)
    with pytest.raises(bounded_http.SafeHttpError, match="too large"):
        await bounded_http.fetch_public_bytes("https://example.com/image", max_bytes=3)


@pytest.mark.asyncio
async def test_binary_fetch_exact_mime_rejects_spoof_before_body_read(monkeypatch):
    class NeverReadContent:
        def iter_chunked(self, _size):
            raise AssertionError("invalid exact MIME body must not be read")

    response = _Response(200, headers={"Content-Type": "image/jpeg-malformed"})
    response.content          = NeverReadContent()
    requested_urls: list[str] = []

    _FakeDns(monkeypatch)
    _mock_session(monkeypatch, [response], requested_urls)

    with pytest.raises(bounded_http.SafeHttpError, match="content type"):
        await bounded_http.fetch_public_bytes(
            "https://example.com/image",
            allowed_content_types={"image/jpeg"},
        )
    assert requested_urls == ["https://example.com/image"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fetcher_name", ["fetch_public_html", "fetch_public_bytes"])
async def test_total_timeout_covers_dns_validation(monkeypatch, fetcher_name):
    dns = _FakeDns(monkeypatch, block=True)
    fetcher = getattr(bounded_http, fetcher_name)

    with pytest.raises(asyncio.TimeoutError):
        await fetcher("https://example.com/resource", timeout_seconds=0.01)

    assert dns.cancelled is True


@pytest.mark.asyncio
async def test_redirects_share_one_total_deadline(monkeypatch):
    responses = [
        _Response(302, headers={"Location": "/next"}),
        _Response(200, chunks=[b"<html/>"]),
    ]
    requested_urls: list[str] = []

    dns = _FakeDns(monkeypatch, delay=0.12)
    _mock_session(monkeypatch, responses, requested_urls)

    with pytest.raises(asyncio.TimeoutError):
        await bounded_http.fetch_public_html(
            "https://example.com/start",
            timeout_seconds=0.2,
        )

    assert len(dns.lookups) == 2
    assert requested_urls == ["https://example.com/start"]


@pytest.mark.asyncio
async def test_cross_origin_redirect_strips_caller_secrets(monkeypatch):
    responses = [
        _Response(302, headers={"Location": "https://cdn.example.com/final"}),
        _Response(200, headers={"Content-Type": "text/html"}, chunks=[b"<html/>"]),
    ]
    requested_urls   : list[str]            = []
    requested_headers: list[dict[str, str]] = []

    _FakeDns(monkeypatch, default=("93.184.216.34",))

    class CapturingSession(_Session):
        def get(self, url, **kwargs):
            requested_headers.append(dict(kwargs["headers"]))
            return super().get(url, **kwargs)

    monkeypatch.setattr(
        aiohttp,
        "ClientSession",
        lambda **_: CapturingSession(responses, requested_urls),
    )

    result = await bounded_http.fetch_public_html(
        "https://example.com/start",
        headers={
            "Author" + "ization": "Bearer cross-origin-canary",
            "Coo" + "kie"       : "session=cross-origin-canary",
            "X-API-Key"         : "cross-origin-canary",
            "User-Agent"        : "safe-agent",
            "Accept"            : "text/html",
            "Referer"           : "https://example.com/",
        },
        allowed_hosts={"example.com", ".cdn.example.com"},
    )

    assert result is not None and result.body == b"<html/>"
    assert requested_headers[0]["Authorization"] == "Bearer cross-origin-canary"
    assert requested_headers[1] == {
        "User-Agent"     : "safe-agent",
        "Accept"         : "text/html",
        "Referer"        : "https://example.com/",
        "Accept-Encoding": "gzip, deflate",
    }
