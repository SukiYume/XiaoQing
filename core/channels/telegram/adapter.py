"""Telegram Bot API 的轮询、Webhook、消息转换与媒体投递。"""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Mapping
from contextlib import ExitStack
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from pydantic import Field, ValidationInfo, field_validator, model_validator

from core.channels.base import (
    ChannelCapabilities,
    ChannelConfig,
    ChannelRuntime,
    InboundEventUnavailable,
    plain_command,
    required_secret,
    start_listener,
)
from core.sdk.delivery import ActionCancelledAfterCommit
from core.sdk.plugin_base import file_uri_to_path
from core.sdk.types import CanonicalAction, CanonicalEvent, CanonicalSegment, Sender
from core.shared.bounded_http import (
    BodyLimits,
    BoundedHttpError,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)

# 标准消息段类型对应的 Bot API 媒体字段
_MEDIA_FIELDS = {
    "image"  : "photo",
    "emoji"  : "photo",
    "audio"  : "audio",
    "video"  : "video",
    "file"   : "document",
    "sticker": "sticker",
}
_BODY = BodyLimits()
_MEDIA = BodyLimits(max_wire_bytes=16 << 20, max_decoded_bytes=16 << 20)  # getFile 下载的图片
# 网络不通、服务端故障或响应不合约定，稍后可以重试。
_API_ERRORS      = (aiohttp.ClientError, OSError, BoundedHttpError, ValueError, KeyError, TypeError)
_STARTUP_SECONDS = 10


class TelegramTokenRejected(RuntimeError):
    """Bot API 对 getMe 回 401 或 404：令牌无效，重试也没用。"""


def text_entities(
    text: str, entities: list[dict[str, Any]], username: str, self_id: str
) -> list[CanonicalSegment]:
    """按 @ 和命令实体切开文本；实体的位置按 UTF-16 码元计。

    @ 机器人自己时，提及对象换成机器人的编号；发给本机器人的 ``/命令@用户名`` 去掉 ``@用户名``。
    """

    encoded  = text.encode("utf-16-le")
    segments = []
    cursor   = 0
    for entity in sorted(entities, key=lambda e: e["offset"]):
        kind = entity["type"]
        if kind not in {"mention", "text_mention", "bot_command"}:
            continue
        start = entity["offset"] * 2
        end   = start + entity["length"] * 2
        if not cursor <= start < end <= len(encoded):
            continue
        value = encoded[start:end].decode("utf-16-le")
        if start > cursor:
            segments.append(
                CanonicalSegment(
                    type="text", data={"text": encoded[cursor:start].decode("utf-16-le")}
                )
            )
        if kind == "bot_command":
            command, _, recipient = value.partition("@")
            segments.append(
                CanonicalSegment(
                    type = "text",
                    data = {
                        "text": command if recipient.casefold() == username.casefold() else value
                    },
                )
            )
        else:
            target = entity.get("user", {}).get("id", value)
            if username and value.casefold() == "@" + username.casefold():
                target = self_id
            segments.append(
                CanonicalSegment(type="mention", data={"user_id": str(target), "text": value})
            )
        cursor = end
    if cursor < len(encoded):
        segments.append(
            CanonicalSegment(type="text", data={"text": encoded[cursor:].decode("utf-16-le")})
        )
    return segments


class TelegramConfig(ChannelConfig):
    type                : Literal["telegram"]
    mode                : Literal["polling", "webhook"] = "polling"
    poll_timeout_seconds: int = Field(default=30, ge=1, le=300)
    api_base            : str | None = None
    proxy               : str | None = None
    # 监听地址的校验要读它，所以写在 webhook_listen 前面。
    trusted_tls_proxy: bool       = False
    webhook_listen   : str | None = None

    @model_validator(mode="after")
    def check_webhook(self) -> TelegramConfig:
        if self.mode == "webhook" and not self.webhook_listen:
            raise ValueError("webhook_listen required in webhook mode")
        return self

    @field_validator("webhook_listen")
    @classmethod
    def check_listener(cls, value: str, info: ValidationInfo) -> str:
        return cls.listener(value, "http", info.data.get("trusted_tls_proxy", False))

    @field_validator("api_base", "proxy")
    @classmethod
    def check_url(cls, value: str, info: ValidationInfo) -> str:
        if info.field_name == "api_base" and urlsplit(value).query:
            raise ValueError("api_base cannot contain a query")
        return cls.endpoint(value, remote_tls=info.field_name == "api_base")


class Adapter:
    config_model     = TelegramConfig
    command_segments = staticmethod(plain_command)
    platform         = "telegram"
    capabilities = ChannelCapabilities(4096, supports_media_fetch=True)

    def __init__(
        self,
        channel_id: str,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        runtime: ChannelRuntime,
    ) -> None:
        self.channel_id = channel_id
        self.config     = config
        self.session    = runtime.http_session
        self.receive    = runtime.receive
        self.token      = required_secret(secrets, "bot_token")
        # 令牌要拼进请求地址。
        if not re.fullmatch(r"[A-Za-z0-9_:-]+", self.token):
            raise ValueError("Telegram bot_token contains invalid characters")
        self.webhook = config["mode"] == "webhook"
        self.secret  = required_secret(secrets, "webhook_secret_token") if self.webhook else ""
        self.base    = config.get("api_base", "https://api.telegram.org").rstrip("/")
        self.roles: OrderedDict[
            tuple[str, str], tuple[float, Literal["member", "owner", "admin"]]
        ] = OrderedDict()
        self.username                          = ""
        self.self_id                           = ""
        self.worker: asyncio.Task[None] | None = None
        self.runner: web.AppRunner | None      = None

    async def _api(self, method: str, payload: dict[str, Any] | aiohttp.FormData) -> dict[str, Any]:
        options = {
            "proxy"  : self.config.get("proxy"),
            "timeout": aiohttp.ClientTimeout(total=self.config["poll_timeout_seconds"] + 10),
        }
        options["data" if isinstance(payload, aiohttp.FormData) else "json"] = payload
        response = await aiohttp_request_bounded(
            self.session,
            "POST",
            f"{self.base}/bot{self.token}/{method}",
            limits           = _BODY,
            request_kwargs   = options,
            success_statuses = range(200, 600),
        )
        if response.status >= 500:
            raise ValueError("Telegram server failure")
        if 400 <= response.status < 500:
            return {"ok": False, "error_code": response.status}
        result = parse_bounded_json(response)
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            raise ValueError("invalid Telegram response")
        code = result.get("error_code")
        if not result["ok"] and not (isinstance(code, int) and 400 <= code < 500):
            raise ValueError("unconfirmed Telegram result")
        return result

    async def _receive(self, event: CanonicalEvent) -> None:
        if event.group_id is not None and event.sender is not None:
            key    = (str(event.group_id), str(event.user_id))
            now    = time.monotonic()
            cached = self.roles.get(key)
            if cached and cached[0] > now:
                event.sender.role = cached[1]
            else:
                try:
                    response = await self._api(
                        "getChatMember", {"chat_id": event.group_id, "user_id": event.user_id}
                    )
                    if response["ok"]:
                        member = response["result"]
                        if str(member["user"]["id"]) == str(event.user_id):
                            status            = member["status"]
                            event.sender.role = (
                                "owner"
                                if status == "creator"
                                else "admin"
                                if status == "administrator"
                                else "member"
                            )
                            self.roles[key] = (now + 30, event.sender.role)
                            self.roles.move_to_end(key)
                            if len(self.roles) > 1024:
                                self.roles.popitem(last=False)
                except _API_ERRORS as exc:
                    logger.warning(
                        LogEvent("member_role.failed", channel=self.channel_id, error=exc)
                    )
        self.receive(event)

    def event(self, update: dict[str, Any]) -> CanonicalEvent | None:
        msg = update.get("message")
        if not isinstance(msg, dict) or "from" not in msg or msg.get("sender_chat"):
            return None
        chat, user = msg["chat"], msg["from"]
        if user.get("is_bot") or chat["type"] not in {"group", "supergroup", "private"}:
            return None
        private  = chat["type"] == "private"
        text     = msg.get("text", msg.get("caption", ""))
        entities = msg.get("entities") or msg.get("caption_entities") or []
        parts    = text_entities(text or "", entities, self.username, self.self_id)
        # 开头的命令还带着 @用户名，说明是发给群里另一个机器人的。
        if any(e["type"] == "bot_command" and e["offset"] == 0 for e in entities) and (
            "@" in parts[0].data["text"]
        ):
            return None
        if "reply_to_message" in msg:
            parts.insert(
                0,
                CanonicalSegment(
                    type="reply", data={"message_id": msg["reply_to_message"]["message_id"]}
                ),
            )
        if msg.get("photo"):
            photo = max(msg["photo"], key=lambda p: p["width"] * p["height"])
            parts.append(
                CanonicalSegment(
                    type="image", data={"file": photo["file_id"], "file_id": photo["file_id"]}
                )
            )
        for field, kind in (
            ("voice", "audio"),
            ("audio", "audio"),
            ("video", "video"),
            ("document", "file"),
            ("sticker", "sticker"),
        ):
            if field in msg:
                media = msg[field]
                if field == "document" and media.get("mime_type", "").startswith("image/"):
                    kind = "image"
                if field == "sticker" and not (media.get("is_animated") or media.get("is_video")):
                    kind = "image"
                parts.append(
                    CanonicalSegment(
                        type = kind,
                        data = {
                            "file"   : media["file_id"],
                            "file_id": media["file_id"],
                            "format" : field,
                            "name"   : media.get("file_name", ""),
                        },
                    )
                )
        return CanonicalEvent(
            channel_id = self.channel_id,
            platform   = self.platform,
            chat_type  = "private" if private else "group",
            user_id    = str(user["id"]),
            group_id   = None if private else str(chat["id"]),
            self_id    = self.self_id,
            message_id = msg["message_id"],
            timestamp  = msg.get("date"),
            raw_text   = text,
            segments   = parts,
            sender     = Sender(
                user_id=str(user["id"]), name=user.get("first_name", user.get("username", ""))
            ),
        )

    async def _identify(self) -> None:
        """取得机器人自己的编号和用户名，认出 @ 时要用。"""

        result = await self._api("getMe", {})
        if not result["ok"]:
            if result["error_code"] in (401, 404):
                raise TelegramTokenRejected("Telegram rejected bot_token")
            raise ValueError("Telegram getMe failed")
        self.username = result["result"].get("username", "")
        self.self_id  = str(result["result"]["id"])

    async def start(self) -> None:
        """令牌被拒时抛出。网络不通时照常启动，由后台继续重试，其他通道不受影响。"""

        try:
            async with asyncio.timeout(_STARTUP_SECONDS):
                await self._identify()
        except _API_ERRORS as exc:
            logger.warning(LogEvent("connect.retrying", channel=self.channel_id, error=exc))
        if self.webhook:
            app = web.Application(client_max_size=1 << 20)
            app.router.add_post("/event", self._webhook)
            self.runner = web.AppRunner(app, access_log=None)
            await start_listener(self.runner, self.config["webhook_listen"])
        self.worker = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while not self.self_id:
            await asyncio.sleep(1)
            try:
                await self._identify()
            except _API_ERRORS:
                continue
            except TelegramTokenRejected:
                logger.error(LogEvent("token.rejected", channel=self.channel_id))
                return
        if not self.webhook:
            await self._poll()

    async def _poll(self) -> None:
        """逐条接纳更新。进入处理队列就算收下，慢命令不挡住后面的人。"""

        offset = 0
        while True:
            try:
                result = await self._api(
                    "getUpdates",
                    {
                        "offset"         : offset,
                        "timeout"        : self.config["poll_timeout_seconds"],
                        "allowed_updates": ["message"],
                    },
                )
                if not result["ok"]:
                    raise ValueError("Telegram polling rejected")
                for update in result["result"]:
                    update_id = update.get("update_id") if isinstance(update, dict) else None
                    if type(update_id) is not int or update_id < offset:
                        continue
                    try:
                        event = self.event(update)
                        if event:
                            await self._receive(event)
                    except InboundEventUnavailable:
                        # 该条尚未进入处理队列。下一次从同一条更新继续。
                        offset = update_id
                        await asyncio.sleep(1)
                        break
                    except Exception as exc:
                        logger.warning(
                            LogEvent("update.invalid", channel=self.channel_id, error=exc)
                        )
                    offset = update_id + 1
            except _API_ERRORS as exc:
                logger.warning(LogEvent("poll.failed", channel=self.channel_id, error=exc))
                await asyncio.sleep(1)

    async def _webhook(self, request: web.Request) -> web.Response:
        if not hmac.compare_digest(
            request.headers.get("X-Telegram-Bot-Api-Secret-Token", "").encode(),
            self.secret.encode(),
        ):
            raise web.HTTPUnauthorized()
        if not self.self_id:
            raise web.HTTPServiceUnavailable()
        try:
            event = self.event(parse_bounded_json(await request.read()))
        except (BoundedHttpError, TypeError, ValueError, KeyError):
            raise web.HTTPBadRequest() from None
        if event:
            try:
                await self._receive(event)
            except InboundEventUnavailable:
                raise web.HTTPServiceUnavailable() from None
        return web.json_response({"ok": True})

    async def stop(self) -> None:
        if self.worker:
            self.worker.cancel()
            await asyncio.gather(self.worker, return_exceptions=True)
        if self.runner:
            await self.runner.cleanup()

    def prepare_actions(self, action: CanonicalAction) -> list[CanonicalAction]:
        if action.kind != "send_message":
            return [action]
        replies                              = [s for s in action.segments if s.type == "reply"]
        groups: list[list[CanonicalSegment]] = []
        media : CanonicalSegment | None      = None
        text                                 = ""
        limit                                = self.capabilities.max_text_length

        def flush() -> None:
            nonlocal text
            if media:
                caption = "" if media.type == "sticker" else text[:1024]
                groups.append(
                    [media, CanonicalSegment(type="text", data={"text": caption})]
                    if caption
                    else [media]
                )
                text = text[len(caption) :]
            for i in range(0, len(text), limit):
                groups.append([CanonicalSegment(type="text", data={"text": text[i : i + limit]})])
            text = ""

        for segment in action.segments:
            if segment.type == "reply" or (
                segment.type == "sticker" and segment.data.get("format") == "builtin"
            ):
                continue
            data = segment.data
            if segment.type in _MEDIA_FIELDS and (
                data.get("file") or data.get("url") or data.get("file_id")
            ):
                if media:
                    flush()
                media = segment
            else:
                fallback = (
                    "@" + str(data.get("user_id", "all"))
                    if segment.type == "mention"
                    else f"[{segment.type}]"
                )
                text += str(data.get("text", data.get("summary", fallback)))
        flush()
        if groups and replies:
            groups[0].insert(0, replies[0])
        return [action.model_copy(update={"segments": group}) for group in (groups or [[]])]

    async def send_action(self, action: CanonicalAction) -> bool | None:
        if not action.target:
            return False
        params: dict[str, Any] = {"chat_id": action.target.target_id}
        if action.kind == "recall_message":
            return await self._send_part(
                action, "deleteMessage", {**params, "message_id": action.message_id}
            )
        if action.kind == "upload_file":
            return await self._send_part(
                action, "sendDocument", {**params, "document": action.file_path}, "document"
            )
        media   = ""
        content = ""
        text    = ""
        for segment in action.segments:
            data = segment.data
            if segment.type == "reply":
                params["reply_parameters"] = {
                    "message_id"                 : data["message_id"],
                    "allow_sending_without_reply": True,
                }
            elif segment.type in _MEDIA_FIELDS:
                media = _MEDIA_FIELDS[segment.type]
                if media == "audio" and data.get("format") == "voice":
                    media = "voice"
                content = str(data.get("file") or data.get("url") or data.get("file_id"))
            elif segment.type == "text":
                text += data["text"]
        if media:
            body = {**params, media: content}
            if text:
                body["caption"] = text
            return await self._send_part(action, "send" + media.capitalize(), body, media)
        elif text:
            return await self._send_part(action, "sendMessage", {**params, "text": text})
        return False

    async def _send_part(
        self, action: CanonicalAction, method: str, params: dict[str, Any], media: str = ""
    ) -> bool | None:
        with ExitStack() as stack:
            payload: dict[str, Any] | aiohttp.FormData = params
            if media:
                value = str(params[media])
                try:
                    if value.startswith(("file://", "base64://")) or action.kind == "upload_file":
                        if value.startswith("base64://"):
                            content: Any = base64.b64decode(value[9:], validate=True)
                            filename = action.file_name or media
                        else:
                            path = (
                                file_uri_to_path(value)
                                if value.startswith("file://")
                                else Path(value)
                            )
                            if path is None:
                                return False
                            filename = action.file_name or path.name
                            content  = stack.enter_context(path.open("rb"))
                        form = aiohttp.FormData()
                        for key, item in params.items():
                            if key != media:
                                form.add_field(
                                    key, json.dumps(item) if isinstance(item, dict) else str(item)
                                )
                        form.add_field(media, content, filename=filename)
                        payload = form
                except (OSError, ValueError):
                    return False
            try:
                result = await self._api(method, payload)
            except asyncio.CancelledError as exc:
                raise ActionCancelledAfterCommit from exc
            except (OSError, aiohttp.ClientError, BoundedHttpError, ValueError):
                return None
            if result["ok"] and isinstance(result.get("result"), dict):
                action.record_message_id(result["result"].get("message_id"))
            return bool(result["ok"])

    async def request_admin(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        return None

    async def get_message(self, message_id: int | str) -> dict[str, Any]:
        return {}

    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]:
        info = await self._api("getFile", {"file_id": file_id or file})
        if not info["ok"]:
            return {}
        path = info["result"]["file_path"]
        if not re.fullmatch(r"[A-Za-z0-9_./-]+", path) or ".." in path.split("/"):
            return {}
        response = await aiohttp_request_bounded(
            self.session,
            "GET",
            f"{self.base}/file/bot{self.token}/{path}",
            limits         = _MEDIA,
            request_kwargs = {"proxy": self.config.get("proxy")},
        )
        return {"base64": base64.b64encode(response.body).decode("ascii")}
