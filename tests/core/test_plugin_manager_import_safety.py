"""源码快照、导入来源和路径安全。"""

from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest

from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_manager_test_support import (
    build_manager,
    runtime_symlink_or_skip,
    write_runtime_manifest,
)


def test_data_directory_inside_the_plugin_tree_is_left_alone(tmp_path: Path):
    """插件目录下名叫 data 的目录只是普通源码目录：不搬、不删，数据目录仍在 data_root 下。"""

    manager = build_manager(tmp_path)
    in_tree = manager.plugins_dir / "demo" / "data"
    in_tree.mkdir(parents=True)
    (in_tree / "state.json").write_text("in-tree", encoding="utf-8")

    manager.build_context("demo")

    assert (in_tree / "state.json").read_text(encoding="utf-8") == "in-tree"
    assert list((tmp_path / "data" / "demo").iterdir()) == []


@pytest.mark.asyncio
async def test_runtime_loads_nested_entry_and_binds_its_exact_origin(tmp_path: Path) -> None:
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


@pytest.mark.asyncio
async def test_runtime_rejects_entry_symlink_without_executing_its_target(tmp_path: Path) -> None:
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
        assert name not in manager._plugins
        assert f"plugins.{name}.main" not in sys.modules
    finally:
        sys.modules.pop(tracker.__name__, None)


@pytest.mark.asyncio
async def test_runtime_rejects_linked_manifest_authorization(tmp_path: Path) -> None:
    manager    = build_manager(tmp_path)
    name       = "linked_manifest_runtime"
    plugin_dir = manager.plugins_dir / name
    plugin_dir.mkdir()
    (plugin_dir / "main.py").write_text("VALUE = 1\n", encoding="utf-8")
    outside_manifest = tmp_path / "outside-plugin.json"
    outside_manifest.write_text(
        f'{{"name":"{name}","entry":"main.py","enabled":true}}',
        encoding="utf-8",
    )
    runtime_symlink_or_skip(outside_manifest, plugin_dir / "plugin.json")

    await manager.load_plugin(plugin_dir)
    assert name not in manager._plugins


@pytest.mark.asyncio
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
