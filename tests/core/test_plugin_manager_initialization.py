"""初始化、发布和失败收敛。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import ModuleType

import pytest

from core.exceptions import PluginLifecycleFatalError
from core.plugin_manager_support import PluginPathError
from tests.helpers.plugin_manager_test_support import (
    DEMO_COMMAND,
    build_manager,
    load_plugin,
    load_plugin_dir,
    write_plugin,
    write_runtime_manifest,
)
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_probe import PROBE


@pytest.mark.asyncio
async def test_load_rejects_same_file_under_noncanonical_alias(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import sys

    manager                     = build_manager(tmp_path)
    plugin_dir                  = write_plugin(manager, "alias_demo")
    alias                       = ModuleType("alias_demo.main")
    alias.__file__              = str(plugin_dir / "main.py")
    sys.modules[alias.__name__] = alias
    try:
        await load_plugin_dir(manager, plugin_dir)

        assert "Non-canonical plugin module aliases" in caplog.text
        assert manager.get("alias_demo") is None
        assert PROBE.log("import") == []
        assert sys.modules[alias.__name__] is alias
    finally:
        sys.modules.pop(alias.__name__, None)
        manager._purge_plugin_modules("alias_demo")


def test_purge_uses_exact_raw_parent_bindings_without_module_hooks(tmp_path: Path) -> None:
    import sys

    manager = build_manager(tmp_path)

    class HookedPackage(ModuleType):
        hook_calls = 0

        def __getattribute__(self, name: str):  # type: ignore[no-untyped-def]
            if name == "__dict__":
                type(self).hook_calls += 1
            return super().__getattribute__(name)

        def __setattr__(self, name: str, value: object) -> None:
            type(self).hook_calls += 1
            super().__setattr__(name, value)

        def __delattr__(self, name: str) -> None:
            type(self).hook_calls += 1
            super().__delattr__(name)

    package                = HookedPackage("plugins.atomic_probe")
    module_a               = ModuleType("plugins.atomic_probe.a")
    module_b               = ModuleType("plugins.atomic_probe.b")
    sentinel               = object()
    package_namespace      = ModuleType.__getattribute__(package, "__dict__")
    package_namespace["a"] = sentinel
    package_namespace["b"] = module_b
    plugins_package        = sys.modules["plugins"]
    ModuleType.__getattribute__(plugins_package, "__dict__")["atomic_probe"] = package
    sys.modules[package.__name__]                   = package
    sys.modules[module_a.__name__]                  = module_a
    sys.modules[module_b.__name__]                  = module_b
    manager._private_plugin_modules["atomic_probe"] = {
        package.__name__ : package,
        module_a.__name__: module_a,
        module_b.__name__: module_b,
    }

    try:
        with pytest.raises(PluginPathError, match="parent binding is foreign"):
            manager._purge_plugin_modules("atomic_probe")

        assert sys.modules[package.__name__] is package
        assert sys.modules[module_a.__name__] is module_a
        assert sys.modules[module_b.__name__] is module_b
        assert plugins_package.atomic_probe is package
        assert package.a is sentinel
        assert package.b is module_b
        assert HookedPackage.hook_calls == 0

        package_namespace["a"] = module_a
        manager._purge_plugin_modules("atomic_probe")

        assert package.__name__ not in sys.modules
        assert module_a.__name__ not in sys.modules
        assert module_b.__name__ not in sys.modules
        assert "atomic_probe" not in ModuleType.__getattribute__(
            plugins_package,
            "__dict__",
        )
        assert HookedPackage.hook_calls == 0
    finally:
        manager._purge_plugin_modules("atomic_probe")


@pytest.mark.asyncio
async def test_plugin_is_published_after_async_init_completes(tmp_path: Path) -> None:
    manager = build_manager(tmp_path)
    started = asyncio.Event()
    release = asyncio.Event()

    async def init(_context) -> None:
        started.set()
        await release.wait()

    PROBE.slots["on_init"] = init
    write_plugin(manager, commands=[DEMO_COMMAND])
    loading = asyncio.create_task(manager.load_all())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert manager.router.resolve("demo") is None
        assert manager.get("demo") is None
    finally:
        release.set()
        await asyncio.wait_for(loading, timeout=2)

    assert manager.router.resolve("demo") is not None
    assert manager.get("demo") is not None


@pytest.mark.asyncio
async def test_init_uses_each_generations_declared_capabilities(tmp_path: Path) -> None:
    manager                 = build_manager(tmp_path)
    manager.context_factory = lambda *args: args[8]
    await load_plugin(manager, "pendo", capabilities=["config_subscription"])
    write_runtime_manifest(manager.plugins_dir / "pendo", "pendo")
    await manager.reload_plugin("pendo")
    assert PROBE.log("init") == [frozenset({"config_subscription"}), frozenset()]
    assert PROBE.log("shutdown") == [frozenset({"config_subscription"})]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ["import", "init"])
async def test_fatal_load_finishes_rollback_before_rethrow(tmp_path: Path, phase: str) -> None:
    manager = build_manager(tmp_path)
    source  = (
        "from tests.helpers.plugin_probe import PROBE\n"
        "async def shutdown(context):\n"
        "    PROBE.log('shutdown').append(1)\n"
    )
    if phase == "init":
        source += "async def init(context):\n    raise SystemExit('stopped')\n"
    else:
        source += "raise SystemExit('stopped')\n"
    write_plugin(manager, "fatal", source)

    with pytest.raises(PluginLifecycleFatalError) as raised:
        await manager.load_all()

    assert isinstance(raised.value.original, SystemExit)
    assert str(raised.value.original) == "stopped"
    assert PROBE.log("shutdown") == [1]
    assert manager.router.resolve("fatal") is None
    if phase == "init":
        assert "fatal" not in manager.list_runtime_plugins()
    else:
        assert "fatal" in manager.list_runtime_plugins()
        await manager.unload_plugin("fatal")
        assert PROBE.log("shutdown") == [1]
        assert "fatal" in manager.list_runtime_plugins()


@pytest.mark.asyncio
async def test_shutdown_system_exit_quarantines_before_rethrow(tmp_path: Path) -> None:
    async def fatal_shutdown(_context) -> None:
        raise SystemExit("fatal shutdown")

    PROBE.slots["on_shutdown"] = fatal_shutdown
    manager                    = build_manager(tmp_path)
    plugin                     = await load_plugin(manager)
    gate                       = plugin.execution_gate
    state                      = manager._plugin_states["demo"]

    with pytest.raises(PluginLifecycleFatalError) as raised:
        await manager.unload_plugin("demo")
    assert isinstance(raised.value.original, SystemExit)
    assert str(raised.value.original) == "fatal shutdown"

    assert manager._plugins["demo"] is plugin
    assert manager._plugin_states["demo"] is state
    assert manager._execution_gates["demo"] is gate
    assert gate.closed is True
    assert plugin.shutdown_attempted is True
    assert plugin.shutdown_completed is False
    assert "demo" in manager._quarantined_plugins
