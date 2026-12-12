from __future__ import annotations

import json
import os
import stat
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from core.shared import atomic_store
from core.shared import atomic_store as private_files
from core.shared.atomic_store import AtomicJsonStore, BoundedFileCache, FileCacheLimits
from tests.helpers.filesystem_faults import fail_replace_onto


def test_atomic_json_store_recovers_last_valid_backup(tmp_path):
    store = AtomicJsonStore(tmp_path / "state.json")
    store.write({"version": 1})
    store.write({"version": 2})
    store.path.write_text('{"truncated":', encoding="utf-8")

    assert store.read({}) == {"version": 1}
    assert json.loads(store.path.read_text(encoding="utf-8")) == {"version": 1}


def test_atomic_json_store_strict_read_rejects_corrupt_primary_with_backup(tmp_path):
    store = AtomicJsonStore(tmp_path / "state.json")
    store.write({"version": 1})
    store.write({"version": 2})
    store.path.write_text('{"truncated":', encoding="utf-8")
    before = store.path.read_bytes()

    with pytest.raises(json.JSONDecodeError):
        store.read({}, raise_on_error=True)

    assert store.path.read_bytes() == before
    assert json.loads(store.backup_path.read_text(encoding="utf-8")) == {"version": 1}


def test_atomic_json_store_concurrent_writes_remain_complete(tmp_path):
    store = AtomicJsonStore(tmp_path / "counter.json")

    def write_value(index: int) -> None:
        store.write({"count": index})

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(write_value, range(200)))

    assert store.read({})["count"] in range(200)
    assert json.loads(store.backup_path.read_text(encoding="utf-8"))["count"] in range(200)


def test_atomic_json_store_write_with_backup_publishes_same_generation(tmp_path):
    store = AtomicJsonStore(tmp_path / "state.json")

    store.write_with_backup({"version": 2})

    assert json.loads(store.path.read_text(encoding="utf-8")) == {"version": 2}
    assert json.loads(store.backup_path.read_text(encoding="utf-8")) == {"version": 2}


def test_atomic_json_store_write_with_backup_keeps_files_consistent_on_partial_failure(
    tmp_path, monkeypatch
):
    store = AtomicJsonStore(tmp_path / "state.json")
    store.write_with_backup({"version": 1})

    # 1. 备份写入失败时主文件不受影响，两者保持上一代一致。
    fail_replace_onto(monkeypatch, "state.json.bak", "backup replace failure")
    with pytest.raises(OSError, match="backup replace failure"):
        store.write_with_backup({"version": 2})
    assert json.loads(store.path.read_text(encoding="utf-8")) == {"version": 1}
    assert json.loads(store.backup_path.read_text(encoding="utf-8")) == {"version": 1}

    # 2. 主文件写入失败时自动回滚备份，防止主备分叉。
    monkeypatch.undo()
    fail_replace_onto(monkeypatch, "state.json", "primary replace failure")
    with pytest.raises(OSError, match="primary replace failure"):
        store.write_with_backup({"version": 3})
    assert json.loads(store.path.read_text(encoding="utf-8")) == {"version": 1}
    assert json.loads(store.backup_path.read_text(encoding="utf-8")) == {"version": 1}


def test_atomic_write_failure_preserves_previous_complete_file(tmp_path, monkeypatch):
    path = tmp_path / "state.bin"
    atomic_store.atomic_write_bytes(path, b"old")
    fail_replace_onto(monkeypatch, "state.bin", "injected replace failure")
    with pytest.raises(OSError, match="injected"):
        atomic_store.atomic_write_bytes(path, b"new")

    assert path.read_bytes() == b"old"
    assert not list(tmp_path.glob(".state.bin.*"))


def test_atomic_write_retries_transient_permission_errors(tmp_path, monkeypatch):
    path         = tmp_path / "state.bin"
    real_replace = atomic_store.os.replace
    attempts     = 0

    def flaky_replace(source, destination):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("target is temporarily busy")
        return real_replace(source, destination)

    monkeypatch.setattr(atomic_store.os, "replace", flaky_replace)
    monkeypatch.setattr(atomic_store.time, "sleep", lambda _delay: None)

    atomic_store.atomic_write_bytes(path, b"complete")

    assert attempts == 3
    assert path.read_bytes() == b"complete"
    assert not list(tmp_path.glob(".state.bin.*"))


def test_quarantine_corrupt_file_renames_with_unique_default_suffix(tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{broken", encoding="utf-8")

    target = atomic_store.quarantine_corrupt_file(path)

    assert target is not None and target.parent == tmp_path
    assert target.name.startswith("state.json.corrupt-")
    assert not path.exists()
    assert target.read_text(encoding="utf-8") == "{broken"

    path.write_text("{again", encoding="utf-8")
    second = atomic_store.quarantine_corrupt_file(path)
    assert second is not None and second != target
    assert target.read_text(encoding="utf-8") == "{broken"


def test_quarantine_corrupt_file_fixed_suffix_overwrites_older_copy(tmp_path):
    path = tmp_path / "terms.json"
    path.write_text("old", encoding="utf-8")
    assert atomic_store.quarantine_corrupt_file(path, suffix=".corrupt") == (
        tmp_path / "terms.json.corrupt"
    )
    path.write_text("new", encoding="utf-8")
    atomic_store.quarantine_corrupt_file(path, suffix=".corrupt")

    assert (tmp_path / "terms.json.corrupt").read_text(encoding="utf-8") == "new"
    assert sorted(item.name for item in tmp_path.iterdir()) == ["terms.json.corrupt"]


def test_quarantine_corrupt_file_missing_file_returns_none(tmp_path):
    assert atomic_store.quarantine_corrupt_file(tmp_path / "absent.json") is None
    assert list(tmp_path.iterdir()) == []


def test_bounded_file_cache_enforces_lru_ttl_entry_and_byte_limits(tmp_path):
    entry_cache = BoundedFileCache(
        tmp_path / "entries", FileCacheLimits(max_entries=2, max_bytes=100, ttl_seconds=60)
    )
    first  = entry_cache.put("first.jpg", b"1")
    second = entry_cache.put("second.jpg", b"2")
    assert first is not None and second is not None
    old = time.time() - 10
    os.utime(first, (old, old))
    os.utime(second, (old + 1, old + 1))
    assert entry_cache.get_any(("first.jpg",)) == first
    assert entry_cache.put("third.jpg", b"3") is not None
    assert first.exists()
    assert not second.exists()

    ttl_cache = BoundedFileCache(
        tmp_path / "ttl", FileCacheLimits(max_entries=5, max_bytes=100, ttl_seconds=1)
    )
    stale = ttl_cache.put("stale.png", b"old")
    assert stale is not None
    expired = time.time() - 5
    os.utime(stale, (expired, expired))
    ttl_cache.prune()
    assert not stale.exists()

    byte_cache = BoundedFileCache(
        tmp_path / "bytes", FileCacheLimits(max_entries=5, max_bytes=5, ttl_seconds=60)
    )
    assert byte_cache.put("a.webp", b"aaa") is not None
    assert byte_cache.put("b.webp", b"bbb") is not None
    assert sum(path.stat().st_size for path in (tmp_path / "bytes").glob("*.*")) <= 5
    assert byte_cache.put("oversized.webp", b"123456") is None


def test_write_private_json_replaces_the_target_atomically(tmp_path):
    path = tmp_path / "secrets" / "token.json"
    private_files.write_private_json(path, {"token": "旧的"})
    private_files.write_private_json(path, {"token": "新的"})
    assert json.loads(path.read_text(encoding="utf-8")) == {"token": "新的"}
    assert [child.name for child in path.parent.iterdir()] == ["token.json"], "临时文件不留下"


@pytest.mark.skipif(os.name == "nt", reason="POSIX 权限位")
def test_private_files_are_owner_only_on_posix(tmp_path):
    directory = tmp_path / "secrets"
    private_files.protect_directory(directory)
    private_files.write_private_json(directory / "token.json", {"token": "x"})
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "token.json").stat().st_mode) == 0o600


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL")
def test_protect_directory_restricts_the_acl_to_the_current_user_on_windows(tmp_path, monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(private_files.subprocess, "check_output", lambda *a, **k: "host\\me\n")
    monkeypatch.setattr(private_files.subprocess, "run", lambda cmd, **k: calls.append(cmd))
    directory = tmp_path / "secrets"
    private_files.protect_directory(directory)
    assert directory.is_dir()
    assert calls == [["icacls", str(directory), "/inheritance:r", "/grant:r", "host\\me:(OI)(CI)F"]]
