"""密钥更新、保存和事务。"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from core.config import (
    _MAX_CONFIG_SOURCE_BYTES,
    _MAX_CONFIG_TREE_DEPTH,
    _MAX_CONFIG_TREE_NODES,
    ConfigLoadError,
    ConfigManager,
    ConfigSourceStatus,
)


class TestConfigManagerUpdateSecret:
    """ConfigManager.update_secret 测试"""

    def test_update_secret_rolls_back_when_save_fails(
        self,
        config_manager: ConfigManager,
        monkeypatch: pytest.MonkeyPatch,
    ):
        """候选落盘失败时 live state 从未发布。"""
        original      = config_manager.secrets
        original_file = config_manager.secrets_path.read_bytes()

        def _boom(_fd: int) -> None:
            raise OSError("disk full")

        # 在 OS 层让落盘失败：写入已经发生，但持久化刷盘报错。
        monkeypatch.setattr("core.config.os.fsync", _boom)

        with pytest.raises(OSError):
            config_manager.update_secret("admin_user_ids", [99999])

        assert config_manager.secrets == original
        assert config_manager.secrets_path.read_bytes() == original_file


class TestConfigManagerSecretTransactions:
    """Content-CAS, revocation, retry, and canonicalization of secret writes."""

    def test_deleted_primary_refuses_mutation_and_is_not_resurrected(
        self,
        config_manager: ConfigManager,
    ):
        config_manager.secrets_path.unlink()

        with pytest.raises(ConfigLoadError, match="primary source is missing"):
            config_manager.set_plugin_secret("qingssh", "passwords.new", "must-not-return")

        assert not config_manager.secrets_path.exists()

    def test_external_valid_change_requires_reload_then_retry_merges_without_overwrite(
        self,
        config_manager: ConfigManager,
    ):
        external = {
            "admin_user_ids": [],
            "plugins"       : {
                "echo"    : {"api_key": "rotated"},
                "external": {"preserve": True},
            },
        }
        original = config_manager.snapshot()
        config_manager.secrets_path.write_text(json.dumps(external), encoding="utf-8")

        with pytest.raises(ConfigLoadError, match="changed on disk"):
            config_manager.set_plugin_secret("qingssh", "passwords.ref-1", "new")

        assert json.loads(config_manager.secrets_path.read_text(encoding="utf-8")) == external
        assert config_manager.snapshot().secrets_status is ConfigSourceStatus.VALID
        assert config_manager.snapshot().mutable_secrets() == original.mutable_secrets()

        config_manager = ConfigManager(config_manager.config_path, config_manager.secrets_path)
        confirmed      = config_manager.snapshot()
        assert confirmed.secrets_status is ConfigSourceStatus.VALID
        assert confirmed.mutable_secrets() == external
        config_manager.set_plugin_secret("qingssh", "passwords.ref-1", "new")

        disk = json.loads(config_manager.secrets_path.read_text(encoding="utf-8"))
        assert disk["plugins"]["echo"]["api_key"] == "rotated"
        assert disk["plugins"]["external"]["preserve"] is True
        assert disk["plugins"]["qingssh"]["passwords"]["ref-1"] == "new"
        assert config_manager.snapshot().mutable_secrets() == disk

    @pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_mutation_never_changes_live_or_disk(
        self,
        config_manager: ConfigManager,
        non_finite: float,
    ):
        before      = config_manager.snapshot()
        before_disk = config_manager.secrets_path.read_bytes()

        with pytest.raises(ValueError):
            config_manager.update_secret("admin_user_ids", [non_finite])

        after = config_manager.snapshot()
        assert after.mutable_secrets() == before.mutable_secrets()
        assert after.revision == before.revision
        assert config_manager.secrets_path.read_bytes() == before_disk

    @pytest.mark.parametrize("limit_kind", ["depth", "nodes", "bytes"])
    def test_mutation_limit_failure_never_changes_live_or_disk(
        self,
        config_manager: ConfigManager,
        limit_kind: str,
    ):
        if limit_kind == "depth":
            candidate: Any = "leaf"
            for _ in range(_MAX_CONFIG_TREE_DEPTH + 1):
                candidate = {"child": candidate}
        elif limit_kind == "nodes":
            candidate = [0] * _MAX_CONFIG_TREE_NODES
        else:
            candidate = "x" * _MAX_CONFIG_SOURCE_BYTES

        before      = config_manager.snapshot()
        before_disk = config_manager.secrets_path.read_bytes()
        with pytest.raises(ValueError):
            config_manager.set_plugin_secret("qingssh", "limits.candidate", candidate)

        after = config_manager.snapshot()
        assert after.revision == before.revision
        assert after.mutable_config() == before.mutable_config()
        assert after.mutable_secrets() == before.mutable_secrets()
        assert config_manager.secrets_path.read_bytes() == before_disk

    def test_tuple_input_is_canonicalized_and_live_matches_disk(
        self,
        config_manager: ConfigManager,
    ):
        config_manager.update_secret("admin_user_ids", (11, 22))
        config_manager.set_plugin_secret(
            "qingssh",
            "passwords.ordered",
            ("first", {"nested": [1, 2]}),
        )

        disk = json.loads(config_manager.secrets_path.read_text(encoding="utf-8"))
        snapshot = config_manager.snapshot()
        assert snapshot.secrets["admin_user_ids"] == (11, 22)
        ordered = snapshot.secrets["plugins"]["qingssh"]["passwords"]["ordered"]
        assert isinstance(ordered, tuple)
        assert ordered[0] == "first"
        assert ordered[1]["nested"] == (1, 2)
        assert snapshot.mutable_secrets() == disk
        assert disk["plugins"]["qingssh"]["passwords"]["ordered"] == [
            "first",
            {"nested": [1, 2]},
        ]


@pytest.mark.parametrize("commit_admin", [False, True])
def test_concurrent_admin_and_plugin_updates_survive_restart(
    config_manager, monkeypatch, commit_admin
):
    from core import config

    manager    = config_manager
    old_admins = manager.secrets["admin_user_ids"]
    manager.set_plugin_secret("demo", "key", "old-demo")
    manager.set_plugin_secret("other", "key", "other-only")
    entered, release = threading.Event(), threading.Event()
    write = config.atomic_write_bytes

    def publish(path, data):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
            if not commit_admin:
                raise OSError("合成磁盘错误")
        return write(path, data)

    monkeypatch.setattr(config, "atomic_write_bytes", publish)
    with ThreadPoolExecutor(max_workers=3) as pool:
        admins = pool.submit(manager.update_secret, "admin_user_ids", [8080])
        try:
            assert entered.wait(5)
            replace = pool.submit(manager.set_plugin_secret, "demo", "key", "updated-demo")
            revoke  = pool.submit(manager.delete_plugin_secret, "other", "key")
        finally:
            release.set()
        if commit_admin:
            admins.result(timeout=5)
        else:
            with pytest.raises(OSError):
                admins.result(timeout=5)
        replace.result(timeout=5)
        assert revoke.result(timeout=5)

    fresh = ConfigManager(manager.config_path, manager.secrets_path)
    assert fresh.secrets == manager.secrets
    assert fresh.secrets["admin_user_ids"] == ((8080,) if commit_admin else old_admins)
    assert fresh.get_plugin_secret("demo", "key") == "updated-demo"
    assert fresh.get_plugin_secret("other", "key") is None
