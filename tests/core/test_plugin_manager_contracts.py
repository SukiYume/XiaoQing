"""插件定义、服务和执行契约。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.sdk.execution import offload_plugin_sync
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.plugin_manager_test_support import (
    DEMO_COMMAND,
    PROBE,
    build_manager,
    detach_repository_plugin_modules,
    load_plugin,
    shipped_manifest,
    shipped_service,
    write_plugin,
    write_runtime_manifest,
)

VOICE_SERVICE = shipped_service("voice.synthesize_text", "synthesize")


async def test_plugin_modules_use_only_the_plugins_namespace(tmp_path):
    import sys

    manager = build_manager(tmp_path)
    loaded  = await load_plugin(manager, "canonical_demo", "VALUE = object()")

    assert loaded.module.__name__ == "plugins.canonical_demo.main"
    assert "canonical_demo.main" not in sys.modules
    await manager.unload_plugin("canonical_demo")


async def test_declared_service_registry_is_caller_scoped(tmp_path):
    manager = build_manager(tmp_path)
    voice   = await load_plugin(
        manager,
        "voice",
        "async def synthesize(payload, context):\n    return payload, context\n",
        services=[VOICE_SERVICE],
    )

    loaded, service = manager.resolve_service(
        caller_plugin="smalltalk", service_name="voice.synthesize_text"
    )
    assert loaded is voice
    assert service.callback is voice.module.synthesize
    with pytest.raises(PermissionError):
        manager.resolve_service(caller_plugin="shell", service_name="voice.synthesize_text")
    with pytest.raises(RuntimeError):
        manager.resolve_service(caller_plugin="smalltalk", service_name="voice.shutdown")

    assert manager.service_loaded("voice.synthesize_text")
    await manager.unload_plugin("voice")
    assert not manager.service_loaded("voice.synthesize_text")
    with pytest.raises(RuntimeError, match="unavailable"):
        manager.resolve_service(caller_plugin="smalltalk", service_name="voice.synthesize_text")


async def test_missing_callback_refused_caller_and_second_provider_fail_to_load(tmp_path):
    manager = build_manager(tmp_path)
    source  = "async def synthesize(payload, context):\n    return payload\n"
    for name in ("shell", "voice", "codex"):
        detach_repository_plugin_modules(manager, name)
    write_plugin(manager, "codex", services=[{"name": "codex.read", "callback": "read"}])
    write_plugin(manager, "shell", uses_services=["voice.synthesize_text"])
    write_plugin(manager, "voice", source, services=[VOICE_SERVICE])
    write_plugin(manager, "voice2", source, services=[VOICE_SERVICE])

    await manager.load_all()

    # 提供方排在后面加载，前面的调用方也按它的规则核对
    assert manager.list_plugins() == ["voice"]


def test_all_shipped_plugin_manifests_validate_against_the_strict_schema():
    paths = sorted((REPOSITORY_ROOT / "plugins").glob("*/plugin.json"))
    assert len(paths) > 30
    for path in paths:
        assert shipped_manifest(path.parent.name).name == path.parent.name


async def test_configure_execution_applies_per_plugin_timeout_override(tmp_path):
    manager = build_manager(tmp_path)
    manager.configure_execution(
        {
            "timeout_seconds"      : 12,
            "parallel_limit"       : 2,
            "drain_timeout_seconds": 7,
            "overrides"            : {"codex": {"timeout_seconds": 0}},
        }
    )

    ordinary = await load_plugin(manager, "ordinary", "VALUE = 1")
    codex    = await load_plugin(manager, "codex", "VALUE = 1")

    assert ordinary.execution_gate.policy.timeout_seconds == 12
    assert ordinary.execution_gate.policy.parallel_limit == 2
    assert ordinary.execution_gate.policy.drain_timeout_seconds == 7
    assert codex.execution_gate.policy.timeout_seconds is None


async def test_close_stops_the_sync_pool_after_the_plugins_are_unloaded(tmp_path):
    manager = build_manager(tmp_path)
    loaded  = await load_plugin(manager)
    assert await loaded.execution_gate.run(lambda: offload_plugin_sync(str, 42)) == "42"

    await manager.unload_plugin("demo", drain_timeout_seconds=0.1)

    assert (await manager.close(timeout_seconds=0.1)).drained is True


async def test_manifest_timeout_capability_is_applied_without_name_based_grant(tmp_path):
    manager         = build_manager(tmp_path)
    name_only       = await load_plugin(manager, "qingssh", "VALUE = 1")
    capability_gate = (
        await load_plugin(manager, "codex", "VALUE = 1", capabilities=["execution_timeout_exempt"])
    ).execution_gate

    assert name_only.execution_gate.policy.timeout_seconds is not None
    assert capability_gate.policy.timeout_seconds is None


async def test_plugin_publishes_after_init_and_unloads_with_its_owned_state(tmp_path):
    manager = build_manager(tmp_path)
    manager.context_factory = lambda *args, **kwargs: SimpleNamespace(state=args[3])
    started, release = asyncio.Event(), asyncio.Event()
    observations = []

    async def initialize(context):
        context.state["generation"] = "first"
        started.set()
        await release.wait()

    async def shutdown(context):
        observations.append((context.state["generation"], manager.router.resolve("demo")))

    PROBE.slots.update(on_init=initialize, on_shutdown=shutdown)
    write_plugin(manager, commands=[DEMO_COMMAND])
    loading = asyncio.create_task(manager.load_all())
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        assert manager.router.resolve("demo") is None
    finally:
        release.set()
        await asyncio.wait_for(loading, timeout=2)
    assert manager.router.resolve("demo") is not None
    await manager.unload_plugin("demo")
    assert observations == [("first", None)]
    assert manager.get("demo") is None and manager.router.resolve("demo") is None


def test_data_directory_inside_the_plugin_tree_is_left_alone(tmp_path):
    """插件目录下名叫 data 的目录只是普通源码目录：不搬、不删，数据目录仍在 data_root 下。"""

    manager = build_manager(tmp_path)
    in_tree = manager.plugins_dir / "demo" / "data"
    in_tree.mkdir(parents=True)
    (in_tree / "state.json").write_text("in-tree", encoding="utf-8")

    manager.build_context("demo")

    assert (in_tree / "state.json").read_text(encoding="utf-8") == "in-tree"
    assert list((tmp_path / "data" / "demo").iterdir()) == []


async def test_runtime_loads_nested_entry(tmp_path):
    manager    = build_manager(tmp_path)
    name       = "nested_entry_runtime"
    plugin_dir = manager.plugins_dir / name
    nested     = plugin_dir / "nested"
    nested.mkdir(parents=True)
    (plugin_dir / "__init__.py").write_text("", encoding="utf-8")
    (nested / "__init__.py").write_text("", encoding="utf-8")
    (nested / "helper.py").write_text("VALUE = 41\n", encoding="utf-8")
    entry = nested / "entry.py"
    entry.write_text("from .helper import VALUE\nRESULT = VALUE + 1\n", encoding="utf-8")
    write_runtime_manifest(plugin_dir, name, "nested/entry.py")

    try:
        await manager.load_plugin(plugin_dir)

        loaded = manager.get(name)
        assert loaded is not None and loaded.module.RESULT == 42
        assert Path(loaded.module.__file__).resolve() == entry.resolve()
    finally:
        await manager.unload_plugin(name)


@pytest.mark.parametrize("entry", ["data/main.py", "ｍain.py"])
async def test_invalid_entry_keeps_plugin_out_of_runtime(tmp_path, entry):
    manager   = build_manager(tmp_path)
    directory = manager.plugins_dir / "invalid_entry"
    target    = directory / entry
    target.parent.mkdir(parents=True)
    marker = tmp_path / "imported"
    target.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()", encoding="utf-8")
    write_runtime_manifest(directory, directory.name, entry)
    await manager.load_all()
    assert manager.get(directory.name) is None
    assert not marker.exists()


async def test_provider_role_follows_its_plugin_lifecycle(tmp_path):
    manager = build_manager(tmp_path)
    first = write_plugin(manager, "alternative", message_roles=["url"])
    second = write_plugin(manager, "other", message_roles=["url"])
    await manager.load_plugin(first)
    assert manager.provider("url") == "alternative"
    await manager.load_plugin(second)
    assert manager.provider("url") == "alternative" and manager.get("other") is None
    await manager.unload_plugin("alternative")
    assert manager.provider("url") == ""
    await manager.load_plugin(second)
    assert manager.provider("url") == "other"
