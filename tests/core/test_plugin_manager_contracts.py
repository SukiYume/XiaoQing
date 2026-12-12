"""插件定义、服务和执行契约。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from core.runtime.plugin_manager import PluginDefinition, PluginManager
from core.sdk.execution import offload_plugin_sync
from core.sdk.router import CommandRouter
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.plugin_manager_test_support import (
    DEMO_COMMAND,
    PROBE,
    build_manager,
    detach_repository_plugin_modules,
    load_plugin,
    runtime_symlink_or_skip,
    write_plugin,
    write_runtime_manifest,
)

VOICE_SERVICE = {
    "name"    : "voice.synthesize_text",
    "callback": "synthesize",
}
CODEX_SERVICE = {
    "name"    : "codex.enqueue_arxiv_summary",
    "callback": "enqueue",
}


async def test_startup_skips_deprecated_plugins(tmp_path):
    manager = build_manager(tmp_path)
    write_plugin(manager, "memo_deprecated")
    write_plugin(manager, "live")
    await manager.load_all()
    assert manager.list_plugins() == ["live"]
    assert len(PROBE.log("import")) == 1


async def test_plugin_modules_use_only_the_plugins_namespace(tmp_path):
    import sys

    manager = build_manager(tmp_path)
    loaded  = await load_plugin(manager, "canonical_demo", "VALUE = object()")

    assert loaded.module.__name__ == "plugins.canonical_demo.main"
    assert "canonical_demo.main" not in sys.modules
    await manager.unload_plugin("canonical_demo")


@pytest.mark.parametrize(
    ("plugin_name", "declarations", "expected_services", "expected_capabilities"),
    [
        (
            "smalltalk",
            '"uses_services":["chat.reply","voice.synthesize_text"]',
            frozenset({"chat.reply", "voice.synthesize_text"}),
            frozenset(),
        ),
        ("bot_core", '"capabilities":["secret_admin"]', frozenset(), frozenset({"secret_admin"})),
    ],
)
def test_load_definition_preserves_manifest_authorization_declarations(
    tmp_path,
    plugin_name: str,
    declarations: str,
    expected_services: frozenset[str],
    expected_capabilities: frozenset[str],
):
    manager    = build_manager(tmp_path)
    plugin_dir = manager.plugins_dir / plugin_name
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text(
        f'{{"name":"{plugin_name}","entry":"main.py",{declarations}}}', encoding="utf-8"
    )

    definition = manager._load_definition(plugin_dir)

    assert definition is not None
    assert definition.uses_services == expected_services
    assert definition.capabilities == expected_capabilities


async def test_declared_service_registry_is_immutable_and_caller_scoped(tmp_path):
    manager = build_manager(tmp_path)
    voice   = await load_plugin(
        manager,
        "voice",
        "async def synthesize(text, context):\n    return text, context\n",
        services=[VOICE_SERVICE],
    )

    loaded, service = manager.resolve_service(
        caller_plugin="smalltalk", service_name="voice.synthesize_text"
    )
    assert loaded is voice
    assert service.callback is voice.module.synthesize
    assert loaded.services["voice.synthesize_text"] is service
    with pytest.raises(TypeError):
        loaded.services["voice.synthesize_text"] = service  # type: ignore[index]
    with pytest.raises(PermissionError):
        manager.resolve_service(caller_plugin="shell", service_name="voice.synthesize_text")
    with pytest.raises(RuntimeError):
        manager.resolve_service(caller_plugin="smalltalk", service_name="voice.shutdown")


async def test_declared_service_callback_and_required_capability_fail_closed(tmp_path, caplog):
    manager = build_manager(tmp_path)
    detach_repository_plugin_modules(manager, "codex")
    await manager.load_plugin(write_plugin(manager, "codex", "VALUE = 1", services=[CODEX_SERVICE]))
    # 声明的回调不存在：这一代加载失败，什么也没有发布。
    assert manager.get("codex") is None
    with pytest.raises(RuntimeError, match="unavailable"):
        manager.resolve_service(
            caller_plugin        = "arxiv_filter",
            service_name         = "codex.enqueue_arxiv_summary",
            granted_capabilities = frozenset({"codex_arxiv_summary"}),
        )

    await load_plugin(
        manager, "codex", "async def enqueue(*args):\n    return args\n", services=[CODEX_SERVICE]
    )
    with pytest.raises(PermissionError, match="requires capability"):
        manager.resolve_service(
            caller_plugin="arxiv_filter", service_name="codex.enqueue_arxiv_summary"
        )
    loaded, _ = manager.resolve_service(
        caller_plugin        = "arxiv_filter",
        service_name         = "codex.enqueue_arxiv_summary",
        granted_capabilities = frozenset({"codex_arxiv_summary"}),
    )
    assert loaded.definition.name == "codex"

    loaded.execution_gate.close_admission()
    with pytest.raises(RuntimeError, match="not accepting calls"):
        manager.resolve_service(
            caller_plugin        = "arxiv_filter",
            service_name         = "codex.enqueue_arxiv_summary",
            granted_capabilities = frozenset({"codex_arxiv_summary"}),
        )


def test_all_active_plugin_manifests_validate_against_the_strict_schema():
    root    = REPOSITORY_ROOT
    manager = PluginManager(
        plugins_dir     = root / "plugins",
        router          = CommandRouter(),
        context_factory = lambda *args, **kwargs: Mock(),
    )

    definitions = [manager._load_definition(path) for path in manager._directories()]
    assert definitions
    assert all(isinstance(item, PluginDefinition) for item in definitions)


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


async def test_execution_broker_closes_only_after_runtimes_and_rebuilds_lazily(tmp_path):
    manager    = build_manager(tmp_path)
    old_broker = manager._sync_broker
    await load_plugin(manager)

    with pytest.raises(RuntimeError, match="runtimes remain: demo"):
        await manager.close_execution_broker(timeout_seconds=0.1)

    await manager.unload_plugin("demo", drain_timeout_seconds=0.1)
    result = await manager.close_execution_broker(timeout_seconds=0.1)

    assert result.drained is True
    assert old_broker.closed is True
    replacement = await load_plugin(manager, "replacement", "VALUE = 1")
    assert await replacement.execution_gate.run(lambda: offload_plugin_sync(str, 42)) == "42"

    await manager.unload_plugin("replacement", drain_timeout_seconds=0.1)
    await manager.close_execution_broker(timeout_seconds=0.1)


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


async def test_runtime_loads_nested_entry_and_binds_its_exact_origin(tmp_path):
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

        loaded = manager._plugins[name]
        assert loaded.module.RESULT == 42
        assert Path(loaded.module.__file__).resolve() == entry.resolve()
        assert loaded.module.__spec__.origin is not None
        assert Path(loaded.module.__spec__.origin).resolve() == entry.resolve()
    finally:
        await manager.unload_plugin(name)


async def test_runtime_rejects_entry_symlink_without_executing_its_target(tmp_path):
    import sys

    manager    = build_manager(tmp_path)
    name       = "linked_entry_runtime"
    plugin_dir = manager.plugins_dir / name
    plugin_dir.mkdir()
    tracker                       = ModuleType("xiaoqing_linked_entry_tracker")
    tracker.executions            = 0
    sys.modules[tracker.__name__] = tracker
    outside                       = tmp_path / "outside.py"
    outside.write_text(
        "import xiaoqing_linked_entry_tracker as tracker\ntracker.executions += 1\n",
        encoding="utf-8",
    )
    runtime_symlink_or_skip(outside, plugin_dir / "main.py")
    write_runtime_manifest(plugin_dir, name)

    try:
        await manager.load_plugin(plugin_dir)

        assert tracker.executions == 0
        assert manager.get(name) is None
        assert f"plugins.{name}.main" not in sys.modules
    finally:
        sys.modules.pop(tracker.__name__, None)


async def test_runtime_rejects_linked_manifest_authorization(tmp_path):
    manager    = build_manager(tmp_path)
    name       = "linked_manifest_runtime"
    plugin_dir = manager.plugins_dir / name
    plugin_dir.mkdir()
    (plugin_dir / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    outside_manifest = tmp_path / "outside-plugin.json"
    outside_manifest.write_text(
        f'{{"name":"{name}","entry":"main.py","enabled":true}}', encoding="utf-8"
    )
    runtime_symlink_or_skip(outside_manifest, plugin_dir / "plugin.json")

    await manager.load_plugin(plugin_dir)
    assert manager.get(name) is None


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
