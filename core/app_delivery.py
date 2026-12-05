"""负责 OneBot 连接、入站消息去重和动作投递。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, cast

from .app_lifecycle import (
    _run_background_operation,
)
from .capabilities import AppIdentityService
from .constants import (
    DEFAULT_INBOUND_WS_MAX_WORKERS,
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
from .interfaces import ACTION_BYPASS_SINK_KEY, ACTION_RESULT_MESSAGE_ID_KEY, EVENT_SOURCE_KEY
from .log import LogEvent, MetricsCollector
from .message import InboundBacklog, ValidatedInboundEvent, _parse_positive_ids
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
from .server import BroadcastResult, InboundAdmission, InboundManager
from .session import SessionManager

logger = logging.getLogger(__name__)


_MESSAGE_ACTIONS = ("send_group_msg", "send_private_msg")


_SOURCE_PLUGIN_KEY = "_source_plugin"


class AppDeliveryMixin:
    if TYPE_CHECKING:
        _recent_event_ids: OrderedDict[tuple[tuple[str, str], ...], float]

        @property
        def config(self) -> Mapping[str, Any]:
            raise NotImplementedError

        async def _cancel_task(self, attr_name: str) -> None:
            raise NotImplementedError

    dispatcher                         : Dispatcher
    inbound_backlog                    : InboundBacklog
    http_sender                        : OneBotHttpSender | None
    inbound_manager                    : InboundManager | None
    plugin_manager                     : PluginManager
    ws_client                          : OneBotWsClient | None
    _last_connect_notification_ts      : float
    identity_service                   : AppIdentityService
    _runtime_onebot_credentials_trusted: bool
    _runtime_onebot_token              : str
    _stopping                          : bool
    metrics                            : MetricsCollector
    scheduler                          : SchedulerManager
    session_manager                    : SessionManager
    _runtime_inbound_token             : str
    _ws_client_task                    : asyncio.Task[None] | None

    async def _on_ws_connected(self) -> None:
        """WebSocket 连接成功回调"""
        groups = self.config.get("default_group_ids", ())
        if not self.ws_client or not groups:
            return
        try:
            targets = _parse_positive_ids(groups, field_name="default_group_ids")
        except (TypeError, ValueError) as exc:
            logger.error(LogEvent("connect_notice.skip.invalid_groups", error=exc))
            return
        message = self.config.get("connect_notification")
        if message is None:
            message = f"🟢 {resolve_bot_name(self.config.get('bot_name'))}已上线~"
        try:
            interval = float(self.config.get("connect_notification_min_interval_seconds", 300))
        except (TypeError, ValueError):
            interval = 300.0
        now = time.monotonic()
        if not message or (
            self._last_connect_notification_ts
            and now - self._last_connect_notification_ts < interval
        ):
            return
        self._last_connect_notification_ts = now
        for group in targets:
            await self._send_action(
                {
                    "action": "send_group_msg",
                    "params": {"group_id": group, "message": [text(message)]},
                }
            )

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

    def _ws_transport_is_trusted(self, client: Any) -> bool:
        return (
            self._runtime_onebot_credentials_trusted
            and client is not None
            and getattr(client, "credentials_trusted", None) is True
            and client is self.ws_client
        )

    def _http_transport_is_trusted(self, sender: Any) -> bool:
        return (
            self._runtime_onebot_credentials_trusted
            and sender is not None
            and getattr(sender, "credentials_trusted", None) is True
            and bool(getattr(sender, "http_base", ""))
            and sender is self.http_sender
        )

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
                        result = (
                            exc.delivered
                            if isinstance(exc, OneBotActionCancelledAfterCommit)
                            else False
                        )
                        if result is True:
                            any_delivered = True
                            receipt.add_message_id(act.get(ACTION_RESULT_MESSAGE_ID_KEY))
                        elif result is False and any_delivered:
                            result = None
                        await asyncio.shield(receipt.record(result))
                    raise
                settled += 1
                if receipt is not None and not captured_by_sink:
                    if sent is True:
                        any_delivered = True
                        # 拆分后的每一条都登记消息 ID，提交回调拿到整条回复的全部 ID。
                        receipt.add_message_id(act.get(ACTION_RESULT_MESSAGE_ID_KEY))
                    # 回执先于旁观者执行，旁观者取消时已确认的动作仍有效。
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
        params = action.get("params")
        length = message_length(params.get("message")) if isinstance(params, Mapping) else 0
        logger.info(LogEvent("send.start", action=action.get("action"), message_length=length))
        sink = current_action_sink.get()
        if (
            not action.get(ACTION_BYPASS_SINK_KEY)
            and sink is not None
            and getattr(sink, "is_active", True)
        ):
            await sink(
                {key: value for key, value in action.items() if key != ACTION_BYPASS_SINK_KEY}
            )
            return True

        wire = {
            key: value
            for key, value in action.items()
            if key not in {ACTION_BYPASS_SINK_KEY, DELIVERY_RECEIPT_KEY, SENSITIVE_ACTION_KEY}
        }
        try:
            client = self.ws_client
            if client and self._ws_transport_is_trusted(client) and client.connected():
                if await client.send_action(wire):
                    return True
                # 当前连接已给出失败回执，此动作下一次交给其他传输。
                wait_ws_seconds = 0
            manager = self.inbound_manager
            if manager and manager.has_active_ws_clients():
                try:
                    result = await manager.broadcast(wire)
                except Exception as exc:
                    logger.warning(LogEvent("broadcast.failed", error=exc))
                else:
                    if isinstance(result, BroadcastResult):
                        if result.delivered:
                            return True
                        if result.timeout_count:
                            return None
            deadline = time.monotonic() + wait_ws_seconds
            while time.monotonic() < deadline:
                client = self.ws_client
                if client and self._ws_transport_is_trusted(client) and client.connected():
                    if await client.send_action(wire):
                        return True
                    break
                await asyncio.sleep(0.1)
            sender = self.http_sender
            if sender and self._http_transport_is_trusted(sender):
                return await sender.send_action(wire)
            return False
        except OneBotActionOutcomeUnknown:
            logger.warning(LogEvent("send.outcome_unknown"))
            return None
        finally:
            if ACTION_RESULT_MESSAGE_ID_KEY in wire:
                action[ACTION_RESULT_MESSAGE_ID_KEY] = wire[ACTION_RESULT_MESSAGE_ID_KEY]

    async def _collect_actions_for_event(
        self,
        event: dict[str, Any],
        *,
        default_source: str,
    ) -> list[dict[str, Any]]:
        # 这条消息开始处理了：它不再是发送者“排着还没处理”的消息。
        self.inbound_backlog.started(event)
        if not self._claim_inbound_event(event):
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

    def _claim_inbound_event(self, event: dict[str, Any]) -> bool:
        """同一消息从 HTTP 和 WebSocket 重复抵达时，只有首次领取者执行。"""
        message_id = event.get("message_id")
        if message_id is None or isinstance(message_id, bool):
            return True
        key    = self._inbound_event_dedupe_key(event)
        now    = time.monotonic()
        recent = self._recent_event_ids
        while recent and next(iter(recent.values())) <= now:
            recent.popitem(last=False)
        if key in recent:
            logger.info(LogEvent("inbound.drop.duplicate", message_id=message_id))
            return False
        if len(recent) >= MAX_INBOUND_EVENT_DEDUP_KEYS:
            recent.popitem(last=False)
        recent[key] = now + INBOUND_EVENT_DEDUP_TTL_SECONDS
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

    async def _handle_upstream_event(
        self,
        event: dict[str, Any],
        *,
        source_client: OneBotWsClient | None = None,
    ) -> None:
        """处理来自 OneBot 上游的事件，并拒绝已撤权连接的迟到消息。

        request id 的作用域由 WebSocket 客户端收到事件时开好，这里和回复发送都沿用它。
        """
        if not self._runtime_onebot_credentials_trusted:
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

    async def _start_transports(self, config: Mapping[str, Any]) -> None:
        """启动时绑定连接、请求凭据和入站监听器。"""

        queue_size = self._parse_ws_queue_size(config)
        workers    = int(config.get("inbound_ws_max_workers", DEFAULT_INBOUND_WS_MAX_WORKERS))
        admission  = InboundAdmission(workers, queue_size)
        uri        = str(config.get("onebot_ws_uri") or "").strip()
        if (
            uri
            and config.get("enable_ws_client", True)
            and self._runtime_onebot_credentials_trusted
        ):
            client = OneBotWsClient(
                uri,
                self._runtime_onebot_token,
                queue_size          = queue_size,
                admission           = admission,
                credentials_trusted = True,
            )
            self.ws_client = client
            client.set_on_connect(self._on_ws_connected)
            client.set_on_event_queued(self.inbound_backlog.arrived)

            async def handle(event: dict[str, Any]) -> None:
                await self._handle_upstream_event(event, source_client=client)

            self._ws_client_task = asyncio.create_task(
                _run_background_operation(lambda: client.connect_and_listen(handle))
            )

        manager = InboundManager.from_config(
            config            = config,
            token             = self._runtime_inbound_token,
            handler           = self._handle_inbound_event,
            on_event_admitted = self.inbound_backlog.arrived,
            admission         = admission,
        )
        if manager is not None:
            self.inbound_manager = manager
            self._bind_inbound_status_providers(manager)
            await manager.start()

    def _bind_inbound_status_providers(self, manager: InboundManager) -> None:
        manager.set_status_providers(
            plugins_count  = lambda: len(self.plugin_manager.list_plugins()),
            sessions_count = lambda: self.session_manager.active_count,
            pending_jobs   = lambda: (
                len(self.scheduler.scheduler.get_jobs()) if self.scheduler.scheduler else 0
            ),
            metrics=self.metrics.summary_snapshot,
        )
