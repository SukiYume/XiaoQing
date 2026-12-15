"""面向外部 Bridge 的标准 JSON 事件、动作与关联回执。"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Mapping
from typing import Any, Literal

from aiohttp import ClientConnectorError, ClientError, ClientTimeout, WSMsgType, web
from pydantic import Field, ValidationInfo, field_validator

from core.channels.base import (
    ChannelCapabilities,
    ChannelConfig,
    ChannelRuntime,
    InboundEventUnavailable,
    plain_command,
    required_secret,
    split_text_action,
    start_listener,
)
from core.sdk.delivery import ActionCancelledAfterCommit
from core.sdk.types import CanonicalAction, CanonicalEvent
from core.shared.bounded_http import (
    BodyLimits,
    BoundedHttpError,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.config import verify_bearer_token
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)


class GenericConfig(ChannelConfig):
    type: Literal["generic"]
    # 监听地址的校验要读它，所以写在 listen 前面。
    trusted_tls_proxy  : bool = False
    listen             : str
    action_url         : str | None = None
    ack_timeout_seconds: float = Field(default=10, gt=0, le=300)

    @field_validator("listen")
    @classmethod
    def check_listener(cls, value: str, info: ValidationInfo) -> str:
        return cls.listener(value, "http", info.data.get("trusted_tls_proxy", False))

    @field_validator("action_url")
    @classmethod
    def check_url(cls, value: str) -> str:
        return cls.endpoint(value, remote_tls=True)


class Adapter:
    config_model     = GenericConfig
    command_segments = staticmethod(plain_command)
    platform         = "generic"
    capabilities     = ChannelCapabilities(4096)

    def __init__(
        self,
        channel_id: str,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        runtime: ChannelRuntime,
    ) -> None:
        self.channel_id = channel_id
        self.config = config
        self.session = runtime.http_session
        self.receive = runtime.receive
        self.token = required_secret(secrets, "inbound_token")
        self.action_url = config.get("action_url", "")
        self.outbound_token = required_secret(secrets, "outbound_token") if self.action_url else ""
        self.ack_timeout = config.get("ack_timeout_seconds", 10)
        self.runner: web.AppRunner | None = None
        self.socket: web.WebSocketResponse | None = None
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.tasks: set[asyncio.Task[None]] = set()

    def _authorize(self, request: web.Request) -> None:
        if not verify_bearer_token(request.headers.get("Authorization", ""), self.token):
            raise web.HTTPUnauthorized()

    def _event(self, payload: Any) -> CanonicalEvent:
        event: CanonicalEvent = CanonicalEvent.model_validate(payload)
        if event.channel_id != self.channel_id or event.platform != self.platform:
            raise ValueError("bridge channel mismatch")
        return event

    async def _http(self, request: web.Request) -> web.Response:
        self._authorize(request)
        try:
            event = self._event(parse_bounded_json(await request.read()))
        except (ValueError, BoundedHttpError):
            raise web.HTTPBadRequest() from None
        try:
            await asyncio.shield(self.receive(event))
        except InboundEventUnavailable:
            raise web.HTTPServiceUnavailable() from None
        return web.json_response({"accepted": True})

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        self._authorize(request)
        if self.socket is not None:
            raise web.HTTPConflict()
        self.socket = socket = web.WebSocketResponse(max_msg_size=1 << 20)
        try:
            await socket.prepare(request)
            async for msg in socket:
                if msg.type != WSMsgType.TEXT:
                    break
                try:
                    payload = parse_bounded_json(msg.data.encode())
                    if isinstance(payload, dict) and "echo" in payload:
                        future = self.pending.get(str(payload["echo"]))
                        if future and not future.done() and type(payload.get("delivered")) is bool:
                            future.set_result(payload)
                        continue
                    event = self._event(payload)
                except (ValueError, BoundedHttpError):
                    await socket.close(code=1008)
                    break
                task = asyncio.create_task(self._receive_ws(socket, event))
                self.tasks.add(task)
                task.add_done_callback(self.tasks.discard)
        finally:
            self.socket = None
            for future in self.pending.values():
                if not future.done():
                    future.set_result({})
        return socket

    async def _receive_ws(self, socket: web.WebSocketResponse, event: CanonicalEvent) -> None:
        """处理一条事件；没能处理时告诉对端能不能重发。"""

        try:
            await asyncio.shield(self.receive(event))
            return
        except InboundEventUnavailable:
            retryable = True
        except Exception:
            retryable = False  # 原因已由通道管理器记进日志。
        logger.warning(
            LogEvent(
                "bridge.rejected",
                channel     = self.channel_id,
                reason_code = "retryable" if retryable else "processing_failed",
            )
        )
        try:
            await socket.send_json(
                {"accepted": False, "message_id": event.message_id, "retryable": retryable}
            )
        except (ConnectionError, RuntimeError):
            await socket.close()

    async def start(self) -> None:
        app = web.Application(client_max_size=1 << 20)
        app.add_routes([web.post("/event", self._http), web.get("/ws", self._ws)])
        self.runner = web.AppRunner(app, access_log=None)
        await start_listener(self.runner, self.config["listen"])

    async def stop(self) -> None:
        if self.socket:
            await self.socket.close()
        if self.runner:
            await self.runner.cleanup()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def prepare_actions(self, action: CanonicalAction) -> list[CanonicalAction]:
        return split_text_action(action, self.capabilities.max_text_length)

    async def send_action(self, action: CanonicalAction) -> bool | None:
        echo = uuid.uuid4().hex
        payload = {**action.model_dump(mode="json"), "echo": echo}
        try:
            if self.socket and not self.socket.closed:
                ack = await self._send_ws(self.socket, echo, payload)
            elif self.action_url:
                ack = await self._send_http(payload)
            else:
                return False
        except ClientConnectorError:
            return False
        except (BoundedHttpError, ClientError, OSError):
            return None
        except asyncio.CancelledError as exc:
            raise ActionCancelledAfterCommit from exc
        if (
            not isinstance(ack, dict)
            or ack.get("echo") != echo
            or type(ack.get("delivered")) is not bool
        ):
            return None
        if ack["delivered"]:
            action.record_message_id(ack.get("message_id"))
        return bool(ack["delivered"])

    async def _send_http(self, payload: dict[str, Any]) -> Any:
        response = await aiohttp_request_bounded(
            self.session,
            "POST",
            self.action_url,
            limits         = BodyLimits(),
            headers        = {"Authorization": f"Bearer {self.outbound_token}"},
            request_kwargs = {
                "json"   : payload,
                "timeout": ClientTimeout(total=self.ack_timeout),
            },
        )
        return parse_bounded_json(response)

    async def _send_ws(
        self, socket: web.WebSocketResponse, echo: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """等到同一个 echo 的回执；连接断开时得到空回执。"""

        self.pending[echo] = future = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(self.ack_timeout):
                await socket.send_json(payload)
                return dict(await future)
        finally:
            del self.pending[echo]

    async def request_admin(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        return None

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        return {}

    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]:
        return {}
