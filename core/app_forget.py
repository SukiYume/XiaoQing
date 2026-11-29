"""忘掉一个范围：一个人的私聊 ``u<QQ号>`` 或一个群 ``g<群号>``，一处触发，各处清掉。

存了分人、分群数据的插件在 ``plugin.json`` 里写 ``"forget": "<入口模块里的函数名>"``，函数是
``async def forget(scope, context)``：清掉这个范围的数据后返回，清不掉时抛出异常。``AtomicJsonStore``
存的数据连备份一起清：一个范围一个的文件连同 ``.bak`` 删掉，几个范围共用的文件去掉这个范围的条目后用
``write_with_backup`` 整份写回。Core 自己的日程表和待清表也这样写。

1. xiaoqing_chat 的 ``/xc 重置`` 经 ``capabilities.scope_forget`` 触发，范围是用户主体所在的会话；
2. 私聊的范围先由 Core 删掉这个人的用户定时任务（``UserScheduleBook.remove_owner``）；
3. 磁盘上每个声明了 ``forget`` 的插件都算（``PluginManager.plugins_declaring_forget``，目录和 manifest
   的判断与加载时相同），加上加载着、声明了 ``forget`` 的。加载着的同时调用，各自限时
   ``FORGET_TIMEOUT_SECONDS`` 秒，上下文是生命周期主体；此刻没加载的（关着、加载失败、缺依赖或正在
   重载）不调用。没加载的插件在数据根下的数据目录（它的 ``context.data_dir``）不在或是空的，就是没存过
   数据，没有东西可忘，直接略过（``PluginManager.has_plugin_data``）；
4. 没加载、存过数据的，和抛出异常、超时或正在关闭的，连同范围记进 ``<data_root>/forget_pending.json``
   （``{"pending": {插件名: [范围, ...]}}``）。加载着的插件有没清成的时，``FORGET_RETRY_SECONDS`` 秒后
   把表里加载着的插件重试一次，还有没清成的再隔这么久；欠着的插件（重新）加载、Bot 启动和调度器重建时
   马上重试。清成的从表里去掉。插件的目录或 manifest 从磁盘上没了，它欠着的照样留在表里，它回来、
   加载时清。
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from typing import TYPE_CHECKING, Any

from .atomic_store import AtomicJsonStore
from .interfaces import ForgetOutcome
from .log import LogEvent, log_scope, new_request_id
from .plugin_execution import call_plugin_callback, invoke_loaded_plugin
from .user_schedules import JOB_PREFIX

if TYPE_CHECKING:
    from .app_identity import AppIdentityService
    from .lifecycle import LazyAsyncLock
    from .plugin_manager import PluginManager
    from .scheduled_settlements import ScheduledSettlements
    from .scheduler import SchedulerManager
    from .user_schedules import UserScheduleBook

logger = logging.getLogger(__name__)

FORGET_PENDING_FILE    = "forget_pending.json"
FORGET_RETRY_JOB       = "core.forget_retry"
FORGET_TIMEOUT_SECONDS = 10.0  # 一个插件清一个范围最多等几秒，超时按没清成
FORGET_RETRY_SECONDS   = 300.0  # 加载着的插件有没清成的范围时，隔多久重试一次


class AppForgetMixin:
    # 由组合类实际提供的成员；这里只为类型检查声明契约，运行时不存在。
    if TYPE_CHECKING:
        identity_service     : AppIdentityService
        plugin_manager       : PluginManager
        scheduler            : SchedulerManager
        scheduled_settlements: ScheduledSettlements
        user_schedules       : UserScheduleBook
        _forget_lock         : LazyAsyncLock

    def _forget_pending_store(self) -> AtomicJsonStore:
        return AtomicJsonStore(self.plugin_manager.data_root / FORGET_PENDING_FILE)

    def _forget_pending(self) -> dict[str, list[str]]:
        """还欠着没清的范围：``{插件名: [范围, ...]}``。"""

        data: Any = self._forget_pending_store().read({})
        pending   = data.get("pending") if isinstance(data, dict) else None
        return {
            str(name): [str(scope) for scope in scopes]
            for name, scopes in (pending.items() if isinstance(pending, dict) else ())
            if isinstance(scopes, list) and scopes
        }

    async def _forget_scope(self, scope: str) -> ForgetOutcome:
        """忘掉 ``scope``，返回这次还没清成、已记下的插件名。"""

        self.scheduled_settlements.forget(scope)
        if scope.startswith("u"):
            removed = await asyncio.to_thread(self.user_schedules.remove_owner, int(scope[1:]))
            for schedule_id in removed:
                self.scheduler.remove_job(f"{JOB_PREFIX}{schedule_id}")
        plugins = self.plugin_manager
        # 磁盘上声明了 forget 的插件和它的数据目录里有没有东西；没加载、也没存过数据的没有东西可忘
        on_disk = await asyncio.to_thread(
            lambda: {
                name: plugins.has_plugin_data(name) for name in plugins.plugins_declaring_forget()
            }
        )
        names = {
            name for name, stored in on_disk.items() if stored or plugins.get(name) is not None
        }
        names.update(
            name
            for name in plugins.list_plugins()
            if (loaded := plugins.get(name)) is not None and loaded.definition.forget
        )
        unloaded = tuple(sorted(name for name in names if plugins.get(name) is None))
        missed   = await self._run_forgets([(name, scope) for name in sorted(names)])
        failed   = tuple(name for name, _scope in missed if name not in unloaded)
        logger.info(
            LogEvent(
                "forget.scope",
                scope    = scope,
                plugins  = len(names),
                failed   = len(failed),
                unloaded = len(unloaded),
            )
        )
        return ForgetOutcome(failed=failed, unloaded=unloaded)

    async def _forget_one(self, name: str, scope: str) -> bool:
        """让插件 ``name`` 清掉 ``scope``；它没加载、出错、超时或正在关闭时返回 ``False``。"""

        loaded = self.plugin_manager.get(name)
        if loaded is None or loaded.definition.forget is None:
            return False
        callback = getattr(loaded.module, loaded.definition.forget)
        context  = self.plugin_manager.build_context(
            name, principal=self.identity_service.issue(kind="lifecycle")
        )
        try:
            await asyncio.wait_for(
                invoke_loaded_plugin(
                    loaded, functools.partial(call_plugin_callback, callback, scope, context)
                ),
                FORGET_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            logger.warning(LogEvent("forget.failed", plugin=name, scope=scope, error=exc))
            return False
        return True

    async def _run_forgets(self, targets: list[tuple[str, str]]) -> list[tuple[str, str]]:
        """``(插件名, 范围)`` 逐个同时去清（没加载的不调用，按没清成算），把结果记进待清表；返回没清成的。

        没清成的里有加载着的插件时，排好 ``FORGET_RETRY_SECONDS`` 秒后的重试。
        """

        cleared = await asyncio.gather(*(self._forget_one(name, scope) for name, scope in targets))
        failed = [target for target, ok in zip(targets, cleared, strict=True) if not ok]
        async with self._forget_lock.get():
            pending = self._forget_pending()
            for (name, scope), ok in zip(targets, cleared, strict=True):
                owed          = [item for item in pending.get(name, []) if item != scope]
                pending[name] = owed if ok else [*owed, scope]
            kept = {name: scopes for name, scopes in sorted(pending.items()) if scopes}
            # 备份写成同一份：清成了的范围不留在上一代的 .bak 里
            await asyncio.to_thread(
                self._forget_pending_store().write_with_backup, {"version": 1, "pending": kept}
            )
        if any(self.plugin_manager.get(name) is not None for name, _scope in failed):
            self.scheduler.add_date_job(
                FORGET_RETRY_JOB, self._retry_forgets, time.time() + FORGET_RETRY_SECONDS
            )
        return failed

    async def _retry_forgets(self) -> None:
        """待清表里加载着的插件各项再试一次；没加载的留在表里，等它加载时再试。"""

        with log_scope(new_request_id()):
            targets = [
                (name, scope)
                for name, scopes in self._forget_pending().items()
                if self.plugin_manager.get(name) is not None
                for scope in scopes
            ]
            if targets:
                failed = await self._run_forgets(targets)
                logger.info(LogEvent("forget.retried", count=len(targets), failed=len(failed)))

    def _queue_forget_retry(self, plugin_name: str) -> None:
        """插件 ``plugin_name`` 变了（``startup`` 是启动或调度器重建）：它加载着、还欠着没清的范围时
        马上重试（启动时是表里任何一个加载着的插件）。"""

        owing = [
            name for name in self._forget_pending() if self.plugin_manager.get(name) is not None
        ]
        if plugin_name in owing or (plugin_name == "startup" and owing):
            self.scheduler.add_date_job(FORGET_RETRY_JOB, self._retry_forgets, time.time())
