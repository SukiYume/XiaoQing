"""清单快照的稳定读取、字节上限和读取期间被替换的检测。"""

import json
import logging
import os
from pathlib import Path

import pytest

from core.plugin_manager import PluginManager
from core.plugin_watcher import _MAX_PLUGIN_MANIFEST_BYTES, _ManifestRejection
from tests.helpers.assertions import logged_events
from tests.helpers.plugin_manager_test_support import build_manager


class _ReadAudit:
    def __init__(self, handle, read_limits: list[int]) -> None:  # type: ignore[no-untyped-def]
        self._handle      = handle
        self._read_limits = read_limits

    def __enter__(self):  # type: ignore[no-untyped-def]
        self._handle.__enter__()
        return self

    def __exit__(self, *args):  # type: ignore[no-untyped-def]
        return self._handle.__exit__(*args)

    def fileno(self) -> int:
        return self._handle.fileno()

    def read(self, size: int = -1) -> bytes:
        self._read_limits.append(size)
        return self._handle.read(size)


def _audit_manifest_open(
    monkeypatch: pytest.MonkeyPatch,
    manifest_path: Path,
) -> tuple[list[str], list[int]]:
    real_open              = Path.open
    modes      : list[str] = []
    read_limits: list[int] = []

    def audited_open(path: Path, *args, **kwargs):  # type: ignore[no-untyped-def]
        mode   = args[0] if args else kwargs.get("mode", "r")
        handle = real_open(path, *args, **kwargs)
        if path == manifest_path and mode == "rb":
            modes.append(mode)
            return _ReadAudit(handle, read_limits)
        return handle

    monkeypatch.setattr(Path, "open", audited_open)
    return modes, read_limits


def _redirect_manifest_open(
    monkeypatch: pytest.MonkeyPatch,
    manifest_path: Path,
    replacement_path: Path,
) -> None:
    """用第二个文件句柄模拟清单在定位与打开之间发生替换。"""

    real_open = Path.open

    def raced_open(path: Path, *args, **kwargs):  # type: ignore[no-untyped-def]
        mode = args[0] if args else kwargs.get("mode", "r")
        if path == manifest_path and mode == "rb":
            return real_open(replacement_path, *args, **kwargs)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", raced_open)


def _write_race_pair(tmp_path: Path) -> tuple[PluginManager, Path, Path, Path]:
    manager    = build_manager(tmp_path)
    plugin_dir = manager.plugins_dir / "demo"
    plugin_dir.mkdir()
    manifest_path    = plugin_dir / "plugin.json"
    replacement_path = tmp_path / "replacement-plugin.json"
    manifest_path.write_bytes(b'{"name":"demo","version":"1.0.0","entry":"main.py"}')
    replacement_path.write_bytes(b'{"name":"demo","version":"2.0.0","entry":"main.py"}')

    # 大小和 mtime 保持一致，这样只有文件描述符与路径的文件身份对比
    # 才能发现替换，而不是靠表面的元数据。
    original = manifest_path.stat()
    os.utime(
        replacement_path,
        ns=(original.st_atime_ns, original.st_mtime_ns),
    )
    replacement = replacement_path.stat()
    assert replacement.st_size == original.st_size
    assert replacement.st_mtime_ns == original.st_mtime_ns
    assert not os.path.samestat(original, replacement)
    return manager, plugin_dir, manifest_path, replacement_path


def test_oversized_manifest_is_rejected_after_at_most_one_mib_plus_one_byte(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager    = build_manager(tmp_path)
    plugin_dir = manager.plugins_dir / "demo"
    plugin_dir.mkdir()
    manifest_path = plugin_dir / "plugin.json"
    manifest_path.write_bytes(b"{" + b" " * _MAX_PLUGIN_MANIFEST_BYTES)
    modes, read_limits = _audit_manifest_open(monkeypatch, manifest_path)

    with caplog.at_level(logging.ERROR, logger="core.plugin_manager"):
        definition = manager._load_definition(plugin_dir)

    assert isinstance(definition, _ManifestRejection)
    assert definition.bucket == "invalid"
    assert modes == ["rb"]
    assert read_limits == [_MAX_PLUGIN_MANIFEST_BYTES + 1]
    (too_large,) = logged_events(caplog, "plugin.manifest.too_large")
    assert too_large.fields["max_bytes"] == _MAX_PLUGIN_MANIFEST_BYTES


def test_manifest_descriptor_identity_rejects_resolver_open_aba(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    manager, plugin_dir, manifest_path, replacement_path = _write_race_pair(tmp_path)
    _redirect_manifest_open(monkeypatch, manifest_path, replacement_path)

    with caplog.at_level(logging.ERROR, logger="core.plugin_manager"):
        definition = manager._load_definition(plugin_dir)

    assert isinstance(definition, _ManifestRejection)
    assert definition.bucket == "read"
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["version"] == "1.0.0"
    with caplog.at_level(logging.ERROR, logger="core.plugin_manager"):
        manager._load_definition_for_watch(plugin_dir)
        manager._load_definition_for_watch(plugin_dir)
        manager._load_definition(plugin_dir)

    assert len(logged_events(caplog, "plugin.manifest.unstable")) == 3
