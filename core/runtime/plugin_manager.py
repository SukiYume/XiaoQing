from __future__ import annotations

import asyncio
import importlib
import importlib.machinery
import importlib.util
import inspect
import logging
import os
import stat
import sys
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from types import MappingProxyType, ModuleType
from typing import Any, cast

from core.runtime.models import (
    PluginManifest,
    PluginServiceManifest,
    canonical_plugin_name,
    canonical_python_entry,
    canonical_relative_path,
    service_rule,
)
from core.runtime.plugin_execution import (
    PluginConcurrency,
    PluginExecutionGate,
    PluginExecutionPolicy,
    invoke_loaded_plugin,
)
from core.sdk.execution import (
    DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT,
    DEFAULT_SYNC_WORKERS,
    MAX_GLOBAL_SYNC_QUEUE_LIMIT,
    PluginDrainResult,
    PluginSyncBroker,
)
from core.sdk.interfaces import PluginContextProtocol, PluginPrincipal
from core.sdk.router import CommandRouter, CommandSpec
from core.shared.constants import PLUGIN_INIT_TIMEOUT_SECONDS
from core.shared.exceptions import PluginLoadError
from core.shared.lifecycle import LazyAsyncLock
from core.shared.log import LogEvent, log_scope


class PluginPathError(ValueError):
    pass


def is_link_like(metadata: object) -> bool:
    mode         = getattr(metadata, "st_mode", 0)
    attributes   = getattr(metadata, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return stat.S_ISLNK(mode) or bool(reparse_flag and attributes & reparse_flag)


def _reject_link_components(root: Path, relative: str, description: str) -> Path:
    current = root
    for part in PurePosixPath(relative).parts:
        current = current / part
        try:
            metadata = current.lstat()
        except OSError as exc:
            raise PluginPathError(f"cannot inspect {description}") from exc
        if is_link_like(metadata):
            raise PluginPathError(f"{description} traverses a link or reparse point")
    return current


def _resolved_root(root: Path, description: str, *, reject_link: bool) -> Path:
    try:
        metadata = root.lstat()
        if reject_link and is_link_like(metadata):
            raise PluginPathError(f"{description} root must not be a link")
        resolved = root.resolve(strict=True)
    except OSError as exc:
        raise PluginPathError(f"cannot resolve {description} root") from exc
    if not resolved.is_dir():
        raise PluginPathError(f"{description} root must be a directory")
    return resolved


def _resolve_contained(
    root: Path, relative: str, *, description: str, reject_root_link: bool, want_dir: bool
) -> Path:
    """解析 root 下的相对路径：拒绝越界、链接分量和 root 本身，并检查目标类型。"""

    try:
        normalized = canonical_relative_path(relative, description=description)
    except ValueError as exc:
        raise PluginPathError(str(exc)) from exc
    root_path = Path(root)
    resolved_root = _resolved_root(root_path, description, reject_link=reject_root_link)
    candidate = _reject_link_components(root_path, normalized, description)
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(resolved_root)
    except (OSError, ValueError) as exc:
        raise PluginPathError(f"{description} escapes its root") from exc
    if resolved == resolved_root or not (resolved.is_dir() if want_dir else resolved.is_file()):
        kind = "a directory" if want_dir else "an ordinary file"
        raise PluginPathError(f"{description} must be {kind} below its root")
    return resolved


def resolve_contained_regular_file(
    root: Path, relative: str, *, description: str = "file", reject_root_link: bool = True
) -> Path:
    return _resolve_contained(
        root, relative, description=description, reject_root_link=reject_root_link, want_dir=False
    )


def resolve_contained_directory(
    root: Path, relative: str, *, description: str = "directory", reject_root_link: bool = True
) -> Path:
    return _resolve_contained(
        root, relative, description=description, reject_root_link=reject_root_link, want_dir=True
    )


def resolve_plugin_root(plugins_dir: Path, plugin_dir: Path) -> Path:
    plugins_path = Path(plugins_dir)
    candidate    = Path(plugin_dir)
    try:
        name = canonical_plugin_name(candidate.name)
    except ValueError as exc:
        raise PluginPathError(str(exc)) from exc
    if candidate.absolute().parent != plugins_path.absolute():
        raise PluginPathError("plugin directory must be one direct child")
    return resolve_contained_directory(
        plugins_path, name, description="plugin directory", reject_root_link=False
    )


def resolve_plugin_entry(plugins_dir: Path, plugin_dir: Path, raw_entry: str) -> Path:
    try:
        entry = canonical_python_entry(raw_entry)
    except ValueError as exc:
        raise PluginPathError(str(exc)) from exc
    plugin_root = resolve_plugin_root(plugins_dir, plugin_dir)
    return resolve_contained_regular_file(plugin_root, entry, description="plugin entry")


def validate_plugin_module_origin(origin: str | None, expected_entry: Path) -> Path:
    if not isinstance(origin, str) or not origin or origin in {"built-in", "frozen"}:
        raise PluginPathError("plugin module has no source origin")
    try:
        expected = Path(expected_entry).resolve(strict=True)
        actual = Path(origin).resolve(strict=True)
    except OSError as exc:
        raise PluginPathError("plugin module origin cannot be resolved") from exc
    if not expected.is_file() or not actual.is_file() or not os.path.samefile(expected, actual):
        raise PluginPathError("plugin module origin does not match its entry")
    return expected


@dataclass
class PluginDefinition:
    name         : str
    version      : str
    entry        : str
    commands     : list[dict[str, Any]]
    schedule     : list[dict[str, Any]]
    concurrency  : PluginConcurrency
    enabled      : bool                                = True  # 插件是否启用
    description  : str | None                          = None
    author       : str | None                          = None
    dependencies : list[str] | None                    = None
    services     : tuple[PluginServiceDefinition, ...] = ()
    uses_services: frozenset[str]                      = frozenset()
    capabilities : frozenset[str]                      = frozenset()
    message_roles: frozenset[str]                      = frozenset()
    # 忘掉一个范围时 Core 调用的入口函数名（manifest 的 ``forget``），没有声明时为 None。
    forget    : str | None = None
    owner_data: str | None = None


@dataclass(frozen=True, slots=True)
class PluginServiceDefinition:
    # callers 为 None 的是开放服务：任何在自己的 uses_services 里声明了它的插件都能调用。
    name               : str
    callback           : str
    callers            : frozenset[str] | None
    required_capability: str | None = None

    @classmethod
    def from_manifest(cls, service: PluginServiceManifest) -> PluginServiceDefinition:
        policy  = service_rule(service.name)
        callers = service.callers or policy.callers
        return cls(
            service.name, service.callback, frozenset(callers) if callers else None, policy.required
        )


@dataclass(frozen=True, slots=True)
class LoadedPluginService:
    owner     : str
    definition: PluginServiceDefinition
    callback  : Callable[..., Any]


@dataclass
class LoadedPlugin:
    definition        : PluginDefinition
    module            : ModuleType
    execution_gate    : PluginExecutionGate
    shutdown_completed: bool                              = False
    services          : Mapping[str, LoadedPluginService] = field(
        default_factory=lambda: MappingProxyType({})
    )


@dataclass(frozen=True, slots=True)
class _PluginDataDirectory:
    data_root    : Path
    path         : Path
    root_identity: os.stat_result
    data_identity: os.stat_result


# 插件在启动时读取清单、导入并初始化，成功后发布命令和服务。


logger = logging.getLogger(__name__)


class PluginManager:
    def __init__(
        self,
        plugins_dir: Path,
        router: CommandRouter,
        context_factory: Any,
        data_root: Path | None = None,
    ):
        self.plugins_dir = plugins_dir.resolve()
        self.data_root   = (data_root or plugins_dir.parent / "data").resolve()
        if self.data_root.is_relative_to(self.plugins_dir):
            raise PluginPathError("plugin data root must be outside the plugin source tree")
        self.router = router
        self.context_factory = context_factory
        self._plugins: dict[str, LoadedPlugin] = {}
        self._closing: dict[str, LoadedPlugin] = {}
        self._services: dict[str, LoadedPluginService] = {}
        self._plugin_states: dict[str, dict[str, Any]] = {}
        self._data_directories: dict[str, _PluginDataDirectory] = {}
        self._execution_gates: dict[str, PluginExecutionGate] = {}
        self._execution_policy = PluginExecutionPolicy()
        self._execution_policy_overrides: dict[str, dict[str, Any]] = {}
        self._global_sync_queue_limit = DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT
        self._sync_broker = PluginSyncBroker(
            max_workers=DEFAULT_SYNC_WORKERS, global_queue_limit=self._global_sync_queue_limit
        )
        self._lifecycle_lock = LazyAsyncLock()
        self.after_publish: Callable[[str], Awaitable[None]] | None = None
        self._package_paths = importlib.import_module("plugins").__path__
        self._added_path = str(self.plugins_dir) not in self._package_paths
        if self._added_path:
            self._package_paths.insert(0, str(self.plugins_dir))

    def _directories(self) -> list[Path]:
        return sorted(
            p
            for p in self.plugins_dir.iterdir()
            if p.is_dir()
            and not p.name.startswith((".", "__"))
            and not p.name.endswith("_deprecated")
        )

    def _read_manifest(self, directory: Path) -> PluginManifest:
        root = resolve_plugin_root(self.plugins_dir, directory)
        path = resolve_contained_regular_file(root, "plugin.json")
        with path.open("rb") as handle:
            payload = handle.read(1024 * 1024 + 1)
        if len(payload) > 1024 * 1024:
            raise ValueError("plugin manifest exceeds 1 MiB")
        manifest: PluginManifest = PluginManifest.model_validate_json(payload)
        if manifest.name != directory.name:
            raise ValueError("manifest name must match directory")
        return manifest

    def storage_plugins(self, field: str) -> list[str]:
        directories = {p.name for p in self._directories()} | set(self._plugins)
        directories.update(
            p.name
            for p in self.data_root.iterdir()
            if p.is_dir() and p.name.isidentifier() and p.name != "scheduled_receipts"
        )
        names = []
        for name in sorted(directories):
            loaded = self.get(name)
            stored = self.has_plugin_data(name)
            if not stored and not loaded:
                continue
            try:
                callback = getattr(self._read_manifest(self.plugins_dir / name), field)
            except (OSError, ValueError) as exc:
                logger.warning(
                    LogEvent("plugin.storage_manifest_unavailable", plugin=name, error=exc)
                )
                if field == "owner_data":
                    raise ValueError(f"无法核对 {name} 的数据归属，请先恢复插件清单。") from exc
                names.append(name)
                continue
            active = getattr(loaded.definition, field) if loaded else None
            if field == "owner_data" and active != callback:
                raise ValueError(f"请先启动或重新加载 {name}，以便核对已有数据。")
            if callback or active:
                names.append(name)
        return names

    def _load_definition(self, directory: Path) -> PluginDefinition:
        manifest = self._read_manifest(directory)
        for dependency in manifest.dependencies:
            if not self._dependency_spec_available(dependency.name):
                if dependency.required:
                    raise PluginLoadError(manifest.name, f"Missing dependency: {dependency.name}")
                logger.info(
                    LogEvent(
                        "plugin.manifest.optional_dependency_missing",
                        plugin     = manifest.name,
                        dependency = dependency.name,
                    )
                )
        return PluginDefinition(
            message_roles = manifest.message_roles,
            name          = manifest.name,
            version       = manifest.version,
            entry         = manifest.entry,
            commands      = [c.model_dump() for c in manifest.commands],
            schedule      = [s.model_dump() for s in manifest.schedule],
            concurrency   = manifest.concurrency,
            enabled       = manifest.enabled,
            description   = manifest.description,
            author        = manifest.author,
            dependencies  = [dependency.name for dependency in manifest.dependencies],
            services      = tuple(
                PluginServiceDefinition.from_manifest(service) for service in manifest.services
            ),
            uses_services = frozenset(manifest.uses_services),
            capabilities  = frozenset(manifest.capabilities),
            forget        = manifest.forget,
            owner_data    = manifest.owner_data,
        )

    @staticmethod
    def _dependency_spec_available(module_name: str) -> bool:
        """查找模块规格时避免导入带点名称的父包。"""

        parts = module_name.split(".")
        if not parts or any(not part.isidentifier() for part in parts) or parts[0] == "plugins":
            return False
        if len(parts) == 1 and parts[0] in sys.builtin_module_names:
            return True

        search_path: list[str] | None = None
        qualified  : list[str]        = []
        for index, part in enumerate(parts):
            qualified.append(part)
            spec = importlib.machinery.PathFinder.find_spec(".".join(qualified), search_path)
            if spec is None:
                return False
            if index == len(parts) - 1:
                return True
            locations = spec.submodule_search_locations
            if locations is None:
                return False
            search_path = list(locations)
        return False

    async def load_all(self) -> None:
        for directory in self._directories():
            await self.load_plugin(directory)

    async def load_plugin(self, directory: Path) -> None:
        name = directory.name
        async with self._lifecycle_lock.get():
            if name in self._execution_gates:
                return
            try:
                definition = self._load_definition(directory)
                if not definition.enabled:
                    return
                entry       = resolve_plugin_entry(self.plugins_dir, directory, definition.entry)
                module_name = (
                    f"plugins.{name}.{definition.entry.removesuffix('.py').replace('/', '.')}"
                )
                # find_spec 会导入父包；先逐层核对包来源，避免执行根目录以外的初始化文件。
                package = "plugins"
                parent  = self.plugins_dir
                for part in entry.parent.relative_to(parent).parts:
                    parent       = parent / part
                    package      = f"{package}.{part}"
                    package_spec = importlib.util.find_spec(package)
                    locations    = package_spec.submodule_search_locations if package_spec else None
                    if locations is None or parent not in {
                        Path(path).resolve() for path in locations
                    }:
                        raise PluginPathError("plugin package origin does not match its directory")
                    if package_spec is not None and package_spec.origin is not None:
                        init_path = resolve_contained_regular_file(parent, "__init__.py")
                        validate_plugin_module_origin(package_spec.origin, init_path)
                spec = importlib.util.find_spec(module_name)
                validate_plugin_module_origin(spec.origin if spec else None, entry)
                module = importlib.import_module(module_name)
                validate_plugin_module_origin(module.__file__, entry)
                services = self._bind_declared_services(definition, module)
                if any(self.provider(role) for role in definition.message_roles):
                    raise PluginLoadError(name, "Duplicate message provider")
                if self._services.keys() & services.keys():
                    raise PluginLoadError(name, "Duplicate service")
                gate = self._new_execution_gate(
                    definition.concurrency, name, definition.capabilities
                )
                commands = [
                    CommandSpec.from_manifest(name, command, module.handle, gate)
                    for command in definition.commands
                ]
                loaded = LoadedPlugin(definition, module, gate, services=services)
                self._execution_gates[name] = gate
                try:
                    context = self.build_context(name, definition=definition)
                    if init := getattr(module, "init", None):
                        if not inspect.iscoroutinefunction(init):
                            raise TypeError("init must be async")
                        with log_scope(None):
                            await asyncio.wait_for(
                                gate.run(lambda: init(context)), PLUGIN_INIT_TIMEOUT_SECONDS
                            )
                    self.router.replace_plugin(name, commands)
                except BaseException:
                    self._closing[name] = loaded
                    await self._stop_plugin(name, loaded, PLUGIN_INIT_TIMEOUT_SECONDS)
                    raise
                self._plugins[name] = loaded
                self._services.update(services)
                if self.after_publish is not None:
                    await self.after_publish(name)
            except Exception as exc:
                logger.error(LogEvent("plugin.load.failed", plugin=name, error=exc))

    async def unload_plugin(self, name: str, *, drain_timeout_seconds: float | None = None) -> None:
        async with self._lifecycle_lock.get():
            loaded = self._closing.get(name) or self._plugins.get(name)
            if loaded:
                timeout = (
                    self.execution_drain_timeout_seconds
                    if drain_timeout_seconds is None
                    else drain_timeout_seconds
                )
                await self._stop_plugin(name, loaded, timeout)

    async def _stop_plugin(self, name: str, loaded: LoadedPlugin, timeout: float) -> None:
        gate     = loaded.execution_gate
        deadline = asyncio.get_running_loop().time() + timeout
        gate.close_admission()
        self.router.clear_plugin(name)
        self._unregister_services_owned_by(name)
        self._closing[name] = loaded
        self._plugins.pop(name, None)
        if not (await gate.close(timeout_seconds=timeout)).drained:
            return
        shutdown = getattr(loaded.module, "shutdown", None)
        if shutdown is not None and not loaded.shutdown_completed:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return
            context = self.build_context(name, definition=loaded.definition)
            with log_scope(None):
                await asyncio.wait_for(
                    invoke_loaded_plugin(loaded, lambda: shutdown(context), allow_closed=True),
                    remaining,
                )
            loaded.shutdown_completed = True
        if not (
            await gate.close(timeout_seconds=max(0, deadline - asyncio.get_running_loop().time()))
        ).drained:
            return
        self._closing.pop(name, None)
        self._execution_gates.pop(name, None)
        self._plugin_states.pop(name, None)
        self._data_directories.pop(name, None)

    def configure_execution(self, raw_policy: Mapping[str, Any] | None) -> None:
        raw_policy = raw_policy if isinstance(raw_policy, Mapping) else {}
        self._execution_policy = PluginExecutionPolicy.from_mapping(raw_policy)
        raw_queue_limit = raw_policy.get("global_sync_queue_limit", DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT)
        if (
            not isinstance(raw_queue_limit, int)
            or isinstance(raw_queue_limit, bool)
            or not 1 <= raw_queue_limit <= MAX_GLOBAL_SYNC_QUEUE_LIMIT
        ):
            self._global_sync_queue_limit = DEFAULT_GLOBAL_SYNC_QUEUE_LIMIT
        else:
            self._global_sync_queue_limit = raw_queue_limit
        if not self._sync_broker.closed:
            self._sync_broker.configure(global_queue_limit=self._global_sync_queue_limit)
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

    @property
    def execution_drain_timeout_seconds(self) -> float:
        """所有插件卸载和线程池关闭共用全局排空期限。仅在调用方未指定期限时采用单插件门控覆盖值。"""

        return float(self._execution_policy.drain_timeout_seconds)

    def _ensure_execution_broker(self) -> PluginSyncBroker:
        """上一线程池完全排空后才允许重建。"""

        broker = self._sync_broker
        if not broker.closed:
            return broker
        runtime_names = self._execution_gates.keys()
        if runtime_names:
            raise RuntimeError(
                "plugin sync broker is closed while runtimes remain: "
                + ", ".join(sorted(runtime_names))
            )
        if not broker.drained:
            raise RuntimeError("plugin sync broker still owns undrained callbacks")
        broker = PluginSyncBroker(
            max_workers=DEFAULT_SYNC_WORKERS, global_queue_limit=self._global_sync_queue_limit
        )
        self._sync_broker = broker
        return broker

    def _new_execution_gate(
        self, mode: PluginConcurrency, plugin_name: str, capabilities: frozenset[str] = frozenset()
    ) -> PluginExecutionGate:
        return PluginExecutionGate(
            mode,
            plugin_name = plugin_name,
            policy      = self._execution_policy_for(plugin_name, capabilities),
            sync_broker = self._ensure_execution_broker(),
        )

    async def close_execution_broker(
        self, timeout_seconds: float | None = None
    ) -> PluginDrainResult:
        runtime_names = self._execution_gates.keys()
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

    async def close(self, timeout_seconds: float | None = None) -> PluginDrainResult:
        result = await self.close_execution_broker(timeout_seconds=timeout_seconds)
        if result.drained and self._added_path and str(self.plugins_dir) in self._package_paths:
            self._package_paths.remove(str(self.plugins_dir))
            self._added_path = False
        return result

    def _execution_policy_for(
        self, plugin_name: str, capabilities: frozenset[str] = frozenset()
    ) -> PluginExecutionPolicy:
        manifest_defaults: dict[str, Any] = {}
        if "execution_timeout_exempt" in capabilities:
            manifest_defaults["timeout_seconds"] = 0
        return PluginExecutionPolicy.from_mapping(
            {**manifest_defaults, **self._execution_policy_overrides.get(plugin_name, {})},
            fallback=self._execution_policy,
        )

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
        return sorted(self._plugins.keys())

    def list_runtime_plugins(self) -> list[str]:
        return sorted(self._execution_gates.keys())

    def get(self, name: str) -> LoadedPlugin | None:
        return self._plugins.get(name)

    @staticmethod
    def _bind_declared_services(
        definition: PluginDefinition, module: ModuleType
    ) -> Mapping[str, LoadedPluginService]:
        for hook_kind in ("forget", "owner_data"):
            callback_name = getattr(definition, hook_kind)
            if callback_name is not None and not callable(getattr(module, callback_name, None)):
                raise PluginLoadError(
                    definition.name,
                    f"Declared {hook_kind} callback is unavailable: {callback_name}",
                )
        bindings: dict[str, LoadedPluginService] = {}
        for service in definition.services:
            callback = getattr(module, service.callback, None)
            if not callable(callback):
                raise PluginLoadError(
                    definition.name, f"Declared service callback is unavailable: {service.callback}"
                )
            bindings[service.name] = LoadedPluginService(
                owner=definition.name, definition=service, callback=callback
            )
        return MappingProxyType(bindings)

    def _unregister_services_owned_by(self, plugin_name: str) -> None:
        for service_name, binding in list(self._services.items()):
            if binding.owner == plugin_name:
                self._services.pop(service_name, None)

    def service_caller_guard(self, name: str) -> Callable[[], None]:
        """初始化和运行期签发的服务都跟随这一代调用插件的执行门关闭。"""
        gate = self._execution_gates.get(name)

        def check() -> None:
            if gate is not self._execution_gates.get(name) or gate is not None and gate.closed:
                raise PermissionError("service caller was unloaded")

        return check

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
        if not loaded.definition.enabled or gate.closed:
            raise RuntimeError(f"plugin service is not accepting calls: {service_name}")
        callers = binding.definition.callers
        # 已注册的调用方每次按当前清单复核，旧上下文不能越过撤销和关闭。
        caller  = self._plugins.get(caller_plugin)
        allowed = caller_plugin in callers if callers is not None else caller is not None
        if caller is not None:
            allowed = (
                allowed
                and caller.definition.enabled
                and not caller.execution_gate.closed
                and service_name in caller.definition.uses_services
            )
        if not allowed:
            raise PermissionError(
                f"plugin {caller_plugin} is not allowed to call service {service_name}"
            )
        required = binding.definition.required_capability
        if required is not None and required not in granted_capabilities:
            raise PermissionError(f"service {service_name} requires capability {required}")
        return loaded, binding

    def build_context(
        self,
        plugin_name: str,
        user_id: int | str | None         = None,
        group_id: int | str | None        = None,
        request_id: str | None            = None,
        principal: PluginPrincipal | None = None,
        *,
        definition: PluginDefinition | None = None,
    ) -> PluginContextProtocol:
        """给插件的一次回调建上下文。

        按插件声明签发能力和服务。初始化时插件尚未登记，由加载方传入已校验的 ``definition``。
        """

        plugin_dir = self.plugins_dir / plugin_name
        data_dir   = self._ensure_plugin_data_dir(plugin_name)

        # 获取或创建插件状态
        state = self._plugin_states.setdefault(plugin_name, {})
        if definition is None:
            loaded     = self._plugins.get(plugin_name)
            definition = loaded.definition if loaded is not None else None
        capabilities  = definition.capabilities if definition is not None else frozenset()
        uses_services = definition.uses_services if definition is not None else frozenset()

        return cast(
            PluginContextProtocol,
            self.context_factory(
                plugin_name,
                plugin_dir,
                data_dir,
                state,
                user_id,
                group_id,
                request_id,
                principal,
                capabilities,
                uses_services,
            ),
        )

    def schedule_definitions(self) -> list[LoadedPlugin]:
        return list(self._plugins.values())

    @staticmethod
    def _ensure_private_directory(path: Path, description: str) -> Path:
        """创建 0700 目录并确认它是普通目录而不是链接，返回解析后的真实路径。"""

        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            metadata = path.lstat()
            if is_link_like(metadata) or not stat.S_ISDIR(metadata.st_mode):
                raise PluginPathError(f"{description} must be an ordinary directory")
            return path.resolve(strict=True)
        except PluginPathError:
            raise
        except OSError as exc:
            raise PluginPathError(f"cannot create {description}") from exc

    @staticmethod
    def _verify_data_directory_record(record: _PluginDataDirectory) -> Path:
        """逐上下文核验目录身份，避免每次扫描所有源码。"""

        try:
            current_root = record.data_root.lstat()
            current_data = record.path.lstat()
        except OSError as exc:
            raise PluginPathError("plugin data directory is no longer available") from exc
        if (
            is_link_like(current_root)
            or is_link_like(current_data)
            or not stat.S_ISDIR(current_root.st_mode)
            or not stat.S_ISDIR(current_data.st_mode)
            or not os.path.samestat(record.root_identity, current_root)
            or not os.path.samestat(record.data_identity, current_data)
        ):
            raise PluginPathError("plugin data directory identity changed")
        return record.path

    def _ensure_plugin_data_dir(self, plugin_name: str, *, force: bool = False) -> Path:
        cached = self._data_directories.get(plugin_name)
        if cached is not None and not force:
            return self._verify_data_directory_record(cached)
        # 只给真实存在的插件目录建数据目录。
        resolve_plugin_root(self.plugins_dir, self.plugins_dir / plugin_name)
        data_root = self._ensure_private_directory(self.data_root, "plugin data root")
        try:
            (data_root / canonical_plugin_name(plugin_name)).mkdir(mode=0o700, exist_ok=True)
        except OSError as exc:
            raise PluginPathError("cannot create plugin data directory") from exc
        verified = resolve_contained_directory(
            data_root,
            canonical_plugin_name(plugin_name),
            description      = "plugin data directory",
            reject_root_link = True,
        )
        record = _PluginDataDirectory(
            data_root     = data_root,
            path          = verified,
            root_identity = data_root.lstat(),
            data_identity = verified.lstat(),
        )
        self._verify_data_directory_record(record)
        self._data_directories[plugin_name] = record
        return verified

    def has_plugin_data(self, plugin_name: str) -> bool:
        """``plugin_name`` 的数据目录（``_ensure_plugin_data_dir`` 在数据根下建出、交给它的
        ``context.data_dir``）里有没有东西；不创建目录，目录不在时为假。"""

        try:
            return any((self.data_root / canonical_plugin_name(plugin_name)).iterdir())
        except FileNotFoundError:
            return False
