"""本机入站服务器、HTTP 客户端与事件排队观察器。"""

import contextlib
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientResponse, ClientSession

from core.server import (
    InboundServer,
    _InboundEventDispatcher,
    _parse_positive_int,
)


class StandaloneInboundServer(InboundServer):
    """测试里单独起的入站服务器，自己带一个事件分发器并管它的启停。

    生产上分发器由 ``InboundManager`` 建好交给服务器；这里替测试做同一件事。事件处理函数
    在执行时才从 ``server.handler`` 取，测试中途换掉它也生效。
    """

    def __init__(self, host: str, port: int, token: str, handler: Any, **options: Any) -> None:
        dispatcher = _InboundEventDispatcher(
            self._call_current_handler,
            max_workers=max(1, _parse_positive_int(options.get("ws_max_workers", 8), default=1)),
            queue_size=_parse_positive_int(options.get("ws_queue_size", 200), default=200),
        )
        super().__init__(host, port, token, handler, event_dispatcher=dispatcher, **options)

    async def _call_current_handler(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        return await self.handler(payload)

    async def start(self, *, accept_events: bool = True) -> None:
        await super().start(accept_events=accept_events)
        await self._event_dispatcher.start()

    async def stop(self) -> None:
        try:
            await super().stop()
        finally:
            self._event_dispatcher._drain_timeout_seconds = self._handler_drain_timeout_seconds
            await self._event_dispatcher.stop()


def auth_headers(token: str | None = "test_token") -> dict[str, str]:
    """HTTP 请求头：带令牌时为 Bearer 鉴权，``None`` 表示不带鉴权。"""

    return {} if token is None else {"Authorization": f"Bearer {token}"}


async def http_request(
    session: ClientSession,
    method: str,
    path: str,
    *,
    token: str | None              = "test_token",
    headers: dict[str, str] | None = None,
    **kwargs: Any,
) -> ClientResponse:
    """对真实启动的服务器发一次请求；``token`` 为 ``None`` 时不带鉴权头。"""

    request_headers = {**auth_headers(token), **(headers or {})}
    async with session.request(method, path, headers=request_headers, **kwargs) as response:
        await response.read()
        return response


async def post_event(
    session: ClientSession,
    payload: Any,
    *,
    token: str | None = "test_token",
    **kwargs: Any,
) -> ClientResponse:
    """POST /event；响应模式取 ``actions``，正文带回处理器返回的动作列表。"""

    headers = {"X-XiaoQing-Response-Mode": "actions", **kwargs.pop("headers", {})}
    return await http_request(
        session, "POST", "/event", token=token, headers=headers, json=payload, **kwargs
    )


@contextlib.asynccontextmanager
async def serving(server: InboundServer) -> AsyncIterator[ClientSession]:
    """在 ``server.port`` 上真实启动服务器，交出指向它的 HTTP 客户端；退出时一定停掉。"""

    await server.start()
    try:
        async with ClientSession(base_url=f"http://{server.host}:{server.port}") as session:
            yield session
    finally:
        await server.stop()


def onebot_message_payload(text: str = "/help") -> dict[str, Any]:
    return {
        "post_type"   : "message",
        "message_type": "private",
        "user_id"     : 10001,
        "raw_message" : text,
        "message"     : [{"type": "text", "data": {"text": text}}],
    }


@pytest.fixture
def mock_handler():
    """返回一项固定 OneBot 动作的异步处理器。"""

    return AsyncMock(return_value=[{"action": "test", "params": {}}])


@pytest.fixture
def sample_server(mock_handler, unused_tcp_port):
    """空闲端口上的 InboundServer：构造后未启动，用 ``serving`` 启动。"""
    return make_server(mock_handler, unused_tcp_port)


def make_server(
    mock_handler,
    port: int,
    token: str = "test_token",
    **options: Any,
) -> InboundServer:
    """在指定的本机端口创建测试服务器。"""
    options.setdefault("ws_max_workers", 2)
    options.setdefault("ws_queue_size", 10)
    return StandaloneInboundServer("127.0.0.1", port, token, mock_handler, **options)
