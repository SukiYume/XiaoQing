"""OneBot 反向连接：HTTP 和 WebSocket 两个入口接收事件，动作经已连接的 WebSocket 送回。"""

import asyncio
import json
import logging
import re
import time
from collections.abc import Coroutine, Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

from aiohttp import WSCloseCode, hdrs, web
from aiohttp.abc import AbstractAccessLogger

from core import VERSION
from core.channels.base import ChannelRuntime, InboundEventOverloaded, InboundEventUnavailable
from core.channels.onebot.codec import decode_event, encode_action
from core.sdk.delivery import ActionCancelledAfterCommit, settle_receipts
from core.sdk.types import CanonicalAction
from core.shared.config import verify_bearer_token
from core.shared.constants import (
    DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS,
    DEFAULT_INBOUND_WS_MAX_WORKERS,
)
from core.shared.log import LogEvent, log_scope, new_request_id

logger = logging.getLogger(__name__)

_JSON_TYPE  = re.compile(r"application/(?:[\w.-]+\+)?json")
_OVERLOADED = {"error": "Inbound event queue overloaded"}
# POST /event 的 request id 记在请求上：访问日志在处理器的作用域退出之后才写。
_REQUEST_ID_KEY = web.RequestKey("xiaoqing_request_id", str)


def _matched_route(request: web.BaseRequest) -> str | None:
    """请求命中的路由模板；没有命中路由、或请求行没能解析时为 None。"""

    # 请求行没能解析时 aiohttp 不做路由，这时读 ``match_info`` 会触发它的内部断言。
    match_info = getattr(request, "_match_info", None)
    resource   = None if match_info is None else match_info.route.resource
    return None if resource is None else resource.canonical


class _InboundAccessLogger(AbstractAccessLogger):
    """入站监听器的访问日志：只记方法、状态码、命中的路由模板和耗时。

    aiohttp 默认的访问日志把请求行（含查询串）、Referer 和 User-Agent 原样写成字符串；这里不记
    路径、查询串、请求头和对端地址。1xx～3xx 记 DEBUG（接纳的事件另有分发日志），4xx/5xx 记
    WARNING。请求在某个 request id 下处理过时，这一行带同一个 id。
    """

    def log(self, request: web.BaseRequest, response: web.StreamResponse, time: float) -> None:
        status = response.status
        self.logger.log(
            logging.WARNING if status >= 400 else logging.DEBUG,
            LogEvent(
                "inbound.http.access",
                # 方法名由客户端发来，只有标准方法原样记。
                method    = request.method if request.method in hdrs.METH_ALL else "OTHER",
                status    = status,
                route     = _matched_route(request),
                elapsed_s = round(time, 3),
            ),
            extra={"request_id": request.get(_REQUEST_ID_KEY)},
        )


def _dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _wire(action: CanonicalAction) -> dict[str, Any]:
    name, params = encode_action(action)
    return {"action": name, "params": params}


class InboundServer:
    """HTTP 与 WebSocket 地址相同时共用一个监听器；两个入口共用令牌、连接集合和计数。"""

    def __init__(
        self, channel_id: str, config: Mapping[str, Any], token: str, runtime: ChannelRuntime
    ) -> None:
        self.channel_id   = channel_id
        self.token        = token
        self.runtime      = runtime
        self.send_timeout = config.get(
            "inbound_ws_broadcast_timeout_seconds", DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS
        )
        self.broadcast_slots = asyncio.Semaphore(
            config.get("inbound_ws_max_workers", DEFAULT_INBOUND_WS_MAX_WORKERS)
        )
        self.routes: dict[tuple[str | None, int | None], list[web.RouteDef]] = {}
        if http := config.get("inbound_http_base"):
            parts                                   = urlsplit(http)
            self.routes[parts.hostname, parts.port] = [
                web.get("/health", self._health),
                web.get("/metrics", self._metrics),
                web.post("/event", self._post_event),
            ]
        if ws := config.get("inbound_ws_uri"):
            parts = urlsplit(ws)
            self.routes.setdefault((parts.hostname, parts.port), []).append(
                web.get(parts.path or "/ws", self._ws)
            )
        self.runners: list[web.AppRunner]        = []
        self.sockets: set[web.WebSocketResponse] = set()
        self.tasks: set[asyncio.Task[None]]      = set()
        self.started_at                          = time.monotonic()
        self.event_count                         = 0

    async def start(self) -> None:
        for (host, port), routes in self.routes.items():
            app = web.Application()
            app.add_routes(routes)
            runner = web.AppRunner(
                app,
                access_log_class = _InboundAccessLogger,
                access_log       = logger,
                shutdown_timeout = self.runtime.shutdown_timeout,
            )
            self.runners.append(runner)
            await runner.setup()
            await web.TCPSite(runner, host, port).start()
            logger.info(LogEvent("inbound.listening", port=port))

    async def stop(self) -> None:
        # 先送完已接纳事件的回复，再断开仍在收帧的连接。
        if self.tasks:
            await asyncio.wait(self.tasks, timeout=self.runtime.shutdown_timeout)
        await asyncio.gather(*(self._close(ws, WSCloseCode.GOING_AWAY) for ws in self.sockets))
        while self.runners:
            await self.runners[-1].cleanup()
            self.runners.pop()

    def _spawn(self, work: Coroutine[Any, Any, None]) -> None:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _authorized(self, request: web.Request) -> bool:
        return verify_bearer_token(request.headers.get("Authorization", ""), self.token)

    async def _health(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"status": "unauthorized"}, status=401)
        uptime = time.monotonic() - self.started_at
        return web.json_response(
            {
                "status"        : "ok",
                "version"       : VERSION,
                "uptime_seconds": round(uptime, 1),
                "uptime_human"  : str(timedelta(seconds=int(uptime))),
                "request_count" : self.event_count,
                "ws_connections": len(self.sockets),
                **self.runtime.status(),
            }
        )

    async def _metrics(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"status": "unauthorized"}, status=401)
        return web.json_response(self.runtime.metrics())

    async def _post_event(self, request: web.Request) -> web.StreamResponse:
        # 处理、写出响应和结算回执都在同一个 request id 下，访问日志从请求上取它。
        request_id               = new_request_id()
        request[_REQUEST_ID_KEY] = request_id
        with log_scope(request_id):
            if not self._authorized(request):
                return web.json_response({"status": "unauthorized"}, status=401)
            if not _JSON_TYPE.fullmatch(request.content_type):
                return web.json_response({"error": "Unsupported Content-Type"}, status=415)
            self.event_count += 1
            try:
                event = decode_event(await request.json(), self.channel_id)
            except ValueError as exc:
                logger.warning(LogEvent("inbound.http.invalid_event", error=exc))
                return web.json_response({"error": str(exc)}, status=400)
            if event is None:
                return web.json_response({})
            # 标准上报只确认收到，回复经 action API 发出；显式要求动作列表的客户端自己执行动作。
            inline = request.headers.get("X-XiaoQing-Response-Mode") == "actions"
            try:
                actions = await self.runtime.receive(event, inline=inline, require_ack=not inline)
            except InboundEventOverloaded:
                logger.warning(LogEvent("inbound.http.rejected"))
                return web.json_response(_OVERLOADED, status=503)
            except InboundEventUnavailable:
                return web.json_response({"status": "shutting_down"}, status=503)
            except Exception:
                # 原因已由通道管理器记进日志。
                return web.json_response({"error": "Event handler unavailable"}, status=500)
            return await self._reply_http(request, actions) if inline else web.json_response({})

    async def _reply_http(
        self, request: web.Request, actions: list[CanonicalAction]
    ) -> web.StreamResponse:
        """响应体完整写出后才确认回执。"""

        parts                  = self._parts(actions)
        delivered: bool | None = False
        try:
            response = web.json_response({"actions": [_wire(part) for part in parts]}, dumps=_dumps)
            await response.prepare(request)
            delivered = None  # 已经开始写出，中途断开时对方收没收到不得而知
            await response.write_eof()
            delivered = True
        finally:
            await settle_receipts(parts, delivered)
        return response

    def _parts(self, actions: list[CanonicalAction]) -> list[CanonicalAction]:
        return [part for action in actions for part in self.runtime.prepare(action)]

    async def _ws(self, request: web.Request) -> web.WebSocketResponse:
        if not self._authorized(request):
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.add(ws)
        try:
            async for message in ws:
                if message.type is web.WSMsgType.TEXT:
                    self.event_count += 1
                    await self._receive_frame(ws, message.data)
        finally:
            self.sockets.discard(ws)
        return ws

    async def _receive_frame(self, ws: web.WebSocketResponse, frame: str) -> None:
        try:
            event = decode_event(json.loads(frame), self.channel_id)
        except json.JSONDecodeError:
            return
        except ValueError as exc:
            await self._send(ws, {"error": str(exc)})
            return
        if event is None:
            return
        with log_scope(new_request_id()):
            try:
                processing = self.runtime.receive(event, inline=True)
            except InboundEventOverloaded:
                await self._send(ws, _OVERLOADED)
            except InboundEventUnavailable:
                pass
            else:
                self._spawn(self._reply_ws(ws, processing))

    async def _reply_ws(
        self, ws: web.WebSocketResponse, processing: asyncio.Task[list[CanonicalAction]]
    ) -> None:
        """回复发回收到事件的那条连接。"""

        try:
            parts = self._parts(await processing)
        except Exception:
            return  # 原因已由通道管理器记进日志。
        for index, part in enumerate(parts):
            sent: bool | None = None
            try:
                sent = await self._send(ws, _wire(part))
            finally:
                await settle_receipts([part], sent)
            if not sent:
                await settle_receipts(parts[index + 1 :], False)
                return

    async def _send(self, ws: web.WebSocketResponse, payload: dict[str, Any]) -> bool | None:
        """写入一条连接；写不进去就断开它，超时时不知道对方收没收到。"""

        try:
            async with asyncio.timeout(self.send_timeout):
                await ws.send_str(_dumps(payload))
            return True
        except OSError as exc:
            logger.warning(LogEvent("inbound.ws_send.failed", error=exc))
            self.sockets.discard(ws)
            self._spawn(self._close(ws, WSCloseCode.POLICY_VIOLATION))
            return None if isinstance(exc, TimeoutError) else False

    async def _close(self, ws: web.WebSocketResponse, code: WSCloseCode) -> None:
        try:
            async with asyncio.timeout(self.send_timeout):
                await ws.close(code=code)
        except OSError as exc:
            logger.debug(LogEvent("inbound.ws_close.failed", error=exc))

    async def broadcast(self, action: CanonicalAction) -> bool | None:
        """发给所有连接：任一连接收到即送达；没有送达但有连接超时，结果未知。"""

        payload = _wire(action)

        async def send(ws: web.WebSocketResponse) -> bool | None:
            async with self.broadcast_slots:
                return await self._send(ws, payload)

        try:
            outcomes = await asyncio.gather(*map(send, self.sockets))
        except asyncio.CancelledError as exc:
            raise ActionCancelledAfterCommit from exc
        return True if True in outcomes else None if None in outcomes else False
