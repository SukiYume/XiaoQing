"""插件管理器测试共享 fixture、导入和私有 helper。"""

from __future__ import annotations

import importlib
import json
import sys
import textwrap
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import Mock

import pytest

from core.runtime.models import PluginManifest
from core.runtime.plugin_manager import LoadedPlugin, PluginManager
from core.sdk.router import CommandCatalogNode, CommandInvocation, CommandRouter, CommandSpec
from tests.helpers import REPOSITORY_ROOT


@pytest.fixture(autouse=True)
def _isolate_process_global_plugin_import_state(monkeypatch, isolate_plugin_search_path):
    """恢复临时插件的模块与父包绑定。搜索路径由共享夹具复原。"""
    PROBE.reset()
    monkeypatch.setattr(sys, "path", list(sys.path))
    previous = {
        name: module
        for name, module in sys.modules.items()
        if name == "plugins" or name.startswith("plugins.")
    }
    bindings = []
    for name in previous:
        package, _, child = name.rpartition(".")
        parent = previous.get(package)
        if isinstance(parent, ModuleType):
            namespace = ModuleType.__getattribute__(parent, "__dict__")
            bindings.append(
                (namespace, child, {child: namespace[child]} if child in namespace else {})
            )
    yield
    current = {
        name: module
        for name, module in sys.modules.items()
        if name == "plugins" or name.startswith("plugins.")
    }
    for name, module in current.items():
        package, _, child = name.rpartition(".")
        parent = current.get(package)
        if isinstance(parent, ModuleType):
            namespace = ModuleType.__getattribute__(parent, "__dict__")
            if namespace.get(child) is module:
                namespace.pop(child, None)
        sys.modules.pop(name, None)
    sys.modules.update(previous)
    for namespace, child, saved in bindings:
        namespace.pop(child, None)
        namespace.update(saved)


def build_manager(tmp_path: Path) -> PluginManager:
    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True)
    (plugins_dir / "__init__.py").write_text("", encoding="utf-8")
    return PluginManager(
        plugins_dir     = plugins_dir,
        router          = CommandRouter(),
        context_factory = lambda *args, **kwargs: Mock(),
        data_root       = tmp_path / "data",
        resolve_owner   = str,
    )


def write_runtime_manifest(
    plugin_dir: Path, name: str, entry: str = "main.py", **fields: Any
) -> None:
    """写 ``plugin.json``；``fields`` 里的 ``commands``、``capabilities`` 等覆盖默认值。"""

    manifest = {"name": name, "version": "1.0.0", "entry": entry, **fields}
    (plugin_dir / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")


DEMO_COMMAND = {"name": "demo", "triggers": ["demo"], "help": "demo"}

# 观察都经 PROBE：导入、``init``、``shutdown`` 各记一笔；后两者再执行测试放进 ``PROBE.slots`` 的协程函数。
HOOKED_PLUGIN_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

PROBE.log("import").append(1)

async def init(context):
    PROBE.log("init").append(context)
    hook = PROBE.slots.get("on_init")
    if hook is not None:
        await hook(context)

async def shutdown(context):
    PROBE.log("shutdown").append(context)
    hook = PROBE.slots.get("on_shutdown")
    if hook is not None:
        await hook(context)

async def handle(request, context):
    return []
"""


def write_plugin(
    manager: PluginManager, name: str = "demo", source: str = HOOKED_PLUGIN_SOURCE, **manifest: Any
) -> Path:
    """在 ``manager.plugins_dir`` 下写（或改写）一个真实插件目录，返回目录。

    ``source`` 是 ``main.py`` 的内容；``manifest`` 里的字段写进 ``plugin.json``。
    """

    plugin_dir: Path = manager.plugins_dir / name
    plugin_dir.mkdir(exist_ok=True)
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (plugin_dir / "main.py").write_text(textwrap.dedent(source).strip() + "\n", encoding="utf-8")
    write_runtime_manifest(plugin_dir, name, **manifest)
    # 导入系统按目录修改时间缓存文件列表，同一时刻连续写两个插件时会漏掉后一个。
    importlib.invalidate_caches()
    return plugin_dir


def detach_repository_plugin_modules(manager: PluginManager, name: str) -> None:
    """摘下同一进程里别的用例留下的同名插件模块（仓库里的真实插件，或别的临时目录里的插件）。

    按 ``plugins.<name>`` 导入时会直接复用 ``sys.modules`` 里已有的同名模块，所以装入临时插件前要先摘掉。
    用例结束时由 ``_isolate_process_global_plugin_import_state`` 放回。
    """

    if manager.get(name) is not None:
        return
    canonical = f"plugins.{name}"
    for module_name in tuple(sys.modules):
        if module_name == canonical or module_name.startswith(f"{canonical}."):
            sys.modules.pop(module_name)
    plugins_package = sys.modules.get("plugins")
    if isinstance(plugins_package, ModuleType):
        vars(plugins_package).pop(name, None)


async def load_plugin(
    manager: PluginManager, name: str = "demo", source: str = HOOKED_PLUGIN_SOURCE, **manifest: Any
) -> LoadedPlugin:
    """写一个真实插件目录并经生产的加载路径装入，返回发布出来的这一代。"""

    detach_repository_plugin_modules(manager, name)
    await manager.load_plugin(write_plugin(manager, name, source, **manifest))
    loaded = manager.get(name)
    assert loaded is not None, f"插件 {name} 没有加载成功（加载失败只写日志）"
    return loaded


class PluginProbe:
    """按钩子名收录调用、预设返回值，以及需要在测试与插件之间共享的对象。"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._logs: defaultdict[str, list[Any]]  = defaultdict(list)
        self._scripted: dict[str, Iterator[Any]] = {}
        self.slots: dict[str, Any]               = {}

    def log(self, hook: str) -> list[Any]:
        """``hook`` 的记录列表（实时的同一个列表）：插件往里追加，测试读取。"""

        return self._logs[hook]

    def script(self, hook: str, *results: Any) -> None:
        """预设 ``hook`` 依次返回的结果；用完后 ``next_result`` 返回 ``None``。"""

        self._scripted[hook] = iter(results)

    def next_result(self, hook: str) -> Any:
        return next(self._scripted.get(hook, iter(())), None)


PROBE = PluginProbe()


@dataclass(frozen=True, slots=True)
class CatalogFixture:
    roots      : tuple[CommandCatalogNode, ...]
    router     : CommandRouter
    invocations: list[CommandInvocation]


def shipped_manifest(plugin: str) -> PluginManifest:
    path = REPOSITORY_ROOT / "plugins" / plugin / "plugin.json"
    return PluginManifest.model_validate_json(path.read_bytes())


def shipped_service(name: str, callback: str) -> dict[str, Any]:
    """随附清单里服务 ``name`` 的声明，回调换成测试插件自己的。"""

    for path in sorted((REPOSITORY_ROOT / "plugins").glob("*/plugin.json")):
        for service in json.loads(path.read_bytes()).get("services", ()):
            if service["name"] == name:
                return {**service, "callback": callback}
    raise LookupError(name)


def shipped_commands(plugin: str, handler: Any) -> tuple[CommandSpec, ...]:
    """用发行清单和指定测试处理器生成 Core 的真实命令。"""
    manifest = shipped_manifest(plugin)
    return tuple(
        CommandSpec.from_manifest(manifest.name, command.model_dump(), handler)
        for command in manifest.commands
    )


def load_production_catalog() -> CatalogFixture:
    """从生产 manifest 构建与 PluginManager 相同的不可变目录。"""

    router                               = CommandRouter()
    invocations: list[CommandInvocation] = []

    async def catalog_handler(request, context: Any) -> list[dict[str, Any]]:
        invocation = context.command_invocation
        invocations.append(invocation)
        return [{"type": "text", "data": {"text": invocation.node.code}}]

    for path in sorted((REPOSITORY_ROOT / "plugins").glob("*/plugin.json")):
        plugin = path.parent.name
        router.replace_plugin(plugin, shipped_commands(plugin, catalog_handler))
    return CatalogFixture(router.get_command_catalog(), router, invocations)
