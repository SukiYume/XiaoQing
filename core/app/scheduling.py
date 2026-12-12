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
from typing import TYPE_CHECKING, Any, get_args

from core.runtime.identity import AppIdentityService
from core.runtime.models import PluginScheduleManifest
from core.runtime.plugin_execution import invoke_loaded_plugin
from core.runtime.scheduler import ScheduledJobSpec
from core.runtime.user_schedules import JOB_PREFIX, UserScheduleLimits
from core.sdk.address import (
    channel_context,
    owner_context,
    owner_scope,
    parse_owner_id,
    parse_scope,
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
    ScheduleDeliveryMode,
)
from core.sdk.plugin_base import build_action
from core.sdk.public_errors import log_public_error, public_error_response
from core.sdk.types import CanonicalAction
from core.shared.atomic_store import atomic_write_text
from core.shared.log import LogEvent, log_scope, new_request_id

logger = logging.getLogger(__name__)


def load_settlement(path: Path) -> tuple[dict[str, Any], tuple[DeliveryTarget, ...]]:
    parse_scope(path.name.partition(".")[0])
    row = json.loads(path.read_bytes())
    if not (
        isinstance(row, dict)
        and isinstance(row.get("entry"), str)
        and row["entry"].isidentifier()
        and not row["entry"].startswith("_")
        and isinstance(row.get("request"), str)
        and row["request"]
        and row.get("mode") in get_args(ScheduleDeliveryMode)
        and isinstance(row.get("payload"), dict)
        and isinstance(row.get("targets"), list)
        and all(
            isinstance(t, dict)
            and type(t.get("id")) in (str, int)
            and isinstance(t.get("channel_id"), str)
            and t["channel_id"]
            for t in row["targets"]
        )
        and isinstance(row.get("ids"), list)
        and all(type(item) in (int, str) for item in row["ids"])
        and "ticket" in row
        and (row["ticket"] is None or isinstance(row["ticket"], dict))
        and "delivered" in row
        and (row["delivered"] is None or type(row["delivered"]) is bool)
    ):
        raise ValueError("invalid scheduled settlement")
    try:
        targets = tuple(DeliveryTarget(t["kind"], t["id"], t["channel_id"]) for t in row["targets"])
    except (KeyError, TypeError) as exc:
        raise ValueError("invalid settlement targets") from exc
    return row, targets


class ScheduledSettlements:
    def __init__(self, data_root: Path) -> None:
        self.root                                = data_root / "scheduled_receipts"
        self.owned: set[Path]                    = set()
        self.unsaved: dict[Path, dict[str, Any]] = {}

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
        self.owned.add(path)

        def confirm(ticket: Mapping[str, Any]) -> bool:
            if not path.exists():
                return False
            row.update(ticket=ticket, delivered=None)
            self.save(path, row)
            return True

        async def settle(outcome: bool | None) -> None:
            try:
                if path.exists():
                    row.update(delivered=outcome, ids=receipt.message_ids)
                    self.save(path, row)
                    await self.complete(path, row, call)
            finally:
                self.owned.discard(path)

        receipt = DeliveryReceipt(
            expected_actions = 1,
            commit           = functools.partial(settle, True),
            rollback         = functools.partial(settle, False),
            unknown          = functools.partial(settle, None),
        )
        return receipt, confirm

    def save(self, path: Path, row: Mapping[str, Any]) -> None:
        try:
            atomic_write_text(path, json.dumps(row, ensure_ascii=False, allow_nan=False))
        except OSError:
            if path in self.owned:
                self.unsaved[path] = dict(row)
            raise
        self.unsaved.pop(path, None)

    def pending(self, scope: str) -> bool:
        parse_scope(scope)
        return any(self.root.glob(f"*/{scope}.*.json"))

    def forget(self, scope: str) -> None:
        parse_scope(scope)
        for path in self.root.glob(f"*/{scope}.*.json"):
            path.unlink(missing_ok=True)
            self.unsaved.pop(path, None)

    async def replay(
        self, plugin: str, identity: AppIdentityService, call: Callable[..., Awaitable[Any]]
    ) -> None:
        for path in sorted((self.root / plugin).glob("*.json")):
            if path in self.owned:
                continue
            self.owned.add(path)
            try:
                if path in self.unsaved:
                    self.save(path, self.unsaved[path])
                row, targets = load_settlement(path)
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
            finally:
                self.owned.discard(path)

    async def complete(
        self, path: Path, row: Mapping[str, Any], call: Callable[..., Awaitable[Any]]
    ) -> None:
        await call(row["entry"], row["payload"], row["delivered"], row["ids"], row["ticket"])
        path.unlink(missing_ok=True)


# 用户定时任务到点时交给的服务：导出它的插件（重新）加载时日程表重排。
RUN_SCHEDULE_SERVICE = "agent.run_schedule"

if TYPE_CHECKING:
    from core.runtime.plugin_manager import LoadedPlugin, PluginManager
    from core.runtime.scheduler import SchedulerManager
    from core.runtime.user_schedules import UserScheduleBook

    from .plugin_context import PluginContextFactory


class AppSchedulingMixin:
    # 由组合类实际提供的成员；这里只为类型检查声明契约，运行时不存在。
    if TYPE_CHECKING:

        async def _send_action(self, action: CanonicalAction) -> bool | None: ...

        _stopping: bool

        @property
        def config(self) -> Mapping[str, Any]: ...

        identity_service     : AppIdentityService
        scheduled_settlements: ScheduledSettlements

        plugin_manager: PluginManager

        scheduler: SchedulerManager

        user_schedules: UserScheduleBook

        plugin_context: PluginContextFactory

    def _reschedule(self) -> None:
        if self._stopping:
            logger.debug(LogEvent("schedule.update.skip.stopping"))
            return
        jobs: list[ScheduledJobSpec] = []
        if self._user_schedules_enabled():
            for loaded in self.plugin_manager.schedule_definitions():
                name = loaded.definition.name
                for raw in loaded.definition.schedule:
                    entry = PluginScheduleManifest.model_validate(raw)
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
                LogEvent("schedule.run.start", plugin=plugin_name, schedule_id=schedule_id or None)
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
                    result = await invoke_loaded_plugin(
                        loaded, functools.partial(getattr(loaded.module, entry.handler), context)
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
        return await invoke_loaded_plugin(loaded, functools.partial(callback, *args, context))

    async def _restore_settlements(self, plugin: str) -> None:
        self.plugin_context.queue_forget_retry()
        await self.scheduled_settlements.replay(
            plugin, self.identity_service, self._call_scheduled_hook
        )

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
                if action is None:
                    return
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
                    outcome = await self._send_action(action)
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

    def _user_schedules_enabled(self) -> bool:
        """``enable_plugin_schedules`` 为 false 的隔离运行里，用户的定时任务也不排进调度器。"""

        return self.config.get("enable_plugin_schedules", True) is not False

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

    async def _create_user_schedule(
        self,
        owner: str,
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
            **self._schedule_options(),
        )
        if self._user_schedules_enabled():
            self._queue_user_run(entry["id"], entry["next_run_at"])
        logger.info(LogEvent("user_schedule.created", schedule=entry["id"], owner=owner))
        return entry

    async def _list_user_schedules(self, owner: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self.user_schedules.entries, owner)

    async def _cancel_user_schedule(self, owner: str, schedule_id: str) -> bool:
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
            if self.identity_service.resolve(primary) != primary:
                logger.error(LogEvent("user_schedule.owner_changed", schedule=schedule_id))
                return
            channel, target_id = parse_owner_id(primary)
            principal = self.identity_service.issue_unattended_principal(target_id, channel)
            context   = self.plugin_manager.build_context(
                service.owner, target_id, None, request_id, principal
            )
            payload = {key: entry[key] for key in ("id", "trigger", "task", "data", "scheduled_at")}
            logger.info(LogEvent("user_schedule.run", schedule=schedule_id, owner=primary))
            try:
                with channel_context(channel), owner_context(self.identity_service.resolve):
                    await invoke_loaded_plugin(
                        loaded, functools.partial(service.callback, payload, context)
                    )
            except (PluginExecutionClosed, PluginExecutionTimeout, PluginExecutionUnavailable):
                logger.warning(LogEvent("user_schedule.agent_unavailable", schedule=schedule_id))
            except Exception:
                logger.exception(LogEvent("user_schedule.run.failed", schedule=schedule_id))
