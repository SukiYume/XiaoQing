"""通道能力、传输契约与 HTTP 监听配置。"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

from aiohttp import ClientSession, web
from pydantic import BaseModel, ConfigDict, field_validator

from core.channels.admission import InboundAdmission
from core.sdk.address import peer_text
from core.sdk.plugin_base import split_message_segments
from core.sdk.types import CanonicalAction, CanonicalEvent, CanonicalSegment
from core.shared.config import InboundTransport, is_loopback_host, validate_inbound_listener

# 接纳一条事件，队列满时抛 ``InboundEventUnavailable``。返回的任务在处理和回发结束后完成。
InboundHandler = Callable[[CanonicalEvent], asyncio.Task[None]]


@dataclass(frozen=True)
class ChannelRuntime:
    """Core 提供给通道的运行资源。收发边界只接受标准事件和动作。"""

    http_session: ClientSession
    receive     : InboundHandler
    send        : Callable[[CanonicalAction], Awaitable[bool | None]]
    prepare     : Callable[[CanonicalAction], list[CanonicalAction]]
    # 已经在传输层排队的事件复用同一份准入配额，避免重新排队。
    admission        : InboundAdmission
    queued           : Callable[[CanonicalEvent], None]
    discarded        : Callable[[CanonicalEvent], None]
    dispatch_admitted: Callable[..., Awaitable[list[CanonicalAction]]]
    status           : Mapping[str, Callable[[], Any]]
    bot_name         : str
    credentials_valid: bool
    shutdown_timeout : float


class ChannelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    default_group_ids: list[int | str] | None = None
    trusted_tls_proxy: bool                   = False

    @field_validator("default_group_ids")
    @classmethod
    def check_groups(cls, value: list[int | str]) -> list[int | str]:
        if value is None:
            raise ValueError("default_group_ids must be a list")
        for group in value:
            peer_text(group)
        return value

    @classmethod
    def listener(cls, value: str, transport: InboundTransport, trusted: bool) -> str:
        if not value or any(char.isspace() or ord(char) < 32 for char in value):
            raise ValueError("listener URL requires an absolute address without whitespace")
        validate_inbound_listener(value, transport, trusted_tls_proxy=trusted)
        return value

    @staticmethod
    def endpoint(value: str, *, websocket: bool = False, remote_tls: bool = False) -> str:
        if not value or any(char.isspace() or ord(char) < 32 for char in value):
            raise ValueError("channel URL requires an absolute address without whitespace")
        parts   = urlsplit(value)
        schemes = ("ws", "wss") if websocket else ("http", "https")
        if (
            parts.scheme not in schemes
            or not parts.hostname
            or parts.port == 0
            or parts.username
            or parts.password
            or parts.fragment
        ):
            raise ValueError("invalid absolute channel URL")
        if remote_tls and parts.scheme == "http" and not is_loopback_host(parts.hostname):
            raise ValueError("HTTPS required for external endpoint")
        return value


@dataclass(frozen=True)
class ChannelCapabilities:
    max_text_length     : int
    sticker_catalog     : Path | None    = None
    builtin_stickers    : bool           = False
    proxy_media_hosts   : frozenset[str] = frozenset()
    supports_media_fetch: bool           = False
    supports_admin      : bool           = False


class ChannelAdapter(Protocol):
    channel_id  : str
    platform    : str
    capabilities: ChannelCapabilities

    def command_segments(self, text: str) -> list[CanonicalSegment]: ...
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def prepare_actions(self, action: CanonicalAction) -> list[CanonicalAction]: ...

    async def send_action(self, action: CanonicalAction) -> bool | None: ...
    async def request_admin(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None: ...
    async def get_message(self, message_id: int | str) -> dict[str, Any]: ...
    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]: ...


async def start_listener(runner: web.AppRunner, listen: str, settings: Mapping[str, Any]) -> None:
    parts = validate_inbound_listener(
        listen, "http", trusted_tls_proxy=settings.get("trusted_tls_proxy", False)
    )
    if parts is None or parts.hostname is None or parts.port is None:
        raise ValueError("listener requires a host and port")
    await runner.setup()
    await web.TCPSite(runner, parts.hostname, parts.port).start()


def split_text_action(action: CanonicalAction, limit: int) -> list[CanonicalAction]:
    if action.kind != "send_message":
        return [action]
    chunks = split_message_segments([s.model_dump() for s in action.segments], limit)
    if len(chunks) < 2:
        return [action]
    return [
        action.model_copy(update={"segments": [CanonicalSegment.model_validate(s) for s in chunk]})
        for chunk in chunks
    ]


def plain_command(text: str) -> list[CanonicalSegment]:
    return [CanonicalSegment(type="text", data={"text": text})]
