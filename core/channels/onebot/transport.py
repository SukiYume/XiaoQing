"""OneBot 的 HTTP 发送器和主动 WebSocket 客户端。"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Callable, Coroutine
from typing import Any

import aiohttp
from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from core.channels.onebot.codec import encode_action, onebot_action_succeeded
from core.sdk.delivery import ActionCancelledAfterCommit, message_length
from core.sdk.types import CanonicalAction
from core.shared.bounded_http import (
    BodyLimits,
    BoundedHttpError,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=15.0)
_BODY_LIMITS = BodyLimits(
    max_wire_bytes=2 * 1024 * 1024, max_decoded_bytes=2 * 1024 * 1024, max_decompression_ratio=20
)
_JSON_LIMITS = JsonLimits(
    max_bytes=2 * 1024 * 1024, max_depth=32, max_nodes=20_000, max_string_chars=512_000
)
_JSON_MIME_POLICY = MimePolicy(
    exact               = frozenset({"application/json", "text/json", "text/plain"}),
    structured_suffixes = frozenset({"+json"}),
    allow_missing       = True,
)

# 动作发出后等待 echo 回执的期限，超过按结果未知处理。
_WS_ACTION_TIMEOUT_SECONDS    = 15.0
_WS_RECONNECT_INITIAL_SECONDS = 5.0
_WS_RECONNECT_MAX_SECONDS     = 60.0
_WS_RECONNECT_STABLE_SECONDS  = 30.0


class OneBotActionOutcomeUnknown(RuntimeError):
    """动作已交给 WebSocket，连接中断后仍可能已执行。"""

    def __init__(self, action_name: str) -> None:
        super().__init__(f"OneBot WebSocket action outcome is unknown: {action_name}")


def _settle(transport: str, name: str, action: CanonicalAction, response: dict[str, Any]) -> bool:
    """按业务回执判断是否送达，记下消息 ID；日志只写正文长度。"""

    succeeded = onebot_action_succeeded(response)
    target    = action.target.target_id if action.target else None
    if succeeded:
        data = response.get("data")
        action.record_message_id(data.get("message_id") if isinstance(data, dict) else None)
        logger.info(
            LogEvent(
                "send.done",
                transport      = transport,
                action         = name,
                target_id      = target,
                message_length = message_length([s.model_dump() for s in action.segments]),
            )
        )
    else:
        logger.warning(
            LogEvent(
                "send.rejected",
                transport = transport,
                action    = name,
                target_id = target,
                status    = response.get("status"),
                retcode   = response.get("retcode"),
            )
        )
    return succeeded


class OneBotHttpSender:
    """OneBot HTTP 发送器"""

    def __init__(self, http_base: str, auth_token: str, session: aiohttp.ClientSession) -> None:
        self.http_base = http_base.rstrip("/")
        self.headers   = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
        self.session   = session

    async def request(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """返回 OneBot 的响应；没有拿到可用响应时返回 ``None``，动作可能已经执行。"""

        try:
            response = await aiohttp_request_bounded(
                self.session,
                "POST",
                f"{self.http_base}/{name}",
                limits         = _BODY_LIMITS,
                mime_policy    = _JSON_MIME_POLICY,
                headers        = self.headers,
                request_kwargs = {"json": params, "timeout": _HTTP_TIMEOUT},
            )
            payload = parse_bounded_json(response, limits=_JSON_LIMITS)
            return payload if isinstance(payload, dict) else None
        except asyncio.CancelledError as exc:
            raise ActionCancelledAfterCommit from exc
        except (aiohttp.ClientError, BoundedHttpError, OSError) as exc:
            logger.warning(LogEvent("http.request.failed", error=exc))
            return None

    async def send_action(self, action: CanonicalAction) -> bool | None:
        """返回成功、明确失败或已提交且结果未知三种状态。"""

        name, params = encode_action(action)
        response = await self.request(name, params)
        return None if response is None else _settle("HTTP", name, action, response)


class OneBotWsClient:
    """主动连接 OneBot 的 WebSocket：断线重连，接收事件，按 echo 编号对应动作回执。"""

    def __init__(
        self,
        ws_uri: str,
        auth_token: str,
        *,
        on_event: Callable[[Any], None],
        on_connect: Callable[[], Coroutine[Any, Any, None]],
    ) -> None:
        self.ws_uri = ws_uri
        self.headers = {"Authorization": f"Bearer {auth_token}"} if auth_token else {}
        self.on_event = on_event
        self.on_connect = on_connect
        self._ws: ClientConnection | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

    def connected(self) -> bool:
        return self._ws is not None

    async def request(self, name: str, params: dict[str, Any]) -> dict[str, Any] | None:
        """发出动作并等待回执；没有连接时返回 ``None``，这时动作没有发出。"""

        if self._ws is None:
            return None
        echo = uuid.uuid4().hex
        frame = json.dumps({"action": name, "params": params, "echo": echo}, ensure_ascii=False)
        receipt: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[echo]                     = receipt
        try:
            async with asyncio.timeout(_WS_ACTION_TIMEOUT_SECONDS):
                await self._ws.send(frame)
                return await receipt
        except asyncio.CancelledError as exc:
            raise ActionCancelledAfterCommit from exc
        except (OSError, WebSocketException) as exc:
            logger.warning(LogEvent("ws.action.unconfirmed", action=name, error=exc))
            raise OneBotActionOutcomeUnknown(name) from exc
        finally:
            del self._pending[echo]

    async def send_action(self, action: CanonicalAction) -> bool:
        name, params = encode_action(action)
        response = await self.request(name, params)
        return response is not None and _settle("WS", name, action, response)

    async def run(self) -> None:
        """保持连接，直到任务被取消；连接稳定过一段时间后，重连间隔从头算。"""

        delay = _WS_RECONNECT_INITIAL_SECONDS
        while True:
            started = time.monotonic()
            try:
                async with connect(self.ws_uri, additional_headers=self.headers) as ws:
                    await self._serve(ws)
            except Exception as exc:  # 一条事件处理失败也只断开重连，不能让通道一直离线。
                logger.warning(LogEvent("ws.reconnect", error=exc))
            if time.monotonic() - started >= _WS_RECONNECT_STABLE_SECONDS:
                delay = _WS_RECONNECT_INITIAL_SECONDS
            await asyncio.sleep(delay)
            delay = min(2 * delay, _WS_RECONNECT_MAX_SECONDS)

    async def _serve(self, ws: ClientConnection) -> None:
        self._ws = ws
        logger.info(LogEvent("ws.connected"))
        # 上线通知要等 echo 回执，必须与读循环同时运行。
        notice = asyncio.create_task(self.on_connect())
        try:
            async for raw in ws:
                try:
                    frame = json.loads(raw)
                except ValueError:
                    logger.debug(LogEvent("ws.frame.non_json"))
                    continue
                if isinstance(frame, dict) and "echo" in frame:
                    receipt = self._pending.get(str(frame["echo"]))
                    if receipt and not receipt.done():
                        receipt.set_result(frame)
                else:
                    self.on_event(frame)
        finally:
            self._ws = None
            for receipt in self._pending.values():
                if not receipt.done():
                    receipt.set_exception(ConnectionError("WebSocket connection closed"))
            notice.cancel()
            await asyncio.gather(notice, return_exceptions=True)
