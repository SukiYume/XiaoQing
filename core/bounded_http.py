"""同时限制传输字节、解压字节与解压倍率。逐跳检查重定向并在跨源时剥离敏感标头，解析结构化数据时另行检查深度、节点与标量大小。公开外链每一跳均校验目标并固定连接地址。"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import math
import re
import socket
import time
import zlib
from collections.abc import Collection, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, fields
from typing import Any
from urllib.parse import SplitResult, urljoin, urlsplit
from xml.parsers import expat

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from multidict import CIMultiDict, CIMultiDictProxy

from .plugin_base import has_control_characters

_REDIRECT_STATUSES        = frozenset({301, 302, 303, 307, 308})
_DEFAULT_SUCCESS_STATUSES = frozenset({200})
_RESERVED_AIOHTTP_KWARGS  = frozenset(
    {"allow_redirects", "auto_decompress", "headers", "method", "url"}
)
_RESERVED_REQUESTS_KWARGS = frozenset({"allow_redirects", "stream", "headers", "method", "url"})
_TOKEN                    = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_CHARSET                  = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")


class BoundedHttpError(RuntimeError):
    pass


class ResponseLimitError(BoundedHttpError):
    pass


class ResponseFormatError(BoundedHttpError):
    pass


class ResponseTransportError(BoundedHttpError):
    pass


class HttpStatusError(BoundedHttpError):
    def __init__(self, status: int) -> None:
        self.status = int(status)
        super().__init__(f"unexpected HTTP status {self.status}")


class RedirectPolicyError(BoundedHttpError):
    pass


def _require_positive_limits(
    limits: object, model: type[BodyLimits | JsonLimits | XmlLimits]
) -> None:
    for field in fields(model):
        if getattr(limits, field.name) <= 0:
            raise ValueError(f"{field.name} must be positive")


@dataclass(frozen=True, slots=True)
class BodyLimits:
    max_wire_bytes         : int = 2 * 1024 * 1024
    max_decoded_bytes      : int = 4 * 1024 * 1024
    max_decompression_ratio: int = 20
    ratio_grace_bytes      : int = 64 * 1024
    chunk_bytes            : int = 64 * 1024

    def __post_init__(self) -> None:
        _require_positive_limits(self, BodyLimits)


@dataclass(frozen=True, slots=True)
class MimePolicy:
    exact              : frozenset[str] = frozenset()
    type_prefixes      : frozenset[str] = frozenset()
    structured_suffixes: frozenset[str] = frozenset()
    allow_missing      : bool           = False

    def __post_init__(self) -> None:
        for name in ("exact", "type_prefixes", "structured_suffixes"):
            object.__setattr__(
                self, name, frozenset(item.casefold() for item in getattr(self, name))
            )
        for value in self.exact:
            _validate_media_type_pattern(value, prefix=False)
        for value in self.type_prefixes:
            _validate_media_type_pattern(value, prefix=True)
        if any(
            not value.startswith("+") or not _TOKEN.fullmatch(value[1:])
            for value in self.structured_suffixes
        ):
            raise ValueError("invalid structured MIME suffix")

    def accepts(self, media_type: str | None) -> bool:
        if media_type is None:
            return self.allow_missing
        media = media_type.casefold()
        return (
            media in self.exact
            or media.startswith(tuple(self.type_prefixes))
            or (
                media.startswith("application/") and media.endswith(tuple(self.structured_suffixes))
            )
        )


@dataclass(frozen=True, slots=True)
class RedirectPolicy:
    max_hops                     : int                   = 0
    allowed_schemes              : frozenset[str]        = frozenset({"https"})
    allowed_origins              : frozenset[str] | None = None
    same_origin_only             : bool                  = True
    allow_https_upgrade_same_host: bool                  = False

    def __post_init__(self) -> None:
        if self.max_hops < 0:
            raise ValueError("max_hops must not be negative")
        if not self.allowed_schemes:
            raise ValueError("allowed_schemes must not be empty")
        normalized_schemes = frozenset(value.casefold() for value in self.allowed_schemes)
        if not normalized_schemes <= {"http", "https"}:
            raise ValueError("redirect schemes must be http or https")
        if self.allowed_origins is not None:
            for origin in self.allowed_origins:
                _origin_from_url(origin)


@dataclass(frozen=True, slots=True)
class JsonLimits:
    max_bytes       : int = 4 * 1024 * 1024
    max_depth       : int = 32
    max_nodes       : int = 20_000
    max_string_chars: int = 256_000
    max_number_chars: int = 4_096

    def __post_init__(self) -> None:
        _require_positive_limits(self, JsonLimits)


@dataclass(frozen=True, slots=True)
class XmlLimits:
    max_bytes          : int = 8 * 1024 * 1024
    max_depth          : int = 64
    max_nodes          : int = 50_000
    max_attributes     : int = 100_000
    max_attribute_chars: int = 1_000_000
    max_name_chars     : int = 512
    max_text_chars     : int = 1_000_000

    def __post_init__(self) -> None:
        _require_positive_limits(self, XmlLimits)


@dataclass(frozen=True, slots=True)
class BoundedHttpResponse:
    url       : str
    status    : int
    body      : bytes
    charset   : str | None
    headers   : Mapping[str, str]
    media_type: str | None = None
    wire_bytes: int        = 0


def _validate_media_type_pattern(value: str, *, prefix: bool) -> None:
    major, separator, subtype = value.casefold().partition("/")
    valid = (
        _TOKEN.fullmatch(major)
        and separator
        and (not subtype if prefix else _TOKEN.fullmatch(subtype))
    )
    if not valid:
        raise ValueError("invalid MIME type prefix" if prefix else "invalid MIME type")


JSON_MIME_POLICY = MimePolicy(
    exact=frozenset({"application/json"}), structured_suffixes=frozenset({"+json"})
)
HTML_MIME_POLICY = MimePolicy(exact=frozenset({"text/html", "application/xhtml+xml"}))
XML_MIME_POLICY = MimePolicy(
    exact=frozenset({"application/xml", "text/xml"}), structured_suffixes=frozenset({"+xml"})
)
NO_REDIRECTS = RedirectPolicy()


def _single_header(headers: Mapping[str, Any], name: str) -> Any:
    getall = getattr(headers, "getall", None)
    if callable(getall):
        try:
            values = list(getall(name, []))
        except KeyError:
            values = []
    else:
        values = [value for key, value in headers.items() if str(key).casefold() == name.casefold()]
    if len(values) > 1:
        raise ResponseFormatError(f"duplicate {name} header")
    return values[0] if values else None


def _parse_content_type(headers: Mapping[str, Any]) -> tuple[str | None, str | None]:
    raw_value = _single_header(headers, "Content-Type")
    if raw_value in (None, ""):
        return None, None
    if not isinstance(raw_value, str) or len(raw_value) > 512:
        raise ResponseFormatError("invalid Content-Type header")
    parts      = [part.strip() for part in raw_value.split(";")]
    media_type = parts[0].casefold()
    try:
        _validate_media_type_pattern(media_type, prefix=False)
    except ValueError as exc:
        raise ResponseFormatError("invalid Content-Type header") from exc
    charset: str | None = None
    for parameter in parts[1:]:
        if "=" not in parameter:
            continue
        name, value = parameter.split("=", 1)
        if name.strip().casefold() != "charset":
            continue
        candidate = value.strip().strip('"').strip("'")
        if not _CHARSET.fullmatch(candidate):
            raise ResponseFormatError("invalid response charset")
        charset = candidate
        break
    return media_type, charset


def _content_length(response: Any) -> int | None:
    headers = getattr(response, "headers", {})
    raw     = _single_header(headers, "Content-Length")
    value   = raw if raw not in (None, "") else getattr(response, "content_length", None)
    if value is None:
        return None
    try:
        length = int(value)
    except (TypeError, ValueError) as exc:
        raise ResponseFormatError("invalid Content-Length header") from exc
    if length < 0:
        raise ResponseFormatError("invalid Content-Length header")
    return length


def _content_encoding(headers: Mapping[str, Any]) -> str:
    raw = _single_header(headers, "Content-Encoding") or "identity"
    if not isinstance(raw, str) or "," in raw:
        raise ResponseFormatError("multiple content encodings are not supported")
    encoding = raw.strip().casefold() or "identity"
    if encoding == "x-gzip":
        encoding = "gzip"
    if encoding not in {"identity", "gzip", "deflate"}:
        raise ResponseFormatError("unsupported content encoding")
    return encoding


class _ResponseBody:
    """两种传输共用字节计数和解压路径。读取时限制传输量，解压器单次最多输出预算加一字节。"""

    def __init__(self, response: Any, limits: BodyLimits, mime_policy: MimePolicy | None):
        self.url      = str(getattr(response, "url", ""))
        self.response = response
        self.limits   = limits
        self.media_type, self.charset = _parse_content_type(response.headers)
        if mime_policy is not None and not mime_policy.accepts(self.media_type):
            raise ResponseFormatError("response content type is not allowed")
        self.encoding = _content_encoding(response.headers)
        self.wire     = bytearray()
        declared      = _content_length(response)
        if declared is not None:
            self._check_size(declared, "declared response body")

    def _check_size(self, size: int, label: str) -> None:
        if size > self.limits.max_wire_bytes:
            raise ResponseLimitError(f"{label} is too large")
        if self.encoding == "identity" and size > self.limits.max_decoded_bytes:
            raise ResponseLimitError("decoded response body is too large")

    def feed(self, chunk: bytes) -> None:
        if not isinstance(chunk, (bytes, bytearray, memoryview)):
            raise ResponseFormatError("response stream yielded a non-bytes chunk")
        self._check_size(len(self.wire) + len(chunk), "response wire body")
        self.wire.extend(chunk)

    def finish(self) -> BoundedHttpResponse:
        size = len(self.wire)
        if self.encoding == "identity":
            body = bytes(self.wire)
        else:
            window = zlib.MAX_WBITS | 16
            if self.encoding == "deflate":
                # B 站等服务同时使用 zlib 包装和裸 deflate，完整头部决定窗口类型。
                header  = int.from_bytes(self.wire[:2], "big")
                wrapped = size >= 2 and self.wire[0] & 15 == 8 and header % 31 == 0
                window  = zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS
            decoder     = zlib.decompressobj(window)
            ratio_limit = max(
                self.limits.ratio_grace_bytes, size * self.limits.max_decompression_ratio
            )
            limit = min(self.limits.max_decoded_bytes, ratio_limit)
            try:
                body = decoder.decompress(self.wire, limit + 1)
            except zlib.error as exc:
                raise ResponseFormatError("invalid compressed response") from exc
            if len(body) > self.limits.max_decoded_bytes:
                raise ResponseLimitError("decoded response body is too large")
            if len(body) > ratio_limit:
                raise ResponseLimitError("response decompression ratio is too large")
            if not decoder.eof:
                raise ResponseFormatError("truncated compressed response")
            if decoder.unused_data:
                raise ResponseFormatError("compressed response has trailing data")
        response = self.response
        headers  = CIMultiDict((str(k), str(v)) for k, v in response.headers.items())
        return BoundedHttpResponse(
            self.url,
            int(getattr(response, "status", getattr(response, "status_code", 0))),
            body,
            self.charset,
            CIMultiDictProxy(headers),
            self.media_type,
            size,
        )

    async def read_async(self) -> BoundedHttpResponse:
        try:
            async for chunk in self.response.content.iter_chunked(self.limits.chunk_bytes):
                self.feed(chunk)
        except BoundedHttpError:
            raise
        except Exception as exc:
            raise ResponseTransportError("response body transport failed") from exc
        return self.finish()


def _raw_chunks(raw: Any, chunk_bytes: int, deadline_monotonic: float | None) -> Iterable[bytes]:
    """逐次取出已到达的原始字节。

    ``stream(n)`` 要凑满 ``n`` 字节或读到 EOF 才返回；远端以小块持续滴入时，每次 socket
    等待都满足读取超时，总截止时间迟迟得不到检查。``read1`` 每次最多一次底层读取，
    截止时间因此在每个到达的小块之间都会生效；同时把 socket 超时压到剩余预算以内。
    """

    read1 = getattr(raw, "read1", None)
    if not callable(read1):
        yield from raw.stream(chunk_bytes, decode_content=False)
        return
    while True:
        _shrink_socket_timeout(raw, deadline_monotonic)
        chunk = read1(chunk_bytes, decode_content=False)
        if not chunk:
            return
        yield chunk


def _shrink_socket_timeout(raw: Any, deadline_monotonic: float | None) -> None:
    if deadline_monotonic is None:
        return
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise ResponseTransportError("response total timeout exceeded")
    sock = getattr(getattr(getattr(raw, "_fp", None), "fp", None), "raw", None)
    sock = getattr(sock, "_sock", None)
    if sock is None or not hasattr(sock, "gettimeout"):
        return
    try:
        current = sock.gettimeout()
        if current is None or current > remaining:
            sock.settimeout(max(0.001, remaining))
    except OSError:
        return


def _ensure_before_deadline(deadline_monotonic: float | None) -> None:
    if deadline_monotonic is not None and time.monotonic() >= deadline_monotonic:
        raise ResponseTransportError("response total timeout exceeded")


async def read_aiohttp_response(
    response: Any,
    *,
    limits: BodyLimits,
    mime_policy: MimePolicy | None = None,
) -> BoundedHttpResponse:
    return await _ResponseBody(response, limits, mime_policy).read_async()


def read_requests_response(
    response: Any,
    *,
    limits: BodyLimits,
    mime_policy: MimePolicy | None   = None,
    deadline_monotonic: float | None = None,
) -> BoundedHttpResponse:
    body = _ResponseBody(response, limits, mime_policy)
    try:
        response.raw.decode_content = False
        for chunk in _raw_chunks(response.raw, limits.chunk_bytes, deadline_monotonic):
            _ensure_before_deadline(deadline_monotonic)
            body.feed(chunk)
        _ensure_before_deadline(deadline_monotonic)
    except BoundedHttpError:
        raise
    except Exception as exc:
        raise ResponseTransportError("response body transport failed") from exc
    return body.finish()


def _origin_from_url(url: str) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(url)
        port   = parsed.port
    except (TypeError, ValueError) as exc:
        raise RedirectPolicyError("invalid request URL") from exc
    scheme = parsed.scheme.casefold()
    host   = (parsed.hostname or "").rstrip(".").casefold()
    if scheme not in {"http", "https"} or not host:
        raise RedirectPolicyError("request URL must be absolute HTTP(S)")
    if parsed.username is not None or parsed.password is not None:
        raise RedirectPolicyError("request URL userinfo is not allowed")
    return scheme, host, port or (443 if scheme == "https" else 80)


def _redirect_target(
    *,
    current_url: str,
    location: str,
    policy: RedirectPolicy,
) -> tuple[str, bool]:
    target_url     = urljoin(current_url, location)
    current_origin = _origin_from_url(current_url)
    target_origin  = _origin_from_url(target_url)
    if current_origin[0] == "https" and target_origin[0] != "https":
        raise RedirectPolicyError("HTTPS redirect downgrade is not allowed")
    if target_origin[0] not in {scheme.casefold() for scheme in policy.allowed_schemes}:
        raise RedirectPolicyError("redirect scheme is not allowed")
    same_origin        = target_origin == current_origin
    upgraded_same_host = (
        policy.allow_https_upgrade_same_host
        and current_origin[0] == "http"
        and target_origin[0] == "https"
        and current_origin[1] == target_origin[1]
    )
    if policy.same_origin_only and not (same_origin or upgraded_same_host):
        raise RedirectPolicyError("cross-origin redirect is not allowed")
    if policy.allowed_origins is not None:
        allowed = {_origin_from_url(origin) for origin in policy.allowed_origins}
        if target_origin not in allowed:
            raise RedirectPolicyError("redirect origin is not allowed")
    return target_url, same_origin


def _request_headers(
    headers: Mapping[str, str] | None,
    *,
    accept_encoding: str,
) -> dict[str, str]:
    if accept_encoding not in {"identity", "gzip, deflate"}:
        raise ValueError("accept_encoding must be identity or gzip, deflate")
    result = {
        str(key): str(value)
        for key, value in (headers or {}).items()
        if str(key).casefold() != "accept-encoding"
    }
    result["Accept-Encoding"] = accept_encoding
    return result


class _RequestRoute:
    """同步和异步传输逐跳使用同一请求选项、状态码策略和凭据过滤。"""

    def __init__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        encoding: str,
        options: Mapping[str, Any] | None,
        policy: RedirectPolicy,
        statuses: Collection[int],
        reserved: frozenset[str],
        *,
        public_url: bool = False,
    ) -> None:
        _origin_from_url(url)
        self.method  = method.upper()
        self.options = dict(options or {})
        if reserved.intersection(self.options):
            raise ValueError("bounded request options cannot override transport guards")
        self.headers = _request_headers(headers, accept_encoding=encoding)
        self.forward = (
            _CROSS_ORIGIN_HEADER_ALLOWLIST
            if public_url
            else _CROSS_ORIGIN_HEADER_ALLOWLIST | {"x-request-id"}
        )
        self.url            = url
        self.foreign_origin = False
        self.hop            = 0
        self.policy         = policy
        self.statuses       = statuses

    def redirected(self, response: Any, status: int) -> bool:
        if status not in _REDIRECT_STATUSES:
            if status not in self.statuses:
                raise HttpStatusError(status)
            return False
        if self.method not in {"GET", "HEAD"}:
            raise RedirectPolicyError("redirects are disabled for this HTTP method")
        if self.hop >= self.policy.max_hops:
            raise RedirectPolicyError("too many redirects")
        location = response.headers.get("Location")
        if not location:
            raise RedirectPolicyError("redirect has no Location header")
        self.url, same_origin = _redirect_target(
            current_url = str(getattr(response, "url", self.url)),
            location    = location,
            policy      = self.policy,
        )
        self.options.pop("params", None)
        if not same_origin:
            self.foreign_origin = True
            self.headers = {k: v for k, v in self.headers.items() if k.casefold() in self.forward}
            for name in ("auth", "cookies", "cert", "data", "json", "files"):
                self.options.pop(name, None)
        self.hop += 1
        return True


async def aiohttp_request_bounded(
    session: Any,
    method: str,
    url: str,
    *,
    limits: BodyLimits,
    mime_policy: MimePolicy | None           = None,
    redirect_policy: RedirectPolicy          = NO_REDIRECTS,
    success_statuses: Collection[int]        = _DEFAULT_SUCCESS_STATUSES,
    headers: Mapping[str, str] | None        = None,
    request_kwargs: Mapping[str, Any] | None = None,
    accept_encoding: str                     = "gzip, deflate",
) -> BoundedHttpResponse:
    route = _RequestRoute(
        method,
        url,
        headers,
        accept_encoding,
        request_kwargs,
        redirect_policy,
        success_statuses,
        _RESERVED_AIOHTTP_KWARGS,
    )
    configured = route.options.get("timeout", getattr(session, "timeout", None))
    seconds    = configured.total if isinstance(configured, aiohttp.ClientTimeout) else configured
    total      = _positive_seconds(seconds) if isinstance(seconds, (float, int)) else 30.0
    client     = session
    async with asyncio.timeout(total), AsyncExitStack() as cleanup:
        while True:
            if (
                route.foreign_origin
                and isinstance(session, aiohttp.ClientSession)
                and client is session
            ):
                # 复用调用方会话会重新注入默认认证或 Cookie。跨源使用无凭据的独立会话。
                client = await cleanup.enter_async_context(
                    aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False)
                )
            async with client.request(
                route.method,
                route.url,
                headers         = route.headers,
                allow_redirects = False,
                auto_decompress = False,
                **route.options,
            ) as response:
                try:
                    if not route.redirected(response, response.status):
                        return await read_aiohttp_response(
                            response, limits=limits, mime_policy=mime_policy
                        )
                finally:
                    _close_response(response)


def requests_request_bounded(
    method: str,
    url: str,
    *,
    limits: BodyLimits,
    mime_policy: MimePolicy | None           = None,
    redirect_policy: RedirectPolicy          = NO_REDIRECTS,
    success_statuses: Collection[int]        = _DEFAULT_SUCCESS_STATUSES,
    headers: Mapping[str, str] | None        = None,
    request_kwargs: Mapping[str, Any] | None = None,
    session: Any                             = None,
    accept_encoding: str                     = "gzip, deflate",
    total_timeout_seconds: float | None      = None,
) -> BoundedHttpResponse:
    route = _RequestRoute(
        method,
        url,
        headers,
        accept_encoding,
        request_kwargs,
        redirect_policy,
        success_statuses,
        _RESERVED_REQUESTS_KWARGS,
    )
    configured = route.options.setdefault("timeout", 30.0)
    deadline   = time.monotonic() + _requests_total_timeout(
        route.options, explicit_seconds=total_timeout_seconds
    )
    import requests

    transport = requests if session is None else session
    while True:
        remaining                = _remaining_before_deadline(deadline)
        route.options["timeout"] = _requests_deadline_timeout(
            configured, remaining_seconds=remaining
        )
        isolated = route.foreign_origin and (
            transport is requests or isinstance(transport, requests.Session)
        )
        with requests.Session() if isolated else nullcontext(transport) as client:
            if isolated:
                client.trust_env = False
            response = client.request(
                route.method,
                route.url,
                headers         = route.headers,
                allow_redirects = False,
                stream          = True,
                **route.options,
            )
            try:
                _ensure_before_deadline(deadline)
                if not route.redirected(response, response.status_code):
                    return read_requests_response(
                        response,
                        limits             = limits,
                        mime_policy        = mime_policy,
                        deadline_monotonic = deadline,
                    )
            finally:
                _close_response(response)


def _remaining_before_deadline(deadline_monotonic: float) -> float:
    """重定向与流式响应读取共用同一截止时间。"""

    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise ResponseTransportError("response total timeout exceeded")
    return remaining


def _positive_seconds(value: Any) -> float:
    try:
        seconds = float(value)
    except (ValueError, TypeError, OverflowError):
        raise ValueError("timeout must be a positive finite number") from None
    if isinstance(value, bool) or not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout must be a positive finite number")
    return seconds


def _requests_deadline_timeout(configured: Any, *, remaining_seconds: float) -> Any:
    from requests.adapters import TimeoutSauce

    connect, read = (
        configured if isinstance(configured, (tuple, list)) else (configured, configured)
    )

    def cap(value: Any) -> float:
        return (
            remaining_seconds if value is None else min(_positive_seconds(value), remaining_seconds)
        )

    return TimeoutSauce(total=remaining_seconds, connect=cap(connect), read=cap(read))


def _requests_total_timeout(options: Mapping[str, Any], *, explicit_seconds: float | None) -> float:
    value = explicit_seconds if explicit_seconds is not None else options.get("timeout", 30.0)
    if isinstance(value, (tuple, list)):
        return sum(_positive_seconds(item) for item in value)
    return _positive_seconds(value)


def _close_response(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        close()


def _body_bytes(source: BoundedHttpResponse | bytes | bytearray | memoryview) -> bytes:
    if isinstance(source, BoundedHttpResponse):
        return source.body
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source)
    raise TypeError("structured response source must be bounded bytes")


def parse_bounded_json(
    source: BoundedHttpResponse | bytes | bytearray | memoryview,
    *,
    limits: JsonLimits = JsonLimits(),
) -> Any:
    """先限制字节数，再解析 JSON 并检查深度、节点和字符串总长。"""

    body = _body_bytes(source)
    if len(body) > limits.max_bytes:
        raise ResponseLimitError("JSON response body is too large")
    try:
        text = body.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError as exc:
        raise ResponseFormatError("JSON response is not valid UTF-8") from exc

    def number(token: str) -> int | float:
        if len(token) > limits.max_number_chars:
            raise ResponseLimitError("JSON number token is too large")
        return float(token) if any(mark in token for mark in ".eE") else int(token)

    def object_pairs(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ResponseFormatError("duplicate JSON object key")
        return result

    try:
        value = json.loads(
            text,
            parse_float       = number,
            parse_int         = number,
            object_pairs_hook = object_pairs,
        )
    except (RecursionError, ValueError) as exc:
        raise ResponseFormatError("invalid JSON response") from exc
    _validate_json_value(value, limits)
    return value


def _validate_json_value(value: Any, limits: JsonLimits) -> None:
    stack: list[tuple[Any, int]] = [(value, 1)]
    nodes                        = 0
    string_chars                 = 0
    while stack:
        current, depth = stack.pop()
        if depth > limits.max_depth:
            raise ResponseLimitError("JSON response is too deeply nested")
        nodes += 1
        if isinstance(current, (dict, list)):
            discovered = len(current) * (2 if isinstance(current, dict) else 1)
            if nodes + len(stack) + discovered > limits.max_nodes:
                raise ResponseLimitError("JSON response has too many nodes")
        if isinstance(current, dict):
            nodes += len(current)
            string_chars += sum(map(len, current))
            stack.extend((child, depth + 1) for child in current.values())
        elif isinstance(current, list):
            stack.extend((child, depth + 1) for child in current)
        elif isinstance(current, str):
            string_chars += len(current)
        elif isinstance(current, float) and not math.isfinite(current):
            raise ResponseFormatError("non-finite JSON number is not allowed")
        if string_chars > limits.max_string_chars:
            raise ResponseLimitError("JSON response strings are too large")


def validate_bounded_xml(
    source: BoundedHttpResponse | bytes | bytearray | memoryview,
    *,
    limits: XmlLimits = XmlLimits(),
) -> bytes:
    body = _body_bytes(source)
    if len(body) > limits.max_bytes:
        raise ResponseLimitError("XML response body is too large")
    folded = body.lower()
    if b"<!doctype" in folded or b"<!entity" in folded:
        raise ResponseFormatError("XML DTD and entity declarations are not allowed")

    if tuple(expat.version_info) < (2, 7, 2):
        raise ResponseFormatError("XML parser version is not safe for external input")
    parser          = expat.ParserCreate()
    depth           = 0
    nodes           = 0
    attributes      = 0
    attribute_chars = 0
    text_chars      = 0

    def account_node() -> None:
        nonlocal nodes
        nodes += 1
        if nodes > limits.max_nodes:
            raise ResponseLimitError("XML response has too many nodes")

    def start_element(_name: str, attrs: Mapping[str, str]) -> None:
        nonlocal depth, attributes, attribute_chars
        depth += 1
        account_node()
        attributes += len(attrs)
        if len(_name) > limits.max_name_chars:
            raise ResponseLimitError("XML element name is too large")
        for name, value in attrs.items():
            if len(name) > limits.max_name_chars:
                raise ResponseLimitError("XML attribute name is too large")
            attribute_chars += len(name) + len(value)
        if depth > limits.max_depth:
            raise ResponseLimitError("XML response is too deeply nested")
        if attributes > limits.max_attributes:
            raise ResponseLimitError("XML response has too many attributes")
        if attribute_chars > limits.max_attribute_chars:
            raise ResponseLimitError("XML response attributes are too large")

    def end_element(_name: str) -> None:
        nonlocal depth
        depth -= 1

    def character_data(value: str) -> None:
        nonlocal text_chars
        text_chars += len(value)
        if text_chars > limits.max_text_chars:
            raise ResponseLimitError("XML response text is too large")

    def comment(value: str) -> None:
        account_node()
        character_data(value)

    def processing_instruction(target: str, data: str) -> None:
        if len(target) > limits.max_name_chars:
            raise ResponseLimitError("XML processing instruction name is too large")
        account_node()
        character_data(data)

    def reject_declaration(*_args: Any) -> None:
        raise ResponseFormatError("XML declarations with entities are not allowed")

    def reject_external_entity(*_args: Any) -> int:
        raise ResponseFormatError("external XML entities are not allowed")

    parser.StartElementHandler          = start_element
    parser.EndElementHandler            = end_element
    parser.CharacterDataHandler         = character_data
    parser.CommentHandler               = comment
    parser.ProcessingInstructionHandler = processing_instruction
    parser.StartDoctypeDeclHandler      = reject_declaration
    parser.EntityDeclHandler            = reject_declaration
    parser.ExternalEntityRefHandler     = reject_external_entity
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    try:
        parser.Parse(body, True)
    except expat.ExpatError as exc:
        raise ResponseFormatError("invalid XML response") from exc
    return body


ALLOWED_SCHEMES         = {"http", "https"}
DEFAULT_PORTS           = {"http": 80, "https": 443}
MAX_REDIRECTS           = 3
MAX_RESPONSE_BYTES      = 2 * 1024 * 1024
MAX_DECOMPRESSION_RATIO = 20
MAX_COMPRESSED_BYTES    = 2 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS = 10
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
    pass


class SafeHttpError(RuntimeError):
    pass


def validated_proxy_url(value: object, *, allow_path: bool = False) -> str:
    """按长度、协议、端口、主机和路径规则检查代理地址，接纳有效凭据。原值原样返回；错误消息与异常链均隐藏地址，避免泄露其中的口令。"""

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

    try:
        literal_ip = ipaddress.ip_address(host)
    except ValueError:
        numeric = r"(?:0x[0-9a-f]+|[0-9]+)"
        if re.fullmatch(rf"{numeric}(?:\.{numeric}){{0,3}}", host, re.IGNORECASE):
            raise UnsafeUrlError("noncanonical IPv4 literal is not allowed") from None
        return parsed
    if not literal_ip.is_global or literal_ip.is_multicast:
        raise UnsafeUrlError("non-public IP address is not allowed")
    return parsed


async def resolve_public_host(
    host: str,
    port: int,
    *,
    allow_transparent_proxy_fake_dns: bool = False,
) -> tuple[str, ...]:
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

    addresses: dict[str, None] = {}
    if not infos:
        raise UnsafeUrlError("hostname has a non-public DNS result")
    for info in infos:
        address = info[4][0]
        if not isinstance(address, str):
            raise UnsafeUrlError("hostname has an invalid DNS result")
        try:
            ip = ipaddress.ip_address(address)
        except ValueError:
            raise UnsafeUrlError("hostname has an invalid DNS result") from None
        if (not ip.is_global or ip.is_multicast) and not (
            allow_transparent_proxy_fake_dns
            and any(ip in net for net in _TRANSPARENT_PROXY_FAKE_DNS_NETWORKS)
        ):
            raise UnsafeUrlError("hostname has a non-public DNS result")
        addresses[address] = None
    return tuple(addresses)


async def validate_public_fetch_target(
    url: str,
    *,
    allow_transparent_proxy_fake_dns: bool = False,
) -> tuple[SplitResult, tuple[str, ...]]:
    parsed    = validate_public_url(url)
    addresses = await resolve_public_host(
        parsed.hostname or "",
        parsed.port or DEFAULT_PORTS[parsed.scheme.lower()],
        allow_transparent_proxy_fake_dns=allow_transparent_proxy_fake_dns,
    )
    return parsed, addresses


class _PinnedResolver(AbstractResolver):
    """解析器只能返回这一跳已通过校验的地址。"""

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


async def _read_public_response(
    response: aiohttp.ClientResponse,
    url: str,
    max_bytes: int | None,
    types: set[str] | None,
    prefixes: tuple[str, ...],
) -> BoundedHttpResponse | None:
    limits = (
        BodyLimits(MAX_COMPRESSED_BYTES, MAX_RESPONSE_BYTES, MAX_DECOMPRESSION_RATIO)
        if max_bytes is None
        else BodyLimits(max_bytes, max_bytes, 1, 1)
    )
    try:
        reader = _ResponseBody(response, limits, None)
        media  = reader.media_type or ""
        if max_bytes is None and not HTML_MIME_POLICY.accepts(reader.media_type):
            return None
        if max_bytes is not None and reader.encoding != "identity":
            raise SafeHttpError("encoded binary responses are not allowed")
        if (types is not None and media not in types) or (
            prefixes and not media.startswith(prefixes)
        ):
            raise SafeHttpError("response content type is not allowed")
        reader.url = url
        if max_bytes is not None:
            reader.charset = None
        return await reader.read_async()
    except BoundedHttpError as exc:
        raise SafeHttpError(
            str(exc).replace("decoded response body", "decompressed response")
        ) from exc


async def fetch_public_html(
    url: str,
    *,
    headers: Mapping[str, str] | None      = None,
    timeout_seconds: float                 = REQUEST_TIMEOUT_SECONDS,
    allowed_hosts: Collection[str] | None  = None,
    allow_transparent_proxy_fake_dns: bool = False,
) -> BoundedHttpResponse | None:
    return await _fetch_with_pinned_redirects(
        url,
        headers                          = headers,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allow_transparent_proxy_fake_dns = allow_transparent_proxy_fake_dns,
    )


async def fetch_public_redirect(
    url: str, *, allowed_hosts: Collection[str], timeout_seconds: float = REQUEST_TIMEOUT_SECONDS
) -> str | None:
    response = await _fetch_with_pinned_redirects(
        url,
        allowed_hosts   = allowed_hosts,
        allowed_schemes = {"https"},
        timeout_seconds = timeout_seconds,
        redirect_only   = True,
    )
    return response.url if response else None


async def _fetch_with_pinned_redirects(
    url: str,
    *,
    timeout_seconds: float,
    headers: Mapping[str, str] | None       = None,
    allowed_hosts: Collection[str] | None   = None,
    allowed_schemes: Collection[str] | None = None,
    allow_transparent_proxy_fake_dns: bool  = False,
    max_bytes: int | None                   = None,
    redirect_only: bool                     = False,
    types: set[str] | None                  = None,
    prefixes: tuple[str, ...]               = (),
    byte_range: tuple[int, int] | None      = None,
) -> BoundedHttpResponse | None:
    timeout_seconds = _positive_seconds(timeout_seconds)
    identity        = max_bytes is not None or any(
        k.casefold() == "accept-encoding" and v.strip().casefold() == "identity"
        for k, v in (headers or {}).items()
    )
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

    policy = RedirectPolicy(
        max_hops         = MAX_REDIRECTS,
        same_origin_only = False,
        allowed_schemes  = frozenset(normalized_schemes or ALLOWED_SCHEMES),
    )
    validate_public_url(url)
    route = _RequestRoute(
        "GET",
        url,
        headers,
        "identity" if identity else "gzip, deflate",
        None,
        policy,
        (206 if byte_range else 200,),
        frozenset(),
        public_url=True,
    )
    async with asyncio.timeout(timeout_seconds):
        while True:
            # 不能复用上一跳的解析结果：每个重定向目标都必须重新解析并固定地址，
            # 否则攻击者可借下一跳或 DNS 重绑定绕过首次校验。
            parsed = validate_public_url(route.url)
            host   = _canonical_host(parsed.hostname)
            if fake_dns_hostname is not None and parsed.scheme != "https":
                raise UnsafeUrlError("transparent proxy fake DNS requires HTTPS")
            addresses = await resolve_public_host(
                host,
                DEFAULT_PORTS[parsed.scheme],
                allow_transparent_proxy_fake_dns=fake_dns_hostname == host,
            )
            if (
                normalized_schemes is not None
                and parsed.scheme.casefold() not in normalized_schemes
            ):
                raise UnsafeUrlError("URL scheme is not allowed")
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
                        route.url,
                        headers         = route.headers,
                        allow_redirects = False,
                    ) as response:
                        if response.status in _REDIRECT_STATUSES and not response.headers.get(
                            "Location"
                        ):
                            return None
                        try:
                            moved = route.redirected(response, response.status)
                        except HttpStatusError:
                            return None
                        except RedirectPolicyError as exc:
                            raise UnsafeUrlError(f"invalid redirect URL: {exc}") from exc
                        except ValueError:
                            raise UnsafeUrlError("invalid redirect URL") from None
                        if moved and not redirect_only:
                            continue
                        if redirect_only:
                            if not moved:
                                return None
                            target = validate_public_url(route.url)
                            if normalized_hosts is None or not _host_allowed(
                                _canonical_host(target.hostname), normalized_hosts
                            ):
                                raise UnsafeUrlError("redirect target is not allowed")
                            return BoundedHttpResponse(
                                route.url, response.status, b"", None, response.headers
                            )
                        result = await _read_public_response(
                            response, route.url, max_bytes, types, prefixes
                        )
                        if byte_range and result:
                            _check_content_range(
                                result.headers.get("Content-Range", ""),
                                byte_range,
                                len(result.body),
                            )
                        return result
            finally:
                await resolver.close()
                await connector.close()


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
) -> BoundedHttpResponse | None:
    """``allowed_hosts`` 每一跳都检查；以点开头的项（``.example.com``）放行这个域名和它的子域。"""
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

    return await _fetch_with_pinned_redirects(
        url,
        headers                          = headers,
        max_bytes                        = max_bytes,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allowed_schemes                  = allowed_schemes,
        allow_transparent_proxy_fake_dns = allow_transparent_proxy_fake_dns,
        types                            = normalized_types,
        prefixes                         = normalized_prefixes,
        byte_range                       = byte_range,
    )


def _check_content_range(header: str, requested: tuple[int, int], size: int) -> None:
    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", header)
    if match:
        first, last, total = map(int, match.groups())
        if (
            first == requested[0]
            and last == min(requested[1], total - 1)
            and first <= last
            and size == last - first + 1
        ):
            return
    raise SafeHttpError("invalid byte range response")
