"""面向外部 Bridge 的标准 JSON 事件、动作与关联回执。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import uuid
from collections.abc import Mapping
from typing import Any, Literal

from aiohttp import ClientConnectorError, ClientError, WSMsgType, web
from pydantic import Field, ValidationInfo, field_validator

from core.channels.admission import InboundEventUnavailable
from core.channels.base import (
    ChannelCapabilities,
    ChannelConfig,
    ChannelRuntime,
    plain_command,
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
    type               : Literal["generic"]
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

    @staticmethod
    def validate_credentials(config: Mapping[str, Any], secrets: Mapping[str, Any]) -> None:
        if (
            not isinstance(secrets.get("inbound_token"), str)
            or not secrets["inbound_token"].strip()
        ):
            raise ValueError("Generic channel requires inbound_token")
        if config.get("action_url") and (
            not isinstance(secrets.get("outbound_token"), str)
            or not secrets["outbound_token"].strip()
        ):
            raise ValueError("generic action_url requires outbound_token")

    def __init__(
        self,
        channel_id: str,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        runtime: ChannelRuntime,
    ) -> None:
        self.channel_id = channel_id
        self.config     = config
        self.token      = secrets.get("inbound_token", "")
        self.validate_credentials(config, secrets)
        self.session                                            = runtime.http_session
        self.outbound_token                                     = secrets.get("outbound_token", "")
        self.action_url                                         = config.get("action_url", "")
        self.receive                                            = runtime.receive
        self.capacity                                           = runtime.admission.capacity
        self.runner: web.AppRunner | None                       = None
        self.socket: web.WebSocketResponse | None               = None
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.tasks: set[asyncio.Task[None]]                     = set()
        self.stopping                                           = False

    def _authorized(self, request: web.Request) -> None:
        if self.stopping:
            raise web.HTTPServiceUnavailable()
        if not verify_bearer_token(request.headers.get("Authorization", ""), self.token):
            raise web.HTTPUnauthorized()

    def _event(self, payload: Any) -> CanonicalEvent:
        event: CanonicalEvent = CanonicalEvent.model_validate(payload)
        if event.channel_id != self.channel_id or event.platform != self.platform:
            raise ValueError("bridge channel mismatch")
        return event

    async def _http(self, request: web.Request) -> web.Response:
        self._authorized(request)
        try:
            event = self._event(parse_bounded_json(await request.read()))
        except (ValueError, BoundedHttpError):
            raise web.HTTPBadRequest() from None
        try:
            await self.receive(event)
        except InboundEventUnavailable:
            raise web.HTTPServiceUnavailable() from None
        return web.json_response({"accepted": True})

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        self._authorized(request)
        if self.socket is not None:
            raise web.HTTPConflict()
        socket = web.WebSocketResponse(max_msg_size=1 << 20)
        self.socket = socket
        try:
            await socket.prepare(request)
            async for msg in socket:
                if msg.type != WSMsgType.TEXT:
                    break
                try:
                    payload = parse_bounded_json(msg.data.encode())
                    if isinstance(payload, dict) and "echo" in payload:
                        future = self.pending.get(payload["echo"])
                        if future and not future.done() and type(payload.get("delivered")) is bool:
                            future.set_result(payload)
                    else:
                        event = self._event(payload)
                        if len(self.tasks) >= self.capacity:
                            await self._reject(socket, event, retryable=True)
                            continue
                        task = asyncio.create_task(self._receive_ws(socket, event))
                        self.tasks.add(task)
                        task.add_done_callback(self.tasks.discard)
                except (TypeError, ValueError, BoundedHttpError):
                    await socket.close(code=1008)
                    break
        finally:
            self.socket = None
            for future in self.pending.values():
                if not future.done():
                    future.set_result({})
        return socket

    async def _receive_ws(self, socket: web.WebSocketResponse, event: CanonicalEvent) -> None:
        try:
            await self.receive(event)
        except InboundEventUnavailable:
            await self._reject(socket, event, retryable=True)
        except Exception:
            logger.exception(LogEvent("bridge.processing_failed", route=self.channel_id))
            await self._reject(socket, event, retryable=False)

    async def _reject(
        self, socket: web.WebSocketResponse, event: CanonicalEvent, *, retryable: bool
    ) -> None:
        event_code = hashlib.sha256(f"{self.channel_id}/{event.message_id}".encode()).hexdigest()[
            :16
        ]
        logger.warning(
            LogEvent(
                "bridge.rejected",
                route       = self.channel_id,
                code        = event_code,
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
        self.stopping = False
        app = web.Application(client_max_size=1 << 20)
        app.add_routes([web.post("/event", self._http), web.get("/ws", self._ws)])
        self.runner = web.AppRunner(app, access_log=None)
        await start_listener(self.runner, self.config["listen"], self.config)

    async def stop(self) -> None:
        self.stopping = True
        if self.socket:
            await self.socket.close()
        if self.runner:
            await self.runner.cleanup()
            self.runner = None
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)

    def prepare_actions(self, action: CanonicalAction) -> list[CanonicalAction]:
        return split_text_action(action, self.capabilities.max_text_length)

    async def send_action(self, action: CanonicalAction) -> bool | None:
        socket = self.socket
        echo   = uuid.uuid4().hex
        payload = {**action.model_dump(mode="json"), "echo": echo}
        if socket is None or socket.closed:
            if not self.action_url:
                return False
            try:
                response = await aiohttp_request_bounded(
                    self.session,
                    "POST",
                    self.action_url,
                    limits         = BodyLimits(),
                    headers        = {"Authorization": f"Bearer {self.outbound_token}"},
                    request_kwargs = {"json": payload},
                )
                ack = parse_bounded_json(response)
                if (
                    not isinstance(ack, dict)
                    or ack.get("echo") != echo
                    or type(ack.get("delivered")) is not bool
                ):
                    return None
                if ack["delivered"]:
                    action.record_message_id(ack.get("message_id"))
                return bool(ack["delivered"])
            except ClientConnectorError:
                return False
            except (BoundedHttpError, ClientError, TimeoutError):
                return None
            except asyncio.CancelledError as exc:
                raise ActionCancelledAfterCommit(delivered=None) from exc
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[echo]                     = future
        try:
            async with asyncio.timeout(float(self.config.get("ack_timeout_seconds", 10))):
                await socket.send_json(payload)
                result = await future
            if result.get("delivered") is True:
                action.record_message_id(result.get("message_id"))
            return result.get("delivered")
        except (TimeoutError, OSError):
            return None
        except asyncio.CancelledError as exc:
            raise ActionCancelledAfterCommit(delivered=None) from exc
        finally:
            self.pending.pop(echo, None)

    async def request_admin(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        return None

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        return {}

    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]:
        return {}

    def health_snapshot(self) -> dict[str, Any]:
        return {
            "platform" : self.platform,
            "running"  : self.runner is not None,
            "connected": bool(
                self.action_url or self.socket is not None and not self.socket.closed
            ),
        }
