"""快照、热重载和权限。"""

from __future__ import annotations

import json
import logging
import platform
from pathlib import Path
from typing import Any

import pytest

from core.config import (
    ConfigManager,
    ConfigSnapshot,
    ConfigSourceStatus,
    _check_secrets_file_permissions,
    materialize_snapshot_value,
)
from tests.helpers.assertions import logged_events


class TestConfigSnapshot:
    """ConfigSnapshot 数据类测试"""

    def test_builtin_base_methods_cannot_mutate_snapshot_containers(self):
        snapshot = ConfigSnapshot(
            config   = {"nested": {"enabled": True}, "items": [1, 2]},
            secrets  = {"plugins": {"demo": {"token": "secret"}}},
            revision = 7,
        )

        with pytest.raises(TypeError):
            dict.__setitem__(snapshot.config, "new", "value")
        with pytest.raises(TypeError):
            dict.update(snapshot.config["nested"], {"enabled": False})
        with pytest.raises(TypeError):
            dict.__ior__(snapshot.config, {"new": "value"})
        with pytest.raises(TypeError):
            list.__setitem__(snapshot.config["items"], 0, 99)
        with pytest.raises(TypeError):
            list.append(snapshot.config["items"], 3)
        with pytest.raises(TypeError):
            list.__iadd__(snapshot.config["items"], [3])
        with pytest.raises((AttributeError, TypeError)):
            object.__setattr__(snapshot, "revision", 999)

        rebound_items = snapshot.config["items"]
        rebound_items += (3,)
        repeated_items = snapshot.config["items"]
        repeated_items *= 2
        with pytest.raises(TypeError):
            rebound_mapping = snapshot.config
            rebound_mapping |= {"new": "detached"}
        merged = snapshot.config | {"new": "detached"}
        assert rebound_items == (1, 2, 3)
        assert repeated_items == (1, 2, 1, 2)
        assert merged["new"] == "detached"
        assert snapshot.config["items"] == (1, 2)
        assert "new" not in snapshot.config
        assert snapshot.config["nested"]["enabled"] is True
        assert snapshot.revision == 7

    def test_constructor_detaches_mutable_inputs(self):
        config  = {"nested": {"items": [1]}}
        secrets = {"plugins": {"demo": {"token": "before"}}}
        snapshot = ConfigSnapshot(config=config, secrets=secrets)

        config["nested"]["items"].append(2)
        secrets["plugins"]["demo"]["token"] = "after"

        assert snapshot.config["nested"]["items"] == (1,)
        assert snapshot.secrets["plugins"]["demo"]["token"] == "before"

    def test_materialize_snapshot_value_returns_detached_mutable_containers(self):
        snapshot = ConfigSnapshot(
            config  = {"nested": {"items": [1, {"enabled": True}]}},
            secrets = {},
        )

        materialized                        = materialize_snapshot_value(snapshot.config["nested"])
        materialized["items"][1]["enabled"] = False
        materialized["items"].append(2)

        assert materialized == {"items": [1, {"enabled": False}, 2]}
        assert snapshot.config["nested"] == {"items": (1, {"enabled": True})}

    def test_replace_snapshot_detaches_caller_aliases(self, config_manager: ConfigManager):
        config  = {"nested": {"items": [1]}}
        secrets = {"plugins": {"demo": {"token": "before"}}}
        config_manager._replace_snapshot(config, secrets)

        config["nested"]["items"].append(2)
        secrets["plugins"]["demo"]["token"] = "after"

        assert config_manager.config["nested"]["items"] == (1,)
        assert config_manager.secrets["plugins"]["demo"]["token"] == "before"

    @pytest.mark.parametrize(
        ("candidate_config", "candidate_secrets"),
        [
            ({"bad": float("inf")}, {"token": "candidate"}),
            ({"bot_name": "candidate"}, {"bad": float("inf")}),
        ],
    )
    def test_replace_snapshot_failure_is_atomic(
        self,
        config_manager: ConfigManager,
        candidate_config: dict[str, Any],
        candidate_secrets: dict[str, Any],
    ):
        before         = config_manager.snapshot()
        before_config  = config_manager.config
        before_secrets = config_manager.secrets
        with pytest.raises(ValueError, match="must be finite"):
            config_manager._replace_snapshot(candidate_config, candidate_secrets)

        assert config_manager.config is before_config
        assert config_manager.secrets is before_secrets
        assert config_manager.snapshot() == before


class TestCheckSecretsFilePermissions:
    """_check_secrets_file_permissions 测试"""

    def test_logs_on_windows(self, tmp_path: Path, caplog, monkeypatch):
        """测试 Windows 上的日志"""
        # 模拟 Windows
        monkeypatch.setattr(platform, "system", lambda: "Windows")

        test_file = tmp_path / "secrets.json"
        test_file.write_text("{}")

        with caplog.at_level(logging.INFO):
            _check_secrets_file_permissions(test_file)

        # 应该记录 INFO 级别事件，说明 Windows 上跳过了权限位检查
        (skipped,) = logged_events(caplog, "config.secrets_permissions.skipped")
        assert skipped.fields["platform"] == "windows"


class TestConfigHotReload:
    """测试配置热加载功能"""

    def test_invalid_config_handling(self, tmp_path: Path):
        """测试无效配置处理"""
        # 创建无效的 config 文件
        invalid_config = tmp_path / "invalid_config.json"
        invalid_config.write_text("{invalid json}", encoding="utf-8")

        invalid_secrets = tmp_path / "invalid_secrets.json"

        # Initial load records the invalid primary and starts from an empty LKG.
        manager = ConfigManager(invalid_config, invalid_secrets)
        assert manager.config == {}
        assert manager.secrets == {}
        assert manager.snapshot().config_status is ConfigSourceStatus.INVALID
        assert manager.snapshot().secrets_status is ConfigSourceStatus.MISSING

    def test_missing_secrets_fallback(self, tmp_path: Path):
        """测试缺失secrets.json的降级处理"""
        config_file = tmp_path / "config.json"
        config_data = {"bot_name": "测试机器人"}
        config_file.write_text(
            json.dumps(config_data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        # 使用不存在的 secrets 文件
        missing_secrets = tmp_path / "nonexistent_secrets.json"

        # ConfigManager 应该能处理缺失的 secrets 文件
        manager = ConfigManager(config_file, missing_secrets)
        assert manager.secrets == {}
        assert manager.config.get("bot_name") == "测试机器人"
