"""
Inbound Server 模块

提供 HTTP/WebSocket 入站服务器，接收来自外部的事件推送。本文件还包含两个监听器共用的
事件分发器（有界、按会话串行）、WebSocket 广播，以及按配置创建、启动和停止监听器的
``InboundManager``。
"""

import asyncio
import functools
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, TypeVar

from aiohttp import ContentTypeError, WSCloseCode, hdrs, web
from aiohttp.abc import AbstractAccessLogger
from pydantic import ValidationError

from . import VERSION
from .config import (
    is_loopback_host,
    validate_inbound_listener,
    verify_bearer_token,
)
from .constants import (
    DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS,
    DEFAULT_INBOUND_WS_MAX_WORKERS,
    DEFAULT_INBOUND_WS_QUEUE_SIZE,
)
from .delivery import OneBotActionCancelledAfterCommit, resolve_action_handoff, strip_receipt
from .interfaces import EVENT_SOURCE_KEY
from .lifecycle import AsyncKeyedLockPool
from .lifecycle import (
    DeferredCancellation as _DeferredCancellation,
)
from .lifecycle import FatalErrorCarrier as _FatalErrorCarrier
from .lifecycle import LazyAsyncLock as _LazyAsyncLock
from .lifecycle import (
    await_owned_task as _await_cleanup_task,
)
from .log import LogEvent, current_request_id, log_scope, new_request_id
from .message import ValidatedInboundEvent
from .models import OneBotEvent

logger = logging.getLogger(__name__)

# 停止时等待已接纳事件、处理器和 worker 自然结束（以及取消后再等一轮）的期限。
_DRAIN_TIMEOUT_SECONDS = 5.0


async def _resolve_delivery_actions(
    actions: list[dict[str, Any]], *, delivered: bool | None
) -> None:
    """依次结算已知传输结果，整批收尾后再传播调用方取消。"""
    if not actions:
        return

    async def settle() -> None:
        for action in actions:
            await resolve_action_handoff(action, delivered=delivered)

    cancellation = _DeferredCancellation()
    await _await_cleanup_task(asyncio.create_task(settle()), cancellation)
    cancellation.raise_if_requested()


async def _finalize_http_action_response(
    request: web.Request,
    actions: list[dict[str, Any]],
    *,
    standard_onebot: bool = False,
) -> web.Response:
    """HTTP 写完响应体并完成 write_eof 后才确认回执。断连或序列化故障会回滚关联回执。"""

    handed        = False
    clean_actions = [strip_receipt(action) for action in actions]
    try:
        response = web.json_response(
            {} if standard_onebot else {"actions": clean_actions},
            dumps=lambda obj: json.dumps(obj, ensure_ascii=False),
        )
        await response.prepare(request)
        handed = True
        await response.write_eof()
    except asyncio.CancelledError:
        await _resolve_delivery_actions(actions, delivered=None if handed else False)
        raise
    except BaseException:
        await _resolve_delivery_actions(actions, delivered=False)
        raise
    await _resolve_delivery_actions(actions, delivered=True)
    return response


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


@dataclass(frozen=True, slots=True)
class BroadcastResult:
    target_count : int = 0
    success_count: int = 0
    failure_count: int = 0
    timeout_count: int = 0

    def __post_init__(self) -> None:
        counts = (
            self.target_count,
            self.success_count,
            self.failure_count,
            self.timeout_count,
        )
        if any(type(count) is not int or count < 0 for count in counts):
            raise ValueError("broadcast counts must be non-negative integers")
        if self.target_count != self.success_count + self.failure_count + self.timeout_count:
            raise ValueError("target_count must equal the sum of broadcast outcomes")

    @property
    def delivered(self) -> bool:
        return self.success_count > 0

    def __bool__(self) -> bool:
        return self.delivered


class InboundEventUnavailable(RuntimeError):
    pass


class InboundEventOverloaded(InboundEventUnavailable):
    pass


class _InboundHandlerFatalError(_FatalErrorCarrier, RuntimeError):
    pass


async def _drain_tasks(tasks: set[asyncio.Task[Any]], timeout: float, label: str) -> None:
    pending = {task for task in tasks if not task.done() and task is not asyncio.current_task()}
    if pending:
        _, pending = await asyncio.wait(pending, timeout=timeout)
    if pending:
        for task in pending:
            task.cancel()
        _, pending = await asyncio.wait(pending, timeout=timeout)
    if pending:
        raise RuntimeError(f"inbound server cleanup failed: {label} ignored cancellation")


_Result = TypeVar("_Result")


class InboundAdmission:
    """所有传输入口共用执行槽和排队预算，同一用户会话保持先到先执行。"""

    def __init__(self, workers: int, queued: int):
        self.capacity = max(1, workers) + max(1, queued)
        self.sessions = AsyncKeyedLockPool(max_keys=self.capacity)
        self.slots                                    = asyncio.Semaphore(max(1, workers))
        self.pending: dict[asyncio.Task[Any], object] = {}

    def submit(
        self,
        event: dict[str, Any],
        run: Callable[[], Awaitable[_Result]],
        on_admit: Callable[[dict[str, Any]], None] | None = None,
    ) -> asyncio.Task[_Result]:
        if len(self.pending) >= self.capacity:
            raise InboundEventOverloaded("inbound queue is full")
        # OneBot 用户编号可能是十进制字符串；从两种传输收到的相同编号映射到同一个键。
        try:
            user        = int(event["user_id"])
            group       = int(event["group_id"]) if event.get("group_id") is not None else None
            key: object = (group, user)
        except (KeyError, TypeError, ValueError, OverflowError):
            key = object()

        async def execute() -> _Result:
            async with self.sessions.hold(key), self.slots:
                return await run()

        task               = asyncio.create_task(execute())
        self.pending[task] = key
        task.add_done_callback(self.pending.pop)
        if on_admit:
            try:
                on_admit(event)
            except Exception:
                logger.exception(LogEvent("inbound.observer.failed"))
        return task


class _InboundEventDispatcher:
    """HTTP 和 WebSocket 共用准入上限，同会话按到达顺序执行。"""

    def __init__(
        self,
        handler: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        *,
        max_workers: int,
        queue_size: int,
        drain_timeout_seconds: float                      = _DRAIN_TIMEOUT_SECONDS,
        on_admit: Callable[[dict[str, Any]], None] | None = None,
        admission: InboundAdmission | None                = None,
    ) -> None:
        self._handler = handler
        self._on_admit = on_admit
        self._admission = admission or InboundAdmission(max_workers, queue_size)
        self._drain_timeout_seconds = drain_timeout_seconds
        self._pending: set[asyncio.Task[list[dict[str, Any]]]] = set()
        self._accepting = False

    @property
    def is_stopped(self) -> bool:
        return not self._accepting and not self._pending

    async def start(self) -> None:
        if not self.is_stopped and not self._accepting:
            raise RuntimeError("inbound dispatcher is still stopping")
        self._accepting = True

    def admit(
        self,
        payload: dict[str, Any],
        deliver: Callable[[list[dict[str, Any]]], Awaitable[None]] | None = None,
    ) -> asyncio.Task[list[dict[str, Any]]]:
        if not self._accepting:
            raise InboundEventUnavailable("inbound dispatcher is not accepting events")
        with log_scope(current_request_id() or new_request_id()):
            task = self._admission.submit(
                payload, functools.partial(self._run, payload, deliver), self._on_admit
            )
        self._pending.add(task)
        task.add_done_callback(self._finished)
        return task

    async def _run(
        self,
        payload: dict[str, Any],
        deliver: Callable[[list[dict[str, Any]]], Awaitable[None]] | None,
    ) -> list[dict[str, Any]]:
        try:
            result = await self._handler(payload)
            if not isinstance(result, list) or any(not isinstance(item, dict) for item in result):
                raise TypeError("inbound event handler must return a list of action objects")
            task = asyncio.current_task()
            if task and task.cancelling():
                await _resolve_delivery_actions(result, delivered=False)
                raise asyncio.CancelledError
            if deliver:
                await deliver(result)
                return []
            return result
        except asyncio.CancelledError as exc:
            task = asyncio.current_task()
            if task and task.cancelling():
                raise
            raise _InboundHandlerFatalError(exc) from exc
        except Exception:
            raise
        except BaseException as exc:
            raise _InboundHandlerFatalError(exc) from exc

    def _finished(self, task: asyncio.Task[list[dict[str, Any]]]) -> None:
        self._pending.discard(task)
        if not task.cancelled() and (error := task.exception()):
            logger.error(LogEvent("inbound.handler.failed", error=error))

    async def dispatch(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        task = self.admit(payload)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            elif not task.cancelled() and task.exception() is None:
                await _resolve_delivery_actions(task.result(), delivered=False)
            raise

    async def stop(self) -> None:
        self._accepting = False
        await _drain_tasks(set(self._pending), self._drain_timeout_seconds, "inbound handlers")


class InboundServer:
    """
    入站服务器

    提供 HTTP POST 和 WebSocket 两种方式接收事件。
    """

    def __init__(
        self,
        host: str,
        port: int,
        token: str,
        handler: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        *,
        enable_http: bool                   = True,
        enable_ws: bool                     = True,
        ws_path: str                        = "/ws",
        ws_max_workers: int                 = 8,
        ws_queue_size: int                  = 200,
        ws_broadcast_timeout_seconds: float = DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS,
        trusted_tls_proxy: bool             = False,
        event_dispatcher: _InboundEventDispatcher,
    ) -> None:
        if type(trusted_tls_proxy) is not bool:
            raise TypeError("trusted_tls_proxy must be a boolean")
        self.host                          = host
        self.port                          = port
        self.ws_path                       = ws_path
        self._token                        = token
        self.handler                       = handler
        self.enable_http                   = bool(enable_http)
        self.enable_ws                     = bool(enable_ws)
        self.trusted_tls_proxy             = trusted_tls_proxy
        self._ws_broadcast_timeout_seconds = _parse_positive_float(
            ws_broadcast_timeout_seconds,
            default=DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS,
        )
        self.app = web.Application()
        routes   = []
        if self.enable_http:
            routes.extend(
                [
                    web.get("/health", self.health),
                    web.get("/metrics", self.metrics),
                    web.post("/event", self.post_event),
                ]
            )
        if self.enable_ws:
            routes.append(web.get(self.ws_path, self.ws_handler))
        self.app.add_routes(routes)

        # 状态追踪
        self._start_time                   = time.time()
        self._request_count                = 0
        self._runner: web.AppRunner | None = None
        self._running                      = False
        self._lifecycle_lock               = _LazyAsyncLock()

        self._ws_replies: set[asyncio.Task[Any]]      = set()
        self._ws_close_tasks: set[asyncio.Task[None]] = set()
        self._handler_drain_timeout_seconds           = _DRAIN_TIMEOUT_SECONDS
        # 事件分发器由 InboundManager 建好、启动和停止；HTTP 和 WS 两个入口共用同一个。
        self._event_dispatcher = event_dispatcher

        self._status_providers: dict[str, Callable[[], Any]] = {}

        # 活跃的 WebSocket 连接集合
        self._active_sockets: set[web.WebSocketResponse] = set()
        # 全部端口就绪后开放准入。
        self._accepting_events                             = False
        self._active_handler_tasks: set[asyncio.Task[Any]] = set()

    @property
    def token(self) -> str:
        return self._token

    def set_status_providers(self, **providers: Callable[[], Any]) -> None:
        self._status_providers.update(providers)

    def _schedule_ws_close(
        self,
        ws: web.WebSocketResponse,
        *,
        reason: bytes,
    ) -> None:
        task = asyncio.create_task(self._close_ws_bounded(ws, code=1008, message=reason))
        self._ws_close_tasks.add(task)
        task.add_done_callback(self._ws_close_tasks.discard)

    @staticmethod
    def _unauthorized_response() -> web.Response:
        return web.json_response({"status": "unauthorized"}, status=401)

    async def _send_ws(self, ws: web.WebSocketResponse, text: str) -> bool | None:
        try:
            async with asyncio.timeout(self._ws_broadcast_timeout_seconds):
                await ws.send_str(text)
            return True
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            result = None
        except BaseException as exc:
            logger.warning(LogEvent("inbound.ws_response.failed", error=exc))
            result = False
        self._active_sockets.discard(ws)
        self._schedule_ws_close(ws, reason=b"inbound response failed")
        return result

    async def _send_ws_json_bounded(
        self, ws: web.WebSocketResponse, payload: dict[str, Any]
    ) -> bool | None:
        return await self._send_ws(ws, json.dumps(payload, ensure_ascii=False))

    async def _close_ws_bounded(
        self, ws: web.WebSocketResponse, *, code: int, message: bytes
    ) -> None:
        try:
            async with asyncio.timeout(self._ws_broadcast_timeout_seconds):
                await ws.close(code=code, message=message)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            logger.debug(LogEvent("inbound.ws_close.inline_failed", error=exc))

    @staticmethod
    def _validate_payload(payload: object) -> ValidatedInboundEvent:
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON object")
        post = payload.get("post_type")
        if not isinstance(post, str) or not post.strip():
            raise ValueError("Missing or invalid post_type")
        if post == "message":
            kind = payload.get("message_type")
            if not isinstance(kind, str) or not kind.strip():
                raise ValueError("Missing or invalid message_type")
            for field in ("user_id", "group_id") if kind == "group" else ("user_id",):
                value = payload.get(field)
                if value is None or isinstance(value, bool) or not str(value).strip():
                    raise ValueError(f"Missing or invalid {field}")
            if payload.get("message") is None and not str(payload.get("raw_message") or "").strip():
                raise ValueError("Missing message or raw_message")
        try:
            return ValidatedInboundEvent(OneBotEvent.model_validate(payload).model_dump())
        except ValidationError as exc:
            raise ValueError("Invalid message payload") from exc

    async def health(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized_response()

        uptime = time.time() - self._start_time

        response = {
            "status"        : "ok",
            "version"       : VERSION,
            "uptime_seconds": round(uptime, 1),
            "uptime_human"  : str(timedelta(seconds=int(uptime))),
            "request_count" : self._request_count,
            "ws_connections": len(self._active_sockets),
        }

        for key, label in (
            ("plugins_loaded", "plugins_count"),
            ("active_sessions", "sessions_count"),
            ("pending_jobs", "pending_jobs"),
        ):
            provider = self._status_providers.get(label)
            if not provider:
                continue
            try:
                response[key] = provider()
            except Exception as exc:
                logger.warning(LogEvent(f"inbound.health.{label}_unavailable", error=exc))
            except BaseException as exc:
                logger.critical(LogEvent(f"inbound.health.{label}_fatal", error=exc))

        return web.json_response(response)

    async def metrics(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return self._unauthorized_response()

        metrics = self._status_providers.get("metrics")
        if metrics is None:
            return web.json_response({"error": "Metrics not configured"}, status=501)

        try:
            return web.json_response(metrics())
        except Exception:
            logger.exception(LogEvent("inbound.metrics.failed"))
            return web.json_response({"error": "Metrics unavailable"}, status=500)
        except BaseException as exc:
            logger.critical(LogEvent("inbound.metrics.fatal", error=exc))
            return web.json_response({"error": "Metrics unavailable"}, status=500)

    def _authorized(
        self,
        request: web.Request,
    ) -> bool:
        auth = request.headers.get("Authorization", "")
        return verify_bearer_token(auth, self._token)

    async def post_event(self, request: web.Request) -> web.Response:
        """处理 HTTP POST 事件"""
        # 处理、写出响应和结算回执都在同一个 request id 下，访问日志从请求上取它。
        request_id               = new_request_id()
        request[_REQUEST_ID_KEY] = request_id
        with log_scope(request_id):
            if not self._accepting_events:
                return web.json_response({"status": "shutting_down"}, status=503)
            if not self._authorized(request):
                return self._unauthorized_response()

            content_type = request.headers.get("Content-Type", "")
            media_type   = content_type.partition(";")[0].strip().lower()
            if media_type != "application/json" and not (
                media_type.startswith("application/") and media_type.endswith("+json")
            ):
                return web.json_response({"error": "Unsupported Content-Type"}, status=415)

            self._request_count += 1
            try:
                payload = await request.json()
            except json.JSONDecodeError as exc:
                logger.warning(LogEvent("inbound.http.invalid_json", error=exc))
                return web.json_response({"error": "Invalid JSON"}, status=400)
            except ContentTypeError:
                return web.json_response({"error": "Unsupported Content-Type"}, status=415)
            try:
                normalized = self._validate_payload(payload)
            except ValueError as exc:
                return web.json_response({"error": str(exc)}, status=400)
            try:
                normalized[EVENT_SOURCE_KEY] = "inbound_http"
                # 只有显式请求 action-envelope 的开发验收客户端接收动作列表。
                # 标准 HTTP 上报由应用通过 action API 投递，响应正文仅确认接收。
                normalized["_http_action_delivery"] = (
                    request.headers.get("X-XiaoQing-Response-Mode", "onebot") != "actions"
                )
                # 上报方断开连接时不取消这件事：标准 OneBot 上报的回复经 action API 发出，这个 POST
                # 只确认收到，NapCat 等超时断开时这条消息照样要处理。
                actions = await self._invoke_handler(normalized)
            except asyncio.CancelledError:
                raise
            except InboundEventOverloaded as exc:
                logger.warning(LogEvent("inbound.http.rejected", error=exc))
                return web.json_response({"error": "Inbound event queue overloaded"}, status=503)
            except InboundEventUnavailable:
                return web.json_response({"status": "shutting_down"}, status=503)
            except Exception:
                logger.exception(LogEvent("inbound.http.handler_failed"))
                return web.json_response({"error": "Event handler unavailable"}, status=500)
            except BaseException as exc:
                logger.critical(LogEvent("inbound.http.handler_fatal", error=exc))
                return web.json_response({"error": "Event handler unavailable"}, status=500)
            return await _finalize_http_action_response(
                request,
                actions,
                standard_onebot=bool(normalized.get("_http_action_delivery")),
            )

    async def ws_handler(self, request: web.Request) -> web.StreamResponse:
        """处理 WebSocket 连接"""
        if not self._accepting_events:
            raise web.HTTPServiceUnavailable()
        if not self._authorized(request):
            raise web.HTTPUnauthorized()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        if not self._accepting_events:
            await self._close_ws_bounded(
                ws,
                code    = 1013,
                message = b"inbound server is not accepting events",
            )
            return ws
        self._active_sockets.add(ws)
        try:
            async for msg in ws:
                if not self._accepting_events:
                    break
                if msg.type != web.WSMsgType.TEXT:
                    continue
                self._request_count += 1
                try:
                    normalized                   = self._validate_payload(json.loads(msg.data))
                    normalized[EVENT_SOURCE_KEY] = "inbound_ws"
                    reply                        = self._event_dispatcher.admit(
                        normalized, functools.partial(self._deliver_ws, ws)
                    )
                except json.JSONDecodeError:
                    continue
                except (ValueError, InboundEventOverloaded) as exc:
                    error = (
                        "Inbound event queue overloaded"
                        if isinstance(exc, InboundEventOverloaded)
                        else str(exc)
                    )
                    if not await self._send_ws_json_bounded(ws, {"error": error}):
                        break
                    continue
                except InboundEventUnavailable:
                    break
                self._ws_replies.add(reply)
                reply.add_done_callback(self._ws_replies.discard)
        finally:
            self._active_sockets.discard(ws)
        return ws

    async def broadcast(self, action: dict[str, Any]) -> BroadcastResult:
        """向当前所有 WebSocket 客户端并发广播，并报告实际投递结果。"""
        text = json.dumps(action, ensure_ascii=False)
        sockets                     = tuple(self._active_sockets)
        outcomes: list[bool | None] = [False] * len(sockets)

        async def send(index: int, ws: web.WebSocketResponse) -> None:
            outcomes[index] = None
            outcomes[index] = await self._send_ws(ws, text)

        try:
            await asyncio.gather(*(send(index, ws) for index, ws in enumerate(sockets)))
        except asyncio.CancelledError as exc:
            delivered = True if True in outcomes else None if None in outcomes else False
            raise OneBotActionCancelledAfterCommit(*exc.args, delivered=delivered) from exc
        return BroadcastResult(
            len(outcomes), outcomes.count(True), outcomes.count(False), outcomes.count(None)
        )

    def active_ws_connections(self) -> int:
        return len(self._active_sockets)

    async def _deliver_ws(self, ws: web.WebSocketResponse, actions: list[dict[str, Any]]) -> None:
        remaining = 0
        try:
            for action in actions:
                remaining += 1
                sent: bool | None = None
                try:
                    sent = await self._send_ws_json_bounded(ws, strip_receipt(action))
                finally:
                    await _resolve_delivery_actions([action], delivered=sent)
                if not sent:
                    break
        finally:
            await _resolve_delivery_actions(actions[remaining:], delivered=False)

    async def start(self, *, accept_events: bool = True) -> None:
        async with self._lifecycle_lock.get():
            if self._running:
                if accept_events:
                    self.commit_admission()
                return
            pending = self._ws_replies | self._ws_close_tasks | self._active_handler_tasks
            if self._runner is not None or any(not task.done() for task in pending):
                raise RuntimeError("inbound server has an incomplete previous start")
            if not self.token.strip():
                raise ValueError("inbound server requires a non-empty inbound token")
            if not is_loopback_host(self.host) and not self.trusted_tls_proxy:
                raise ValueError(
                    "non-loopback inbound server bind is plaintext and requires trusted_tls_proxy=true"
                )
            runner = web.AppRunner(
                self.app, access_log_class=_InboundAccessLogger, access_log=logger
            )
            self._runner = runner
            try:
                await runner.setup()
                await web.TCPSite(runner, self.host, self.port, ssl_context=None).start()
            except BaseException:
                await runner.cleanup()
                self._runner = None
                raise
            self._running          = True
            self._accepting_events = accept_events
            logger.info(
                LogEvent(
                    "inbound.listening", port=self.port, http=self.enable_http, ws=self.enable_ws
                )
            )

    def commit_admission(self) -> None:
        if not self._running:
            raise RuntimeError("cannot commit admission before inbound server start")
        self._accepting_events = True

    async def stop(self) -> None:
        async with self._lifecycle_lock.get():
            self._running = self._accepting_events = False
            # runner 拥有监听端口。先送完已接纳的回复，再关闭仍在读帧的连接。
            await _drain_tasks(
                self._active_handler_tasks | self._ws_replies,
                self._handler_drain_timeout_seconds,
                "inbound handler",
            )
            await asyncio.gather(
                *(
                    self._close_ws_bounded(ws, code=WSCloseCode.GOING_AWAY, message=b"stopping")
                    for ws in tuple(self._active_sockets)
                )
            )
            await _drain_tasks(
                self._ws_close_tasks, self._handler_drain_timeout_seconds, "WebSocket close"
            )
            if self._runner is not None:
                await self._runner.cleanup()
                self._runner = None
            self._active_sockets.clear()

    async def _invoke_handler(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        if not self._accepting_events:
            raise InboundEventUnavailable("inbound server is shutting down")
        task = asyncio.current_task()
        assert task is not None
        self._active_handler_tasks.add(task)
        try:
            return await self._event_dispatcher.dispatch(payload)
        finally:
            self._active_handler_tasks.discard(task)


def _parse_positive_int(value: Any, *, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = int(default)
    return max(1, parsed)


def _parse_positive_float(value: Any, *, default: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = float(default)
    if not 0 < parsed <= 300:
        parsed = float(default)
    return parsed


class InboundManager:
    def __init__(
        self,
        *,
        inbound_http_base: str,
        inbound_ws_uri: str,
        token: str,
        handler: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        ws_max_workers: int = DEFAULT_INBOUND_WS_MAX_WORKERS,
        ws_queue_size: int = DEFAULT_INBOUND_WS_QUEUE_SIZE,
        ws_broadcast_timeout_seconds: float = DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS,
        trusted_tls_proxy: bool = False,
        on_event_admitted: Callable[[dict[str, Any]], None] | None = None,
        admission: InboundAdmission | None = None,
    ) -> None:
        if type(trusted_tls_proxy) is not bool:
            raise TypeError("trusted_tls_proxy must be a boolean")
        http_parts = validate_inbound_listener(
            inbound_http_base,
            "http",
            trusted_tls_proxy=trusted_tls_proxy,
        )
        ws_parts = validate_inbound_listener(
            inbound_ws_uri,
            "ws",
            trusted_tls_proxy=trusted_tls_proxy,
        )
        non_loopback = any(
            parts is not None and not is_loopback_host(parts.hostname or "")
            for parts in (http_parts, ws_parts)
        )
        if non_loopback and not token.strip():
            raise ValueError("non-loopback inbound listeners require a non-empty inbound token")
        # 合并同一地址上的 HTTP 与 WebSocket；启动和端口冲突检查共用这份已校验的监听计划。
        self._listeners: dict[tuple[str, int], tuple[bool, str | None]] = {}
        if http_parts is not None:
            assert http_parts.hostname is not None and http_parts.port is not None
            self._listeners[(http_parts.hostname, http_parts.port)] = (True, None)
        if ws_parts is not None:
            assert ws_parts.hostname is not None and ws_parts.port is not None
            address                  = (ws_parts.hostname, ws_parts.port)
            self._listeners[address] = (address in self._listeners, ws_parts.path or "/ws")
        self._trusted_tls_proxy = trusted_tls_proxy
        self._token             = token
        self._admission         = admission
        self._handler           = handler
        self._on_event_admitted = on_event_admitted
        self._ws_max_workers    = _parse_positive_int(
            ws_max_workers,
            default=DEFAULT_INBOUND_WS_MAX_WORKERS,
        )
        self._ws_queue_size = _parse_positive_int(
            ws_queue_size,
            default=DEFAULT_INBOUND_WS_QUEUE_SIZE,
        )
        self._ws_broadcast_timeout_seconds = _parse_positive_float(
            ws_broadcast_timeout_seconds,
            default=DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS,
        )

        self.http_server: InboundServer | None                 = None
        self.ws_server: InboundServer | None                   = None
        self._event_dispatcher: _InboundEventDispatcher | None = None
        self._running                                          = False
        self._lifecycle_lock                                   = _LazyAsyncLock()
        self._status_providers: dict[str, Callable[[], Any]]   = {}
        if trusted_tls_proxy:
            logger.warning(LogEvent("inbound.listener.non_loopback"))

    @classmethod
    def from_config(
        cls,
        *,
        config: Mapping[str, Any],
        token: str,
        handler: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
        on_event_admitted: Callable[[dict[str, Any]], None] | None = None,
        admission: InboundAdmission | None                         = None,
    ) -> "InboundManager | None":
        if not config.get("enable_inbound_server", True):
            return None
        http = str(config.get("inbound_http_base") or "").strip()
        ws   = str(config.get("inbound_ws_uri") or "").strip()
        if not (http or ws):
            return None
        if not token.strip():
            raise ValueError("configured inbound listeners require a non-empty inbound token")
        proxy = config.get("inbound_trusted_tls_proxy", False)
        if type(proxy) is not bool:
            raise ValueError("inbound_trusted_tls_proxy must be a boolean")
        return cls(
            inbound_http_base=http,
            inbound_ws_uri=ws,
            token=token,
            handler=handler,
            ws_max_workers=config.get("inbound_ws_max_workers", DEFAULT_INBOUND_WS_MAX_WORKERS),
            ws_queue_size=config.get("ws_queue_size", DEFAULT_INBOUND_WS_QUEUE_SIZE),
            ws_broadcast_timeout_seconds=config.get(
                "inbound_ws_broadcast_timeout_seconds", DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS
            ),
            trusted_tls_proxy = proxy,
            on_event_admitted = on_event_admitted,
            admission         = admission,
        )

    async def broadcast(self, action: dict[str, Any]) -> BroadcastResult:
        if self.ws_server is None:
            return BroadcastResult()
        return await self.ws_server.broadcast(action)

    def active_ws_connections(self) -> int:
        return self.ws_server.active_ws_connections() if self.ws_server else 0

    def has_active_ws_clients(self) -> bool:
        return self.active_ws_connections() > 0

    def set_status_providers(self, **providers: Callable[[], Any]) -> None:
        self._status_providers.update(providers)

    def _publish_server(
        self,
        host: str,
        port: int,
        dispatcher: Any,
        *,
        http: bool,
        ws_path: str | None,
    ) -> InboundServer:
        # 同地址的 HTTP 和 WS 共用一个监听器。
        server = InboundServer(
            host,
            port,
            self._token,
            self._handler,
            enable_http                  = http,
            enable_ws                    = ws_path is not None,
            ws_broadcast_timeout_seconds = self._ws_broadcast_timeout_seconds,
            trusted_tls_proxy            = self._trusted_tls_proxy,
            event_dispatcher             = dispatcher,
            ws_path                      = ws_path or "/ws",
            ws_max_workers               = self._ws_max_workers,
            ws_queue_size                = self._ws_queue_size,
        )
        server._status_providers = self._status_providers
        if http:
            self.http_server = server
        if ws_path is not None:
            self.ws_server = server
        return server

    async def start(self, *, accept_events: bool = True) -> None:
        async with self._lifecycle_lock.get():
            if self._running:
                if accept_events:
                    self.commit_admission()
                return
            if not self._token.strip():
                raise ValueError("inbound manager requires a non-empty inbound token")
            if self._event_dispatcher is not None:
                await self._stop_servers()
            try:
                await self._start_servers(accept_events=accept_events)
            except BaseException:
                await self._stop_servers()
                raise
            self._running = True

    async def _start_servers(self, *, accept_events: bool = True) -> None:
        if not self._listeners:
            return

        dispatcher = _InboundEventDispatcher(
            self._handler,
            max_workers           = self._ws_max_workers,
            queue_size            = self._ws_queue_size,
            drain_timeout_seconds = _DRAIN_TIMEOUT_SECONDS,
            on_admit              = self._on_event_admitted,
            admission             = self._admission,
        )
        self._event_dispatcher = dispatcher
        await dispatcher.start()

        for (host, port), (http, ws_path) in self._listeners.items():
            server = self._publish_server(host, port, dispatcher, http=http, ws_path=ws_path)
            await server.start(accept_events=False)

        # 全部端口绑定成功后，在同一轮事件循环中开放所有监听器。
        if accept_events:
            self.commit_admission()

    def commit_admission(self) -> None:
        """所有分期启动的监听器在同一轮事件循环同步开放。"""

        if not self._running and self.http_server is None and self.ws_server is None:
            raise RuntimeError("cannot commit admission before inbound manager start")
        for server in {self.http_server, self.ws_server}:
            if server is not None:
                server.commit_admission()

    async def stop(self) -> None:
        async with self._lifecycle_lock.get():
            await self._stop_servers()

    async def _stop_servers(self) -> None:
        self._running               = False
        errors: list[BaseException] = []
        dispatcher                  = self._event_dispatcher
        for child in dict.fromkeys((self.http_server, self.ws_server, dispatcher)):
            if child is None:
                continue
            try:
                await child.stop()
            except BaseException as exc:
                errors.append(exc)
                continue
            if child is self.http_server:
                self.http_server = None
            if child is self.ws_server:
                self.ws_server = None
            if child is dispatcher and self.http_server is None and self.ws_server is None:
                self._event_dispatcher = None
        if errors:
            cancellation = next((e for e in errors if isinstance(e, asyncio.CancelledError)), None)
            task         = asyncio.current_task()
            if cancellation is not None and task is not None and task.cancelling():
                raise cancellation
            raise RuntimeError(f"inbound manager cleanup failed: {errors[0]}") from errors[0]
