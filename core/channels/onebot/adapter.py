"""每个 OneBot 通道独占连接、监听器及其凭据。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationInfo, field_validator, model_validator

from core.channels.base import (
    ChannelCapabilities,
    ChannelConfig,
    ChannelRuntime,
    InboundEventUnavailable,
    required_secret,
    split_text_action,
)
from core.channels.onebot.codec import (
    decode_event,
    decode_segments,
    decode_text,
    display_name,
    onebot_action_succeeded,
)
from core.channels.onebot.server import InboundServer
from core.channels.onebot.transport import (
    OneBotActionOutcomeUnknown,
    OneBotHttpSender,
    OneBotWsClient,
)
from core.sdk.plugin_base import build_action, text
from core.sdk.types import CanonicalAction
from core.shared.constants import DEFAULT_INBOUND_WS_QUEUE_SIZE, MAX_MESSAGE_TEXT_LENGTH
from core.shared.log import LogEvent, log_scope, new_request_id

logger = logging.getLogger(__name__)

# 主动连接刚断开时，插件主动发的消息先等它重连这么久，再改走其他传输。
_WS_RECONNECT_WAIT_SECONDS = 2.0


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
    command_segments = staticmethod(decode_text)

    def __init__(
        self,
        channel_id: str,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        runtime: ChannelRuntime,
    ) -> None:
        self.channel_id                           = channel_id
        self.config                               = config
        self.runtime                              = runtime
        self.http_sender: OneBotHttpSender | None = None
        self.ws_client: OneBotWsClient | None     = None
        self.inbound: InboundServer | None        = None
        self._ws_task: asyncio.Task[None] | None  = None
        self._last_notice                         = float("-inf")
        token                                     = secrets.get("onebot_token", "")
        if not isinstance(token, str):
            raise ValueError("onebot_token must be a string")
        # 密钥文件读不了时不发起任何连接，免得变成匿名连接。
        if runtime.credentials_valid:
            if base := config.get("onebot_http_base"):
                self.http_sender = OneBotHttpSender(base, token, runtime.http_session)
            if (uri := config.get("onebot_ws_uri")) and config.get("enable_ws_client", True):
                self.ws_client = OneBotWsClient(
                    uri, token, on_event=self._ws_event, on_connect=self._announce
                )
        if config.get("enable_inbound_server", True) and (
            config.get("inbound_http_base") or config.get("inbound_ws_uri")
        ):
            self.inbound = InboundServer(
                channel_id, config, required_secret(secrets, "inbound_token"), runtime
            )

    async def start(self) -> None:
        if self.ws_client:
            self._ws_task = asyncio.create_task(self.ws_client.run())
        if self.inbound:
            await self.inbound.start()

    async def stop(self) -> None:
        if self._ws_task:
            self._ws_task.cancel()
            await asyncio.gather(self._ws_task, return_exceptions=True)
        if self.inbound:
            await self.inbound.stop()

    def prepare_actions(self, action: CanonicalAction) -> list[CanonicalAction]:
        return split_text_action(action, self.capabilities.max_text_length)

    def _connected(self) -> bool:
        return bool(
            self.ws_client and self.ws_client.connected() or self.inbound and self.inbound.sockets
        )

    async def send_action(self, action: CanonicalAction) -> bool | None:
        """依次试主动连接、反向连接和 HTTP；前一种明确没有送达时才换下一种。"""

        if self.ws_client and action.source_plugin:
            deadline = time.monotonic() + _WS_RECONNECT_WAIT_SECONDS
            while not self._connected() and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
        try:
            if self.ws_client and await self.ws_client.send_action(action):
                return True
        except OneBotActionOutcomeUnknown:
            return None
        if self.inbound and (delivered := await self.inbound.broadcast(action)) is not False:
            return delivered
        return await self.http_sender.send_action(action) if self.http_sender else False

    async def _request(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """请求一个有返回数据的 OneBot 动作；连不上或结果未知时为 ``None``。"""

        response = None
        if self.ws_client:
            try:
                response = await self.ws_client.request(name, params)
            except OneBotActionOutcomeUnknown:
                return None
        if response is None and self.http_sender:
            response = await self.http_sender.request(name, params)
        return response

    async def request_admin(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """把通道管理操作转换成 OneBot 动作、原生编号和错误信息。"""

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
        response = await self._request(action, params)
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

    async def _fetch(self, name: str, params: dict[str, Any]) -> dict[str, Any]:
        response = await self._request(name, params)
        data     = response.get("data") if onebot_action_succeeded(response) else None
        return data if isinstance(data, dict) else {}

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        data = await self._fetch("get_msg", {"message_id": message_id})
        if isinstance(sender := data.get("sender"), dict):
            data["sender"] = {"user_id": sender.get("user_id"), "name": display_name(sender)}
        if data.get("message") or data.get("raw_message"):
            segments        = decode_segments(data.get("message"), data.get("raw_message"))
            data["message"] = [segment.model_dump() for segment in segments]
        return data

    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]:
        return await self._fetch("get_image", {"file_id": file_id} if file_id else {"file": file})

    def _ws_event(self, frame: Any) -> None:
        with log_scope(new_request_id()):
            logger.debug(LogEvent("ws.event.received", channel=self.channel_id))
            try:
                if event := decode_event(frame, self.channel_id):
                    limit = self.config.get("ws_queue_size", DEFAULT_INBOUND_WS_QUEUE_SIZE)
                    self.runtime.receive(event, waiting_limit=limit)
            except ValueError as exc:
                logger.warning(LogEvent("event.invalid", channel=self.channel_id, error=exc))
            except InboundEventUnavailable as exc:
                logger.warning(LogEvent("ws.event.dropped", channel=self.channel_id, error=exc))

    async def _announce(self) -> None:
        """连上以后向默认群报一声上线；反复断线时按最短间隔限流。"""

        message  = self.config.get("connect_notification", f"🟢 {self.runtime.bot_name}已上线~")
        interval = self.config.get("connect_notification_min_interval_seconds", 300.0)
        now      = time.monotonic()
        if not message or now - self._last_notice < interval:
            return
        self._last_notice = now
        for group in self.config.get("default_group_ids", ()):
            if action := build_action([text(message)], None, group, self.channel_id):
                await self.runtime.send(action)
