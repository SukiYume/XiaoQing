"""生成回复并按通道投递标准动作。"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from core.runtime.dispatcher import Dispatcher
from core.runtime.identity import AppIdentityService
from core.runtime.plugin_execution import invoke_loaded_plugin
from core.runtime.plugin_manager import PluginManager
from core.sdk.address import channel_context, owner_context
from core.sdk.delivery import ActionCancelledAfterCommit, DeliveryReceipt, current_action_sink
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

logger = logging.getLogger(__name__)


class AppDeliveryMixin:
    if TYPE_CHECKING:
        from ..channels.registry import ChannelManager

        channel_manager: ChannelManager
    dispatcher      : Dispatcher
    inbound_backlog : InboundBacklog
    plugin_manager  : PluginManager
    identity_service: AppIdentityService
    _stopping       : bool

    async def _process_event(self, event: CanonicalEvent) -> CanonicalAction | None:
        result  = await self.dispatcher.handle_event(event)
        action  = build_action(result, event.user_id, event.group_id, event.channel_id)
        receipt = getattr(result, "delivery_receipt", None)
        if isinstance(receipt, DeliveryReceipt):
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

    async def _send_action(self, action: CanonicalAction) -> bool | None:
        receipt = action.receipt
        if receipt:
            receipt.defer_to_transport()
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
        except BaseException:
            if receipt:
                await asyncio.shield(receipt.record(False))
            raise
        adapter   = self.channel_manager.adapters.get(action.channel_id)
        confirmed = False
        logger.info(LogEvent("send.start", action=action.kind, channel=action.channel_id))
        for index, part in enumerate(actions):
            try:
                if index:
                    await asyncio.sleep(MESSAGE_SPLIT_DELAY)
                with channel_context(action.channel_id):
                    sent = await adapter.send_action(part) if adapter else False
            except BaseException as exc:
                known   = exc.delivered if isinstance(exc, ActionCancelledAfterCommit) else False
                outcome = known
                if (confirmed and known is False) or (known is True and index + 1 < len(actions)):
                    outcome = None
                if receipt:
                    await asyncio.shield(receipt.record(outcome))
                if isinstance(exc, ActionCancelledAfterCommit) and outcome is not known:
                    raise ActionCancelledAfterCommit(*exc.args, delivered=outcome) from exc
                raise
            if receipt:
                try:
                    await asyncio.shield(
                        receipt.record(None if confirmed and sent is False else sent)
                    )
                except asyncio.CancelledError:
                    if sent is True and index + 1 < len(actions):
                        await asyncio.shield(receipt.record(None))
                    raise
            if sent is not True:
                return None if confirmed else sent
            confirmed = True
            try:
                await self._notify_outgoing_action_observers(part)
            except BaseException:
                if receipt and index + 1 < len(actions):
                    await asyncio.shield(receipt.record(None))
                raise
        return True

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

            with owner_context(self.identity_service.resolve):
                await invoke_loaded_plugin(loaded, run_observer)
        except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
            logger.debug(LogEvent("observer.skip.unload"))
        except Exception as exc:
            logger.debug(LogEvent("observer.failed", error=exc), exc_info=True)
