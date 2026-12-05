# 插件运行期控制：执行策略、服务绑定和旧代排空统一收口。
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Awaitable


import asyncio
import logging
import math
import re
import time
from collections.abc import Callable, Mapping
from types import MappingProxyType, ModuleType
from typing import Any, cast

from .exceptions import PluginLoadError
from .log import LogEvent
from .plugin_data import PluginDataMixin
from .plugin_execution import (
    DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT,
    DEFAULT_SYNC_WORKERS,
    MAX_GLOBAL_SYNC_QUEUE_LIMIT,
    PluginCallbackFatalError,
    PluginConcurrency,
    PluginExecutionDrainResult,
    PluginExecutionGate,
    PluginExecutionPolicy,
    PluginSyncBroker,
    PluginSyncBrokerDrainResult,
)
from .plugin_manager_support import (
    _MIN_PLUGIN_POLL_INTERVAL_SECONDS,
    LoadedPlugin,
    LoadedPluginService,
    PluginDefinition,
    _LifecycleTaskOutcome,
)

logger = logging.getLogger(__name__)


def _reason_code(reason: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", reason).strip("_")


class PluginRuntimeMixin(PluginDataMixin):
    # 由组合类实际提供的成员；这里只为类型检查声明契约，运行时不存在。
    if TYPE_CHECKING:
        _change_handlers: list[Any]

        _deferred_lifecycle_errors: dict[str, list[BaseException]]

        _execution_gates: dict[str, PluginExecutionGate]

        def _log_watch_error(
            self,
            bucket: str,
            name: str,
            exc: BaseException,
            *,
            level: int = logging.WARNING,
            **fields: object,
        ) -> None:
            raise NotImplementedError

        def _plugin_runtime_names(self) -> set[str]:
            raise NotImplementedError

        def _release_import_paths(self) -> None:
            raise NotImplementedError

        _watch_waiters: set[tuple[asyncio.AbstractEventLoop, asyncio.Event]]

        _watch_waiters_lock: Any

        router: Any
    _plugins             : dict[str, LoadedPlugin]
    _quarantined_plugins : set[str]
    _services            : dict[str, LoadedPluginService]
    _poll_interval       : float
    _poll_revision       : int
    _sync_broker         : PluginSyncBroker
    _purge_plugin_modules: Callable[[str], dict[str, ModuleType]]

    @staticmethod
    def _is_fatal_base_exception(exc: BaseException) -> bool:
        return not isinstance(exc, (Exception, asyncio.CancelledError))

    @staticmethod
    async def _capture_lifecycle(awaitable: Awaitable[Any]) -> _LifecycleTaskOutcome:
        """在受管任务中保存 SystemExit 等致命异常，等到收尾完成再传播。"""

        try:
            return _LifecycleTaskOutcome(value=await awaitable)
        except BaseException as exc:
            return _LifecycleTaskOutcome(error=exc)

    @staticmethod
    def _unwrap_lifecycle_outcome(value: Any) -> Any:
        if isinstance(value, BaseException):
            raise value
        if isinstance(value, _LifecycleTaskOutcome):
            if value.error is not None:
                error = value.error
                if isinstance(error, PluginCallbackFatalError):
                    raise error.original from error
                raise error
            return value.value
        return value

    @classmethod
    def _raise_preferred_lifecycle_error(
        cls,
        primary: BaseException,
        cleanup: BaseException,
    ) -> None:
        """优先传播致命异常，以次要故障作为异常原因保留。"""

        if cls._is_fatal_base_exception(cleanup):
            raise cleanup from primary
        if cls._is_fatal_base_exception(primary):
            raise primary from cleanup
        if isinstance(cleanup, asyncio.CancelledError):
            raise cleanup from primary
        if isinstance(primary, asyncio.CancelledError):
            raise primary from cleanup
        raise cleanup from primary

    def on_change(self, handler) -> None:
        self._change_handlers.append(handler)

    @staticmethod
    def _parse_poll_interval(poll_interval: Any) -> float | None:
        if isinstance(poll_interval, bool):
            return None
        try:
            parsed = float(poll_interval)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(parsed) or parsed <= 0:
            return None
        return max(_MIN_PLUGIN_POLL_INTERVAL_SECONDS, parsed)

    def update_poll_interval(self, poll_interval: float) -> bool:
        parsed = self._parse_poll_interval(poll_interval)
        if parsed is None:
            self._log_watch_error(
                "poll-interval",
                "plugin.watch.invalid_poll_interval",
                ValueError("invalid poll interval"),
                value=poll_interval,
            )
            return False
        with self._watch_waiters_lock:
            changed             = parsed != self._poll_interval
            self._poll_interval = parsed
            if not changed:
                return False
            self._poll_revision += 1
            waiters = tuple(self._watch_waiters)
        for loop, wakeup in waiters:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(wakeup.set)
            except RuntimeError:
                # A generation can unregister while a cross-thread config
                # update is publishing.  Its finally block remains the owner
                # of cleanup. The next generation snapshots the latest value.
                continue
        return changed

    def configure_execution(self, raw_policy: Mapping[str, Any] | None) -> None:
        raw_policy             = raw_policy if isinstance(raw_policy, Mapping) else {}
        self._execution_policy = PluginExecutionPolicy.from_mapping(raw_policy)
        raw_queue_limit        = raw_policy.get(
            "global_sync_queue_limit",
            DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT,
        )
        if (
            not isinstance(raw_queue_limit, int)
            or isinstance(raw_queue_limit, bool)
            or not 1 <= raw_queue_limit <= MAX_GLOBAL_SYNC_QUEUE_LIMIT
        ):
            self._global_sync_queue_limit = DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT
        else:
            self._global_sync_queue_limit = raw_queue_limit
        if not self._sync_broker.closed:
            self._sync_broker.configure(
                global_queue_limit=self._global_sync_queue_limit,
            )
        raw_overrides                    = raw_policy.get("overrides", {})
        self._execution_policy_overrides = (
            {
                name: dict(values)
                for name, values in raw_overrides.items()
                if isinstance(name, str) and isinstance(values, Mapping)
            }
            if isinstance(raw_overrides, Mapping)
            else {}
        )

        for name, gate in self._execution_gates.items():
            gate.set_policy(self._execution_policy_for(name, self._runtime_capabilities(name)))

    @property
    def execution_drain_timeout_seconds(self) -> float:
        """所有插件卸载和线程池关闭共用全局排空期限。仅在调用方未指定期限时采用单插件门控覆盖值。"""

        return float(self._execution_policy.drain_timeout_seconds)

    def _ensure_execution_broker(self) -> PluginSyncBroker:
        """上一线程池完全排空后才允许重建。"""

        broker = self._sync_broker
        if not broker.closed:
            return broker
        runtime_names = self._plugin_runtime_names()
        if runtime_names:
            raise RuntimeError(
                "plugin sync broker is closed while runtimes remain: "
                + ", ".join(sorted(runtime_names))
            )
        if not broker.drained:
            raise RuntimeError("plugin sync broker still owns undrained callbacks")
        broker = PluginSyncBroker(
            max_workers        = DEFAULT_SYNC_WORKERS,
            global_queue_limit = self._global_sync_queue_limit,
        )
        self._sync_broker = broker
        return broker

    def _new_execution_gate(
        self,
        mode: PluginConcurrency,
        plugin_name: str,
        capabilities: frozenset[str] = frozenset(),
    ) -> PluginExecutionGate:
        return PluginExecutionGate(
            mode,
            plugin_name = plugin_name,
            policy      = self._execution_policy_for(plugin_name, capabilities),
            sync_broker = self._ensure_execution_broker(),
        )

    async def close_execution_broker(
        self,
        timeout_seconds: float | None = None,
    ) -> PluginSyncBrokerDrainResult:
        runtime_names = self._plugin_runtime_names()
        if runtime_names:
            raise RuntimeError(
                "cannot close plugin sync broker while runtimes remain: "
                + ", ".join(sorted(runtime_names))
            )
        timeout = (
            self._execution_policy.drain_timeout_seconds
            if timeout_seconds is None
            else max(0.0, float(timeout_seconds))
        )
        return await self._sync_broker.close(timeout_seconds=timeout)

    async def close(
        self,
        timeout_seconds: float | None = None,
    ) -> PluginSyncBrokerDrainResult:
        result = await self.close_execution_broker(timeout_seconds=timeout_seconds)
        if result.drained:
            self._release_import_paths()
        return result

    def _runtime_capabilities(self, plugin_name: str) -> frozenset[str]:
        loaded = self._plugins.get(plugin_name)
        if loaded is not None:
            return loaded.definition.capabilities
        return frozenset()

    def _execution_policy_for(
        self,
        plugin_name: str,
        capabilities: frozenset[str] = frozenset(),
    ) -> PluginExecutionPolicy:
        manifest_defaults: dict[str, Any] = {}
        if "execution_timeout_exempt" in capabilities:
            manifest_defaults["timeout_seconds"] = 0
        return PluginExecutionPolicy.from_mapping(
            {
                **manifest_defaults,
                **self._execution_policy_overrides.get(plugin_name, {}),
            },
            fallback=self._execution_policy,
        )

    def _notify_change(self, name: str) -> None:
        for handler in self._change_handlers:
            try:
                handler(name)
            except Exception as exc:
                logger.warning(LogEvent("plugin.change_handler.failed", plugin=name, error=exc))

    def list_plugins(self) -> list[str]:
        return sorted(self._plugins.keys())

    def list_runtime_plugins(self) -> list[str]:
        return sorted(self._plugin_runtime_names())

    def _quarantine_generation(
        self,
        name: str,
        plugin: LoadedPlugin | None,
        gate: PluginExecutionGate,
        result: PluginExecutionDrainResult | None = None,
        *,
        phase: str,
        reason: str,
        discard_registered_plugin: bool = False,
    ) -> None:
        """保留未结束回调所属的代。撤下命令后，插件的服务也会由隔离状态拒绝调用。"""

        pending = result is not None and not result.drained
        if discard_registered_plugin or (plugin is None and not pending):
            self._plugins.pop(name, None)
            self._unregister_services_owned_by(name)
        if plugin is not None:
            plugin.execution_gate = gate
            self._plugins[name]   = plugin
        self._execution_gates[name] = gate
        self.router.clear_plugin(name)
        self._quarantined_plugins.add(name)
        details: dict[str, Any] = {"reason_code": _reason_code(reason)}
        if result is not None and not result.drained:
            details = {
                "pending_async": result.pending_async_tasks,
                "pending_sync" : result.pending_sync_callbacks,
                "waited_s"     : round(result.waited_seconds, 2),
            }
        logger.warning(
            LogEvent("plugin.quarantined", plugin=name, phase=_reason_code(phase), **details)
        )
        self._notify_change(name)

    async def _purge_generation_modules_async(
        self,
        name: str,
        plugin: LoadedPlugin | None,
        gate: PluginExecutionGate,
        *,
        phase: str,
    ) -> dict[str, ModuleType]:
        try:
            return cast(
                dict[str, ModuleType],
                await self._await_uncancellable_thread_transaction(
                    self._purge_plugin_modules,
                    name,
                ),
            )
        except BaseException as exc:
            self._quarantine_generation(
                name,
                plugin,
                gate,
                None,
                phase                     = phase,
                reason                    = f"module purge failed ({type(exc).__name__})",
                discard_registered_plugin = plugin is None,
            )
            raise

    async def _await_uncancellable_thread_transaction(
        self,
        callback: Callable[..., Any],
        /,
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """先等修改状态的工作线程终止，再向上传播中断。"""

        worker = asyncio.create_task(asyncio.to_thread(callback, *args, **kwargs))
        interrupted: BaseException | None = None
        current_task = asyncio.current_task()
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError as exc:
                if current_task is not None and getattr(current_task, "cancelling", lambda: 0)():
                    interrupted = interrupted or exc
                if worker.done():
                    break
            except BaseException:
                # A non-cancellation error originates from the now-terminal
                # worker and is re-raised from ``worker.result()`` below.
                break
        try:
            result = worker.result()
        except BaseException as worker_error:
            if interrupted is not None:
                self._raise_preferred_lifecycle_error(interrupted, worker_error)
            raise
        if interrupted is not None:
            raise interrupted
        return result

    async def _close_generation_gate(
        self,
        name: str,
        plugin: LoadedPlugin | None,
        gate: PluginExecutionGate,
        *,
        phase: str,
        discard_registered_plugin: bool = False,
        shutdown_deadline: float | None = None,
    ) -> PluginExecutionDrainResult:
        """先同步关闭准入，再由受保护的子任务限时排空。取消须等本代次的状态和门控一同隔离后才传播。"""

        gate.close_admission()
        close_timeout = (
            None if shutdown_deadline is None else max(0.0, shutdown_deadline - time.monotonic())
        )
        close_task = asyncio.create_task(
            self._capture_lifecycle(gate.close(timeout_seconds=close_timeout))
        )
        interrupted: BaseException | None              = None
        result     : PluginExecutionDrainResult | None = None

        while result is None:
            try:
                result = self._unwrap_lifecycle_outcome(await asyncio.shield(close_task))
            except BaseException as exc:
                if not close_task.done():
                    interrupted = interrupted or exc
                    continue
                try:
                    result = self._unwrap_lifecycle_outcome(close_task.result())
                except BaseException as close_exc:
                    self._quarantine_generation(
                        name,
                        plugin,
                        gate,
                        None,
                        phase=phase,
                        reason=f"gate close failed ({type(close_exc).__name__})",
                        discard_registered_plugin=discard_registered_plugin,
                    )
                    if self._is_fatal_base_exception(close_exc):
                        if interrupted is not None:
                            raise close_exc from interrupted
                        raise
                    if interrupted is not None:
                        raise interrupted from close_exc
                    raise
                interrupted = interrupted or exc

        if not result.drained:
            self._quarantine_generation(
                name,
                plugin,
                gate,
                result,
                phase                     = phase,
                reason                    = "gate drain did not complete",
                discard_registered_plugin = discard_registered_plugin,
            )
        deferred_fatal = gate.consume_deferred_fatal_error()
        if deferred_fatal is not None:
            # Preserve the fatal outcome, but let the lifecycle owner finish
            # shutdown/purge first.  Public lifecycle entry points replay it
            # only after cleanup is terminal.
            self._deferred_lifecycle_errors.setdefault(name, []).append(deferred_fatal)
        if interrupted is not None:
            if result.drained:
                self._quarantine_generation(
                    name,
                    plugin,
                    gate,
                    result,
                    phase=phase,
                    reason=f"gate close interrupted ({type(interrupted).__name__})",
                    discard_registered_plugin=discard_registered_plugin,
                )
            raise interrupted
        return result

    def get(self, name: str) -> LoadedPlugin | None:
        return self._plugins.get(name)

    @staticmethod
    def _bind_declared_services(
        definition: PluginDefinition,
        module: ModuleType,
    ) -> Mapping[str, LoadedPluginService]:
        if definition.forget is not None and not callable(getattr(module, definition.forget, None)):
            raise PluginLoadError(
                definition.name, f"Declared forget callback is unavailable: {definition.forget}"
            )
        bindings: dict[str, LoadedPluginService] = {}
        for service in definition.services:
            callback = getattr(module, service.callback, None)
            if not callable(callback):
                raise PluginLoadError(
                    definition.name,
                    f"Declared service callback is unavailable: {service.callback}",
                )
            bindings[service.name] = LoadedPluginService(
                owner      = definition.name,
                definition = service,
                callback   = callback,
            )
        return MappingProxyType(bindings)

    def _unregister_services_owned_by(self, plugin_name: str) -> None:
        for service_name, binding in list(self._services.items()):
            if binding.owner == plugin_name:
                self._services.pop(service_name, None)

    def resolve_service(
        self,
        *,
        caller_plugin: str,
        service_name: str,
        granted_capabilities: frozenset[str] = frozenset(),
    ) -> tuple[LoadedPlugin, LoadedPluginService]:
        """Core 解析当前已绑定的服务并复核生命周期状态。插件只取得固定类型的能力对象。"""

        binding = self._services.get(service_name)
        if binding is None:
            raise RuntimeError(f"plugin service is unavailable: {service_name}")
        loaded = self._plugins.get(binding.owner)
        if loaded is None or loaded.services.get(service_name) is not binding:
            raise RuntimeError(f"plugin service is stale: {service_name}")
        gate = loaded.execution_gate
        if (
            not loaded.definition.enabled
            or binding.owner in self._quarantined_plugins
            or gate.closed
        ):
            raise RuntimeError(f"plugin service is not accepting calls: {service_name}")
        callers = binding.definition.callers
        # 开放服务按调用方当前加载的 plugin.json 判断：uses_services 里声明了它才能调用。
        caller  = self._plugins.get(caller_plugin)
        allowed = (
            caller is not None and service_name in caller.definition.uses_services
            if callers is None
            else caller_plugin in callers
        )
        if not allowed:
            raise PermissionError(
                f"plugin {caller_plugin} is not allowed to call service {service_name}"
            )
        required = binding.definition.required_capability
        if required is not None and required not in granted_capabilities:
            raise PermissionError(f"service {service_name} requires capability {required}")
        return loaded, binding
