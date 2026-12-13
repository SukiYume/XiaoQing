"""以真实应用启动的 OneBot 反向连接，以及向它发请求的客户端。"""

import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import ClientResponse, ClientSession

from core.app import XiaoQingApp
from core.sdk.delivery import DeliveryReceipt
from core.sdk.types import CanonicalAction, CanonicalEvent
from tests.helpers.app_test_support import update_settings_file
from tests.helpers.assertions import message_action

Processor = Callable[[CanonicalEvent], Awaitable[CanonicalAction | None]]


@contextlib.asynccontextmanager
async def onebot_app(
    root: Path, process: Processor, channel: dict[str, Any], **config: Any
) -> AsyncIterator[XiaoQingApp]:
    """按 ``channel`` 配置启动应用，接纳的事件交给 ``process``；排队、收发和回执走生产代码。"""

    update_settings_file(
        root / "config/config.json", {"channels": {"qq": {"type": "onebot", **channel}}, **config}
    )
    update_settings_file(
        root / "config/secrets.json",
        {"channels": {"qq": {"inbound_token": "test_token", "onebot_token": "test_token"}}},
    )
    app                         = XiaoQingApp(root)
    app.channel_manager.process = process
    try:
        await app.start()
        yield app
    finally:
        await app.stop()


@contextlib.asynccontextmanager
async def inbound_session(
    root: Path, port: int, process: Processor, **channel: Any
) -> AsyncIterator[ClientSession]:
    """HTTP 和 WebSocket 共用 ``port`` 的反向连接，交出指向它的客户端。"""

    listen = {
        "inbound_http_base": f"http://127.0.0.1:{port}",
        "inbound_ws_uri"   : f"ws://127.0.0.1:{port}/ws",
    }
    async with (
        onebot_app(root, process, {**listen, **channel}),
        ClientSession(base_url=f"http://127.0.0.1:{port}") as session,
    ):
        yield session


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
    request_headers = {**auth_headers(token), **(headers or {})}
    async with session.request(method, path, headers=request_headers, **kwargs) as response:
        await response.read()
        return response


async def post_event(
    session: ClientSession, payload: Any, *, mode: str = "actions"
) -> ClientResponse:
    """POST /event；默认要求把动作列表放进响应正文。"""

    return await http_request(
        session, "POST", "/event", headers={"X-XiaoQing-Response-Mode": mode}, json=payload
    )


def onebot_message_payload(text: str = "/help", **overrides: Any) -> dict[str, Any]:
    return {
        "post_type"   : "message",
        "message_type": "private",
        "user_id"     : 10001,
        "raw_message" : text,
        "message"     : [{"type": "text", "data": {"text": text}}],
        **overrides,
    }


def recorded_receipt(outcomes: list[bool | None]) -> DeliveryReceipt:
    """把结算结果记进 ``outcomes``：送达 True、明确失败 False、未知 None。"""

    return DeliveryReceipt(
        commit   = lambda: outcomes.append(True),
        rollback = lambda: outcomes.append(False),
        unknown  = lambda: outcomes.append(None),
    )


async def echo(event: CanonicalEvent) -> CanonicalAction:
    """原样回一句话给发送者。"""

    return message_action(event.raw_text, user_id=event.user_id)


async def ignore(_event: CanonicalEvent) -> None:
    return None
