"""Small, fail-closed HTTP client for untrusted URLs.

Plugins must use this module when a chat message controls the request target.
It validates every DNS result before connecting and pins the validated address
in an aiohttp resolver, which prevents a hostname from being rebound between
validation and the TCP connection.

这里处理的是聊天内容可控的 URL：每一跳都重新校验 URL 与全部 DNS 结果，再把已验证
地址固定到本次连接。外层总超时覆盖 DNS、重定向和正文读取，跨源重定向只继承明确
允许的无凭据请求头；任何一步无法证明目标仍是公网地址时都必须拒绝请求。
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import math
import re
import socket
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from typing import ParamSpec, TypeVar, cast
from urllib.parse import SplitResult, urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult

from core.bounded_http import (
    HTML_MIME_POLICY,
    BodyLimits,
    BoundedHttpError,
    read_aiohttp_response,
)
from core.plugin_base import has_control_characters

ALLOWED_SCHEMES         = {"http", "https"}
DEFAULT_PORTS           = {"http": 80, "https": 443}
MAX_REDIRECTS           = 3
MAX_RESPONSE_BYTES      = 2 * 1024 * 1024
MAX_DECOMPRESSION_RATIO = 20
MAX_COMPRESSED_BYTES    = 2 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 10
_P                      = ParamSpec("_P")
_R                      = TypeVar("_R")
# Referer 不是凭据，浏览器跨源重定向时也会带上；B站 媒体 CDN 把 Range 请求 302 到边缘节点后，
# 边缘节点没有 Referer 就返回 403。
_CROSS_ORIGIN_HEADER_ALLOWLIST = frozenset(
    {"accept", "accept-encoding", "accept-language", "range", "referer", "user-agent"}
)
_TRANSPARENT_PROXY_FAKE_DNS_NETWORKS = (
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("fdfe:dcba:9876::/48"),
)

MAX_PROXY_URL_CHARS = 2_048
# 抓取普通网页时冒充桌面 Chrome 的 User-Agent，供各插件共用；明确要求客户端自报身份的
# 站点（例如维基）不用它。
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/136.0.0.0 Safari/537.36"
)


class UnsafeUrlError(ValueError):
    """Raised when a URL is not an allowed public Internet target."""


class SafeHttpError(RuntimeError):
    """Raised when a remote response exceeds the safe client limits."""


def validated_proxy_url(value: object, *, allow_path: bool = False) -> str:
    """Return ``value`` unchanged when it is a well-formed HTTP(S) proxy URL.

    The value must be a non-empty string of at most ``MAX_PROXY_URL_CHARS`` without
    surrounding whitespace or C0/DEL controls, with an ``http``/``https`` scheme, a
    host, no query or fragment, and a port in 1-65535. Credentials are allowed. The
    path must be empty or ``/`` unless ``allow_path`` is set. The value is never
    trimmed: callers that tolerate padding ``strip`` it before calling.

    Raises ``ValueError`` with a fixed message. The proxy URL can carry a password,
    so neither the message nor the exception chain contains any part of it.
    """

    invalid = ValueError("proxy URL is invalid")
    if (
        not isinstance(value, str)
        or not value
        or len(value) > MAX_PROXY_URL_CHARS
        or value != value.strip()
        or has_control_characters(value)
    ):
        raise invalid
    try:
        parsed = urlsplit(value)
        port   = parsed.port
    except ValueError:
        raise invalid from None
    if (
        parsed.scheme.casefold() not in ALLOWED_SCHEMES
        or not parsed.hostname
        or (not allow_path and parsed.path not in {"", "/"})
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65_535)
    ):
        raise invalid
    return value


@dataclass(frozen=True)
class SafeHttpResponse:
    """The bounded, decoded body returned by :func:`fetch_public_html`."""

    url    : str
    status : int
    body   : bytes
    charset: str | None
    headers: Mapping[str, str]


_ResponseReader = Callable[
    [aiohttp.ClientResponse, str],
    Awaitable[SafeHttpResponse | None],
]


def _is_public_ip(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return False


def _is_transparent_proxy_fake_ip(address: str) -> bool:
    """识别 Clash 等透明代理默认使用的保留地址段。"""

    try:
        resolved = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(resolved in network for network in _TRANSPARENT_PROXY_FAKE_DNS_NETWORKS)


def _looks_like_noncanonical_ipv4(host: str) -> bool:
    """Reject integer, octal and hexadecimal IPv4 spellings before DNS.

    Different resolvers disagree on forms such as ``2130706433`` and
    ``0x7f000001``. A resolver can interpret these hostnames as loopback addresses
    after text validation. IPv4 input therefore requires canonical dotted-decimal
    notation.
    """

    if re.fullmatch(r"(?:0x[0-9a-f]+|\d+)", host, flags=re.IGNORECASE):
        return True
    if "." not in host:
        return False
    parts = host.split(".")
    if len(parts) != 4:
        return False
    if all(re.fullmatch(r"(?:0x[0-9a-f]+|\d+)", part, flags=re.IGNORECASE) for part in parts):
        try:
            canonical = str(ipaddress.IPv4Address(host))
        except ipaddress.AddressValueError:
            return True
        return canonical != host
    return False


def split_https_url_on_hosts(url: str, hosts: Collection[str]) -> SplitResult | None:
    """``url`` 是指向 ``hosts`` 之一的 https 地址时返回拆开的结果，否则返回 ``None``。

    只看地址的写法，不做 DNS：协议是 https、主机（去掉末尾的点、不分大小写）在名单里、
    不带用户信息、端口是默认端口。``hosts`` 里写小写、不带末尾点的主机名。
    """

    try:
        parsed = urlsplit(url)
        port   = parsed.port
    except (TypeError, ValueError):
        return None
    if (
        parsed.scheme.casefold() != "https"
        or _canonical_host(parsed.hostname) not in hosts
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, DEFAULT_PORTS["https"])
    ):
        return None
    return parsed


def validate_public_url(url: str) -> SplitResult:
    """Validate URL syntax and literal targets without performing DNS."""

    try:
        parsed = urlsplit(url)
        port   = parsed.port
    except (TypeError, ValueError) as exc:
        raise UnsafeUrlError("invalid URL") from exc

    scheme = parsed.scheme.lower()
    host   = (parsed.hostname or "").rstrip(".").lower()
    if scheme not in ALLOWED_SCHEMES or not host:
        raise UnsafeUrlError("only absolute http(s) URLs are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise UnsafeUrlError("URL userinfo is not allowed")
    if port not in (None, DEFAULT_PORTS[scheme]):
        raise UnsafeUrlError("non-standard URL port is not allowed")
    if host == "localhost" or host.endswith(".localhost"):
        raise UnsafeUrlError("local hostname is not allowed")
    if _looks_like_noncanonical_ipv4(host):
        raise UnsafeUrlError("noncanonical IPv4 literal is not allowed")

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        return parsed
    if not literal_ip.is_global:
        raise UnsafeUrlError("non-public IP address is not allowed")
    return parsed


async def resolve_public_host(
    host: str,
    port: int,
    *,
    allow_transparent_proxy_fake_dns: bool = False,
) -> tuple[str, ...]:
    """Resolve every address and reject private results outside an explicit fake-DNS opt-in."""

    if type(allow_transparent_proxy_fake_dns) is not bool:
        raise TypeError("allow_transparent_proxy_fake_dns must be a boolean")

    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(
            host,
            port,
            type   = socket.SOCK_STREAM,
            family = socket.AF_UNSPEC,
        )
    except socket.gaierror as exc:
        raise UnsafeUrlError("hostname could not be resolved") from exc

    resolved: list[str] = []
    for info in infos:
        address = info[4][0]
        if not isinstance(address, str):
            raise UnsafeUrlError("hostname has an invalid DNS result")
        resolved.append(address)
    addresses = tuple(dict.fromkeys(resolved))
    if not addresses or any(
        not _is_public_ip(address)
        and not (allow_transparent_proxy_fake_dns and _is_transparent_proxy_fake_ip(address))
        for address in addresses
    ):
        raise UnsafeUrlError("hostname has a non-public DNS result")
    return addresses


async def validate_public_fetch_target(
    url: str,
    *,
    allow_transparent_proxy_fake_dns: bool = False,
) -> tuple[SplitResult, tuple[str, ...]]:
    """Validate URL and DNS records before an untrusted resource is used."""

    parsed    = validate_public_url(url)
    addresses = await resolve_public_host(
        parsed.hostname or "",
        parsed.port or DEFAULT_PORTS[parsed.scheme.lower()],
        allow_transparent_proxy_fake_dns=allow_transparent_proxy_fake_dns,
    )
    return parsed, addresses


class _PinnedResolver(AbstractResolver):
    """aiohttp resolver which can return only the addresses already validated."""

    def __init__(self, hostname: str, addresses: tuple[str, ...]) -> None:
        self._hostname  = hostname.rstrip(".").lower()
        self._addresses = addresses

    async def resolve(
        self,
        host: str,
        port: int                    = 0,
        family: socket.AddressFamily = socket.AF_UNSPEC,
    ) -> list[ResolveResult]:
        if host.rstrip(".").lower() != self._hostname:
            raise OSError("resolver hostname mismatch")

        records: list[ResolveResult] = []
        for address in self._addresses:
            ip             = ipaddress.ip_address(address)
            address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            if family not in (socket.AF_UNSPEC, address_family):
                continue
            records.append(
                ResolveResult(
                    hostname = host,
                    host     = address,
                    port     = port,
                    family   = address_family,
                    proto    = 0,
                    flags    = 0,
                )
            )
        if not records:
            raise OSError("no validated address matches requested family")
        return records

    async def close(self) -> None:
        return None


def _response_charset(response: aiohttp.ClientResponse) -> str | None:
    try:
        charset = response.charset
    except (LookupError, ValueError):
        return None
    return charset if isinstance(charset, str) else None


def _canonical_host(hostname: str | None) -> str:
    """去掉末尾的点并按大小写折叠：主机允许名单、同源判断和假 DNS 判断共用的写法。"""

    return (hostname or "").rstrip(".").casefold()


def _host_allowed(host: str, allowed: Collection[str]) -> bool:
    """主机在允许名单里：以点开头的项（``.example.com``）放行这个域名和它的全部子域，其余项要完全相同。

    ``host`` 和名单项都已经过 ``_canonical_host``；以点开头的项保留开头的点。
    """

    return any(
        host == entry or (entry.startswith(".") and (host == entry[1:] or host.endswith(entry)))
        for entry in allowed
    )


def _content_media_type(response: aiohttp.ClientResponse) -> str:
    """响应 ``Content-Type`` 里不带参数的主类型；缺失时为空串。"""

    header = str(response.headers.get("Content-Type", ""))
    return header.split(";", 1)[0].strip().casefold()


def _url_origin(url: str) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(url)
        port   = parsed.port
    except (TypeError, ValueError) as exc:
        raise UnsafeUrlError("invalid redirect URL") from exc
    scheme = parsed.scheme.casefold()
    host   = _canonical_host(parsed.hostname)
    if scheme not in DEFAULT_PORTS or not host:
        raise UnsafeUrlError("invalid redirect URL")
    return scheme, host, port or DEFAULT_PORTS[scheme]


def _headers_after_redirect(
    headers: Mapping[str, str],
    *,
    current_url: str,
    next_url: str,
) -> dict[str, str]:
    if _url_origin(current_url) == _url_origin(next_url):
        return dict(headers)
    # 跨源时采用正向白名单，调用方后来新增的认证类请求头不会被意外透传。
    return {
        key: value
        for key, value in headers.items()
        if key.casefold() in _CROSS_ORIGIN_HEADER_ALLOWLIST
    }


def _public_request_headers(
    headers: Mapping[str, str] | None,
    *,
    binary: bool,
) -> dict[str, str]:
    result             = {str(key): str(value) for key, value in (headers or {}).items()}
    requested_encoding = ""
    for key in tuple(result):
        if key.casefold() == "accept-encoding":
            requested_encoding = result.pop(key).strip().casefold()
    if binary or requested_encoding == "identity":
        result["Accept-Encoding"] = "identity"
    else:
        result["Accept-Encoding"] = "gzip, deflate"
    return result


async def _read_limited_body(response: aiohttp.ClientResponse) -> bytes:
    """Read a response with compressed and decompressed size limits."""
    limits = BodyLimits(
        max_wire_bytes          = MAX_COMPRESSED_BYTES,
        max_decoded_bytes       = MAX_RESPONSE_BYTES,
        max_decompression_ratio = MAX_DECOMPRESSION_RATIO,
        ratio_grace_bytes       = 64 * 1024,
        chunk_bytes             = 64 * 1024,
    )
    try:
        return cast(bytes, (await read_aiohttp_response(response, limits=limits)).body)
    except BoundedHttpError as exc:
        message = str(exc).replace(
            "decoded response body is too large",
            "decompressed response is too large",
        )
        raise SafeHttpError(message) from exc


def _validated_total_timeout(value: float) -> float:
    """总超时必须是有限正数；布尔值不算数字。"""

    if isinstance(value, bool):
        raise ValueError("timeout_seconds must be a positive finite number")
    try:
        timeout = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("timeout_seconds must be a positive finite number") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout_seconds must be a positive finite number")
    return timeout


def _with_total_deadline(
    fetch: Callable[_P, Awaitable[_R]],
) -> Callable[_P, Awaitable[_R]]:
    """校验 ``timeout_seconds`` 并让它成为覆盖 DNS 与全部重定向的总截止时间。"""

    @functools.wraps(fetch)
    async def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        timeout = _validated_total_timeout(
            cast(float, kwargs.get("timeout_seconds", REQUEST_TIMEOUT_SECONDS))
        )
        kwargs["timeout_seconds"] = timeout
        return await asyncio.wait_for(fetch(*args, **kwargs), timeout=timeout)

    return wrapper


@_with_total_deadline
async def fetch_public_html(
    url: str,
    *,
    headers: Mapping[str, str] | None      = None,
    timeout_seconds: float                 = REQUEST_TIMEOUT_SECONDS,
    allowed_hosts: Collection[str] | None  = None,
    allow_transparent_proxy_fake_dns: bool = False,
) -> SafeHttpResponse | None:
    """Fetch one public HTML document with DNS pinning and checked redirects."""

    async def read_html_response(
        response: aiohttp.ClientResponse,
        response_url: str,
    ) -> SafeHttpResponse | None:
        content_type = _content_media_type(response)
        if not HTML_MIME_POLICY.accepts(content_type or None):
            return None
        body = await _read_limited_body(response)
        return SafeHttpResponse(
            url     = response_url,
            status  = response.status,
            body    = body,
            charset = _response_charset(response),
            headers = response.headers,
        )

    return await _fetch_with_pinned_redirects(
        url,
        headers                          = headers,
        binary                           = False,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allowed_schemes                  = None,
        allow_transparent_proxy_fake_dns = allow_transparent_proxy_fake_dns,
        read_response                    = read_html_response,
    )


@_with_total_deadline
async def fetch_public_redirect(
    url: str,
    *,
    allowed_hosts: Collection[str],
    timeout_seconds: float = REQUEST_TIMEOUT_SECONDS,
) -> str | None:
    """读取一跳公开重定向；目标请求继续经过公共 HTTP 客户端的 DNS 校验。"""

    async def read_redirect(
        response: aiohttp.ClientResponse, response_url: str
    ) -> SafeHttpResponse:
        return SafeHttpResponse(response_url, response.status, b"", None, response.headers)

    response = await _fetch_with_pinned_redirects(
        url,
        headers                          = None,
        binary                           = False,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allowed_schemes                  = {"https"},
        allow_transparent_proxy_fake_dns = False,
        read_response                    = read_redirect,
        accepted_statuses                = (),
        follow_redirects                 = False,
    )
    if response is None or not response.headers.get("Location"):
        return None
    target  = urljoin(response.url, response.headers["Location"])
    parsed  = validate_public_url(target)
    allowed = {_canonical_host(host) for host in allowed_hosts}
    if parsed.scheme != "https" or not _host_allowed(_canonical_host(parsed.hostname), allowed):
        raise UnsafeUrlError("redirect target is not allowed")
    return target


async def _fetch_with_pinned_redirects(
    url: str,
    *,
    headers: Mapping[str, str] | None,
    binary: bool,
    timeout_seconds: float,
    allowed_hosts: Collection[str] | None,
    allowed_schemes: Collection[str] | None,
    allow_transparent_proxy_fake_dns: bool,
    read_response: _ResponseReader,
    accepted_statuses: Collection[int] = (200,),
    follow_redirects: bool             = True,
) -> SafeHttpResponse | None:
    """Run the shared validate-pin-request-redirect lifecycle for one fetch.

    HTML and binary callers deliberately share this transport skeleton so DNS
    pinning, redirect header stripping, connector cleanup and hop limits cannot
    drift apart.  The callback only validates and reads a successful response.
    Each hop owns and closes its connector/session so a connection pool cannot
    carry a previously pinned address into the next, independently validated
    redirect target.
    """

    current_url = url
    current_headers = _public_request_headers(headers, binary=binary)
    timeout = aiohttp.ClientTimeout(total=timeout_seconds, sock_read=min(5, timeout_seconds))
    normalized_hosts = (
        {_canonical_host(host) for host in allowed_hosts} if allowed_hosts is not None else None
    )
    normalized_schemes = (
        {scheme.casefold() for scheme in allowed_schemes} if allowed_schemes is not None else None
    )
    if type(allow_transparent_proxy_fake_dns) is not bool:
        raise TypeError("allow_transparent_proxy_fake_dns must be a boolean")
    if allow_transparent_proxy_fake_dns and normalized_hosts is None:
        raise ValueError("transparent proxy fake DNS requires an explicit host allowlist")
    fake_dns_hostname: str | None = None
    if allow_transparent_proxy_fake_dns:
        initial_target = validate_public_url(url)
        if initial_target.scheme.casefold() != "https":
            raise UnsafeUrlError("transparent proxy fake DNS requires HTTPS")
        fake_dns_hostname = _canonical_host(initial_target.hostname)

    for _ in range(MAX_REDIRECTS + 1):
        # 不能复用上一跳的解析结果：每个重定向目标都必须重新解析并固定地址，
        # 否则攻击者可借下一跳或 DNS 重绑定绕过首次校验。
        current_hostname = None
        if fake_dns_hostname is not None:
            current_target = validate_public_url(current_url)
            if current_target.scheme.casefold() != "https":
                raise UnsafeUrlError("transparent proxy fake DNS requires HTTPS")
            current_hostname = _canonical_host(current_target.hostname)
        if current_hostname == fake_dns_hostname and fake_dns_hostname is not None:
            parsed, addresses = await validate_public_fetch_target(
                current_url,
                allow_transparent_proxy_fake_dns=True,
            )
        else:
            parsed, addresses = await validate_public_fetch_target(current_url)
        if normalized_schemes is not None and parsed.scheme.casefold() not in normalized_schemes:
            raise UnsafeUrlError("URL scheme is not allowed")
        host = _canonical_host(parsed.hostname)
        if normalized_hosts is not None and not _host_allowed(host, normalized_hosts):
            raise UnsafeUrlError("URL host is not allowed")

        resolver  = _PinnedResolver(parsed.hostname or "", addresses)
        connector = aiohttp.TCPConnector(
            resolver      = resolver,
            use_dns_cache = False,
            force_close   = True,
        )
        try:
            async with aiohttp.ClientSession(
                connector       = connector,
                timeout         = timeout,
                auto_decompress = False,
                trust_env       = False,
            ) as session:
                async with session.get(
                    current_url,
                    headers         = current_headers,
                    allow_redirects = False,
                ) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        if not follow_redirects:
                            return await read_response(response, current_url)
                        location = response.headers.get("Location")
                        if not location:
                            return None
                        next_url        = urljoin(current_url, location)
                        current_headers = _headers_after_redirect(
                            current_headers,
                            current_url = current_url,
                            next_url    = next_url,
                        )
                        current_url = next_url
                        continue
                    if response.status not in accepted_statuses:
                        return None
                    return await read_response(response, current_url)
        finally:
            # ClientSession 构造或请求阶段失败时也要回收本跳专用连接器；连接器不跨跳
            # 复用，确保下一跳只能连接它自己刚刚通过校验的地址集合。
            await resolver.close()
            await connector.close()

    raise UnsafeUrlError("too many redirects")


async def _read_identity_body_limited(
    response: aiohttp.ClientResponse,
    *,
    max_bytes: int,
) -> bytes:
    """Read an untrusted binary response without transparent decompression."""
    encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if encoding not in {"", "identity"}:
        raise SafeHttpError("encoded binary responses are not allowed")
    try:
        return cast(
            bytes,
            (
                await read_aiohttp_response(
                    response,
                    limits=BodyLimits(
                        max_wire_bytes          = max_bytes,
                        max_decoded_bytes       = max_bytes,
                        max_decompression_ratio = 1,
                        ratio_grace_bytes       = 1,
                        chunk_bytes             = 64 * 1024,
                    ),
                )
            ).body,
        )
    except BoundedHttpError as exc:
        raise SafeHttpError("response is too large") from exc


@_with_total_deadline
async def fetch_public_bytes(
    url: str,
    *,
    headers: Mapping[str, str] | None              = None,
    timeout_seconds: float                         = REQUEST_TIMEOUT_SECONDS,
    max_bytes: int                                 = MAX_RESPONSE_BYTES,
    allowed_content_type_prefixes: tuple[str, ...] = ("image/",),
    allowed_content_types: Collection[str] | None  = None,
    allowed_hosts: Collection[str] | None          = None,
    allowed_schemes: Collection[str] | None        = None,
    allow_transparent_proxy_fake_dns: bool         = False,
    byte_range: tuple[int, int] | None             = None,
) -> SafeHttpResponse | None:
    """Fetch bounded bytes from a public URL with DNS pinning on every hop.

    ``allowed_hosts`` 每一跳都检查；以点开头的项（``.example.com``）放行这个域名和它的子域。
    """
    if max_bytes <= 0:
        raise ValueError("max_bytes must be positive")
    if byte_range is not None:
        start, end = byte_range
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start <= end
            or end - start + 1 > max_bytes
        ):
            raise ValueError("byte_range must fit the response byte budget")
        headers = {**(headers or {}), "Range": f"bytes={start}-{end}"}
    normalized_types = (
        {value.strip().casefold() for value in allowed_content_types}
        if allowed_content_types is not None
        else None
    )
    normalized_prefixes = tuple(prefix.casefold() for prefix in allowed_content_type_prefixes)

    async def read_binary_response(
        response: aiohttp.ClientResponse,
        response_url: str,
    ) -> SafeHttpResponse | None:
        content_type = _content_media_type(response)
        if normalized_types is not None and content_type not in normalized_types:
            raise SafeHttpError("response content type is not allowed")
        if normalized_prefixes and not any(
            content_type.startswith(prefix) for prefix in normalized_prefixes
        ):
            raise SafeHttpError("response content type is not allowed")
        body = await _read_identity_body_limited(response, max_bytes=max_bytes)
        if byte_range is not None:
            content_range = str(response.headers.get("Content-Range", ""))
            match         = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
            if match is None:
                raise SafeHttpError("invalid byte range response")
            first, last, total = (int(value) for value in match.groups())
            if (
                first != byte_range[0]
                or last != min(byte_range[1], total - 1)
                or last < first
                or len(body) != last - first + 1
            ):
                raise SafeHttpError("invalid byte range response")
        return SafeHttpResponse(
            url     = response_url,
            status  = response.status,
            body    = body,
            charset = None,
            headers = response.headers,
        )

    return await _fetch_with_pinned_redirects(
        url,
        headers                          = headers,
        binary                           = True,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allowed_schemes                  = allowed_schemes,
        allow_transparent_proxy_fake_dns = allow_transparent_proxy_fake_dns,
        read_response                    = read_binary_response,
        accepted_statuses                = (206,) if byte_range is not None else (200,),
    )
