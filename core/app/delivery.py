"""生成回复并按通道投递标准动作。"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from core.runtime.dispatcher import Dispatcher
from core.runtime.identity import AppIdentityService
from core.runtime.plugin_execution import invoke_loaded_plugin
from core.runtime.plugin_manager import PluginManager
from core.sdk.address import channel_context
from core.sdk.delivery import (
    ActionCancelledAfterCommit,
    DeliverySegments,
    current_action_sink,
    settle_receipts,
)
from core.sdk.execution import (
    PluginExecutionClosed,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
)
from core.sdk.message import InboundBacklog
from core.sdk.plugin_base import build_action
from core.sdk.types import CanonicalAction, CanonicalEvent
from core.shared.constants import (
    MESSAGE_SPLIT_DELAY,
)
from core.shared.log import LogEvent

if TYPE_CHECKING:
    from core.channels.registry import ChannelManager

logger = logging.getLogger(__name__)


class AppDeliveryMixin:
    channel_manager : ChannelManager
    dispatcher      : Dispatcher
    inbound_backlog : InboundBacklog
    plugin_manager  : PluginManager
    identity_service: AppIdentityService
    _stopping       : bool

    async def _process_event(self, event: CanonicalEvent) -> CanonicalAction | None:
        result  = await self.dispatcher.handle_event(event)
        action  = build_action(result, event.user_id, event.group_id, event.channel_id)
        receipt = result.delivery_receipt if isinstance(result, DeliverySegments) else None
        if receipt is not None:
            if action is None:
                await receipt.record(False)
            else:
                action.receipt = receipt
        return action

    def _prepare_action_delivery(self, action: CanonicalAction) -> list[CanonicalAction]:
        adapter = self.channel_manager.adapters.get(action.channel_id)
        actions = adapter.prepare_actions(action) if adapter else [action]
        if not actions or any(
            part.target != action.target or part.channel_id != action.channel_id for part in actions
        ):
            raise ValueError("adapter must prepare at least one action for the original target")
        if action.receipt and len(actions) > 1:
            action.receipt.add_expected_actions(len(actions) - 1)
        return actions

    async def send_action(self, action: CanonicalAction) -> bool | None:
        """经动作自己的通道发出，返回送达、明确失败或不明（``None``），并据此结算回执。"""

        if action.receipt:
            action.receipt.defer_to_transport()
        sink = current_action_sink.get()
        if (
            sink
            and sink.active
            and sink.channel_id == action.channel_id
            and not (action.bypass_sink or action.sensitive)
        ):
            sink.actions.append(action)
            return True
        try:
            actions = self._prepare_action_delivery(action)
        except Exception:
            await settle_receipts([action], False)
            raise
        adapter = self.channel_manager.adapters.get(action.channel_id)
        if adapter is None:
            logger.warning(LogEvent("send.channel_missing", channel=action.channel_id))
            await settle_receipts([action], False)
            return False
        logger.info(LogEvent("send.start", action=action.kind, channel=action.channel_id))
        # 第一条就被明确拒绝时整条消息没有发出，可以重来；之后某条失败或结果不明时照样发完其余几条，
        # 整条记为未知。
        outcome: bool | None = True
        exposed              = False  # 对方可能已经收到其中一部分
        try:
            for index, part in enumerate(actions):
                if index:
                    await asyncio.sleep(MESSAGE_SPLIT_DELAY)
                with channel_context(action.channel_id):
                    sent = await adapter.send_action(part)
                if sent is False and not exposed:
                    await settle_receipts([action], False)
                    return False
                exposed = True
                if sent is True:
                    await settle_receipts([action], True)
                    await self._notify_outgoing_action_observers(part)
                else:
                    outcome = None
        except BaseException as exc:
            unknown = exposed or isinstance(exc, ActionCancelledAfterCommit)
            await settle_receipts([action], None if unknown else False)
            raise
        if outcome is None:
            await settle_receipts([action], None)
        return outcome

    async def _notify_outgoing_action_observers(self, action: CanonicalAction) -> None:
        source_plugin = action.source_plugin
        if (
            action.sensitive
            or not source_plugin
            or action.kind != "send_message"
            or action.target is None
        ):
            return

        try:
            loaded, observer_service = self.plugin_manager.resolve_service(
                caller_plugin="core", service_name="core.observe_outgoing_action"
            )
        except RuntimeError as exc:
            logger.debug(LogEvent("observer.unavailable", error=exc))
            return

        group_id = action.target.group_id
        user_id  = action.target.user_id
        try:
            context = self.plugin_manager.build_context(
                observer_service.owner,
                user_id  = user_id if group_id in (None, "") else None,
                group_id = group_id,
                # 路由范围由上下文参数提供；生命周期主体不能伪装成用户主体携带群范围。
                principal=self.identity_service.issue(
                    kind="lifecycle", channel_id=action.channel_id
                ),
            )

            async def run_observer() -> None:
                await observer_service.callback(
                    {
                        "action": {
                            **action.model_dump(),
                            "result_message_id": action.result_message_id,
                        },
                        "source_plugin": source_plugin,
                    },
                    context,
                )

            await invoke_loaded_plugin(loaded, run_observer)
        except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
            logger.debug(LogEvent("observer.skip.unload"))
        except Exception as exc:
            logger.debug(LogEvent("observer.failed", error=exc), exc_info=True)
