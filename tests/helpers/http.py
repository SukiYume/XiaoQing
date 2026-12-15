"""HTTP 边界的测试替身：有界读取的响应和会话、能在当前 aiohttp 上构造响应的 aioresponses，以及最小图片字节。"""

from __future__ import annotations

import base64
import io
import json
from collections.abc import AsyncIterator, Mapping
from typing import Any
from unittest.mock import Mock

from aiohttp import ClientResponse
from aioresponses import CallbackResult, aioresponses
from yarl import URL

from core.shared.bounded_http import BoundedHttpResponse

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def bounded_json_response(payload: object, *, url: str) -> BoundedHttpResponse:
    """构造已经完成有界读取的 UTF-8 JSON 响应。"""

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return BoundedHttpResponse(
        url        = url,
        status     = 200,
        body       = body,
        media_type = "application/json",
        charset    = "utf-8",
        headers    = {"Content-Type": "application/json"},
    )


class AiohttpResponse:
    """提供有界传输读取所需的最小 aiohttp 响应表面。"""

    def __init__(
        self,
        body: bytes,
        *,
        media_type: str,
        status: int                       = 200,
        url: str                          = "https://example.invalid/",
        charset: str | None               = "utf-8",
        headers: Mapping[str, str] | None = None,
    ) -> None:
        self.status         = status
        self.url            = url
        self.closed         = False
        self.content        = self
        self._body          = body
        self.content_length = len(body)
        self.headers        = dict(headers or {})
        content_type        = media_type
        if charset is not None:
            content_type = f"{content_type}; charset={charset}"
        self.headers.setdefault("Content-Type", content_type)
        self.headers.setdefault("Content-Length", str(len(body)))

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for offset in range(0, len(self._body), max(1, size)):
            yield self._body[offset : offset + size]

    async def __aenter__(self) -> AiohttpResponse:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    def close(self) -> None:
        self.closed = True


def aiohttp_text_response(
    text: str, *, media_type: str = "text/plain", **options: Any
) -> AiohttpResponse:
    """编码文本，状态、URL 与响应头由调用方指定。"""
    return AiohttpResponse(text.encode("utf-8"), media_type=media_type, **options)


def aiohttp_json_response(
    payload: object, *, media_type: str = "application/json", **options: Any
) -> AiohttpResponse:
    return aiohttp_text_response(
        json.dumps(payload, ensure_ascii=False), media_type=media_type, **options
    )


class QueuedAiohttpSession:
    """记录标准 ``request`` 调用，并按顺序返回预置响应。"""

    def __init__(self, *responses: AiohttpResponse) -> None:
        self.responses                                       = list(responses)
        self.requests: list[tuple[str, str, dict[str, Any]]] = []

    def queue(self, *responses: AiohttpResponse) -> None:
        self.responses.extend(responses)

    def request(self, method: str, url: str, **kwargs: Any) -> AiohttpResponse:
        normalized_method = method.upper()
        self.requests.append((normalized_method, url, dict(kwargs)))
        if not self.responses:
            raise AssertionError("unexpected HTTP request")
        response = self.responses.pop(0)
        if response.url == "https://example.invalid/":
            response.url = url
        return response


class MockedClientResponse(ClientResponse):
    """aioresponses 按旧签名构造响应；aiohttp 3.14 起多了必填的 ``stream_writer``，这里补上。"""

    def __init__(self, method: str, url: URL, **kwargs: Any) -> None:
        super().__init__(method, url, stream_writer=Mock(), **kwargs)


def callback_result(**kwargs: Any) -> CallbackResult:
    """``aioresponses`` 回调的返回值，响应类同样补上了当前 aiohttp 要求的构造参数。"""

    return CallbackResult(response_class=MockedClientResponse, **kwargs)


class mocked_aiohttp(aioresponses):  # noqa: N801 - 和 aioresponses 一样当上下文管理器用
    """``aioresponses``，登记的响应都能在当前的 aiohttp 上构造出来。"""

    def add(self, url: Any, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("response_class", MockedClientResponse)
        super().add(url, *args, **kwargs)


def image_bytes(
    image_format: str           = "PNG",
    color: tuple[int, int, int] = (1, 2, 3),
    *,
    size: tuple[int, int] = (2, 2),
) -> bytes:
    """生成一个最小 RGB 图片，供格式识别和下载边界测试使用。"""

    from PIL import Image

    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format=image_format)
    return output.getvalue()


def json_session(payload, **options):
    return QueuedAiohttpSession(aiohttp_json_response(payload, **options))
