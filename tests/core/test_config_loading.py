"""配置初始化、快照和字段校验。"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest

from core.app.config import (
    _MAX_CONFIG_SOURCE_BYTES,
    ConfigLoadError,
    ConfigManager,
    normalize_config,
)
from core.runtime.config import _MAX_CONFIG_TREE_DEPTH, _MAX_CONFIG_TREE_NODES
from core.shared.config import ConfigSourceStatus, materialize_snapshot_value
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.assertions import logged_events


class TestConfigManagerInit:
    """ConfigManager 初始化测试"""

    def test_published_settings_are_read_only_and_their_copies_are_detached(self, config_manager):
        snapshot                              = config_manager.snapshot()
        config                                = materialize_snapshot_value(snapshot.config)
        secrets                               = materialize_snapshot_value(snapshot.secrets)
        config["plugins"]["echo"]["enabled"]  = False
        secrets["plugins"]["echo"]["api_key"] = "changed"

        with pytest.raises(TypeError):
            snapshot.config["plugins"]["echo"]["enabled"] = False
        assert config_manager.config["plugins"]["echo"]["enabled"] is True
        assert config_manager.secrets["plugins"]["echo"]["api_key"] == "test_key"


class TestStartupConfig:
    """启动配置校验"""

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("max_concurrency", 0),
            ("data_root", "bad\x00path"),
            ("bot_name", ["名字"]),
            ("command_prefixes", ["/", " "]),
            ("ws_queue_size", 0),
            ("inbound_ws_broadcast_timeout_seconds", 0),
            ("inbound_ws_broadcast_timeout_seconds", 301),
            ("timezone", "Mars/Olympus"),
            ("onebot_http_base", "ftp://example.com"),
            ("inbound_http_base", "https://127.0.0.1:12000"),
            ("inbound_ws_uri", "wss://127.0.0.1:12000/ws"),
            ("inbound_http_base", "http://0.0.0.0:12000"),
            ("inbound_trusted_tls_proxy", "true"),
            ("logging", {"level": "TRACE"}),
            ("logging", {"colour": True}),
            ("logging", {"keep_days": 0}),
            ("logging", "INFO"),
        ],
    )
    def test_startup_rejects_invalid_runtime_field_before_replacing_snapshot(
        self, config_manager, caplog, field: str, value: Any
    ):
        original  = config_manager.config
        candidate = materialize_snapshot_value(config_manager.config)
        if field.startswith(("ws_", "onebot_", "inbound_")):
            candidate["channels"]["qq"][field] = value
        else:
            candidate[field] = value
        config_manager.config_path.write_text(json.dumps(candidate), encoding="utf-8")

        with caplog.at_level(logging.ERROR, logger="core.app.config"):
            rejected = ConfigManager(
                config_manager.config_path, config_manager.secrets_path
            ).snapshot()

        assert rejected.config_status is ConfigSourceStatus.INVALID
        assert rejected.secrets_status is ConfigSourceStatus.INCONSISTENT
        assert rejected.secrets == {}
        assert config_manager.config == original
        # 日志按字段路径和错误类型码说明哪里不对，路径的第一段就是出错的配置项。
        invalid = logged_events(caplog, "config.field.invalid")
        assert {
            event.fields["field"].removeprefix("channels.qq.").split(".")[0] for event in invalid
        } == {field}
        assert all(event.fields["error_type"] for event in invalid)

    @pytest.mark.parametrize(
        ("http_base", "ws_uri"),
        [
            ("http://localhost:12000", "ws://localhost:12000/ws"),
            ("http://127.0.0.1:12000", "ws://127.0.0.1:12000/ws"),
            ("http://[::1]:12000", "ws://[::1]:12000/ws"),
        ],
    )
    def test_startup_accepts_plaintext_inbound_on_loopback(
        self, config_manager, http_base: str, ws_uri: str
    ):
        candidate = materialize_snapshot_value(config_manager.config)
        candidate["channels"]["qq"].update(
            {"inbound_http_base": http_base, "inbound_ws_uri": ws_uri}
        )
        config_manager.config_path.write_text(json.dumps(candidate), encoding="utf-8")

        config_manager = ConfigManager(config_manager.config_path, config_manager.secrets_path)

        assert config_manager.config["channels"]["qq"]["inbound_http_base"] == http_base
        assert config_manager.config["channels"]["qq"]["inbound_ws_uri"] == ws_uri

    def test_startup_accepts_non_loopback_only_with_trusted_tls_proxy_acknowledgement(
        self, config_manager
    ):
        candidate = materialize_snapshot_value(config_manager.config)
        candidate["channels"]["qq"].update(
            {
                "inbound_http_base"        : "http://0.0.0.0:12000",
                "inbound_ws_uri"           : "ws://0.0.0.0:12000/ws",
                "inbound_trusted_tls_proxy": True,
            }
        )
        config_manager.config_path.write_text(json.dumps(candidate), encoding="utf-8")

        config_manager = ConfigManager(config_manager.config_path, config_manager.secrets_path)

        assert config_manager.config["channels"]["qq"]["inbound_trusted_tls_proxy"] is True

    def test_packaged_config_loads_with_safe_defaults(self, tmp_path):
        example_path = REPOSITORY_ROOT / "config" / "config.json.example"

        manager = ConfigManager(example_path, tmp_path / "secrets.json")
        assert manager.snapshot().config_status is ConfigSourceStatus.VALID
        validated = manager.config

        assert validated["channels"]["qq"]["inbound_trusted_tls_proxy"] is False
        assert validated["channels"]["qq"]["inbound_ws_broadcast_timeout_seconds"] == 5.0
        assert validated["plugin_execution"]["global_sync_queue_limit"] >= 1
        # 照抄示例装好的实例不主动私聊任何人，也不往谁的账本里递论文
        assert validated["plugins"]["xiaoqing_companion"]["default_on"] == ()
        assert validated["plugins"]["arxiv_filter"]["offer_scopes"] == ()

    def test_plugin_execution_accepts_strict_global_and_override_limits(self):
        policy = {
            "timeout_seconds"        : 0,
            "parallel_limit"         : 1024,
            "admission_queue_limit"  : 0,
            "drain_timeout_seconds"  : 3600,
            "global_sync_queue_limit": 100000,
            "overrides"              : {"demo_2": {"timeout_seconds": 0.1}},
        }

        validated = normalize_config({"plugin_execution": policy})

        assert validated["plugin_execution"] == policy

    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("timeout_seconds", 0.01),
            ("timeout_seconds", 86400.1),
            ("timeout_seconds", None),
            ("timeout_seconds", "60"),
            ("parallel_limit", 0),
            ("parallel_limit", 1025),
            ("parallel_limit", True),
            ("parallel_limit", 4.0),
            ("parallel_limit", "4"),
            ("admission_queue_limit", -1),
            ("admission_queue_limit", 10001),
            ("admission_queue_limit", False),
            ("drain_timeout_seconds", 0),
            ("drain_timeout_seconds", 3600.1),
            ("drain_timeout_seconds", float("nan")),
            ("global_sync_queue_limit", 0),
            ("global_sync_queue_limit", 100001),
            ("global_sync_queue_limit", "256"),
        ],
    )
    def test_plugin_execution_rejects_invalid_or_coerced_limits(self, field: str, value: Any):
        with pytest.raises(ConfigLoadError, match="plugin_execution"):
            normalize_config({"plugin_execution": {field: value}})

    def test_plugin_execution_override_omits_unspecified_fields(self):
        validated = normalize_config(
            {
                "plugin_execution": {
                    "parallel_limit": 8,
                    "overrides"     : {"demo": {"timeout_seconds": 0}},
                }
            }
        )

        assert validated["plugin_execution"]["overrides"]["demo"] == {"timeout_seconds": 0.0}


class TestConfigManagerUpdateSecret:
    """ConfigManager.update_secret 测试"""

    def test_update_secret_rolls_back_when_save_fails(self, config_manager, monkeypatch):
        """候选落盘失败时 live state 从未发布。"""
        original      = config_manager.secrets
        original_file = config_manager.secrets_path.read_bytes()

        def _boom(_fd: int) -> None:
            raise OSError("disk full")

        # 在 OS 层让落盘失败：写入已经发生，但持久化刷盘报错。
        monkeypatch.setattr("core.app.config.os.fsync", _boom)

        with pytest.raises(OSError):
            config_manager.update_secret("admin_user_ids", ["qq:99999"])

        assert config_manager.secrets == original
        assert config_manager.secrets_path.read_bytes() == original_file


class TestConfigManagerSecretTransactions:
    """Content-CAS, revocation, retry, and canonicalization of secret writes."""

    def test_deleted_primary_refuses_mutation_and_is_not_resurrected(self, config_manager):
        config_manager.secrets_path.unlink()

        with pytest.raises(ConfigLoadError, match="primary source is missing"):
            config_manager.set_plugin_secret("qingssh", "passwords.new", "must-not-return")

        assert not config_manager.secrets_path.exists()

    def test_external_valid_change_requires_reload_then_retry_merges_without_overwrite(
        self, config_manager
    ):
        external = {
            "admin_user_ids": [],
            "plugins"       : {"echo": {"api_key": "rotated"}, "external": {"preserve": True}},
        }
        original = config_manager.snapshot()
        config_manager.secrets_path.write_text(json.dumps(external), encoding="utf-8")

        with pytest.raises(ConfigLoadError, match="changed on disk"):
            config_manager.set_plugin_secret("qingssh", "passwords.ref-1", "new")

        assert json.loads(config_manager.secrets_path.read_text(encoding="utf-8")) == external
        assert config_manager.snapshot().secrets_status is ConfigSourceStatus.VALID
        assert config_manager.secrets == original.secrets

        config_manager = ConfigManager(config_manager.config_path, config_manager.secrets_path)
        confirmed      = config_manager.snapshot()
        assert confirmed.secrets_status is ConfigSourceStatus.VALID
        assert materialize_snapshot_value(confirmed.secrets) == external
        config_manager.set_plugin_secret("qingssh", "passwords.ref-1", "new")

        disk = json.loads(config_manager.secrets_path.read_text(encoding="utf-8"))
        assert disk["plugins"]["echo"]["api_key"] == "rotated"
        assert disk["plugins"]["external"]["preserve"] is True
        assert disk["plugins"]["qingssh"]["passwords"]["ref-1"] == "new"
        assert materialize_snapshot_value(config_manager.secrets) == disk

    @pytest.mark.parametrize("non_finite", [float("nan"), float("inf"), float("-inf")])
    def test_non_finite_mutation_never_changes_live_or_disk(
        self, config_manager, non_finite: float
    ):
        before      = config_manager.snapshot()
        before_disk = config_manager.secrets_path.read_bytes()

        with pytest.raises(ValueError):
            config_manager.update_secret("admin_user_ids", [non_finite])

        after = config_manager.snapshot()
        assert after.secrets == before.secrets
        assert after.revision == before.revision
        assert config_manager.secrets_path.read_bytes() == before_disk

    @pytest.mark.parametrize("limit_kind", ["depth", "nodes", "bytes"])
    def test_mutation_limit_failure_never_changes_live_or_disk(
        self, config_manager, limit_kind: str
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
        assert after.config == before.config
        assert after.secrets == before.secrets
        assert config_manager.secrets_path.read_bytes() == before_disk

    def test_tuple_input_is_canonicalized_and_live_matches_disk(self, config_manager):
        config_manager.update_secret("admin_user_ids", ("qq:11", "tg:22"))
        with pytest.raises(ValueError):
            config_manager.update_secret("admin_user_ids", [11, 22])
        config_manager.set_plugin_secret(
            "qingssh", "passwords.ordered", ("first", {"nested": [1, 2]})
        )

        disk = json.loads(config_manager.secrets_path.read_text(encoding="utf-8"))
        snapshot = config_manager.snapshot()
        assert snapshot.secrets["admin_user_ids"] == ("qq:11", "tg:22")
        ordered = snapshot.secrets["plugins"]["qingssh"]["passwords"]["ordered"]
        assert isinstance(ordered, tuple)
        assert ordered[0] == "first"
        assert ordered[1]["nested"] == (1, 2)
        assert materialize_snapshot_value(snapshot.secrets) == disk
        assert disk["plugins"]["qingssh"]["passwords"]["ordered"] == ["first", {"nested": [1, 2]}]
        # 插件读到的是副本，改动不影响已发布的密钥。
        detached = config_manager.get_plugin_secret("qingssh", "passwords.ordered")
        detached[1]["nested"].append(3)
        assert ordered[1]["nested"] == (1, 2)


@pytest.mark.parametrize("commit_admin", [False, True])
def test_concurrent_admin_and_plugin_updates_survive_restart(
    config_manager, monkeypatch, commit_admin
):
    from core.app import config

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
        admins = pool.submit(manager.update_secret, "admin_user_ids", ["qq:8080"])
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
    assert fresh.secrets["admin_user_ids"] == (("qq:8080",) if commit_admin else old_admins)
    assert fresh.get_plugin_secret("demo", "key") == "updated-demo"
    assert fresh.get_plugin_secret("other", "key") is None
