"""每个 OneBot 通道独占连接、监听器及其凭据。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, ValidationInfo, field_validator, model_validator

from core.channels.base import ChannelCapabilities, ChannelConfig, ChannelRuntime, split_text_action
from core.channels.onebot.codec import (
    ACTION_RESULT_MESSAGE_ID_KEY,
    OneBotEvent,
    decode_event,
    decode_segments,
    display_name,
    encode_action,
    onebot_action_succeeded,
)
from core.channels.onebot.server import InboundManager
from core.channels.onebot.transport import (
    OneBotActionOutcomeUnknown,
    OneBotHttpSender,
    OneBotWsClient,
)
from core.sdk.address import channel_context
from core.sdk.plugin_base import build_action, text
from core.sdk.types import CanonicalAction, CanonicalSegment
from core.shared.constants import DEFAULT_INBOUND_WS_QUEUE_SIZE, MAX_MESSAGE_TEXT_LENGTH
from core.shared.lifecycle import run_background_operation
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OneBotMediaService:
    _request: Callable[[str, dict[str, Any]], Awaitable[dict[str, Any] | None]]

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        if (
            isinstance(message_id, bool)
            or not isinstance(message_id, (int, str))
            or not str(message_id).strip()
        ):
            raise ValueError("message_id is required")
        response = await self._request("get_msg", {"message_id": message_id})
        data     = self._response_data(response)
        if isinstance(sender := data.get("sender"), dict):
            data["sender"] = {"user_id": sender.get("user_id"), "name": display_name(sender)}
        if isinstance(data.get("message"), (list, str)) or data.get("raw_message"):
            message = OneBotEvent.model_validate(
                {"message": data.get("message"), "raw_message": data.get("raw_message") or ""}
            ).message

            data["message"] = [
                s.model_dump()
                for s in decode_segments(
                    message if isinstance(message, list) else [], str(data.get("raw_message") or "")
                )
            ]
        return data

    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]:
        provided = [("file_id", file_id), ("file", file)]
        if any(value is not None and not isinstance(value, str) for _, value in provided):
            raise ValueError("file_id and file must be strings")
        selected = [(key, value.strip()) for key, value in provided if isinstance(value, str)]
        if len(selected) != 1 or not selected[0][1]:
            raise ValueError("exactly one of file_id or file is required")
        key, value = selected[0]
        response = await self._request("get_image", {key: value})
        return self._response_data(response)

    @staticmethod
    def _response_data(response: dict[str, Any] | None) -> dict[str, Any]:
        if not onebot_action_succeeded(response):
            return {}
        data = response.get("data")
        return dict(data) if isinstance(data, dict) else {}


class OneBotConfig(ChannelConfig):
    type                                     : Literal["onebot"]
    napcat_account                           : str         = ""
    enable_ws_client                         : bool | None = None
    enable_inbound_server                    : bool | None = None
    inbound_trusted_tls_proxy                : bool | None = None
    inbound_http_base                        : str | None  = None
    inbound_ws_uri                           : str | None  = None
    onebot_http_base                         : str | None  = None
    onebot_ws_uri                            : str | None  = None
    ws_queue_size                            : int | None = Field(default=None, ge=1, le=10000)
    inbound_ws_max_workers                   : int | None = Field(default=None, ge=1, le=128)
    inbound_ws_broadcast_timeout_seconds     : float | None = Field(default=None, gt=0, le=300)
    connect_notification                     : str | None = None
    connect_notification_min_interval_seconds: float | None = Field(default=None, ge=0)

    @field_validator("default_group_ids")
    @classmethod
    def check_numeric_groups(cls, value: list[int | str]) -> list[int | str]:
        if any(
            not str(group).isascii() or not str(group).isdecimal() or int(group) <= 0
            for group in value
        ):
            raise ValueError("group IDs must be positive integers")
        return value

    @model_validator(mode="after")
    def check_ws(self) -> OneBotConfig:
        if self.enable_ws_client and not self.onebot_ws_uri:
            raise ValueError("onebot_ws_uri required when enable_ws_client is true")
        return self

    @field_validator("inbound_http_base", "inbound_ws_uri")
    @classmethod
    def check_listener(cls, value: str, info: ValidationInfo) -> str:
        return cls.listener(
            value,
            "ws" if info.field_name == "inbound_ws_uri" else "http",
            info.data.get("inbound_trusted_tls_proxy") or info.data.get("trusted_tls_proxy", False),
        )

    @field_validator("onebot_http_base", "onebot_ws_uri")
    @classmethod
    def check_url(cls, value: str, info: ValidationInfo) -> str:
        return cls.endpoint(value, websocket=info.field_name == "onebot_ws_uri")


class Adapter:
    config_model = OneBotConfig
    platform     = "onebot"
    capabilities = ChannelCapabilities(
        MAX_MESSAGE_TEXT_LENGTH,
        builtin_stickers     = True,
        sticker_catalog      = Path(__file__).with_name("stickers.json"),
        proxy_media_hosts    = frozenset({"multimedia.nt.qq.com.cn"}),
        supports_media_fetch = True,
        supports_admin       = True,
    )

    @staticmethod
    def validate_credentials(config: Mapping[str, Any], secrets: Mapping[str, Any]) -> None:
        if not isinstance(secrets.get("onebot_token", ""), str):
            raise ValueError("invalid OneBot credentials")
        InboundManager.validate_token(config, secrets.get("inbound_token", ""))

    def __init__(
        self,
        channel_id: str,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        runtime: ChannelRuntime,
    ) -> None:
        token                              = secrets.get("onebot_token", "")
        self.channel_id                    = channel_id
        self.config                        = config
        self.runtime                       = runtime
        self._last_connect_notification_ts = 0.0
        self._stopping                     = False
        # 凭据不可用时为 None，启动时不创建主动连接和 HTTP 发送器。
        self._onebot_token = token if runtime.credentials_valid and isinstance(token, str) else None
        self._inbound_token = secrets.get("inbound_token", "")
        self._ws_client_task: asyncio.Task[None] | None = None
        self.ws_client: OneBotWsClient | None = None
        self.inbound_manager: InboundManager | None = None
        self.http_sender: OneBotHttpSender | None = None
        self.media = OneBotMediaService(self.request_raw)

    async def start(self) -> None:
        self._stopping = False
        base           = self.config.get("onebot_http_base")
        if base and self._onebot_token is not None:
            self.http_sender = OneBotHttpSender(base, self._onebot_token, self.runtime.http_session)
        with channel_context(self.channel_id):
            self._start_ws_client()
            await self._start_inbound()

    async def stop(self) -> None:
        self._stopping          = True
        errors: list[Exception] = []
        if self.inbound_manager:
            try:
                await self.inbound_manager.stop()
                self.inbound_manager = None
            except Exception as exc:
                errors.append(exc)
        if self.ws_client:
            try:
                await self.ws_client.stop(self.runtime.shutdown_timeout)
                self.ws_client = None
            except Exception as exc:
                errors.append(exc)
        if self._ws_client_task and self.ws_client is None:
            self._ws_client_task.cancel()
            await asyncio.gather(self._ws_client_task, return_exceptions=True)
            self._ws_client_task = None
        if errors:
            raise ExceptionGroup("transport shutdown", errors)
        self.http_sender = None

    async def send_action(self, action: CanonicalAction) -> bool | None:
        wire = encode_action(action)
        try:
            return await self._send_onebot_wire(wire, 2.0 if action.source_plugin else 0.0)
        finally:
            action.record_message_id(wire.get(ACTION_RESULT_MESSAGE_ID_KEY))

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        return await self.media.get_message(message_id)

    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]:
        return await self.media.get_image(file_id=file_id, file=file)

    async def request_admin(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """通道管理接口在适配器内转换 OneBot 动作、原生编号和错误信息。"""
        if name == "groups":
            action = "get_group_list"
        elif name == "members":
            action = "get_group_member_list"
            params = {"group_id": int(params["group_id"])}
        elif name == "recall":
            action = "delete_msg"
            params = {"message_id": int(params["message_id"])}
        elif name.startswith("call.") and name[5:]:
            action = name[5:]
            if action in {"send_msg", "send_group_msg", "send_private_msg"}:
                return {"error": "发消息请使用 /channel say"}
        else:
            raise ValueError("unknown channel operation")
        response = await self.request_raw(action, params)
        if response is None:
            return None
        if not onebot_action_succeeded(response):
            return {
                "error": str(
                    response.get("wording")
                    or response.get("message")
                    or f"retcode={response.get('retcode')}"
                )
            }
        return {"data": response.get("data")}

    async def request_raw(self, action_name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """直接请求可关联的 OneBot 响应，绕过动作收集器与广播。"""

        if self._stopping:
            return None
        action    = {"action": action_name, "params": dict(params)}
        ws_client = self.ws_client
        if ws_client is not None and ws_client.connected():
            try:
                response = await ws_client.request_action(action)
            except OneBotActionOutcomeUnknown:
                logger.warning(
                    LogEvent("request.outcome_unknown", transport="ws", action=action_name)
                )
                return None
            if response is not None:
                return response
        if self.http_sender is not None:
            return await self.http_sender.request_action(action)
        return None

    async def _send_onebot_wire(
        self, action: dict[str, Any], wait_ws_seconds: float = 0.0
    ) -> bool | None:
        try:
            client = self.ws_client
            if client and client.connected():
                if await client.send_action(action):
                    return True
                # 当前连接已给出失败回执，此动作下一次交给其他传输。
                wait_ws_seconds = 0
            manager = self.inbound_manager
            if manager and manager.has_active_ws_clients():
                try:
                    delivered = await manager.broadcast(action)
                except Exception as exc:
                    logger.warning(LogEvent("broadcast.failed", error=exc))
                else:
                    if delivered is not False:
                        return delivered
            deadline = time.monotonic() + wait_ws_seconds
            while time.monotonic() < deadline:
                client = self.ws_client
                if client and client.connected():
                    if await client.send_action(action):
                        return True
                    break
                await asyncio.sleep(0.1)
            if self.http_sender:
                return await self.http_sender.send_action(action)
            return False
        except OneBotActionOutcomeUnknown:
            logger.warning(LogEvent("send.outcome_unknown"))
            return None

    async def _on_ws_connected(self) -> None:
        """WebSocket 连接成功回调"""
        groups = self.config.get("default_group_ids", ())
        if not groups:
            return
        message = self.config.get("connect_notification")
        if message is None:
            message = f"🟢 {self.runtime.bot_name}已上线~"
        interval = self.config.get("connect_notification_min_interval_seconds", 300.0)
        now      = time.monotonic()
        if not message or (
            self._last_connect_notification_ts
            and now - self._last_connect_notification_ts < interval
        ):
            return
        self._last_connect_notification_ts = now
        for group in groups:
            action = build_action([text(message)], None, group, self.channel_id)
            if action:
                await self.runtime.send(action)

    def prepare_actions(self, action: CanonicalAction) -> list[CanonicalAction]:
        return split_text_action(action, self.capabilities.max_text_length)

    def _event_queued(self, raw: dict[str, Any], *, discarded: bool = False) -> None:
        try:
            event = decode_event(raw, self.channel_id)
        except (ValidationError, TypeError, ValueError):
            return
        if event:
            (self.runtime.discarded if discarded else self.runtime.queued)(event)

    @staticmethod
    def command_segments(text: str) -> list[CanonicalSegment]:
        return decode_segments([{"type": "text", "data": {"text": text}}], "")

    async def _handle_upstream_event(self, event: dict[str, Any]) -> None:
        try:
            canonical = decode_event(event, self.channel_id)
        except (ValidationError, ValueError, TypeError):
            logger.warning(LogEvent("event.invalid", channel=self.channel_id))
            return
        if canonical:
            await self.runtime.dispatch_admitted(canonical)

    async def _handle_inbound_event(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            canonical = decode_event(event, self.channel_id)
        except (ValidationError, ValueError, TypeError):
            logger.warning(LogEvent("event.invalid", channel=self.channel_id))
            return []
        if canonical is None:
            return []
        inline  = not event.get("_http_action_delivery")
        actions = await self.runtime.dispatch_admitted(
            canonical, inline=inline, require_ack=not inline
        )
        try:
            return [
                encode_action(part, handoff=True)
                for action in actions
                for part in self.runtime.prepare(action)
            ]
        except BaseException:
            for action in actions:
                if action.receipt:
                    await asyncio.shield(action.receipt.record(False))
            raise

    def _start_ws_client(self) -> None:
        uri = self.config.get("onebot_ws_uri")
        if not uri or not self.config.get("enable_ws_client", True) or self._onebot_token is None:
            return
        client = OneBotWsClient(
            uri,
            self._onebot_token,
            queue_size = self.config.get("ws_queue_size", DEFAULT_INBOUND_WS_QUEUE_SIZE),
            admission  = self.runtime.admission,
        )
        self.ws_client = client
        client.set_on_connect(self._on_ws_connected)
        client.set_on_event_queued(
            self._event_queued, lambda event: self._event_queued(event, discarded=True)
        )
        self._ws_client_task = asyncio.create_task(
            run_background_operation(lambda: client.connect_and_listen(self._handle_upstream_event))
        )

    async def _start_inbound(self) -> None:
        manager = InboundManager.from_config(
            config            = self.config,
            token             = self._inbound_token,
            handler           = self._handle_inbound_event,
            on_event_admitted = self._event_queued,
            admission         = self.runtime.admission,
        )
        if manager is not None:
            self.inbound_manager = manager
            manager.set_status_providers(**self.runtime.status)
            await manager.start()
