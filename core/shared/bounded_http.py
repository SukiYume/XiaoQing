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
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass
from typing import Any
from urllib.parse import SplitResult, urljoin, urlsplit
from xml.parsers import expat

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from multidict import CIMultiDict, CIMultiDictProxy

from core.shared.text import has_control_characters

_REDIRECT_STATUSES        = frozenset({301, 302, 303, 307, 308})
_DEFAULT_SUCCESS_STATUSES = frozenset({200})
_MEDIA_TYPE               = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+/[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
_CHARSET                  = re.compile(r"[A-Za-z0-9._-]{1,64}\Z")
# Referer 不是凭据，浏览器跨源重定向时也会带上；B站 媒体 CDN 把 Range 请求 302 到边缘节点后，
# 边缘节点没有 Referer 就返回 403。
_CROSS_ORIGIN_HEADER_ALLOWLIST = frozenset(
    {"accept", "accept-encoding", "accept-language", "range", "referer", "user-agent"}
)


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


@dataclass(frozen=True, slots=True)
class BodyLimits:
    max_wire_bytes         : int = 2 * 1024 * 1024
    max_decoded_bytes      : int = 4 * 1024 * 1024
    max_decompression_ratio: int = 20
    ratio_grace_bytes      : int = 64 * 1024
    chunk_bytes            : int = 64 * 1024


@dataclass(frozen=True, slots=True)
class MimePolicy:
    exact              : frozenset[str] = frozenset()
    type_prefixes      : frozenset[str] = frozenset()
    structured_suffixes: frozenset[str] = frozenset()
    allow_missing      : bool           = False

    def accepts(self, media_type: str | None) -> bool:
        if media_type is None:
            return self.allow_missing
        return (
            media_type in self.exact
            or media_type.startswith(tuple(self.type_prefixes))
            or (
                media_type.startswith("application/")
                and media_type.endswith(tuple(self.structured_suffixes))
            )
        )


@dataclass(frozen=True, slots=True)
class RedirectPolicy:
    max_hops                     : int                   = 0
    allowed_schemes              : frozenset[str]        = frozenset({"https"})
    allowed_origins              : frozenset[str] | None = None
    same_origin_only             : bool                  = True
    allow_https_upgrade_same_host: bool                  = False


@dataclass(frozen=True, slots=True)
class JsonLimits:
    max_bytes       : int = 4 * 1024 * 1024
    max_depth       : int = 32
    max_nodes       : int = 20_000
    max_string_chars: int = 256_000
    max_number_chars: int = 4_096


@dataclass(frozen=True, slots=True)
class XmlLimits:
    max_bytes          : int = 8 * 1024 * 1024
    max_depth          : int = 64
    max_nodes          : int = 50_000
    max_attributes     : int = 100_000
    max_attribute_chars: int = 1_000_000
    max_name_chars     : int = 512
    max_text_chars     : int = 1_000_000


@dataclass(frozen=True, slots=True)
class BoundedHttpResponse:
    url       : str
    status    : int
    body      : bytes
    charset   : str | None
    headers   : Mapping[str, str]
    media_type: str | None = None


JSON_MIME_POLICY = MimePolicy(
    exact=frozenset({"application/json"}), structured_suffixes=frozenset({"+json"})
)
HTML_MIME_POLICY = MimePolicy(exact=frozenset({"text/html", "application/xhtml+xml"}))
XML_MIME_POLICY = MimePolicy(
    exact=frozenset({"application/xml", "text/xml"}), structured_suffixes=frozenset({"+xml"})
)
NO_REDIRECTS = RedirectPolicy()


def _canonical_host(hostname: str | None) -> str:
    """去掉末尾的点并按大小写折叠：主机允许名单、同源判断和假 DNS 判断共用的写法。"""

    return (hostname or "").rstrip(".").casefold()


def _single_header(headers: Mapping[str, str], name: str) -> str | None:
    """读取只允许出现一次的响应头；重复出现就拒绝。"""

    values = [value for key, value in headers.items() if key.casefold() == name.casefold()]
    if len(values) > 1:
        raise ResponseFormatError(f"duplicate {name} header")
    return values[0] if values else None


def _parse_content_type(headers: Mapping[str, str]) -> tuple[str | None, str | None]:
    raw_value = _single_header(headers, "Content-Type")
    if not raw_value:
        return None, None
    if len(raw_value) > 512:
        raise ResponseFormatError("invalid Content-Type header")
    parts      = [part.strip() for part in raw_value.split(";")]
    media_type = parts[0].casefold()
    if not _MEDIA_TYPE.fullmatch(media_type):
        raise ResponseFormatError("invalid Content-Type header")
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


class _ResponseBody:
    """两种传输共用字节计数和解压路径。读取时限制传输量，解压器单次最多输出预算加一字节。"""

    def __init__(self, response: Any, limits: BodyLimits, mime_policy: MimePolicy | None):
        self.url      = str(getattr(response, "url", ""))
        self.response = response
        self.limits   = limits
        self.media_type, self.charset = _parse_content_type(response.headers)
        if mime_policy is not None and not mime_policy.accepts(self.media_type):
            raise ResponseFormatError("response content type is not allowed")
        raw_encoding = _single_header(response.headers, "Content-Encoding") or "identity"
        if "," in raw_encoding:
            raise ResponseFormatError("multiple content encodings are not supported")
        self.encoding = raw_encoding.strip().casefold() or "identity"
        if self.encoding == "x-gzip":
            self.encoding = "gzip"
        if self.encoding not in {"identity", "gzip", "deflate"}:
            raise ResponseFormatError("unsupported content encoding")
        self.wire = bytearray()
        declared  = _single_header(response.headers, "Content-Length")
        if declared:
            try:
                size = int(declared)
            except ValueError as exc:
                raise ResponseFormatError("invalid Content-Length header") from exc
            if size < 0:
                raise ResponseFormatError("invalid Content-Length header")
            self._check_size(size, "declared response body")

    def _check_size(self, size: int, label: str) -> None:
        if size > self.limits.max_wire_bytes:
            raise ResponseLimitError(f"{label} is too large")
        if self.encoding == "identity" and size > self.limits.max_decoded_bytes:
            raise ResponseLimitError("decoded response body is too large")

    def feed(self, chunk: bytes) -> None:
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
        return BoundedHttpResponse(
            self.url,
            int(getattr(response, "status", getattr(response, "status_code", 0))),
            body,
            self.charset,
            CIMultiDictProxy(CIMultiDict(response.headers.items())),
            self.media_type,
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


def _remaining_seconds(deadline_monotonic: float) -> float:
    """距总截止时间还剩的秒数；已经过期就抛出。重定向和流式读取共用同一截止时间。"""

    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise ResponseTransportError("response total timeout exceeded")
    return remaining


def _raw_chunks(raw: Any, chunk_bytes: int, deadline_monotonic: float) -> Iterable[bytes]:
    """逐次取出已到达的原始字节。

    ``stream(n)`` 要凑满 ``n`` 字节或读到 EOF 才返回；远端以小块持续滴入时，每次 socket
    等待都满足读取超时，总截止时间迟迟得不到检查。``read1`` 每次最多一次底层读取，
    截止时间因此在每个到达的小块之间都会生效；同时把 socket 超时压到剩余预算以内。
    """

    read1 = getattr(raw, "read1", None)
    if read1 is None:
        yield from raw.stream(chunk_bytes, decode_content=False)
        return
    sock = getattr(
        getattr(getattr(getattr(raw, "_fp", None), "fp", None), "raw", None), "_sock", None
    )
    while True:
        remaining = _remaining_seconds(deadline_monotonic)
        if sock is not None:
            current = sock.gettimeout()
            if current is None or current > remaining:
                sock.settimeout(max(0.001, remaining))
        chunk = read1(chunk_bytes, decode_content=False)
        if not chunk:
            return
        yield chunk


async def read_aiohttp_response(
    response: Any, *, limits: BodyLimits, mime_policy: MimePolicy | None = None
) -> BoundedHttpResponse:
    return await _ResponseBody(response, limits, mime_policy).read_async()


def _read_requests_response(
    response: Any, limits: BodyLimits, mime_policy: MimePolicy | None, deadline_monotonic: float
) -> BoundedHttpResponse:
    body = _ResponseBody(response, limits, mime_policy)
    try:
        response.raw.decode_content = False
        for chunk in _raw_chunks(response.raw, limits.chunk_bytes, deadline_monotonic):
            _remaining_seconds(deadline_monotonic)
            body.feed(chunk)
        _remaining_seconds(deadline_monotonic)
    except BoundedHttpError:
        raise
    except Exception as exc:
        raise ResponseTransportError("response body transport failed") from exc
    return body.finish()


def _origin_from_url(url: str) -> tuple[str, str, int]:
    try:
        parsed = urlsplit(url)
        port   = parsed.port
    except ValueError as exc:
        raise RedirectPolicyError("invalid request URL") from exc
    scheme = parsed.scheme.casefold()
    host   = _canonical_host(parsed.hostname)
    if scheme not in {"http", "https"} or not host:
        raise RedirectPolicyError("request URL must be absolute HTTP(S)")
    if parsed.username is not None or parsed.password is not None:
        raise RedirectPolicyError("request URL userinfo is not allowed")
    return scheme, host, port or (443 if scheme == "https" else 80)


def _redirect_target(
    *, current_url: str, location: str, policy: RedirectPolicy
) -> tuple[str, bool]:
    target_url     = urljoin(current_url, location)
    current_origin = _origin_from_url(current_url)
    target_origin  = _origin_from_url(target_url)
    if current_origin[0] == "https" and target_origin[0] != "https":
        raise RedirectPolicyError("HTTPS redirect downgrade is not allowed")
    if target_origin[0] not in policy.allowed_schemes:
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


class _RequestRoute:
    """同步和异步传输逐跳使用同一请求选项、状态码策略和凭据过滤。"""

    def __init__(
        self,
        method: str,
        url: str,
        headers: Mapping[str, str] | None,
        accept_encoding: str,
        options: Mapping[str, Any] | None,
        policy: RedirectPolicy,
        statuses: Collection[int],
    ) -> None:
        _origin_from_url(url)
        self.method  = method.upper()
        self.url     = url
        self.options = dict(options or {})
        self.headers = {
            key: value
            for key, value in (headers or {}).items()
            if key.casefold() != "accept-encoding"
        } | {"Accept-Encoding": accept_encoding}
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
            self.headers        = {
                k: v
                for k, v in self.headers.items()
                if k.casefold() in _CROSS_ORIGIN_HEADER_ALLOWLIST
            }
            for name in ("auth", "cookies", "cert", "data", "json", "files"):
                self.options.pop(name, None)
        self.hop += 1
        return True


def _positive_seconds(value: Any) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError("timeout must be a positive finite number")
    return seconds


def _close_response(response: Any) -> None:
    close = getattr(response, "close", None)
    if callable(close):
        close()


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
        method, url, headers, accept_encoding, request_kwargs, redirect_policy, success_statuses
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
    headers: Mapping[str, str] | None        = None,
    request_kwargs: Mapping[str, Any] | None = None,
    session: Any                             = None,
    total_timeout_seconds: float | None      = None,
) -> BoundedHttpResponse:
    import requests
    from requests.adapters import TimeoutSauce

    route = _RequestRoute(
        method,
        url,
        headers,
        "gzip, deflate",
        request_kwargs,
        redirect_policy,
        _DEFAULT_SUCCESS_STATUSES,
    )
    configured = route.options.setdefault("timeout", 30.0)
    connect, read = (
        configured if isinstance(configured, (tuple, list)) else (configured, configured)
    )
    budget   = configured if total_timeout_seconds is None else total_timeout_seconds
    deadline = time.monotonic() + (
        sum(map(_positive_seconds, budget))
        if isinstance(budget, (tuple, list))
        else _positive_seconds(budget)
    )
    transport = requests if session is None else session
    while True:
        remaining                = _remaining_seconds(deadline)
        route.options["timeout"] = TimeoutSauce(
            total   = remaining,
            connect = remaining if connect is None else min(_positive_seconds(connect), remaining),
            read    = remaining if read is None else min(_positive_seconds(read), remaining),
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
                _remaining_seconds(deadline)
                if not route.redirected(response, response.status_code):
                    return _read_requests_response(response, limits, mime_policy, deadline)
            finally:
                _close_response(response)


def _body_bytes(source: BoundedHttpResponse | bytes | bytearray | memoryview) -> bytes:
    return source.body if isinstance(source, BoundedHttpResponse) else bytes(source)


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
            text, parse_float=number, parse_int=number, object_pairs_hook=object_pairs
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
    source: BoundedHttpResponse | bytes | bytearray | memoryview, *, limits: XmlLimits = XmlLimits()
) -> bytes:
    body = _body_bytes(source)
    if len(body) > limits.max_bytes:
        raise ResponseLimitError("XML response body is too large")
    if expat.version_info < (2, 7, 2):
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

    def start_element(element: str, attrs: Mapping[str, str]) -> None:
        nonlocal depth, attributes, attribute_chars
        depth += 1
        account_node()
        attributes += len(attrs)
        if len(element) > limits.max_name_chars:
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

    def reject_doctype(*_args: Any) -> None:
        raise ResponseFormatError("XML DTD and entity declarations are not allowed")

    parser.StartElementHandler          = start_element
    parser.EndElementHandler            = end_element
    parser.CharacterDataHandler         = character_data
    parser.CommentHandler               = comment
    parser.ProcessingInstructionHandler = processing_instruction
    parser.StartDoctypeDeclHandler      = reject_doctype
    try:
        parser.Parse(body, True)
    except expat.ExpatError as exc:
        raise ResponseFormatError("invalid XML response") from exc
    return body


ALLOWED_SCHEMES                      = {"http", "https"}
DEFAULT_PORTS                        = {"http": 80, "https": 443}
MAX_REDIRECTS                        = 3
MAX_RESPONSE_BYTES                   = 2 * 1024 * 1024
REQUEST_TIMEOUT_SECONDS              = 10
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
    host   = _canonical_host(parsed.hostname)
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
    host: str, port: int, *, allow_transparent_proxy_fake_dns: bool = False
) -> tuple[str, ...]:
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM, family=socket.AF_UNSPEC
        )
    except socket.gaierror as exc:
        raise UnsafeUrlError("hostname could not be resolved") from exc

    addresses: dict[str, None] = {}
    for info in infos:
        address = str(info[4][0])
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


async def validate_public_fetch_target(url: str) -> tuple[SplitResult, tuple[str, ...]]:
    parsed    = validate_public_url(url)
    addresses = await resolve_public_host(
        parsed.hostname or "", parsed.port or DEFAULT_PORTS[parsed.scheme.lower()]
    )
    return parsed, addresses


class _PinnedResolver(AbstractResolver):
    """解析器只能返回这一跳已通过校验的地址。"""

    def __init__(self, hostname: str, addresses: tuple[str, ...]) -> None:
        self._hostname  = _canonical_host(hostname)
        self._addresses = addresses

    async def resolve(
        self, host: str, port: int = 0, family: socket.AddressFamily = socket.AF_UNSPEC
    ) -> list[ResolveResult]:
        if _canonical_host(host) != self._hostname:
            raise OSError("resolver hostname mismatch")

        records: list[ResolveResult] = []
        for address in self._addresses:
            ip             = ipaddress.ip_address(address)
            address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
            if family not in (socket.AF_UNSPEC, address_family):
                continue
            records.append(
                ResolveResult(
                    hostname=host, host=address, port=port, family=address_family, proto=0, flags=0
                )
            )
        if not records:
            raise OSError("no validated address matches requested family")
        return records

    async def close(self) -> None:
        return None


def _host_allowed(host: str, allowed: Collection[str]) -> bool:
    """主机在允许名单里：以点开头的项（``.example.com``）放行这个域名和它的全部子域，其余项要完全相同。

    ``host`` 和名单项都已经过 ``_canonical_host``；以点开头的项保留开头的点。
    """

    return any(
        host == entry or (entry.startswith(".") and (host == entry[1:] or host.endswith(entry)))
        for entry in allowed
    )


_PublicReader = Callable[[aiohttp.ClientResponse, str], Awaitable[BoundedHttpResponse | None]]


async def _fetch_with_pinned_redirects(
    url: str,
    *,
    headers: Mapping[str, str] | None,
    timeout_seconds: float,
    allowed_hosts: Collection[str] | None,
    allowed_schemes: Collection[str] | None,
    allow_transparent_proxy_fake_dns: bool,
    identity: bool,
    status: int,
    read: _PublicReader | None,
) -> BoundedHttpResponse | None:
    """逐跳校验目标、重新解析并固定地址后取 ``url``，把最终响应交给 ``read``。

    ``read`` 为 ``None`` 时不读正文，只返回第一跳重定向的目标；没有重定向时返回 ``None``。
    ``allowed_hosts`` 每一跳都检查。
    """

    timeout_seconds = _positive_seconds(timeout_seconds)
    timeout = aiohttp.ClientTimeout(total=timeout_seconds, sock_read=min(5, timeout_seconds))
    hosts = None
    if allowed_hosts is not None:
        hosts = {_canonical_host(host) for host in allowed_hosts}
    first = validate_public_url(url)
    # 假 DNS 的许可只属于起始主机，且每一跳都必须是 HTTPS。
    fake_dns_host = None
    if allow_transparent_proxy_fake_dns:
        if hosts is None:
            raise ValueError("transparent proxy fake DNS requires an explicit host allowlist")
        fake_dns_host = _canonical_host(first.hostname)
    policy = RedirectPolicy(
        max_hops         = MAX_REDIRECTS,
        same_origin_only = False,
        allowed_schemes  = frozenset(allowed_schemes or ALLOWED_SCHEMES),
    )
    route = _RequestRoute(
        "GET", url, headers, "identity" if identity else "gzip, deflate", None, policy, (status,)
    )
    async with asyncio.timeout(timeout_seconds):
        while True:
            # 不能复用上一跳的解析结果：每个重定向目标都必须重新解析并固定地址，
            # 否则攻击者可借下一跳或 DNS 重绑定绕过首次校验。
            parsed = validate_public_url(route.url)
            host   = _canonical_host(parsed.hostname)
            if fake_dns_host is not None and parsed.scheme != "https":
                raise UnsafeUrlError("transparent proxy fake DNS requires HTTPS")
            addresses = await resolve_public_host(
                host,
                DEFAULT_PORTS[parsed.scheme],
                allow_transparent_proxy_fake_dns=fake_dns_host == host,
            )
            if allowed_schemes is not None and parsed.scheme not in allowed_schemes:
                raise UnsafeUrlError("URL scheme is not allowed")
            if hosts is not None and not _host_allowed(host, hosts):
                raise UnsafeUrlError("URL host is not allowed")

            connector = aiohttp.TCPConnector(
                resolver=_PinnedResolver(host, addresses), use_dns_cache=False, force_close=True
            )
            async with (
                aiohttp.ClientSession(
                    connector=connector, timeout=timeout, auto_decompress=False, trust_env=False
                ) as session,
                session.get(route.url, headers=route.headers, allow_redirects=False) as response,
            ):
                if response.status in _REDIRECT_STATUSES and not response.headers.get("Location"):
                    return None
                try:
                    moved = route.redirected(response, response.status)
                except HttpStatusError:
                    return None
                except RedirectPolicyError as exc:
                    raise UnsafeUrlError(f"invalid redirect URL: {exc}") from exc
                except ValueError:
                    raise UnsafeUrlError("invalid redirect URL") from None
                if read is not None:
                    if moved:
                        continue
                    try:
                        return await read(response, route.url)
                    except BoundedHttpError as exc:
                        raise SafeHttpError(str(exc)) from exc
                if not moved:
                    return None
                target = validate_public_url(route.url)
                if hosts is None or not _host_allowed(_canonical_host(target.hostname), hosts):
                    raise UnsafeUrlError("redirect target is not allowed")
                return BoundedHttpResponse(route.url, response.status, b"", None, response.headers)


async def _read_public_html(
    response: aiohttp.ClientResponse, url: str
) -> BoundedHttpResponse | None:
    reader = _ResponseBody(
        response,
        BodyLimits(max_wire_bytes=MAX_RESPONSE_BYTES, max_decoded_bytes=MAX_RESPONSE_BYTES),
        None,
    )
    if not HTML_MIME_POLICY.accepts(reader.media_type):
        return None
    reader.url = url
    return await reader.read_async()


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
        allowed_schemes                  = None,
        allow_transparent_proxy_fake_dns = allow_transparent_proxy_fake_dns,
        identity                         = any(
            key.casefold() == "accept-encoding" and value.strip().casefold() == "identity"
            for key, value in (headers or {}).items()
        ),
        status = 200,
        read   = _read_public_html,
    )


async def fetch_public_redirect(
    url: str, *, allowed_hosts: Collection[str], timeout_seconds: float = REQUEST_TIMEOUT_SECONDS
) -> str | None:
    response = await _fetch_with_pinned_redirects(
        url,
        headers                          = None,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allowed_schemes                  = {"https"},
        allow_transparent_proxy_fake_dns = False,
        identity                         = False,
        status                           = 200,
        read                             = None,
    )
    return response.url if response else None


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

    if byte_range is not None:
        start, end = byte_range
        if not 0 <= start <= end or end - start + 1 > max_bytes:
            raise ValueError("byte_range must fit the response byte budget")
        headers = {**(headers or {}), "Range": f"bytes={start}-{end}"}

    async def read(response: aiohttp.ClientResponse, final_url: str) -> BoundedHttpResponse | None:
        reader = _ResponseBody(response, BodyLimits(max_bytes, max_bytes, 1, 1), None)
        media  = reader.media_type or ""
        if reader.encoding != "identity":
            raise SafeHttpError("encoded binary responses are not allowed")
        if (allowed_content_types is not None and media not in allowed_content_types) or (
            allowed_content_type_prefixes and not media.startswith(allowed_content_type_prefixes)
        ):
            raise SafeHttpError("response content type is not allowed")
        reader.url     = final_url
        reader.charset = None
        result         = await reader.read_async()
        if byte_range is not None:
            _check_content_range(
                result.headers.get("Content-Range", ""), byte_range, len(result.body)
            )
        return result

    return await _fetch_with_pinned_redirects(
        url,
        headers                          = headers,
        timeout_seconds                  = timeout_seconds,
        allowed_hosts                    = allowed_hosts,
        allowed_schemes                  = allowed_schemes,
        allow_transparent_proxy_fake_dns = allow_transparent_proxy_fake_dns,
        identity                         = True,
        status                           = 206 if byte_range else 200,
        read                             = read,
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
