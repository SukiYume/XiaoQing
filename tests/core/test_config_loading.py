"""配置初始化、快照和字段校验。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest

from core.config import ConfigLoadError, ConfigManager, ConfigSourceStatus, _validate_runtime_config
from tests.helpers.assertions import logged_events
from tests.helpers.paths import REPOSITORY_ROOT


class TestConfigManagerInit:
    """ConfigManager 初始化测试"""

    def test_snapshot_mutable_exports_are_detached(self, config_manager: ConfigManager):
        snapshot                              = config_manager.snapshot()
        config                                = snapshot.mutable_config()
        secrets                               = snapshot.mutable_secrets()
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
        self,
        config_manager: ConfigManager,
        caplog: pytest.LogCaptureFixture,
        field: str,
        value: Any,
    ):
        original         = config_manager.config
        candidate        = config_manager.snapshot().mutable_config()
        candidate[field] = value
        config_manager.config_path.write_text(json.dumps(candidate), encoding="utf-8")

        with caplog.at_level(logging.ERROR, logger="core.config"):
            rejected = ConfigManager(
                config_manager.config_path, config_manager.secrets_path
            ).snapshot()

        assert rejected.config_status is ConfigSourceStatus.INVALID
        assert rejected.secrets_status is ConfigSourceStatus.INCONSISTENT
        assert rejected.secrets == {}
        assert config_manager.config == original
        # 日志按字段路径和错误类型码说明哪里不对，路径的第一段就是出错的配置项。
        invalid = logged_events(caplog, "config.field.invalid")
        assert {event.fields["field"].split(".")[0] for event in invalid} == {field}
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
        self,
        config_manager: ConfigManager,
        http_base: str,
        ws_uri: str,
    ):
        candidate = config_manager.snapshot().mutable_config()
        candidate.update(
            {
                "inbound_http_base": http_base,
                "inbound_ws_uri"   : ws_uri,
            }
        )
        config_manager.config_path.write_text(json.dumps(candidate), encoding="utf-8")

        config_manager = ConfigManager(config_manager.config_path, config_manager.secrets_path)

        assert config_manager.config["inbound_http_base"] == http_base
        assert config_manager.config["inbound_ws_uri"] == ws_uri

    def test_startup_accepts_non_loopback_only_with_trusted_tls_proxy_acknowledgement(
        self,
        config_manager: ConfigManager,
    ):
        candidate = config_manager.snapshot().mutable_config()
        candidate.update(
            {
                "inbound_http_base"        : "http://0.0.0.0:12000",
                "inbound_ws_uri"           : "ws://0.0.0.0:12000/ws",
                "inbound_trusted_tls_proxy": True,
            }
        )
        config_manager.config_path.write_text(json.dumps(candidate), encoding="utf-8")

        config_manager = ConfigManager(config_manager.config_path, config_manager.secrets_path)

        assert config_manager.config["inbound_trusted_tls_proxy"] is True

    def test_packaged_config_loads_with_safe_defaults(self, tmp_path: Path):
        example_path = REPOSITORY_ROOT / "config" / "config.json.example"

        manager = ConfigManager(example_path, tmp_path / "secrets.json")
        assert manager.snapshot().config_status is ConfigSourceStatus.VALID
        validated = manager.config

        assert validated["inbound_trusted_tls_proxy"] is False
        assert validated["inbound_ws_broadcast_timeout_seconds"] == 5.0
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
            "overrides"              : {
                "demo_2": {
                    "timeout_seconds": 0.1,
                }
            },
        }

        validated = _validate_runtime_config({"plugin_execution": policy})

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
    def test_plugin_execution_rejects_invalid_or_coerced_limits(
        self,
        field: str,
        value: Any,
    ):
        with pytest.raises(ConfigLoadError, match="plugin_execution"):
            _validate_runtime_config({"plugin_execution": {field: value}})

    def test_plugin_execution_override_omits_unspecified_fields(self):
        validated = _validate_runtime_config(
            {
                "plugin_execution": {
                    "parallel_limit": 8,
                    "overrides"     : {"demo": {"timeout_seconds": 0}},
                }
            }
        )

        assert validated["plugin_execution"]["overrides"]["demo"] == {"timeout_seconds": 0.0}
