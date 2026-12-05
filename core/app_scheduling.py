"""定时任务：插件的按 manifest 发布、按投递模式执行回调；用户自己的按日程表发布，到点交给 agent。"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .delivery import (
    DeliveryReceipt,
    ScheduledBroadcastError,
    ScheduledDelivery,
    attach_receipt,
    scheduled_broadcast,
)
from .interfaces import (
    GROUP_TARGET_MODES,
    DeliveryTarget,
    PluginPrincipal,
    ScheduleDeliveryMode,
)
from .log import LogEvent, log_scope, new_request_id
from .message import _parse_positive_ids
from .models import PluginScheduleManifest
from .plugin_base import build_action
from .plugin_execution import (
    PluginExecutionClosed,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
    invoke_loaded_plugin,
)
from .public_errors import log_public_error, public_error_response
from .scheduled_settlements import ScheduledSettlements
from .scheduler import ScheduledJobSpec
from .user_schedules import JOB_PREFIX, UserScheduleLimits

# 用户定时任务到点时交给的服务：导出它的插件（重新）加载时日程表重排。
RUN_SCHEDULE_SERVICE = "agent.run_schedule"

if TYPE_CHECKING:
    from .capabilities import AppIdentityService
    from .plugin_manager import PluginManager
    from .plugin_manager_support import LoadedPlugin
    from .scheduler import SchedulerManager
    from .user_schedules import UserScheduleBook

logger = logging.getLogger(__name__)


def resolve_schedule_targets(
    config: Mapping[str, Any],
    plugin_name: str,
    schedule_id: str,
    manifest_group_ids: Sequence[int] | None,
) -> tuple[tuple[int, ...], str]:
    """按部署的任务覆盖、清单配置、默认群的顺序选择目标。显式空列表也覆盖默认目标。"""

    plugins  = config.get("plugins")
    section  = plugins.get(plugin_name) if isinstance(plugins, Mapping) else None
    schedule = section.get("schedules") if isinstance(section, Mapping) else None
    entry    = schedule.get(schedule_id) if schedule_id and isinstance(schedule, Mapping) else None
    if isinstance(entry, Mapping) and "group_ids" in entry:
        field_name = f"plugins.{plugin_name}.schedules.{schedule_id}.group_ids"
        raw_groups = entry["group_ids"]
    elif manifest_group_ids is not None:
        field_name = f"{plugin_name} plugin.json schedule {schedule_id} group_ids"
        raw_groups = list(manifest_group_ids)
    else:
        field_name = "default_group_ids"
        raw_groups = config.get("default_group_ids", [])
    return _parse_positive_ids(raw_groups, field_name=field_name), field_name


class AppSchedulingMixin:
    # 由组合类实际提供的成员；这里只为类型检查声明契约，运行时不存在。
    if TYPE_CHECKING:
        _defer_plugin_schedule_updates: bool

        async def _send_action(
            self,
            action: dict[str, Any],
            wait_ws_seconds: float = 0.0,
        ) -> bool | None:
            raise NotImplementedError

        _stopping: bool

        @staticmethod
        def _tag_action_source(action: dict[str, Any], plugin_name: str) -> dict[str, Any]:
            raise NotImplementedError

        @property
        def config(self) -> Mapping[str, Any]:
            raise NotImplementedError

        identity_service     : AppIdentityService
        scheduled_settlements: ScheduledSettlements

        plugin_manager: PluginManager

        scheduler: SchedulerManager

        user_schedules: UserScheduleBook

        def _queue_forget_retry(self, plugin_name: str) -> None:
            raise NotImplementedError

    def _reschedule(self, plugin_name: str) -> None:
        if self._stopping:
            logger.debug(LogEvent("schedule.update.skip.stopping", plugin=plugin_name))
            return
        if self._defer_plugin_schedule_updates and plugin_name != "startup":
            logger.debug(LogEvent("schedule.update.deferred", plugin=plugin_name))
            return
        if plugin_name == "startup":
            prefix         = "plugin."
            target_plugins = self.plugin_manager.schedule_definitions()
        else:
            prefix         = f"plugin.{plugin_name}."
            loaded         = self.plugin_manager.get(plugin_name)
            target_plugins = [loaded] if loaded else []
        if self.config.get("enable_plugin_schedules", True) is False:
            # 隔离运行（例如 UAT）关闭全部插件定时任务：不触达真实账号，也不向生产群投递。
            logger.info(LogEvent("schedule.disabled", plugin=plugin_name))
            target_plugins = []

        jobs: list[ScheduledJobSpec] = []
        try:
            for loaded in target_plugins:
                for raw_entry in loaded.definition.schedule:
                    entry = PluginScheduleManifest.model_validate(raw_entry)
                    if not entry.enabled:
                        logger.info(
                            LogEvent(
                                "schedule.skip.manifest_disabled",
                                plugin      = loaded.definition.name,
                                schedule_id = entry.id or entry.handler,
                            )
                        )
                        continue
                    handler = getattr(loaded.module, entry.handler, None)
                    if not callable(handler):
                        raise ValueError(
                            f"plugin {loaded.definition.name!r} schedule handler "
                            f"{entry.handler!r} is missing or not callable"
                        )
                    group_ids   = tuple(entry.group_ids) if entry.group_ids is not None else None
                    schedule_id = entry.id or entry.handler
                    job_id      = f"plugin.{loaded.definition.name}.{schedule_id}"
                    jobs.append(
                        ScheduledJobSpec(
                            job_id = job_id,
                            func   = functools.partial(
                                self._run_job,
                                handler,
                                loaded.definition.name,
                                group_ids,
                                delivery      = entry.delivery,
                                loaded_plugin = loaded,
                                schedule_id   = schedule_id,
                            ),
                            cron        = entry.cron,
                            description = entry.description,
                        )
                    )
        except Exception:
            if plugin_name != "startup":
                self.scheduler.replace_prefix(prefix, [])
            raise

        self.scheduler.replace_prefix(prefix, jobs)
        # 启动、换时区，或者跑用户定时任务的那个插件（重新）加载了：日程表整份重排，
        # 它不在时到点没跑成的，按补跑规则在这时补上。
        if plugin_name == "startup" or any(
            service.name == RUN_SCHEDULE_SERVICE
            for loaded in target_plugins
            for service in loaded.definition.services
        ):
            self._publish_user_schedules()
        # 欠着没清的范围：这个插件回来了、或者调度器重建了，马上重试。
        self._queue_forget_retry(plugin_name)

    async def _run_job(
        self,
        handler,
        plugin_name: str,
        group_ids: tuple[int, ...] | list[int] | None = None,
        *,
        delivery: ScheduleDeliveryMode = "broadcast",
        loaded_plugin: LoadedPlugin,
        schedule_id: str = "",
    ) -> None:
        if self._stopping:
            logger.debug(LogEvent("schedule.run.skip.stopping", plugin=plugin_name))
            return
        request_id = new_request_id()
        with log_scope(request_id):
            logger.debug(
                LogEvent("schedule.run.start", plugin=plugin_name, schedule_id=schedule_id or None)
            )
            parsed_target_groups: tuple[int, ...] = ()
            if delivery in GROUP_TARGET_MODES:
                try:
                    parsed_target_groups, _source = resolve_schedule_targets(
                        self.config, plugin_name, schedule_id, group_ids
                    )
                except (TypeError, ValueError) as exc:
                    logger.error(
                        LogEvent("schedule.run.skip.invalid_groups", plugin=plugin_name, error=exc)
                    )
                    return
            delivery_targets = tuple(
                DeliveryTarget("group", value) for value in parsed_target_groups
            )
            principal = self.identity_service.issue(
                kind              = "scheduled_system",
                is_private        = False,
                delivery_targets  = delivery_targets,
                schedule_delivery = delivery,
            )
            context = self.plugin_manager.build_context(
                plugin_name, request_id=request_id, principal=principal
            )
            try:
                try:
                    result = await invoke_loaded_plugin(
                        loaded_plugin, functools.partial(handler, context)
                    )
                except ScheduledBroadcastError as failure:
                    if delivery != "broadcast":
                        raise
                    error  = failure.__cause__ or failure
                    result = await scheduled_broadcast(
                        context,
                        public_error_response(context, error, component="scheduler.broadcast"),
                    )
                await self._deliver_schedule_result(result, plugin_name, principal, request_id)

            except asyncio.CancelledError:
                logger.info(LogEvent("schedule.run.cancelled", plugin=plugin_name))
            except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
                logger.debug(LogEvent("schedule.run.skip.unload", plugin=plugin_name))
            except Exception as exc:
                log_public_error(context, exc, component="scheduler.run")

    async def _call_current_generation(
        self,
        plugin_name: str,
        entry: str,
        *args: Any,
        principal: PluginPrincipal,
        request_id: str,
    ) -> Any:
        """按名字调用插件此刻加载着的那一代入口模块里的函数 ``entry``（经它的执行闸门），末尾交上下文。

        和 ``forget`` 一样每次调用时才取：插件热重载过，调到的就是新的一代。插件此刻没加载时抛出
        ``PluginExecutionClosed``。
        """

        loaded = self.plugin_manager.get(plugin_name)
        if loaded is None:
            raise PluginExecutionClosed(f"plugin {plugin_name} is not loaded")
        callback = getattr(loaded.module, entry)
        context  = self.plugin_manager.build_context(
            plugin_name, request_id=request_id, principal=principal
        )
        return await invoke_loaded_plugin(loaded, functools.partial(callback, *args, context))

    async def _restore_settlements(self, plugin: str) -> None:
        await self.scheduled_settlements.replay(
            plugin, self.identity_service, self._call_current_generation
        )
        if self.plugin_manager.get(plugin) and any(
            path not in self.scheduled_settlements.owned
            for path in (self.scheduled_settlements.root / plugin).glob("*.json")
        ):
            self._queue_settlement_retry(plugin)

    def _queue_settlement_retry(self, plugin: str) -> None:
        try:
            self.scheduler.add_date_job(
                f"core.settlements.{plugin}",
                functools.partial(self._restore_settlements, plugin),
                time.time() + 60,
            )
        except Exception as exc:
            logger.warning(
                LogEvent("schedule.settlement_retry_unavailable", plugin=plugin, error=exc)
            )

    def _settlement_receipt(
        self,
        delivery: ScheduledDelivery,
        ticket: Mapping[str, Any] | None,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str,
        pending: tuple[Path, dict[str, Any]] | None = None,
    ) -> DeliveryReceipt | None:
        """这条消息的回执：插件给了闭包回执就用它；写了 ``settle`` 时由 Core 建一份，送达、明确失败、
        结果未知各调一次插件当前这一代的 ``settle``，连同确认交回的票据 ``ticket``；都没有时为 None。

        已命名的回执先保存传输结果。插件下次加载时继续未完成的结算。
        """

        if not delivery.settle:
            return delivery.receipt
        journal = self.scheduled_settlements
        path, row = pending or journal.begin(delivery, plugin_name, principal, request_id)

        async def settle(delivered: bool | None) -> None:
            if not path.exists():
                journal.owned.discard(path)
                return
            row.update(delivered=delivered, ids=receipt.message_ids, ticket=ticket)
            try:
                journal.save(path, row)
                await self._call_current_generation(
                    plugin_name,
                    delivery.settle,
                    delivery.payload,
                    delivered,
                    receipt.message_ids,
                    ticket,
                    principal  = principal,
                    request_id = request_id,
                )
                path.unlink(missing_ok=True)
                return
            except PluginExecutionClosed:
                receipt.defer_settlement()
                journal.receipts[path] = receipt
            except BaseException:
                journal.receipts[path] = receipt
                raise
            finally:
                journal.owned.discard(path)
                if path.exists() and self.plugin_manager.get(plugin_name) is not None:
                    self._queue_settlement_retry(plugin_name)
            await self.plugin_manager.lifecycle_settled()
            if self.plugin_manager.get(plugin_name) is not None:
                await self._restore_settlements(plugin_name)

        receipt = DeliveryReceipt(
            expected_actions = 1,
            commit           = functools.partial(settle, True),
            rollback         = functools.partial(settle, False),
            unknown          = functools.partial(settle, None),
        )
        return receipt

    async def _confirmed(
        self,
        delivery: ScheduledDelivery,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str,
    ) -> Mapping[str, Any] | None:
        """交给传输前的确认，通过时返回交给 ``settle`` 的票据，不通过时为 None。

        没写 ``confirm`` 的照发；插件当前这一代的 ``confirm`` 返回 True 或一份数据（票据）才发，返回 True 时
        票据是空的；返回别的、抛错或插件此刻没加载都不发。
        """

        if not delivery.confirm:
            return {}
        try:
            confirmed = await self._call_current_generation(
                plugin_name,
                delivery.confirm,
                delivery.payload,
                principal  = principal,
                request_id = request_id,
            )
        except Exception as exc:
            logger.warning(
                LogEvent("schedule.targeted.confirm_failed", plugin=plugin_name, error=exc)
            )
            return None
        if confirmed is True:
            return {}
        return confirmed if isinstance(confirmed, Mapping) else None

    async def _deliver_schedule_result(
        self,
        result: Any,
        plugin_name: str,
        principal: PluginPrincipal,
        request_id: str,
    ) -> None:
        """校验定时任务返回的投递列表，逐目标确认、发送和结算。

        ``targeted`` 的群目标限在这个任务的目标群里；``reply`` 的目标是插件记下的请求所在会话，
        群目标不受目标群限制。私聊目标两种模式都照发。每条在交给传输之前过一遍插件的确认
        （``ScheduledDelivery.confirm``），没通过的不发、按未投递结算；通过的连同确认交回的票据交给传输，
        结算时票据原样交回。
        """

        if not isinstance(result, list) or not all(
            isinstance(item, ScheduledDelivery) for item in result
        ):
            logger.error(
                LogEvent(
                    "schedule.targeted.invalid_result",
                    plugin      = plugin_name,
                    result_type = type(result).__name__,
                )
            )
            return

        mode           = principal.schedule_delivery
        allowed_groups = {
            target.target_id for target in principal.delivery_targets if target.kind == "group"
        }
        remaining = dict(enumerate(result))

        async def send_one(index: int, delivery: ScheduledDelivery) -> None:
            remaining.pop(index)
            pending = None
            receipt = None
            handled = False
            try:
                if delivery.settle:
                    pending = self.scheduled_settlements.begin(
                        delivery, plugin_name, principal, request_id
                    )
                rejected = (
                    mode == "silent"
                    or (mode == "broadcast" and delivery.target.kind != "group")
                    or (
                        mode in GROUP_TARGET_MODES
                        and delivery.target.kind == "group"
                        and delivery.target.target_id not in allowed_groups
                    )
                )
                if rejected:
                    logger.warning(LogEvent("schedule.targeted.group_rejected", plugin=plugin_name))
                action = build_action(
                    list(delivery.message), delivery.target.user_id, delivery.target.group_id
                )
                ticket = (
                    None
                    if rejected or action is None
                    else await self._confirmed(delivery, plugin_name, principal, request_id)
                )
                receipt = self._settlement_receipt(
                    delivery, ticket, plugin_name, principal, request_id, pending
                )
                if pending and ticket is not None:
                    path, row = pending
                    if path.exists():
                        row.update(ticket=ticket, delivered=None)
                        self.scheduled_settlements.save(path, row)
                    else:
                        ticket = None
                if action is None or ticket is None:
                    if receipt is not None:
                        await receipt.record(False)
                    return
                action = self._tag_action_source(action, plugin_name)
                if receipt is not None:
                    attach_receipt(action, receipt)
                try:
                    async with asyncio.timeout(delivery.timeout_seconds):
                        outcome = await self._send_action(action)
                    if receipt and not receipt.resolved and not receipt.handoff_pending:
                        await receipt.record(outcome)
                    handled = True
                except TimeoutError:
                    if receipt and not receipt.resolved and not receipt.handoff_pending:
                        await receipt.record(None)
                    logger.warning(LogEvent("schedule.targeted.send_timeout", plugin=plugin_name))
                except Exception as exc:
                    logger.warning(
                        LogEvent("schedule.targeted.send_failed", plugin=plugin_name, error=exc)
                    )
            finally:
                if receipt is None and (pending is not None or delivery.receipt is not None):
                    receipt = self._settlement_receipt(
                        delivery, None, plugin_name, principal, request_id, pending
                    )
                if not handled and receipt and not receipt.handoff_pending and not receipt.resolved:
                    await asyncio.shield(receipt.record(False))

        try:
            # 设置独立时限的目标可并发；普通任务保持交出顺序，一个目标的结果先于下一条确认。
            async with asyncio.TaskGroup() as independent:
                for index, delivery in enumerate(result):
                    if delivery.timeout_seconds is None:
                        await send_one(index, delivery)
                    else:
                        independent.create_task(send_one(index, delivery))
        finally:
            for delivery in remaining.values():
                receipt = self._settlement_receipt(
                    delivery, None, plugin_name, principal, request_id
                )
                if receipt is not None:
                    await asyncio.shield(receipt.record(False))

    # ──────────────────── 用户自己的定时任务 ────────────────────

    def _user_schedules_enabled(self) -> bool:
        """``enable_plugin_schedules`` 为 false 的隔离运行里，用户的定时任务也不排进调度器。"""

        return self.config.get("enable_plugin_schedules", True) is not False

    def _queue_user_run(self, schedule_id: str, run_at: float) -> None:
        self.scheduler.add_date_job(
            f"{JOB_PREFIX}{schedule_id}",
            functools.partial(self._run_user_schedule, schedule_id),
            run_at,
        )

    def _publish_user_schedules(self) -> None:
        """启动和换时区后把日程表里每一条排进调度器；停机错过的补跑或跳过（见 ``UserScheduleBook.plan``）。"""

        if not self._user_schedules_enabled():
            logger.info(LogEvent("user_schedule.disabled"))
            return
        planned = self.user_schedules.plan(
            now      = time.time(),
            limits   = UserScheduleLimits.from_config(self.config.get("user_schedules")),
            timezone = self.scheduler.timezone,
        )
        for schedule_id, run_at in planned:
            self._queue_user_run(schedule_id, run_at)
        logger.info(LogEvent("user_schedule.published", count=len(planned)))

    async def _create_user_schedule(
        self,
        owner: int,
        trigger: Mapping[str, Any],
        task: str,
        data: Mapping[str, Any],
    ) -> dict[str, Any]:
        entry = await asyncio.to_thread(
            self.user_schedules.create,
            owner,
            trigger,
            task,
            data,
            now      = time.time(),
            limits   = UserScheduleLimits.from_config(self.config.get("user_schedules")),
            timezone = self.scheduler.timezone,
        )
        if self._user_schedules_enabled():
            self._queue_user_run(entry["id"], entry["next_run_at"])
        logger.info(LogEvent("user_schedule.created", schedule=entry["id"], owner=owner))
        return entry

    async def _list_user_schedules(self, owner: int) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.user_schedules.entries, owner)

    async def _cancel_user_schedule(self, owner: int, schedule_id: str) -> bool:
        removed = await asyncio.to_thread(self.user_schedules.cancel, owner, schedule_id)
        if removed:
            self.scheduler.remove_job(f"{JOB_PREFIX}{schedule_id}")
            logger.info(LogEvent("user_schedule.cancelled", schedule=schedule_id, owner=owner))
        return removed

    async def _run_user_schedule(self, schedule_id: str) -> None:
        """一条用户定时任务到点：先记下这一次、排好下一次，再以这个人此刻的身份交给 agent。

        主体是 Core 此刻签发的、他在私聊里的无人值守主体，权限按现在的配置算，不沿用排任务时的。
        agent 不在（没装、停用或正在重载）时这一条原样留着：它回来时日程表重排，按补跑规则处理。
        """

        if self._stopping:
            return
        request_id = new_request_id()
        with log_scope(request_id):
            try:
                loaded, service = self.plugin_manager.resolve_service(
                    caller_plugin = "core",
                    service_name  = RUN_SCHEDULE_SERVICE,
                )
            except (RuntimeError, PermissionError) as exc:
                logger.warning(
                    LogEvent("user_schedule.agent_unavailable", schedule=schedule_id, error=exc)
                )
                return
            entry = await asyncio.to_thread(
                self.user_schedules.begin_run,
                schedule_id,
                now      = time.time(),
                limits   = UserScheduleLimits.from_config(self.config.get("user_schedules")),
                timezone = self.scheduler.timezone,
            )
            if entry is None:
                return
            if entry["next_run_at"] is not None and entry["next_run_at"] > entry["scheduled_at"]:
                self._queue_user_run(schedule_id, entry["next_run_at"])
            if not entry["ran"]:
                return
            owner     = int(entry["owner"])
            principal = self.identity_service.issue_unattended_principal(owner)
            context   = self.plugin_manager.build_context(
                service.owner, owner, None, request_id, principal
            )
            payload = {key: entry[key] for key in ("id", "trigger", "task", "data", "scheduled_at")}
            logger.info(LogEvent("user_schedule.run", schedule=schedule_id, owner=owner))
            try:
                await invoke_loaded_plugin(
                    loaded,
                    functools.partial(service.callback, payload, context),
                )
            except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
                logger.warning(LogEvent("user_schedule.agent_unavailable", schedule=schedule_id))
            except Exception:
                logger.exception(LogEvent("user_schedule.run.failed", schedule=schedule_id))
