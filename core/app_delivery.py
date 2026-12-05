"""负责 OneBot 连接重配、入站消息去重和动作投递。"""

from __future__ import annotations

import asyncio
import heapq
import logging
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from .app_lifecycle import (
    ApplicationLifecycleFatalError,
    InboundReconcileError,
    _AppLifecycleState,
    _ConfigApplyOwner,
    _inbound_token_from_secrets,
    _run_background_operation,
)
from .capabilities import AppIdentityService
from .constants import (
    DEFAULT_INBOUND_WS_QUEUE_SIZE,
    INBOUND_EVENT_DEDUP_TTL_SECONDS,
    MAX_INBOUND_EVENT_DEDUP_KEYS,
    MESSAGE_SPLIT_DELAY,
)
from .delivery import (
    DELIVERY_RECEIPT_KEY,
    SENSITIVE_ACTION_KEY,
    DeliveryReceipt,
    attach_receipt,
    current_action_sink,
    message_length,
    receipt_from_action,
)
from .dispatcher import Dispatcher
from .inbound_backlog import InboundBacklog
from .interfaces import ACTION_BYPASS_SINK_KEY, ACTION_RESULT_MESSAGE_ID_KEY, EVENT_SOURCE_KEY
from .lifecycle import (
    DeferredCancellation as _DeferredCancellation,
)
from .lifecycle import (
    await_owned_task as _await_owned_task,
)
from .lifecycle import (
    run_owned_operation as _run_owned_operation,
)
from .lifecycle import (
    unwrap_owned_failure as _unwrap_owned_failure,
)
from .log import LogEvent
from .message import ValidatedInboundEvent, _parse_positive_ids
from .metrics import MetricsCollector
from .onebot import (
    OneBotActionCancelledAfterCommit,
    OneBotActionOutcomeUnknown,
    OneBotHttpSender,
    OneBotWsClient,
)
from .plugin_base import build_action, resolve_bot_name, split_message_segments, text
from .plugin_execution import (
    PluginExecutionClosed,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
    invoke_loaded_plugin,
)
from .plugin_manager import PluginManager
from .scheduler import SchedulerManager
from .server import BroadcastResult, InboundManager
from .session import SessionManager

logger = logging.getLogger(__name__)


_MESSAGE_ACTIONS = ("send_group_msg", "send_private_msg")


_SOURCE_PLUGIN_KEY = "_source_plugin"


class AppDeliveryMixin:
    if TYPE_CHECKING:
        _event_dedupe_expirations: list[tuple[float, int, tuple[tuple[str, str], ...]]]
        _event_dedupe_lock       : Any
        _event_dedupe_sequence   : int
        _recent_event_ids        : dict[tuple[tuple[str, str], ...], float]
        _runtime_auth_lock       : Any

        @property
        def config(self) -> Mapping[str, Any]:
            raise NotImplementedError

        async def _cancel_task(self, attr_name: str) -> None:
            raise NotImplementedError

        _inbound_candidates_active: set[InboundManager]
        _inbound_candidates_lock  : Any
        _inbound_reconcile_lock   : Any

        def _latest_safe_inbound_token(self, manager: InboundManager) -> str:
            raise NotImplementedError

        def _inbound_token_for_locked(
            self,
            manager: InboundManager,
            desired_key: tuple[Any, ...] | None,
            token: str,
        ) -> str:
            raise NotImplementedError

        _lifecycle_state: Any

        def _owns_config_apply(self, owner: _ConfigApplyOwner | None) -> bool:
            raise NotImplementedError

        def _owns_config_apply_locked(self, owner: _ConfigApplyOwner | None) -> bool:
            raise NotImplementedError

        async def _stop_ws_client(self, *, owner: _ConfigApplyOwner | None = None) -> None:
            raise NotImplementedError

    dispatcher                         : Dispatcher
    inbound_backlog                    : InboundBacklog
    http_sender                        : OneBotHttpSender | None
    inbound_manager                    : InboundManager | None
    plugin_manager                     : PluginManager
    ws_client                          : OneBotWsClient | None
    _last_connect_notification_ts      : float
    _onebot_auth_generation            : int
    identity_service                   : AppIdentityService
    _runtime_onebot_credentials_trusted: bool
    _runtime_onebot_token              : str
    _stopping                          : bool
    _ws_client_auth_generation         : int
    _ws_client_auth_quarantine         : OneBotWsClient | None
    metrics                            : MetricsCollector
    scheduler                          : SchedulerManager
    session_manager                    : SessionManager
    _inbound_cleanup_pending           : list[InboundManager]
    _inbound_cleanup_quarantine        : dict[int, BaseException]
    _inbound_stand_in                  : tuple[InboundManager, tuple[Any, ...]] | None
    _runtime_inbound_key               : tuple[Any, ...] | None
    _runtime_inbound_token             : str
    _ws_client_task                    : asyncio.Task[None] | None

    async def _on_ws_connected(self) -> None:
        """WebSocket 连接成功回调"""
        ws_client = self.ws_client
        if not ws_client:
            return
        # 获取 default 群列表
        default_groups = self.config.get("default_group_ids", [])
        if not default_groups:
            logger.info(LogEvent("connect_notice.skip.no_groups"))
            return
        try:
            parsed_groups = _parse_positive_ids(default_groups, field_name="default_group_ids")
        except (TypeError, ValueError) as exc:
            logger.error(LogEvent("connect_notice.skip.invalid_groups", error=exc))
            return

        # 发送上线通知（可通过 config 配置）
        connect_msg = self.config.get("connect_notification")
        if connect_msg is None:
            connect_msg = f"🟢 {resolve_bot_name(self.config.get('bot_name'))}已上线~"
        if not connect_msg:
            return
        now          = time.monotonic()
        min_interval = self._connect_notification_min_interval()
        if (
            min_interval > 0
            and self._last_connect_notification_ts > 0
            and now - self._last_connect_notification_ts < min_interval
        ):
            logger.info(LogEvent("connect_notice.skip.min_interval"))
            return
        self._last_connect_notification_ts = now
        message                            = [text(connect_msg)]
        for group_id in parsed_groups:
            action = {
                "action": "send_group_msg",
                "params": {
                    "group_id": int(group_id),
                    "message" : message,
                },
            }
            await self._send_action(action)

    def _connect_notification_min_interval(self) -> float:
        try:
            return max(
                0.0,
                float(self.config.get("connect_notification_min_interval_seconds", 300)),
            )
        except (TypeError, ValueError):
            return 300.0

    async def _process_event(self, event: dict[str, Any]) -> dict[str, Any] | None:
        """处理事件并返回 action（通用逻辑）"""
        if self._stopping:
            logger.debug(LogEvent("event.drop.stopping"))
            return None
        result  = await self.dispatcher.handle_event(event)
        receipt = getattr(result, "delivery_receipt", None)
        action  = build_action(result, event.get("user_id"), event.get("group_id"))
        if not isinstance(receipt, DeliveryReceipt):
            return cast(dict[str, Any] | None, action)
        if action is None:
            await receipt.record(False)
            return None
        return cast(dict[str, Any], attach_receipt(action, receipt))

    def _onebot_credentials_are_trusted(self) -> bool:
        with self._runtime_auth_lock:
            return self._runtime_onebot_credentials_trusted

    def _ws_transport_is_trusted(self, client: Any) -> bool:
        """在网络调用前核验连接代次、隔离状态与凭据信任状态。"""

        if client is None:
            return False
        with self._runtime_auth_lock:
            if (
                not self._runtime_onebot_credentials_trusted
                or client is not self.ws_client
                or client is self._ws_client_auth_quarantine
            ):
                return False
            if getattr(client, "credentials_trusted", None) is not True:
                return False
            # holder 属性可能是可重入描述符；读取后必须再次确认它仍是当前发布对象。
            return bool(
                self._runtime_onebot_credentials_trusted
                and client is self.ws_client
                and client is not self._ws_client_auth_quarantine
            )

    def _http_transport_is_trusted(self, sender: Any) -> bool:
        if sender is None:
            return False
        with self._runtime_auth_lock:
            if (
                not self._runtime_onebot_credentials_trusted
                or sender is not self.http_sender
                or getattr(sender, "credentials_trusted", None) is not True
            ):
                return False
            # 外部 holder 的属性读取可以重入并撤下自身，避免继续解引用已失效对象。
            if not self._runtime_onebot_credentials_trusted or sender is not self.http_sender:
                return False
            if not str(getattr(sender, "http_base", "")).strip():
                return False
            return self._runtime_onebot_credentials_trusted and sender is self.http_sender

    async def _request_onebot_action(
        self,
        action_name: str,
        params: dict[str, Any],
    ) -> dict[str, Any] | None:
        """直接请求可关联的 OneBot 响应，绕过动作收集器与广播。"""

        if self._stopping:
            return None
        action    = {"action": action_name, "params": dict(params)}
        ws_client = self.ws_client
        if (
            ws_client is not None
            and self._ws_transport_is_trusted(ws_client)
            and ws_client.connected()
        ):
            try:
                response = await ws_client.request_action(action)
            except OneBotActionOutcomeUnknown:
                logger.warning(
                    LogEvent("request.outcome_unknown", transport="ws", action=action_name)
                )
                return None
            if response is not None:
                return cast(dict[str, Any], response)
        http_sender = self.http_sender
        if http_sender is not None and self._http_transport_is_trusted(http_sender):
            return cast(dict[str, Any] | None, await http_sender.request_action(action))
        return None

    async def _send_action(
        self,
        action: dict[str, Any],
        wait_ws_seconds: float = 0.0,
    ) -> bool | None:
        actions = self._prepare_action_delivery(action)
        receipt = receipt_from_action(action)
        if receipt is not None:
            # Core 负责每个物理动作的确认，辅助发送器不能重复累计部分成功。
            receipt.defer_to_transport()
        sink             = current_action_sink.get()
        captured_by_sink = bool(
            not action.get(ACTION_BYPASS_SINK_KEY, False)
            and sink is not None
            and getattr(sink, "is_active", True)
        )
        sent_all: bool | None = True
        settled               = 0
        any_delivered         = False
        try:
            for i, act in enumerate(actions):
                try:
                    if i > 0:
                        await asyncio.sleep(MESSAGE_SPLIT_DELAY)
                    sent = await self._send_single_action(
                        act,
                        wait_ws_seconds=wait_ws_seconds,
                    )
                except BaseException as exc:
                    if receipt is not None and not captured_by_sink:
                        settled += 1
                        # 已写入传输层后才被取消的动作可能已经发出；之前的片段已经送达时，
                        # 整条回复只发了一部分。两种情况都记为未知，不能回滚业务预留，
                        # 否则后续重试会重复投递。
                        committed = isinstance(exc, OneBotActionCancelledAfterCommit)
                        await asyncio.shield(
                            receipt.record(None if committed or any_delivered else False)
                        )
                    raise
                settled += 1
                if receipt is not None and not captured_by_sink:
                    if sent is True:
                        any_delivered = True
                        # 拆分后的每一条都登记消息 ID，提交回调拿到整条回复的全部 ID。
                        receipt.add_message_id(act.get(ACTION_RESULT_MESSAGE_ID_KEY))
                    # The transport result is the delivery boundary.  Observer
                    # cancellation/failure after this point must not roll back a
                    # reply that OneBot already accepted.
                    await asyncio.shield(receipt.record(sent))
                if sent is True and not captured_by_sink:
                    await self._notify_outgoing_action_observers(
                        {key: value for key, value in act.items() if key != DELIVERY_RECEIPT_KEY}
                    )
                if sent is False:
                    sent_all = False
                elif sent is None and sent_all is True:
                    sent_all = None
        finally:
            if receipt is not None and not captured_by_sink and settled < len(actions):
                # 观察回调或拆分间隔被取消时，剩余片段不会再发：终结这份逻辑回执。
                # 已有片段送达时整条回复只发了一部分，记为未知。
                await asyncio.shield(receipt.record(None if any_delivered else False))
        return sent_all

    def _prepare_action_delivery(self, action: dict[str, Any]) -> list[dict[str, Any]]:
        """主动传输与入站响应使用同一套消息拆分规则。回执等到全部分片结算后才确认整条回复。"""

        actions = self._maybe_split_action(action)
        receipt = receipt_from_action(action)
        if receipt is not None and len(actions) > 1:
            receipt.add_expected_actions(len(actions) - 1)
        return actions

    @staticmethod
    def _tag_action_source(action: dict[str, Any], plugin_name: str) -> dict[str, Any]:
        if not isinstance(action, dict):
            return action
        tagged                     = dict(action)
        tagged[_SOURCE_PLUGIN_KEY] = plugin_name
        return tagged

    async def _notify_outgoing_action_observers(self, action: dict[str, Any]) -> None:
        if action.get(SENSITIVE_ACTION_KEY):
            return
        source_plugin = str(action.get(_SOURCE_PLUGIN_KEY, "") or "").strip()
        if not source_plugin:
            return
        if str(action.get("action", "") or "").strip() not in _MESSAGE_ACTIONS:
            return

        try:
            loaded, observer_service = self.plugin_manager.resolve_service(
                caller_plugin = "core",
                service_name  = "core.observe_outgoing_action",
            )
        except RuntimeError as exc:
            logger.debug(LogEvent("observer.unavailable", error=exc))
            return

        raw_params             = action.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        group_id               = params.get("group_id")
        user_id                = params.get("user_id")
        try:
            context = self.plugin_manager.build_context(
                observer_service.owner,
                user_id  = user_id if group_id in (None, "") else None,
                group_id = group_id,
                # 路由范围由上下文参数提供；生命周期主体不能伪装成用户主体携带群范围。
                principal=self.identity_service.issue(
                    kind="lifecycle",
                ),
            )

            async def run_observer() -> None:
                await observer_service.callback(
                    {"action": action, "source_plugin": source_plugin},
                    context,
                )

            await invoke_loaded_plugin(loaded, run_observer)
        except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
            logger.debug(LogEvent("observer.skip.unload"))
        except Exception as exc:
            logger.debug(LogEvent("observer.failed", error=exc), exc_info=True)

    def _maybe_split_action(self, action: dict[str, Any]) -> list[dict[str, Any]]:
        """将包含过长文本的 action 拆分为多个 action"""
        act_name = action.get("action", "")
        if act_name not in _MESSAGE_ACTIONS:
            return [action]

        params = action.get("params")
        if not isinstance(params, dict):
            return [action]

        message = params.get("message")
        if not isinstance(message, list):
            return [action]

        chunks = split_message_segments(message)
        if len(chunks) <= 1:
            return [action]

        logger.debug(LogEvent("send.split", chunks=len(chunks), action=act_name))
        return [{**action, "params": {**params, "message": chunk}} for chunk in chunks]

    async def _send_single_action(
        self, action: dict[str, Any], wait_ws_seconds: float = 0.0
    ) -> bool | None:
        act = str(action.get("action", "") or "")
        if act in _MESSAGE_ACTIONS:
            params = action.get("params") or {}
            if isinstance(params, dict):
                logger.info(
                    LogEvent(
                        "send.start",
                        action         = act,
                        group_id       = params.get("group_id") or None,
                        user_id        = params.get("user_id") or None,
                        message_length = message_length(params.get("message")),
                    )
                )
        bypass_sink = bool(action.get(ACTION_BYPASS_SINK_KEY, False))
        sink        = current_action_sink.get()
        if not bypass_sink and sink is not None and getattr(sink, "is_active", True):
            receipt = receipt_from_action(action)
            if receipt is not None:
                receipt.defer_to_transport()
            await sink(
                {key: value for key, value in action.items() if key != ACTION_BYPASS_SINK_KEY}
            )
            return True

        delivery_action = {
            key: value
            for key, value in action.items()
            if key not in {ACTION_BYPASS_SINK_KEY, DELIVERY_RECEIPT_KEY, SENSITIVE_ACTION_KEY}
        }

        def copy_delivery_result() -> None:
            if ACTION_RESULT_MESSAGE_ID_KEY in delivery_action:
                action[ACTION_RESULT_MESSAGE_ID_KEY] = delivery_action[ACTION_RESULT_MESSAGE_ID_KEY]

        ws_client = self.ws_client
        if (
            ws_client is not None
            and self._ws_transport_is_trusted(ws_client)
            and ws_client.connected()
        ):
            try:
                sent = await ws_client.send_action(delivery_action)
            except OneBotActionOutcomeUnknown:
                logger.warning(LogEvent("send.outcome_unknown", transport="ws"))
                return None
            if sent:
                copy_delivery_result()
                return True

        # 尝试通过 Inbound WebSocket 广播（如果存在活跃连接）
        if self.inbound_manager and self.inbound_manager.has_active_ws_clients():
            try:
                broadcast_result = await self.inbound_manager.broadcast(delivery_action)
            except Exception as exc:
                logger.warning(LogEvent("broadcast.failed", error=exc))
            else:
                if isinstance(broadcast_result, BroadcastResult) and broadcast_result.delivered:
                    return True
                if not isinstance(broadcast_result, BroadcastResult):
                    logger.error(
                        LogEvent(
                            "broadcast.invalid_result",
                            result_type=type(broadcast_result).__name__,
                        )
                    )
                else:
                    # 有客户端超时时投递结果未知，不再兜底；否则没有客户端收到，继续兜底。
                    logger.warning(
                        LogEvent(
                            "broadcast.outcome_unknown"
                            if broadcast_result.timeout_count
                            else "broadcast.no_clients",
                            targets  = broadcast_result.target_count,
                            failures = broadcast_result.failure_count,
                            timeouts = broadcast_result.timeout_count,
                        )
                    )
                    if broadcast_result.timeout_count:
                        return None

        if wait_ws_seconds > 0:
            deadline = asyncio.get_running_loop().time() + float(wait_ws_seconds)
            while asyncio.get_running_loop().time() < deadline:
                candidate = self.ws_client
                if (
                    candidate is not None
                    and self._ws_transport_is_trusted(candidate)
                    and candidate.connected()
                ):
                    try:
                        sent = await candidate.send_action(delivery_action)
                    except OneBotActionOutcomeUnknown:
                        logger.warning(LogEvent("send.outcome_unknown", transport="ws"))
                        return None
                    if sent:
                        copy_delivery_result()
                        return True
                await asyncio.sleep(0.1)

        http_sender = self.http_sender
        if http_sender is not None and self._http_transport_is_trusted(http_sender):
            http_sent: bool | None = cast(
                bool | None,
                await http_sender.send_action(delivery_action),
            )
            copy_delivery_result()
            if http_sent is None:
                logger.warning(LogEvent("send.outcome_unknown", transport="http"))
                return None
            return http_sent

        logger.debug(LogEvent("send.drop.no_sender"))
        return False

    async def _collect_actions_for_event(
        self,
        event: dict[str, Any],
        *,
        default_source: str,
    ) -> list[dict[str, Any]]:
        # 这条消息开始处理了：它不再是发送者“排着还没处理”的消息。
        self.inbound_backlog.started(event)
        if not await self._claim_inbound_event(event):
            return []
        sink  = current_action_sink.get()
        event = (
            ValidatedInboundEvent(event)
            if isinstance(event, ValidatedInboundEvent)
            else dict(event)
        )
        event.setdefault(EVENT_SOURCE_KEY, default_source)

        if sink is not None:
            action = await self._process_event(event)
            return self._prepare_action_delivery(action) if action else []

        collected: list[dict[str, Any]] = []

        async def _collect(action: dict[str, Any]) -> None:
            collected.append(action)

        # 标记 sink 为活动状态
        setattr(_collect, "is_active", True)  # noqa: B010 - 函数对象上的动态标记

        token = current_action_sink.set(_collect)
        try:
            action = await self._process_event(event)
            if action:
                collected.append(action)
        finally:
            # 标记 sink 为失效，使后续（后台任务）调用能直通发送逻辑
            setattr(_collect, "is_active", False)  # noqa: B010 - 函数对象上的动态标记
            current_action_sink.reset(token)

        return [
            prepared for action in collected for prepared in self._prepare_action_delivery(action)
        ]

    async def _claim_inbound_event(self, event: dict[str, Any]) -> bool:
        """同一消息从 HTTP 和 WebSocket 重复抵达时，只有首次领取者执行。"""
        message_id = event.get("message_id")
        if message_id is None or isinstance(message_id, bool):
            return True
        key = self._inbound_event_dedupe_key(event)
        now = time.monotonic()
        async with self._event_dedupe_lock.get():
            self._prune_expired_event_ids(now)
            if key in self._recent_event_ids:
                logger.info(LogEvent("inbound.drop.duplicate", message_id=event.get("message_id")))
                return False
            capacity = max(1, MAX_INBOUND_EVENT_DEDUP_KEYS)
            while len(self._recent_event_ids) >= capacity:
                expires_at, _sequence, oldest_key = heapq.heappop(self._event_dedupe_expirations)
                if self._recent_event_ids.get(oldest_key) == expires_at:
                    self._recent_event_ids.pop(oldest_key, None)
                    break
            expires_at = now + INBOUND_EVENT_DEDUP_TTL_SECONDS
            self._event_dedupe_sequence += 1
            self._recent_event_ids[key] = expires_at
            heapq.heappush(
                self._event_dedupe_expirations,
                (expires_at, self._event_dedupe_sequence, key),
            )
            return True

    @staticmethod
    def _inbound_event_dedupe_key(
        event: Mapping[str, Any],
    ) -> tuple[tuple[str, str], ...]:
        """去重键含会话范围，防止跨会话共用消息编号时发生碰撞。"""

        return tuple(
            (type(value).__name__, repr(value))
            for value in (
                event.get("self_id"),
                event.get("post_type"),
                event.get("message_type"),
                event.get("group_id"),
                event.get("user_id"),
                event.get("message_id"),
            )
        )

    def _prune_expired_event_ids(self, now: float) -> None:
        """按堆顶顺序回收过期键，避免遍历全部有效消息。"""

        while self._event_dedupe_expirations and self._event_dedupe_expirations[0][0] <= now:
            expires_at, _sequence, key = heapq.heappop(self._event_dedupe_expirations)
            if self._recent_event_ids.get(key) == expires_at:
                self._recent_event_ids.pop(key, None)

    async def _handle_upstream_event(
        self,
        event: dict[str, Any],
        *,
        source_client: OneBotWsClient | None = None,
    ) -> None:
        """处理来自 OneBot 上游的事件，并拒绝已撤权连接的迟到消息。

        request id 的作用域由 WebSocket 客户端收到事件时开好，这里和回复发送都沿用它。
        """
        if not self._onebot_credentials_are_trusted():
            logger.warning(LogEvent("inbound.drop.credentials_revoked"))
            return
        if source_client is not None and not self._ws_transport_is_trusted(source_client):
            logger.warning(LogEvent("inbound.drop.stale_client"))
            return
        actions = await self._collect_actions_for_event(event, default_source="upstream_ws")
        for action in actions:
            await self._send_action(action)

    async def _handle_inbound_event(self, event: dict[str, Any]) -> list[dict[str, Any]]:
        """接收事件；标准 HTTP 模式通过真实 action API 确认每个回复。

        request id 的作用域由入站服务器按事件开好，这里和回复发送都沿用它。
        """
        actions = await self._collect_actions_for_event(event, default_source="inbound_http")
        if event.get(EVENT_SOURCE_KEY) == "inbound_http" and event.get("_http_action_delivery"):
            for index, action in enumerate(actions):
                try:
                    # 脱离事件暂存器，投递失败由收据明确回滚，未知结果保持未知。
                    action[ACTION_BYPASS_SINK_KEY] = True
                    if await self._send_action(action) is not True:
                        raise RuntimeError("OneBot action delivery was not acknowledged")
                except BaseException:
                    # 尚未尝试的其他逻辑回复也必须终结；同一收据重复结算保持幂等。
                    for pending in actions[index + 1 :]:
                        pending_receipt = receipt_from_action(pending)
                        if pending_receipt is not None:
                            await asyncio.shield(pending_receipt.record(False))
                    raise
            return []
        return actions

    def _parse_ws_queue_size(self, config: Mapping[str, Any]) -> int:
        ws_queue_size_raw = config.get("ws_queue_size", DEFAULT_INBOUND_WS_QUEUE_SIZE)
        try:
            return cast(int, int(ws_queue_size_raw))
        except (TypeError, ValueError):
            return cast(int, DEFAULT_INBOUND_WS_QUEUE_SIZE)

    async def _stop_current_ws_client(self, owner: _ConfigApplyOwner | None) -> bool:
        """停止当前 WS 客户端及其监听任务；期间失去配置所有权时返回 False。"""

        if self.ws_client:
            await self._stop_ws_client(owner=owner)
            if not self._owns_config_apply(owner):
                return False
            await self._cancel_task("_ws_client_task")
        return self._owns_config_apply(owner)

    async def _reconcile_ws_client(
        self,
        *,
        enable_ws: bool,
        ws_uri: str,
        token: str,
        queue_size: int,
        credentials_trusted: bool       = True,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        if not self._owns_config_apply(owner):
            return
        # 关闭 WS 或凭据不可信时只停止旧连接
        if not enable_ws or not ws_uri or not credentials_trusted:
            await self._stop_current_ws_client(owner)
            return

        needs_restart = (
            self.ws_client is None
            or self.ws_client.ws_uri != ws_uri
            or self.ws_client.auth_token != token
            or self.ws_client.credentials_trusted != credentials_trusted
            or self._ws_client_auth_generation != self._onebot_auth_generation
            or getattr(self.ws_client, "_queue_size", queue_size) != queue_size
            or self._ws_client_task is None
            or self._ws_client_task.done()
        )
        if not needs_restart:
            return

        if not await self._stop_current_ws_client(owner):
            return

        with self._runtime_auth_lock:
            if not self._owns_config_apply_locked(owner):
                return
            ws_client = OneBotWsClient(
                ws_uri,
                token,
                queue_size          = queue_size,
                credentials_trusted = credentials_trusted,
            )
            if not self._owns_config_apply_locked(owner):
                ws_client.update(ws_uri, "", credentials_trusted=False)
                return
            ws_client.set_on_connect(self._on_ws_connected)
            ws_client.set_on_event_queued(self.inbound_backlog.arrived)
            self.ws_client                  = ws_client
            self._ws_client_auth_quarantine = None
            self._ws_client_auth_generation = self._onebot_auth_generation

            async def handle_upstream_event(event: dict[str, Any]) -> None:
                await self._handle_upstream_event(event, source_client=ws_client)

            self._ws_client_task = asyncio.create_task(
                _run_background_operation(
                    lambda: ws_client.connect_and_listen(handle_upstream_event)
                )
            )

    async def _reconcile_inbound_manager(
        self,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        *,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        if self._stopping or not self._owns_config_apply(owner):
            return
        inbound_token = _inbound_token_from_secrets(secrets)
        current       = self.inbound_manager
        try:
            with self._inbound_candidates_lock:
                desired = InboundManager.from_config(
                    config            = config,
                    token             = inbound_token,
                    handler           = self._handle_inbound_event,
                    on_event_admitted = self.inbound_backlog.arrived,
                )
                if desired is not None:
                    self._inbound_candidates_active.add(desired)
        except BaseException:
            if current is not None:
                current.update_token("")
            raise
        try:
            with self._runtime_auth_lock:
                if not self._owns_config_apply_locked(owner):
                    if desired is not None:
                        desired.update_token("")
                    return
                self._sync_current_inbound_token(inbound_token, desired)
            deferred_cancellation = _DeferredCancellation()
            try:
                await self._reconcile_inbound_manager_impl(
                    inbound_token,
                    deferred_cancellation,
                    desired,
                    owner=owner,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                deferred_cancellation.raise_if_requested(cause=exc)
                raise
            except BaseException as exc:
                deferred_cancellation.raise_if_requested(cause=exc)
                raise ApplicationLifecycleFatalError(exc) from None
            deferred_cancellation.raise_if_requested()
        finally:
            if desired is not None:
                with self._inbound_candidates_lock:
                    self._inbound_candidates_active.discard(desired)

    def _sync_current_inbound_token(
        self,
        inbound_token: str,
        desired: InboundManager | None,
    ) -> InboundManager | None:
        """监听配置未变（或它正顶替这份配置声明的监听器）时当前监听器沿用新 token，否则先吊销。"""

        current = self.inbound_manager
        if current is not None:
            current.update_token(
                self._inbound_token_for_locked(
                    current,
                    self._inbound_manager_key(desired),
                    inbound_token,
                )
            )
        return current

    async def _discard_inbound_candidate(
        self,
        desired: InboundManager,
        deferred_cancellation: _DeferredCancellation,
    ) -> None:
        """吊销候选监听器的 token 并停止它。"""

        desired.update_token("")
        await self._cleanup_inbound_candidate(desired, deferred_cancellation)

    async def _rollback_inbound_manager(
        self,
        current: InboundManager,
        error: BaseException | None,
        deferred_cancellation: _DeferredCancellation,
    ) -> None:
        """恢复最新可用 token 后重新启动旧监听器；error 为空表示配置所有权已变化。

        已发布的配置不再声明旧监听器时，它的凭据在发布那一刻就已收回，重新启动必然失败。
        这时不再尝试：旧监听器转入待清理，入站暂时没有监听器，由调用方抛出真正的失败原因。
        """

        token = self._latest_safe_inbound_token(current)
        current.update_token(token)
        if not token:
            self.inbound_manager = None
            if all(current is not pending for pending in self._inbound_cleanup_pending):
                self._inbound_cleanup_pending.append(current)
            logger.error(LogEvent("inbound.restart.skipped", reason_code="not_declared"))
            return
        await self._restore_inbound_manager(
            current,
            error or RuntimeError("runtime configuration ownership changed"),
            deferred_cancellation,
        )

    async def _stand_in_for_failed_listener(
        self,
        current: InboundManager,
        desired: InboundManager,
        candidate_error: BaseException,
        deferred_cancellation: _DeferredCancellation,
        *,
        owner: _ConfigApplyOwner | None,
        running: bool,
    ) -> None:
        """新声明的监听器起不来时，让旧监听器在原地址带着当前发布的凭据继续收消息。

        只在这次配置应用仍归自己、且当前发布了可信凭据时生效；旧监听器已经停下（端口重叠）就在原
        地址重新启动。之后再发布同一份监听配置时它继续顶替，并再试一次切换；监听配置一变就照常收回。
        """

        with self._runtime_auth_lock:
            token = ""
            if not self._stopping and self._owns_config_apply_locked(owner):
                self._inbound_stand_in = (current, desired.config_key)
                token                  = self._latest_safe_inbound_token(current)
                if not token:
                    self._inbound_stand_in = None
            if running:
                current.update_token(token)
        if not running:
            await self._rollback_inbound_manager(current, candidate_error, deferred_cancellation)
        if token and self.inbound_manager is current:
            logger.error(
                LogEvent("inbound.restart.candidate_failed"),
                exc_info=candidate_error,
            )

    async def _reconcile_inbound_manager_impl(
        self,
        inbound_token: str,
        deferred_cancellation: _DeferredCancellation,
        desired: InboundManager | None,
        *,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        if self._stopping or not self._owns_config_apply(owner):
            return
        async with self._inbound_reconcile_lock.get():
            with self._runtime_auth_lock:
                if self._stopping or not self._owns_config_apply_locked(owner):
                    return
                self._sync_current_inbound_token(inbound_token, desired)
            await self._drain_inbound_cleanup_pending(deferred_cancellation)
            if not self._owns_config_apply(owner):
                if desired is not None:
                    await self._discard_inbound_candidate(desired, deferred_cancellation)
                return
            with self._runtime_auth_lock:
                if not self._owns_config_apply_locked(owner):
                    if desired is not None:
                        desired.update_token("")
                    return
                current = self._sync_current_inbound_token(inbound_token, desired)
            desired_key = self._inbound_manager_key(desired)
            current_key = self._inbound_manager_key(current)

            if desired is None:
                if current is not None:
                    try:
                        await current.stop()
                    except BaseException as stop_error:
                        if not self._stopping:
                            await self._restore_inbound_manager(
                                current,
                                stop_error,
                                deferred_cancellation,
                            )
                        raise
                    if not self._owns_config_apply(owner):
                        await self._rollback_inbound_manager(current, None, deferred_cancellation)
                        return
                    if self.inbound_manager is current:
                        self.inbound_manager = None
                    self._inbound_stand_in = None
                return

            if current is None:
                self._bind_inbound_status_providers(desired)
                try:
                    await desired.start()
                    if not self._owns_config_apply(owner):
                        await self._discard_inbound_candidate(desired, deferred_cancellation)
                        return
                except BaseException:
                    cleanup_error = await self._cleanup_inbound_candidate(
                        desired,
                        deferred_cancellation,
                    )
                    if cleanup_error is not None:
                        desired.update_token("")
                        with self._runtime_auth_lock:
                            if self.inbound_manager is None:
                                self.inbound_manager = desired
                    raise
                with self._runtime_auth_lock:
                    publish_candidate = not self._stopping and self._owns_config_apply_locked(owner)
                    if publish_candidate:
                        self.inbound_manager   = desired
                        self._inbound_stand_in = None
                if not publish_candidate:
                    await self._discard_inbound_candidate(desired, deferred_cancellation)
                    return
                return

            if current_key == desired_key:
                with self._runtime_auth_lock:
                    if not self._owns_config_apply_locked(owner):
                        return
                    current.update_token(inbound_token)
                    self._inbound_stand_in = None
                self._bind_inbound_status_providers(current)
                return

            self._bind_inbound_status_providers(desired)
            disjoint_ports = current.binding_ports.isdisjoint(desired.binding_ports)
            if disjoint_ports:
                await self._switch_disjoint_inbound_manager(
                    current,
                    desired,
                    deferred_cancellation,
                    owner=owner,
                )
            else:
                await self._switch_overlapping_inbound_manager(
                    current,
                    desired,
                    deferred_cancellation,
                    owner=owner,
                )

    async def _cleanup_inbound_candidate(
        self,
        manager: InboundManager,
        deferred_cancellation: _DeferredCancellation,
    ) -> BaseException | None:
        cleanup_task = asyncio.create_task(_run_owned_operation(manager.stop))
        try:
            await _await_owned_task(cleanup_task, deferred_cancellation)
        except BaseException as exc:
            cleanup_error = _unwrap_owned_failure(exc)
            if all(manager is not pending for pending in self._inbound_cleanup_pending):
                self._inbound_cleanup_pending.append(manager)
            if self._lifecycle_state is _AppLifecycleState.STARTING:
                self._inbound_cleanup_quarantine[id(manager)] = cleanup_error
            logger.exception(LogEvent("inbound.candidate.cleanup_failed"), exc_info=exc)
            return cast(BaseException, cleanup_error)
        self._inbound_cleanup_quarantine.pop(id(manager), None)
        self._inbound_cleanup_pending = [
            pending for pending in self._inbound_cleanup_pending if pending is not manager
        ]
        return None

    async def _drain_inbound_cleanup_pending(
        self,
        deferred_cancellation: _DeferredCancellation,
    ) -> None:
        for manager in tuple(self._inbound_cleanup_pending):
            cleanup_error = await self._cleanup_inbound_candidate(
                manager,
                deferred_cancellation,
            )
            if cleanup_error is not None:
                raise RuntimeError(
                    "an earlier inbound candidate still cannot be cleaned"
                ) from cleanup_error

    async def _restore_inbound_manager(
        self,
        manager: InboundManager,
        original_error: BaseException,
        deferred_cancellation: _DeferredCancellation,
    ) -> None:
        restore_task = asyncio.create_task(_run_owned_operation(manager.start))
        try:
            await _await_owned_task(restore_task, deferred_cancellation)
        except BaseException as restore_error:
            restore_error        = _unwrap_owned_failure(restore_error)
            self.inbound_manager = None
            if self._inbound_stand_in is not None and self._inbound_stand_in[0] is manager:
                self._inbound_stand_in = None
            if all(manager is not pending for pending in self._inbound_cleanup_pending):
                self._inbound_cleanup_pending.append(manager)
            raise InboundReconcileError(original_error, restore_error) from original_error
        self.inbound_manager = manager

    async def _switch_disjoint_inbound_manager(
        self,
        current: InboundManager,
        desired: InboundManager,
        deferred_cancellation: _DeferredCancellation,
        *,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        if not self._owns_config_apply(owner):
            return
        try:
            # Bind disjoint replacement ports first, but keep admission closed
            # until the old manager has drained its shared HTTP/WS dispatcher.
            # This preserves preflight bind safety without allowing two
            # generations to execute the same session concurrently.
            await desired.start(accept_events=False)
        except BaseException as candidate_error:
            await self._cleanup_inbound_candidate(desired, deferred_cancellation)
            await self._stand_in_for_failed_listener(
                current,
                desired,
                candidate_error,
                deferred_cancellation,
                owner   = owner,
                running = True,
            )
            raise
        if self._stopping or not self._owns_config_apply(owner):
            await self._discard_inbound_candidate(desired, deferred_cancellation)
            return
        try:
            await current.stop()
        except BaseException as stop_error:
            await self._discard_inbound_candidate(desired, deferred_cancellation)
            if not self._stopping:
                await self._rollback_inbound_manager(current, stop_error, deferred_cancellation)
            raise
        if not self._owns_config_apply(owner):
            await self._discard_inbound_candidate(desired, deferred_cancellation)
            await self._rollback_inbound_manager(current, None, deferred_cancellation)
            return
        commit_error: BaseException | None = None
        try:
            with self._runtime_auth_lock:
                publish_candidate = not self._stopping and self._owns_config_apply_locked(owner)
                if publish_candidate:
                    desired.commit_admission()
                    self.inbound_manager   = desired
                    self._inbound_stand_in = None
        except BaseException as exc:
            commit_error      = exc
            publish_candidate = False
        if not publish_candidate:
            await self._discard_inbound_candidate(desired, deferred_cancellation)
            if commit_error is not None:
                if not self._stopping:
                    await self._stand_in_for_failed_listener(
                        current,
                        desired,
                        commit_error,
                        deferred_cancellation,
                        owner   = owner,
                        running = False,
                    )
                raise commit_error
            if not self._stopping:
                await self._rollback_inbound_manager(current, None, deferred_cancellation)
            return

    async def _switch_overlapping_inbound_manager(
        self,
        current: InboundManager,
        desired: InboundManager,
        deferred_cancellation: _DeferredCancellation,
        *,
        owner: _ConfigApplyOwner | None = None,
    ) -> None:
        if not self._owns_config_apply(owner):
            return
        try:
            await current.stop()
        except BaseException as stop_error:
            if not self._stopping:
                await self._rollback_inbound_manager(current, stop_error, deferred_cancellation)
            raise
        if not self._owns_config_apply(owner):
            await self._rollback_inbound_manager(current, None, deferred_cancellation)
            return
        if self._stopping:
            return
        try:
            await desired.start()
        except BaseException as candidate_error:
            await self._discard_inbound_candidate(desired, deferred_cancellation)
            if self._stopping:
                raise
            await self._stand_in_for_failed_listener(
                current,
                desired,
                candidate_error,
                deferred_cancellation,
                owner   = owner,
                running = False,
            )
            raise
        with self._runtime_auth_lock:
            publish_candidate = not self._stopping and self._owns_config_apply_locked(owner)
            if publish_candidate:
                self.inbound_manager   = desired
                self._inbound_stand_in = None
        if not publish_candidate:
            await self._discard_inbound_candidate(desired, deferred_cancellation)
            if not self._stopping:
                await self._rollback_inbound_manager(current, None, deferred_cancellation)
            return

    @staticmethod
    def _inbound_manager_key(manager: InboundManager | None) -> tuple[Any, ...] | None:
        if manager is None:
            return None
        return cast(tuple[Any, ...], manager.config_key)

    def _bind_inbound_status_providers(self, manager: InboundManager) -> None:
        def _plugins_count() -> int:
            return len(self.plugin_manager.list_plugins())

        def _sessions_count() -> int:
            return cast(int, self.session_manager.active_count)

        def _pending_jobs() -> int:
            scheduler = self.scheduler.scheduler
            if not scheduler:
                return 0
            return len(scheduler.get_jobs())

        def _metrics() -> dict[str, Any]:
            return cast(dict[str, Any], self.metrics.summary_snapshot())

        manager.set_status_providers(
            plugins_count  = _plugins_count,
            sessions_count = _sessions_count,
            pending_jobs   = _pending_jobs,
            metrics        = _metrics,
        )
