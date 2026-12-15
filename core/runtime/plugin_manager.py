"""插件的加载和卸载：读清单、导入入口、发布命令和服务，给每次回调建上下文。"""

from __future__ import annotations

import asyncio
import importlib
import importlib.util
import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, cast

from core.runtime.models import PluginManifest, PluginServiceManifest
from core.runtime.plugin_execution import PluginExecutionGate, PluginExecutionPolicy
from core.sdk.address import PeerId
from core.sdk.execution import DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT, PluginDrainResult, PluginSyncBroker
from core.sdk.interfaces import PluginContextProtocol, PluginPrincipal
from core.sdk.router import CommandRouter, CommandSpec
from core.shared.constants import PLUGIN_INIT_TIMEOUT_SECONDS
from core.shared.exceptions import PluginLoadError
from core.shared.log import LogEvent, log_scope


@dataclass(frozen=True, slots=True)
class LoadedPluginService:
    owner   : str
    callback: Callable[..., Any]
    callers : list[str] | None


@dataclass
class LoadedPlugin:
    definition    : PluginManifest
    module        : ModuleType
    execution_gate: PluginExecutionGate
    state         : dict[str, Any] = field(default_factory=dict)


logger = logging.getLogger(__name__)


class PluginManager:
    """启动时读取清单、导入并初始化插件，成功后发布命令和服务；停止时逐个卸载。"""

    def __init__(
        self,
        plugins_dir: Path,
        router: CommandRouter,
        context_factory: Any,
        data_root: Path,
        resolve_owner: Callable[[str], str],
    ) -> None:
        self.plugins_dir = plugins_dir.resolve()
        self.data_root   = data_root.resolve()
        if self.data_root.is_relative_to(self.plugins_dir):
            raise ValueError("plugin data root must be outside the plugin source tree")
        self.router                                                 = router
        self.context_factory                                        = context_factory
        self.resolve_owner                                          = resolve_owner
        self.after_publish: Callable[[str], Awaitable[None]] | None = None
        self._plugins: dict[str, LoadedPlugin]                      = {}
        self._services: dict[str, LoadedPluginService]              = {}
        # 服务名 -> 提供它的插件和清单里的调用规则，提供方没有加载成功时规则也在。
        self._declared: dict[str, tuple[str, PluginServiceManifest]] = {}
        self._execution_policy                                       = PluginExecutionPolicy()
        self._execution_overrides: Mapping[str, Mapping[str, Any]]   = {}
        self._sync_broker                                            = PluginSyncBroker()
        # 自定义插件目录挂进 plugins 包，才能按 plugins.<名字> 导入。
        package_paths = importlib.import_module("plugins").__path__
        if str(self.plugins_dir) not in package_paths:
            package_paths.insert(0, str(self.plugins_dir))

    def _directories(self) -> list[Path]:
        return sorted(
            p
            for p in self.plugins_dir.iterdir()
            if p.is_dir() and not p.name.startswith((".", "__"))
        )

    def _read_manifest(self, directory: Path) -> PluginManifest:
        manifest: PluginManifest = PluginManifest.model_validate_json(
            (directory / "plugin.json").read_bytes()
        )
        if manifest.name != directory.name:
            raise ValueError("manifest name must match directory")
        return manifest

    def storage_plugins(self, hook: str) -> tuple[list[str], list[str]]:
        """声明了清单字段 ``hook`` 的已加载插件，以及留有数据但没有加载、现在核对不了的插件。"""

        names = {p.name for p in self._directories()}
        names.update(
            p.name
            for p in self.data_root.iterdir()
            if p.is_dir() and p.name.isidentifier() and p.name != "scheduled_receipts"
        )
        ready, missing = [], []
        for name in sorted(names):
            loaded = self._plugins.get(name)
            if loaded is not None:
                if getattr(loaded.definition, hook):
                    ready.append(name)
                continue
            if not (self.data_root / name).is_dir() or not any((self.data_root / name).iterdir()):
                continue
            try:
                declared = getattr(self._read_manifest(self.plugins_dir / name), hook)
            except (OSError, ValueError) as exc:
                logger.warning(
                    LogEvent("plugin.storage_manifest_unavailable", plugin=name, error=exc)
                )
                missing.append(name)
                continue
            if declared:
                missing.append(name)
        return ready, missing

    def declare_services(self) -> None:
        """登记所有插件清单里的服务，先加载的插件也能查到后加载的插件怎么授权。"""

        for directory in self._directories():
            try:
                definition = self._read_manifest(directory)
                if definition.enabled:
                    self._declare(definition)
            except (OSError, ValueError, PluginLoadError):
                continue  # 加载这个插件时会再次出错并记下原因

    def _declare(self, definition: PluginManifest) -> None:
        for service in definition.services:
            owner, _ = self._declared.get(service.name, (definition.name, service))
            if owner != definition.name:
                raise PluginLoadError(
                    definition.name, f"Service {service.name} is already provided by {owner}"
                )
            self._declared[service.name] = (definition.name, service)

    def service_rule(self, name: str) -> PluginServiceManifest | None:
        """提供方在清单里写的调用规则；没有插件提供这项服务时为 ``None``。"""

        return self._declared[name][1] if name in self._declared else None

    def service_loaded(self, name: str) -> bool:
        """提供 ``name`` 的插件已经加载，还没有开始卸载。"""

        return name in self._services

    async def load_all(self) -> None:
        self.declare_services()
        for directory in self._directories():
            await self.load_plugin(directory)

    async def load_plugin(self, directory: Path) -> None:
        """加载一个插件目录；失败只记日志，不影响其余插件。"""

        name = directory.name
        try:
            definition = self._read_manifest(directory)
            if not definition.enabled:
                return
            for dependency in definition.dependencies:
                if importlib.util.find_spec(dependency.name) is not None:
                    continue
                if dependency.required:
                    raise PluginLoadError(name, f"Missing dependency: {dependency.name}")
                logger.info(
                    LogEvent(
                        "plugin.manifest.optional_dependency_missing",
                        plugin     = name,
                        dependency = dependency.name,
                    )
                )
            self._declare(definition)
            for service_name in definition.uses_services:
                rule = self.service_rule(service_name)
                if rule is not None and rule.callers is not None and name not in rule.callers:
                    raise PluginLoadError(
                        name, f"Service {service_name} does not accept this plugin"
                    )
            module_name = f"plugins.{name}.{definition.entry.removesuffix('.py').replace('/', '.')}"
            module      = importlib.import_module(module_name)
            services    = self._bind_declared_services(definition, module)
            if any(self.provider(role) for role in definition.message_roles):
                raise PluginLoadError(name, "Duplicate message provider")
            exempt = (
                {"timeout_seconds": 0}
                if "execution_timeout_exempt" in definition.capabilities
                else {}
            )
            gate = PluginExecutionGate(
                definition.concurrency,
                plugin_name = name,
                policy      = self._execution_policy.override(
                    {**exempt, **self._execution_overrides.get(name, {})}
                ),
                sync_broker   = self._sync_broker,
                resolve_owner = self.resolve_owner,
            )
            commands = [
                CommandSpec.from_manifest(name, command.model_dump(), module.handle, gate)
                for command in definition.commands
            ]
            self._plugins[name] = LoadedPlugin(definition, module, gate)
            try:
                context = self.build_context(name)
                if init := getattr(module, "init", None):
                    if not inspect.iscoroutinefunction(init):
                        raise TypeError("init must be async")
                    with log_scope(None):
                        await asyncio.wait_for(
                            gate.run(lambda: init(context)), PLUGIN_INIT_TIMEOUT_SECONDS
                        )
                self.router.replace_plugin(name, commands)
            except Exception:
                await self.unload_plugin(name, drain_timeout_seconds=PLUGIN_INIT_TIMEOUT_SECONDS)
                self._plugins.pop(name, None)
                raise
            self._services.update(services)
            if self.after_publish is not None:
                await self.after_publish(name)
        except Exception as exc:
            logger.error(LogEvent("plugin.load.failed", plugin=name, error=exc))

    async def unload_plugin(self, name: str, *, drain_timeout_seconds: float | None = None) -> None:
        """停止插件：先收回命令和服务，等进行中的回调退出，再调用 ``shutdown``。

        期限内没有排空时插件留在 ``_plugins`` 里，由停机流程报告。
        """

        loaded = self._plugins.get(name)
        if loaded is None:
            return
        gate    = loaded.execution_gate
        timeout = (
            self.execution_drain_timeout_seconds
            if drain_timeout_seconds is None
            else drain_timeout_seconds
        )
        loop     = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        gate.close_admission()
        self.router.clear_plugin(name)
        self._services = {n: s for n, s in self._services.items() if s.owner != name}
        if not (await gate.close(timeout_seconds=timeout)).drained:
            return
        if (shutdown := getattr(loaded.module, "shutdown", None)) is not None:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return
            context = self.build_context(name)
            with log_scope(None):
                await asyncio.wait_for(
                    gate.run(lambda: shutdown(context), allow_closed=True), remaining
                )
        if (await gate.close(timeout_seconds=max(0, deadline - loop.time()))).drained:
            del self._plugins[name]

    def configure_execution(self, settings: Mapping[str, Any]) -> None:
        """读入配置入口校验过的 ``plugin_execution``。"""

        self._execution_policy    = PluginExecutionPolicy().override(settings)
        self._execution_overrides = settings.get("overrides", {})
        self._sync_broker.configure(
            global_queue_limit=settings.get(
                "global_sync_queue_limit", DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT
            )
        )

    @property
    def execution_drain_timeout_seconds(self) -> float:
        """所有插件卸载和线程池关闭共用的排空期限。"""

        return self._execution_policy.drain_timeout_seconds

    async def close(self, timeout_seconds: float) -> PluginDrainResult:
        """所有插件卸载后关闭同步线程池，等线程退出。"""

        return await self._sync_broker.close(timeout_seconds=timeout_seconds)

    def provider(self, role: str) -> str:
        return next(
            (
                name
                for name, plugin in self._plugins.items()
                if role in plugin.definition.message_roles
            ),
            "",
        )

    def list_plugins(self) -> list[str]:
        return sorted(self._plugins)

    def get(self, name: str) -> LoadedPlugin | None:
        return self._plugins.get(name)

    @staticmethod
    def _bind_declared_services(
        definition: PluginManifest, module: ModuleType
    ) -> dict[str, LoadedPluginService]:
        for hook_kind in ("forget", "owner_data"):
            callback_name = getattr(definition, hook_kind)
            if callback_name is not None and not callable(getattr(module, callback_name, None)):
                raise PluginLoadError(
                    definition.name,
                    f"Declared {hook_kind} callback is unavailable: {callback_name}",
                )
        if definition.web is not None and not callable(getattr(module, definition.web.app, None)):
            raise PluginLoadError(
                definition.name, f"Declared web app is unavailable: {definition.web.app}"
            )
        bindings: dict[str, LoadedPluginService] = {}
        for service in definition.services:
            callback = getattr(module, service.callback, None)
            if not callable(callback):
                raise PluginLoadError(
                    definition.name, f"Declared service callback is unavailable: {service.callback}"
                )
            bindings[service.name] = LoadedPluginService(definition.name, callback, service.callers)
        return bindings

    def resolve_service(
        self, *, caller_plugin: str, service_name: str
    ) -> tuple[LoadedPlugin, LoadedPluginService]:
        """找到服务的提供方，并按清单核对调用方；没有已加载的提供方或不许调用时抛错。"""

        # 卸载时先关执行门再收回服务，还在表里的提供方都接受调用。
        binding = self._services.get(service_name)
        if binding is None:
            raise RuntimeError(f"plugin service is unavailable: {service_name}")
        loaded  = self._plugins[binding.owner]
        callers = binding.callers
        # 已注册的调用方每次按当前清单复核，旧上下文不能越过撤销和关闭。
        caller  = self._plugins.get(caller_plugin)
        allowed = caller_plugin in callers if callers is not None else caller is not None
        if caller is not None:
            allowed = (
                allowed
                and not caller.execution_gate.closed
                and service_name in caller.definition.uses_services
            )
        if not allowed:
            raise PermissionError(
                f"plugin {caller_plugin} is not allowed to call service {service_name}"
            )
        return loaded, binding

    def build_context(
        self,
        plugin_name: str,
        user_id: PeerId | None            = None,
        group_id: PeerId | None           = None,
        request_id: str | None            = None,
        principal: PluginPrincipal | None = None,
    ) -> PluginContextProtocol:
        """给插件的一次回调建上下文，按插件声明签发能力和服务。"""

        # 数据目录只在 data_root 下建，插件源码目录里的同名目录不动。
        data_dir = self.data_root / plugin_name
        data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        loaded = self._plugins.get(plugin_name)
        return cast(
            PluginContextProtocol,
            self.context_factory(
                plugin_name,
                self.plugins_dir / plugin_name,
                data_dir,
                loaded.state if loaded else {},
                user_id,
                group_id,
                request_id,
                principal,
                frozenset(loaded.definition.capabilities if loaded else ()),
                frozenset(loaded.definition.uses_services if loaded else ()),
            ),
        )

    def loaded_plugins(self) -> list[LoadedPlugin]:
        return list(self._plugins.values())
