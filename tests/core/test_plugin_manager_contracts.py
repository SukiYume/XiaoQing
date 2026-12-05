"""插件定义、服务和执行契约。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from core.plugin_execution import offload_plugin_sync
from core.plugin_manager import PluginDefinition, PluginManager
from core.router import CommandRouter
from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.plugin_manager_test_support import (
    DEMO_COMMAND,
    build_manager,
    detach_repository_plugin_modules,
    load_plugin,
    write_plugin,
)
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_probe import PROBE

VOICE_SERVICE = {
    "name"    : "voice.synthesize_text",
    "callback": "synthesize",
    "callers" : ["smalltalk"],
}
CODEX_SERVICE = {
    "name"               : "codex.enqueue_arxiv_summary",
    "callback"           : "enqueue",
    "callers"            : ["arxiv_filter"],
    "required_capability": "codex_arxiv_summary",
}


@pytest.mark.asyncio
async def test_startup_skips_deprecated_plugins(tmp_path: Path) -> None:
    manager = build_manager(tmp_path)
    write_plugin(manager, "memo_deprecated")
    write_plugin(manager, "live")
    await manager.load_all()
    assert manager.list_plugins() == ["live"]
    assert len(PROBE.log("import")) == 1


@pytest.mark.asyncio
async def test_plugin_modules_use_only_the_plugins_namespace(tmp_path: Path):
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
        (
            "bot_core",
            '"capabilities":["secret_admin"]',
            frozenset(),
            frozenset({"secret_admin"}),
        ),
    ],
)
def test_load_definition_preserves_manifest_authorization_declarations(
    tmp_path: Path,
    plugin_name: str,
    declarations: str,
    expected_services: frozenset[str],
    expected_capabilities: frozenset[str],
) -> None:
    manager    = build_manager(tmp_path)
    plugin_dir = manager.plugins_dir / plugin_name
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text(
        f'{{"name":"{plugin_name}","entry":"main.py",{declarations}}}',
        encoding="utf-8",
    )

    definition = manager._load_definition(plugin_dir)

    assert definition is not None
    assert definition.uses_services == expected_services
    assert definition.capabilities == expected_capabilities


@pytest.mark.asyncio
async def test_declared_service_registry_is_immutable_and_caller_scoped(tmp_path: Path):
    manager = build_manager(tmp_path)
    voice   = await load_plugin(
        manager,
        "voice",
        "async def synthesize(text, context):\n    return text, context\n",
        services=[VOICE_SERVICE],
    )

    loaded, service = manager.resolve_service(
        caller_plugin = "smalltalk",
        service_name  = "voice.synthesize_text",
    )
    assert loaded is voice
    assert service.callback is voice.module.synthesize
    assert loaded.services["voice.synthesize_text"] is service
    with pytest.raises(TypeError):
        loaded.services["voice.synthesize_text"] = service  # type: ignore[index]
    with pytest.raises(PermissionError):
        manager.resolve_service(
            caller_plugin = "shell",
            service_name  = "voice.synthesize_text",
        )
    with pytest.raises(RuntimeError):
        manager.resolve_service(
            caller_plugin = "smalltalk",
            service_name  = "voice.shutdown",
        )


@pytest.mark.asyncio
async def test_declared_service_callback_and_required_capability_fail_closed(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
):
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
        manager,
        "codex",
        "async def enqueue(*args):\n    return args\n",
        services=[CODEX_SERVICE],
    )
    with pytest.raises(PermissionError, match="requires capability"):
        manager.resolve_service(
            caller_plugin = "arxiv_filter",
            service_name  = "codex.enqueue_arxiv_summary",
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


@pytest.mark.asyncio
async def test_configure_execution_applies_per_plugin_timeout_override(tmp_path: Path):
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


@pytest.mark.asyncio
async def test_execution_broker_closes_only_after_runtimes_and_rebuilds_lazily(
    tmp_path: Path,
):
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


@pytest.mark.asyncio
async def test_manifest_timeout_capability_is_applied_without_name_based_grant(tmp_path: Path):
    manager         = build_manager(tmp_path)
    name_only       = await load_plugin(manager, "qingssh", "VALUE = 1")
    capability_gate = (
        await load_plugin(
            manager,
            "codex",
            "VALUE = 1",
            capabilities=["execution_timeout_exempt"],
        )
    ).execution_gate

    assert name_only.execution_gate.policy.timeout_seconds is not None
    assert capability_gate.policy.timeout_seconds is None


@pytest.mark.asyncio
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
