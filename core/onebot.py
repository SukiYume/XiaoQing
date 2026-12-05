"""
OneBot 协议支持

提供 HTTP 发送器和 WebSocket 客户端。
"""

import asyncio
import functools
import json
import logging
import math
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import aiohttp

from .bounded_http import (
    BodyLimits,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from .constants import (
    DEFAULT_ONEBOT_HTTP_TIMEOUT_SECONDS,
    DEFAULT_ONEBOT_WS_ACTION_TIMEOUT_SECONDS,
)
from .delivery import OneBotActionCancelledAfterCommit as OneBotActionCancelledAfterCommit
from .delivery import message_length, onebot_action_succeeded
from .interfaces import ACTION_RESULT_MESSAGE_ID_KEY
from .lifecycle import LazyAsyncLock as _LazyAsyncLock
from .lifecycle import run_owned_operation
from .log import LogEvent, log_scope, new_request_id
from .server import InboundAdmission, InboundEventOverloaded

logger = logging.getLogger(__name__)


class OneBotActionOutcomeUnknown(RuntimeError):
    """动作已交给 WebSocket，连接中断后仍可能已执行。"""

    def __init__(self, action_name: str) -> None:
        self.action_name = action_name
        super().__init__(f"OneBot WebSocket action outcome is unknown: {action_name}")


@dataclass(frozen=True, slots=True)
class _EndpointAuthState:
    endpoint           : str
    token              : str
    credentials_trusted: bool = True

    def __post_init__(self) -> None:
        if type(self.endpoint) is not str or type(self.token) is not str:
            raise TypeError("OneBot endpoint and token must be strings")
        if type(self.credentials_trusted) is not bool:
            raise TypeError("OneBot credential trust flag must be a boolean")


_ONEBOT_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=DEFAULT_ONEBOT_HTTP_TIMEOUT_SECONDS)
_ONEBOT_BODY_LIMITS = BodyLimits(
    max_wire_bytes          = 2 * 1024 * 1024,
    max_decoded_bytes       = 2 * 1024 * 1024,
    max_decompression_ratio = 20,
)
_ONEBOT_JSON_LIMITS = JsonLimits(
    max_bytes        = 2 * 1024 * 1024,
    max_depth        = 32,
    max_nodes        = 20_000,
    max_string_chars = 512_000,
)
_ONEBOT_JSON_MIME_POLICY = MimePolicy(
    exact               = frozenset({"application/json", "text/json", "text/plain"}),
    structured_suffixes = frozenset({"+json"}),
    allow_missing       = True,
)
_ONEBOT_SUCCESS_STATUSES = range(200, 300)

_ONEBOT_WS_SHUTDOWN_TIMEOUT_SECONDS  = 5.0
_ONEBOT_WS_RECONNECT_INITIAL_SECONDS = 5.0
_ONEBOT_WS_RECONNECT_MAX_SECONDS     = 60.0
_ONEBOT_WS_RECONNECT_STABLE_SECONDS  = 30.0


class _UnsupportedWebSocketAuthentication(RuntimeError):
    """客户端必须能证明已携带配置令牌才允许建立连接。"""


def _normalize_segment_for_onebot(seg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(seg, Mapping):
        raise TypeError("OneBot message segments must be mappings")
    raw_type = seg.get("type")
    if type(raw_type) is not str or not raw_type.strip():
        raise ValueError("OneBot message segment type must be a non-empty string")
    seg_type = raw_type.strip()
    raw_data = seg.get("data", {})
    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, Mapping):
        raise TypeError("OneBot message segment data must be a mapping")
    data = dict(raw_data)
    if seg_type == "text":
        text = data.get("text", "")
        if text is None:
            text = ""
        if not isinstance(text, (str, int, float, bool)):
            raise TypeError("OneBot text segment content must be a scalar")
        data["text"] = str(text)
    if seg_type == "emoji":
        return {"type": "image", "data": {"sub_type": "emoji", **data}}
    return {**seg, "type": seg_type, "data": data}


def _normalize_action_for_onebot(action: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(action, dict):
        raise TypeError("OneBot action must be a mapping")
    action_name = action.get("action")
    if type(action_name) is not str or not action_name.strip():
        raise ValueError("OneBot action name must be a non-empty string")
    params  = dict(action.get("params", {}) or {})
    message = params.get("message")
    if isinstance(message, list):
        params["message"] = [_normalize_segment_for_onebot(segment) for segment in message]
    elif message is not None and not isinstance(message, str):
        raise TypeError("OneBot message must be text or a segment list")
    return {**action, "action": action_name.strip(), "params": params}


def _finalize_onebot_action(
    transport: str,
    action: dict[str, Any],
    response: dict[str, Any] | None,
) -> bool:
    """统一处理两种传输的业务回执、消息 ID 回写与脱敏日志。"""

    raw_params  = action.get("params", {})
    params      = raw_params if isinstance(raw_params, Mapping) else {}
    target      = params.get("group_id") or params.get("user_id")
    message     = params.get("message", [])
    action_name = str(action.get("action", "unknown") or "unknown").strip()
    if onebot_action_succeeded(response):
        data       = response.get("data")
        message_id = data.get("message_id") if isinstance(data, dict) else None
        if message_id not in (None, ""):
            action[ACTION_RESULT_MESSAGE_ID_KEY] = message_id
        logger.info(
            LogEvent(
                "send.done",
                transport      = transport,
                action         = action_name,
                target_id      = target,
                message_length = message_length(message),
            )
        )
        return True
    if response is not None:
        logger.warning(
            LogEvent(
                "send.rejected",
                transport = transport,
                action    = action_name,
                target_id = target,
                status    = response.get("status"),
                retcode   = response.get("retcode"),
            )
        )
    return False


def _select_connect_header_parameter(websockets_module, token: str) -> str | None:
    if not token:
        return None
    import inspect

    try:
        parameters = {
            p.name
            for p in inspect.signature(websockets_module.connect).parameters.values()
            if p.kind in (p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)
        }
    except (ValueError, TypeError):
        parameters = set()
    if "additional_headers" in parameters:
        return "additional_headers"
    if "extra_headers" in parameters:
        return "extra_headers"
    raise _UnsupportedWebSocketAuthentication(
        "configured OneBot WebSocket authentication cannot be sent because "
        "the installed websockets.connect signature exposes neither "
        "additional_headers nor extra_headers"
    )


class _EndpointAuthHolder:
    _endpoint_auth: _EndpointAuthState

    @property
    def auth_token(self) -> str:
        return self._endpoint_auth.token

    @property
    def credentials_trusted(self) -> bool:
        return self._endpoint_auth.credentials_trusted


class OneBotHttpSender(_EndpointAuthHolder):
    """OneBot HTTP 发送器"""

    def __init__(
        self,
        http_base: str,
        auth_token: str,
        session: aiohttp.ClientSession,
        *,
        credentials_trusted: bool = True,
    ) -> None:
        self._endpoint_auth = _EndpointAuthState(
            http_base.rstrip("/"),
            auth_token,
            credentials_trusted=credentials_trusted,
        )
        self.session = session

    @property
    def http_base(self) -> str:
        return self._endpoint_auth.endpoint

    async def request_action(self, action: dict[str, Any]) -> dict[str, Any] | None:
        normalized_action = _normalize_action_for_onebot(action)
        endpoint_auth     = self._endpoint_auth
        if not endpoint_auth.endpoint or not endpoint_auth.credentials_trusted:
            return None

        url     = f"{endpoint_auth.endpoint}/{normalized_action['action']}"
        headers = {"Authorization": f"Bearer {endpoint_auth.token}"} if endpoint_auth.token else {}
        params  = normalized_action.get("params", {})

        try:
            bounded_response = await aiohttp_request_bounded(
                self.session,
                "POST",
                url,
                limits           = _ONEBOT_BODY_LIMITS,
                mime_policy      = _ONEBOT_JSON_MIME_POLICY,
                success_statuses = _ONEBOT_SUCCESS_STATUSES,
                headers          = headers,
                request_kwargs   = {"json": params, "timeout": _ONEBOT_HTTP_TIMEOUT},
            )
            response = parse_bounded_json(bounded_response, limits=_ONEBOT_JSON_LIMITS)
            return response if isinstance(response, dict) else None
        except asyncio.CancelledError as exc:
            # 请求可能已抵达上游，继续传播取消并让收据登记为未知。
            raise OneBotActionCancelledAfterCommit(*exc.args) from exc
        except Exception as exc:
            logger.warning(LogEvent("http.request.failed", error=exc))
            return None

    async def send_action(self, action: dict[str, Any]) -> bool | None:
        """返回成功、明确失败或已提交且结果未知三种状态。"""

        endpoint_auth = self._endpoint_auth
        if not endpoint_auth.endpoint or not endpoint_auth.credentials_trusted:
            return False
        response = await self.request_action(action)
        if response is None:
            return None
        return _finalize_onebot_action("HTTP", action, response)


class OneBotWsClient(_EndpointAuthHolder):
    """OneBot WebSocket 客户端"""

    def __init__(
        self,
        ws_uri: str,
        auth_token: str,
        max_pending_events: int                = 100,
        queue_size: int                        = 100,
        action_response_timeout_seconds: float = DEFAULT_ONEBOT_WS_ACTION_TIMEOUT_SECONDS,
        *,
        credentials_trusted: bool          = True,
        admission: InboundAdmission | None = None,
    ) -> None:
        if type(max_pending_events) is not int or max_pending_events <= 0:
            raise ValueError("max_pending_events must be a positive integer")
        if type(queue_size) is not int or queue_size <= 0:
            raise ValueError("queue_size must be a positive integer")
        value = action_response_timeout_seconds
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError("action_response_timeout_seconds must be a positive finite number")
        self._endpoint_auth = _EndpointAuthState(
            ws_uri,
            auth_token,
            credentials_trusted=credentials_trusted,
        )
        self._ws: Any | None = None
        self._running = False
        self._accepting_events = True
        self._on_connect: Callable[[], Awaitable[None]] | None = None
        self._on_event_queued: Callable[[dict[str, Any]], None] | None = None
        self._admission = admission or InboundAdmission(max_pending_events, queue_size)
        self._events: set[asyncio.Task[None]] = set()
        self._main_task: asyncio.Task[Any] | None = None
        self._close_task: asyncio.Task[Any] | None = None
        self._stop_lock = _LazyAsyncLock()
        self._shutdown_timeout_seconds = _ONEBOT_WS_SHUTDOWN_TIMEOUT_SECONDS
        self._pending_action_futures: dict[str, tuple[Any, asyncio.Future[dict[str, Any]]]] = {}
        self._action_response_timeout_seconds = max(
            0.1,
            float(action_response_timeout_seconds),
        )

    def set_on_connect(self, callback: Callable[[], Awaitable[None]]) -> None:
        """设置连接成功回调"""
        self._on_connect = callback

    def set_on_event_queued(self, callback: Callable[[dict[str, Any]], None]) -> None:
        """事件放进按发送者排队的队列时通知一声（只是登记，不影响排队）。"""
        self._on_event_queued = callback

    @property
    def ws_uri(self) -> str:
        return self._endpoint_auth.endpoint

    def _connected_target(self) -> Any:
        """仅在初始凭据可信且套接字仍开放时发送。"""

        ws = self._ws
        if ws is None or not self.credentials_trusted:
            return None
        try:
            if getattr(ws, "closed", False) is True:
                return None
            close_code = getattr(ws, "close_code", None)
            if isinstance(close_code, int):
                return None
            state      = getattr(ws, "state", None)
            state_name = getattr(state, "name", "")
            if isinstance(state_name, str) and state_name.upper() in {"CLOSING", "CLOSED"}:
                return None
        except Exception as exc:
            logger.debug(LogEvent("ws.state.inspect_failed", error=exc))
            return None
        return ws if ws is self._ws else None

    def connected(self) -> bool:
        """是否已连接"""

        return self._connected_target() is not None

    async def request_action(self, action: dict[str, Any]) -> dict[str, Any] | None:
        request     = _normalize_action_for_onebot(action)
        action_name = request["action"]
        echo        = uuid.uuid4().hex
        payload = json.dumps({**request, "echo": echo}, ensure_ascii=False)
        ws = self._connected_target()
        if ws is None:
            return None
        response_future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending_action_futures[echo]              = (ws, response_future)
        try:
            await ws.send(payload)
            response = await asyncio.wait_for(
                asyncio.shield(response_future),
                timeout=self._action_response_timeout_seconds,
            )
            return response
        except asyncio.CancelledError as exc:
            delivered = None
            if (
                response_future.done()
                and not response_future.cancelled()
                and response_future.exception() is None
            ):
                delivered = _finalize_onebot_action("WS", action, response_future.result())
            raise OneBotActionCancelledAfterCommit(*exc.args, delivered=delivered) from exc
        except TimeoutError as exc:
            logger.warning(LogEvent("ws.action.timeout", action=action_name))
            raise OneBotActionOutcomeUnknown(action_name) from exc
        except Exception as exc:
            logger.warning(LogEvent("ws.send.failed", error=exc))
            if self._ws is ws:
                self._ws = None
            self._fail_pending_action_futures(
                "WebSocket send failed", exclude=response_future, ws=ws
            )
            raise OneBotActionOutcomeUnknown(action_name) from exc
        finally:
            self._pending_action_futures.pop(echo, None)
            if not response_future.done():
                response_future.cancel()
            elif not response_future.cancelled():
                response_future.exception()

    async def send_action(self, action: dict[str, Any]) -> bool:
        response = await self.request_action(action)
        return _finalize_onebot_action("WS", action, response)

    def _resolve_action_response(self, event: dict[str, Any], *, ws: Any) -> bool:
        if "echo" not in event or not ("status" in event or "retcode" in event):
            return False
        echo    = event["echo"]
        pending = self._pending_action_futures.get(echo) if isinstance(echo, str) else None
        if pending and pending[0] is ws and not pending[1].done():
            pending[1].set_result(event)
        return True

    def _fail_pending_action_futures(
        self, reason: str, *, ws: Any = None, exclude: asyncio.Future[Any] | None = None
    ) -> None:
        for socket, future in self._pending_action_futures.values():
            if (ws is None or socket is ws) and future is not exclude and not future.done():
                future.set_exception(ConnectionError(reason))

    async def connect_and_listen(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]]
    ) -> None:
        if self._main_task is not None or self._close_task is not None or self._events:
            raise RuntimeError("OneBot WS client is already running or stopping")
        self._main_task = asyncio.current_task()
        self._running = self._accepting_events = True
        try:
            delay = _ONEBOT_WS_RECONNECT_INITIAL_SECONDS
            while self._running:
                try:
                    started = time.monotonic()
                    await self._connect_once(handler)
                    if time.monotonic() - started >= _ONEBOT_WS_RECONNECT_STABLE_SECONDS:
                        delay = _ONEBOT_WS_RECONNECT_INITIAL_SECONDS
                except _UnsupportedWebSocketAuthentication:
                    raise
                except Exception as exc:
                    logger.warning(LogEvent("ws.reconnect", error=exc))
                if self._running:
                    await asyncio.sleep(delay)
                    delay = min(2 * delay, _ONEBOT_WS_RECONNECT_MAX_SECONDS)
        finally:
            self._main_task = None
            self._running   = False

    async def _connect_once(self, handler: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        import websockets

        if not self.credentials_trusted:
            raise _UnsupportedWebSocketAuthentication("OneBot credential source is unavailable")
        header  = _select_connect_header_parameter(websockets, self.auth_token)
        options = {header: {"Authorization": f"Bearer {self.auth_token}"}} if header else {}
        async with websockets.connect(self.ws_uri, **options) as ws:
            await self._listen(ws, handler)

    async def _listen(self, ws: Any, handler: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        self._ws = ws
        logger.info(LogEvent("ws.connected"))
        # 上线回调可能等待 echo，必须与读循环同时运行。
        notice = (
            asyncio.create_task(run_owned_operation(self._on_connect)) if self._on_connect else None
        )
        try:
            async for raw in ws:
                try:
                    event = json.loads(raw)
                    if isinstance(event, dict) and not self._resolve_action_response(event, ws=ws):
                        await self._dispatch_event(handler, event)
                except (ValueError, TypeError):
                    logger.debug(LogEvent("ws.frame.non_json"))
        finally:
            self._fail_pending_action_futures("WebSocket connection closed", ws=ws)
            if self._ws is ws:
                self._ws = None
            if notice:
                notice.cancel()
                await asyncio.gather(notice, return_exceptions=True)

    async def _dispatch_event(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]], event: dict[str, Any]
    ) -> None:
        with log_scope(new_request_id()):
            logger.debug(LogEvent("ws.event.received"))
            if not self._accepting_events:
                return
            observer = self._on_event_queued if event.get("user_id") is not None else None
            try:
                task = self._admission.submit(
                    event, functools.partial(self._handle_event, handler, event), observer
                )
            except InboundEventOverloaded:
                logger.warning(LogEvent("ws.event.dropped"))
                return
            self._events.add(task)
            task.add_done_callback(self._events.discard)

    async def _handle_event(
        self, handler: Callable[[dict[str, Any]], Awaitable[None]], event: dict[str, Any]
    ) -> None:
        try:
            await handler(event)
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            logger.error(LogEvent("ws.handler.failed", error=exc))

    async def stop(self, *, timeout_seconds: float | None = None) -> None:
        async with self._stop_lock.get():
            self._running = self._accepting_events = False
            self._fail_pending_action_futures("WebSocket client stopped")
            socket = self._ws
            if socket is not None and self._close_task is None:
                self._close_task = asyncio.create_task(run_owned_operation(socket.close))
            tasks = set(self._events)
            if self._main_task is not None and self._main_task is not asyncio.current_task():
                tasks.add(self._main_task)
            for task in tasks:
                task.cancel()
            if self._close_task is not None:
                tasks.add(self._close_task)
            if tasks:
                timeout = (
                    self._shutdown_timeout_seconds
                    if timeout_seconds is None
                    else min(timeout_seconds, self._shutdown_timeout_seconds)
                )
                done, pending = await asyncio.wait(tasks, timeout=timeout)
                if self._close_task in done:
                    close            = self._close_task
                    self._close_task = None
                    try:
                        close.result()
                    except BaseException as exc:
                        raise RuntimeError("WebSocket close failed") from exc
                    if self._ws is socket:
                        self._ws = None
                if pending:
                    raise RuntimeError("OneBot WS tasks ignored cancellation")
