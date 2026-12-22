"""定时任务：插件的按 manifest 发布、按投递模式执行回调；用户自己的按日程表发布，到点交给 agent。"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.runtime.identity import AppIdentityService
from core.runtime.models import PluginScheduleManifest
from core.runtime.scheduler import ScheduledJobSpec
from core.runtime.user_schedules import JOB_PREFIX, UserScheduleLimits
from core.sdk.address import (
    channel_context,
    owner_scope,
    parse_owner_id,
)
from core.sdk.delivery import (
    DeliveryReceipt,
    ScheduledBroadcastError,
    ScheduledDelivery,
    resolve_schedule_targets,
    scheduled_broadcast,
)
from core.sdk.execution import (
    PluginExecutionClosed,
    PluginExecutionTimeout,
    PluginExecutionUnavailable,
)
from core.sdk.interfaces import (
    GROUP_TARGET_MODES,
    DeliveryTarget,
    PluginPrincipal,
)
from core.sdk.plugin_base import build_action
from core.sdk.public_errors import log_public_error, public_error_response
from core.sdk.types import CanonicalAction
from core.shared.atomic_store import atomic_write_text
from core.shared.log import LogEvent, log_scope, new_request_id

if TYPE_CHECKING:
    from core.app.plugin_context import PluginContextFactory
    from core.runtime.plugin_manager import LoadedPlugin, PluginManager
    from core.runtime.scheduler import SchedulerManager
    from core.runtime.user_schedules import UserScheduleBook

logger = logging.getLogger(__name__)

# 用户定时任务到点时交给的服务。
RUN_SCHEDULE_SERVICE = "agent.run_schedule"


class ScheduledSettlements:
    """定时投递的待结算记录：每条一个文件，交给传输前写下，结算完删掉；插件加载时补结算留下的。"""

    def __init__(self, data_root: Path) -> None:
        self.root = data_root / "scheduled_receipts"

    def begin(
        self,
        delivery: ScheduledDelivery,
        plugin: str,
        principal: PluginPrincipal,
        request: str,
        call: Callable[..., Awaitable[Any]],
    ) -> tuple[DeliveryReceipt | None, Callable[[Mapping[str, Any]], bool] | None]:
        if not delivery.settle:
            return delivery.receipt, None
        scope = owner_scope(delivery.reply_owner) if delivery.reply_owner else delivery.target.scope
        path = self.root / plugin / f"{scope}.{uuid.uuid4().hex}.json"
        row: dict[str, Any] = {
            "entry"  : delivery.settle,
            "payload": dict(delivery.payload),
            "request": request,
            "mode"   : principal.schedule_delivery,
            "targets": [
                {"kind": t.kind, "id": t.target_id, "channel_id": t.channel_id}
                for t in principal.delivery_targets
            ],
            "ticket"   : None,
            "delivered": False,
            "ids"      : [],
        }
        self.save(path, row)

        def confirm(ticket: Mapping[str, Any]) -> bool:
            if not path.exists():
                return False
            row.update(ticket=ticket, delivered=None)
            self.save(path, row)
            return True

        async def settle(outcome: bool | None) -> None:
            if path.exists():
                row.update(delivered=outcome, ids=receipt.message_ids)
                self.save(path, row)
                await self.complete(path, row, call)

        receipt = DeliveryReceipt(
            commit   = functools.partial(settle, True),
            rollback = functools.partial(settle, False),
            unknown  = functools.partial(settle, None),
        )
        return receipt, confirm

    def save(self, path: Path, row: Mapping[str, Any]) -> None:
        atomic_write_text(path, json.dumps(row, ensure_ascii=False, allow_nan=False))

    def pending(self, scope: str) -> bool:
        return any(self.root.glob(f"*/{scope}.*.json"))

    def forget(self, scope: str) -> None:
        for path in self.root.glob(f"*/{scope}.*.json"):
            path.unlink(missing_ok=True)

    async def replay(
        self, plugin: str, identity: AppIdentityService, call: Callable[..., Awaitable[Any]]
    ) -> None:
        for path in sorted((self.root / plugin).glob("*.json")):
            try:
                row     = json.loads(path.read_bytes())
                targets = tuple(
                    DeliveryTarget(t["kind"], t["id"], t["channel_id"]) for t in row["targets"]
                )
                principal = identity.issue(
                    kind="scheduled_system", schedule_delivery=row["mode"], delivery_targets=targets
                )
                hook = functools.partial(
                    call, plugin, principal=principal, request_id=row["request"]
                )
                await self.complete(path, row, hook)
            except PluginExecutionClosed:
                return
            except Exception as exc:
                logger.warning(LogEvent("schedule.settlement_retry", plugin=plugin, error=exc))

    async def complete(
        self, path: Path, row: Mapping[str, Any], call: Callable[..., Awaitable[Any]]
    ) -> None:
        await call(row["entry"], row["payload"], row["delivered"], row["ids"], row["ticket"])
        path.unlink(missing_ok=True)


class AppSchedulingMixin:
    # 由组合类实际提供的成员；这里只为类型检查声明，运行时不存在。
    if TYPE_CHECKING:
        identity_service     : AppIdentityService
        plugin_context       : PluginContextFactory
        plugin_manager       : PluginManager
        scheduled_settlements: ScheduledSettlements
        scheduler            : SchedulerManager
        user_schedules       : UserScheduleBook
        _stopping            : bool

        @property
        def config(self) -> Mapping[str, Any]: ...

        async def send_action(self, action: CanonicalAction) -> bool | None: ...

    def _schedules_enabled(self) -> bool:
        """``enable_plugin_schedules`` 为 false 的隔离运行里，插件和用户的定时任务都不排进调度器。"""

        return self.config.get("enable_plugin_schedules", True) is not False

    def _reschedule(self) -> None:
        """插件加载完后登记清单里的定时任务和用户的定时任务。"""

        jobs: list[ScheduledJobSpec] = []
        if self._schedules_enabled():
            for loaded in self.plugin_manager.loaded_plugins():
                name = loaded.definition.name
                for entry in loaded.definition.schedule:
                    if not entry.enabled:
                        continue
                    if not callable(getattr(loaded.module, entry.handler, None)):
                        raise ValueError(
                            f"plugin {name!r} schedule handler {entry.handler!r} is missing or not callable"
                        )
                    job_id = f"plugin.{name}.{entry.id or entry.handler}"
                    run    = functools.partial(self._run_job, loaded, entry)
                    jobs.append(ScheduledJobSpec(job_id, run, entry.cron, entry.description))
            self.scheduler.register_jobs(jobs)
            for schedule_id, run_at in self.user_schedules.plan(**self._schedule_options()):
                self._queue_user_run(schedule_id, run_at)
        self.plugin_context.queue_forget_retry()

    async def _run_job(self, loaded: LoadedPlugin, entry: PluginScheduleManifest) -> None:
        plugin_name = loaded.definition.name
        delivery    = entry.delivery
        schedule_id = entry.id or entry.handler
        if self._stopping:
            logger.debug(LogEvent("schedule.run.skip.stopping", plugin=plugin_name))
            return
        request_id = new_request_id()
        with log_scope(request_id):
            logger.debug(
                LogEvent("schedule.run.start", plugin=plugin_name, schedule_id=schedule_id)
            )
            parsed_target_groups: tuple[str, ...] = ()
            if delivery in GROUP_TARGET_MODES:
                try:
                    parsed_target_groups, _source = resolve_schedule_targets(
                        self.config, plugin_name, schedule_id, entry.group_ids
                    )
                except (TypeError, ValueError) as exc:
                    logger.error(
                        LogEvent("schedule.run.skip.invalid_groups", plugin=plugin_name, error=exc)
                    )
                    return
            delivery_targets = tuple(
                DeliveryTarget("group", group, channel)
                for channel, group in map(parse_owner_id, parsed_target_groups)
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
                    result = await loaded.execution_gate.run(
                        functools.partial(getattr(loaded.module, entry.handler), context)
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

    async def _call_scheduled_hook(
        self, plugin_name: str, entry: str, *args: Any, principal: PluginPrincipal, request_id: str
    ) -> Any:
        """使用插件的执行权限调用确认或结算入口。"""

        loaded = self.plugin_manager.get(plugin_name)
        if loaded is None:
            raise PluginExecutionClosed(f"plugin {plugin_name} is not loaded")
        callback = getattr(loaded.module, entry)
        context  = self.plugin_manager.build_context(
            plugin_name, request_id=request_id, principal=principal
        )
        return await loaded.execution_gate.run(functools.partial(callback, *args, context))

    async def _deliver_schedule_result(
        self, result: Any, plugin_name: str, principal: PluginPrincipal, request_id: str
    ) -> None:
        """授权目标在发送前确认；保存票据后再交给传输。逐目标的三态结果用于结算或重放。"""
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
        mode      = principal.schedule_delivery
        targets   = set(principal.delivery_targets)
        remaining = dict(enumerate(result))
        hook      = functools.partial(
            self._call_scheduled_hook, plugin_name, principal=principal, request_id=request_id
        )
        journal = self.scheduled_settlements

        async def send_one(
            index: int, delivery: ScheduledDelivery, *, cancelled: bool = False
        ) -> None:
            remaining.pop(index)
            receipt              = delivery.receipt
            stage                = "prepare"
            outcome: bool | None = False
            try:
                if cancelled or mode == "silent":
                    return
                target = delivery.target
                owner  = delivery.reply_owner
                if target.kind == "private":
                    if mode == "reply":
                        if not owner:
                            logger.warning(
                                LogEvent("schedule.reply_owner_missing", plugin=plugin_name)
                            )
                            return
                    else:
                        owner, target = self.identity_service.private_recipient(target)
                        delivery = replace(delivery, target=target, reply_owner="")
                stage = "journal"
                receipt, confirm = journal.begin(delivery, plugin_name, principal, request_id, hook)
                if (mode == "broadcast" and target.kind != "group") or (
                    mode in GROUP_TARGET_MODES and target.kind == "group" and target not in targets
                ):
                    logger.warning(LogEvent("schedule.targeted.group_rejected", plugin=plugin_name))
                    return
                action = build_action(
                    list(delivery.message), target.user_id, target.group_id, target.channel_id
                )
                assert action is not None  # 投递的消息不为空，目标总带着 ID
                stage  = "confirm"
                ticket = (
                    await hook(delivery.confirm, delivery.payload) if delivery.confirm else True
                )
                if ticket is not True and not isinstance(ticket, Mapping):
                    return
                if target.kind == "private":
                    if (
                        self.identity_service.resolve_owner(target.channel_id, target.target_id)
                        != owner
                    ):
                        return
                stage = "ticket"
                if confirm and not confirm({} if ticket is True else ticket):
                    return
                if receipt:
                    action.receipt = receipt
                # 一旦交给传输，超时或取消都可能发生在对端收到消息之后。
                action.source_plugin = plugin_name
                stage                = "transport"
                outcome              = None
                async with asyncio.timeout(delivery.timeout_seconds):
                    outcome = await self.send_action(action)
            except TimeoutError:
                logger.warning(
                    LogEvent("schedule.targeted.send_timeout", plugin=plugin_name, stage=stage)
                )
            except Exception as exc:
                logger.warning(
                    LogEvent(
                        "schedule.targeted.send_failed", plugin=plugin_name, stage=stage, error=exc
                    )
                )
            finally:
                if receipt:
                    await asyncio.shield(receipt.record(outcome, fallback=True))
                elif delivery.settle:
                    # 交接前失败或批次取消。直接释放插件租约，不依赖故障中的回执目录。
                    try:
                        await asyncio.shield(
                            hook(delivery.settle, delivery.payload, False, (), None)
                        )
                    except Exception as exc:
                        logger.warning(
                            LogEvent("schedule.release_failed", plugin=plugin_name, error=exc)
                        )

        try:
            # 设置独立时限的目标可并发；普通任务保持交出顺序，一个目标的结果先于下一条确认。
            async with asyncio.TaskGroup() as independent:
                for index, delivery in enumerate(result):
                    if delivery.timeout_seconds is None:
                        await send_one(index, delivery)
                    else:
                        independent.create_task(send_one(index, delivery))
        finally:
            for index, delivery in list(remaining.items()):
                await send_one(index, delivery, cancelled=True)

    # ──────────────────── 用户自己的定时任务 ────────────────────

    def _queue_user_run(self, schedule_id: str, run_at: float) -> None:
        self.scheduler.add_date_job(
            f"{JOB_PREFIX}{schedule_id}",
            functools.partial(self._run_user_schedule, schedule_id),
            run_at,
        )

    def _schedule_options(self) -> dict[str, Any]:
        return {
            "now"     : time.time(),
            "timezone": self.scheduler.timezone,
            "limits"  : UserScheduleLimits.from_config(self.config.get("user_schedules")),
        }

    async def create_user_schedule(
        self,
        owner: str,
        trigger: Mapping[str, Any],
        task: str,
        data: Mapping[str, Any],
        group: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        entry = await asyncio.to_thread(
            self.user_schedules.create,
            owner,
            trigger,
            task,
            data,
            group=group,
            **self._schedule_options(),
        )
        if self._schedules_enabled():
            self._queue_user_run(entry["id"], entry["next_run_at"])
        logger.info(LogEvent("user_schedule.created", schedule=entry["id"], owner=owner))
        return entry

    async def cancel_user_schedule(self, owner: str, schedule_id: str) -> bool:
        removed = await asyncio.to_thread(self.user_schedules.cancel, owner, schedule_id)
        if removed:
            self.scheduler.remove_job(f"{JOB_PREFIX}{schedule_id}")
            logger.info(LogEvent("user_schedule.cancelled", schedule=schedule_id, owner=owner))
        return removed

    async def _run_user_schedule(self, schedule_id: str) -> None:
        """每次触发时重新签发用户的无人值守身份，按补跑策略更新日程。"""
        if self._stopping:
            return
        request_id = new_request_id()
        with log_scope(request_id):
            try:
                loaded, service = self.plugin_manager.resolve_service(
                    caller_plugin="core", service_name=RUN_SCHEDULE_SERVICE
                )
            except (RuntimeError, PermissionError) as exc:
                logger.warning(
                    LogEvent("user_schedule.agent_unavailable", schedule=schedule_id, error=exc)
                )
                return
            entry = await asyncio.to_thread(
                self.user_schedules.begin_run, schedule_id, **self._schedule_options()
            )
            if entry is None:
                return
            if entry["next_run_at"] is not None and entry["next_run_at"] > entry["scheduled_at"]:
                self._queue_user_run(schedule_id, entry["next_run_at"])
            if not entry["ran"]:
                return
            primary = entry["owner"]
            group   = entry["group"]
            if group is None:
                channel, target_id = parse_owner_id(primary)
                group_id = None
            else:
                # 群里排的：回到那个群，用他在那个通道的账号；这个账号得还是他的。
                channel, target_id, group_id = (
                    group["channel_id"],
                    group["user_id"],
                    group["group_id"],
                )
            if self.identity_service.resolve_owner(channel, target_id) != primary:
                logger.error(LogEvent("user_schedule.owner_changed", schedule=schedule_id))
                return
            principal = self.identity_service.issue_unattended_principal(
                target_id, channel, group_id
            )
            context = self.plugin_manager.build_context(
                service.owner, target_id, group_id, request_id, principal
            )
            payload = {key: entry[key] for key in ("id", "trigger", "task", "data", "scheduled_at")}
            logger.info(LogEvent("user_schedule.run", schedule=schedule_id, owner=primary))
            try:
                with channel_context(channel):
                    await loaded.execution_gate.run(
                        functools.partial(service.callback, payload, context)
                    )
            except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
                logger.warning(LogEvent("user_schedule.agent_unavailable", schedule=schedule_id))
            except Exception:
                logger.exception(LogEvent("user_schedule.run.failed", schedule=schedule_id))
