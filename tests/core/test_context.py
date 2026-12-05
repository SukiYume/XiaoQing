"""
PluginContext 单元测试
"""

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.config import ConfigSnapshot, lookup_dotted
from core.context import PluginContext
from core.interfaces import (
    DeliveryTarget,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from core.session import SessionManager


def _settings_generation(
    config: dict[str, Any],
    secrets: dict[str, Any],
    revision: int = 0,
) -> PluginSettingsSnapshot:
    """按 Core 的方式冻结一代配置，交给读取器返回。"""

    frozen = ConfigSnapshot(config=config, secrets=secrets, revision=revision)
    return PluginSettingsSnapshot(
        config   = frozen.config,
        secrets  = frozen.secrets,
        revision = frozen.revision,
    )


def _readers(plugin_name: str, settings: PluginSettingsSnapshot) -> dict[str, Any]:
    """Core 交给插件上下文的两个读取器：同一代配置里读设置与密钥。"""

    return {
        "settings_reader": lambda: settings,
        "secret_reader"  : lambda path: lookup_dotted(settings.plugin_secrets(plugin_name), path),
    }


@pytest.fixture
def sample_context(tmp_path: Path) -> PluginContext:
    """创建示例 PluginContext"""
    config  = {"bot_name": "测试机器人", "command_prefixes": ["/"]}
    secrets = {
        "admin_user_ids": [12345],
        "plugins"       : {"echo": {"api_key": "plugin-key"}, "other": {"hidden": True}},
    }
    return PluginContext(
        config       = config,
        secrets      = secrets,
        plugin_name  = "echo",
        plugin_dir   = tmp_path / "plugins" / "echo",
        data_dir     = tmp_path / "data" / "echo",
        runtime_root = tmp_path,
        http_session = None,
        send_action=AsyncMock(return_value=True),
        reload_config       = lambda: None,
        reload_plugins      = lambda: None,
        get_command_catalog = lambda: (),
        list_plugins        = lambda: [],
        current_user_id     = 12345,
        current_group_id    = 67890,
        principal=PluginPrincipal(kind="user", user_id=12345, is_bot_admin=True),
        capabilities=PluginCapabilities(is_bot_admin=True),
        request_id = "test_request_001",
        state      = {},
        **_readers("echo", _settings_generation(config, secrets)),
    )


class TestPluginContextInit:
    """PluginContext 初始化测试"""

    def test_default_groups_and_nested_secrets_are_detached(self, sample_context: PluginContext):
        snapshot = ConfigSnapshot(
            config  = {"default_group_ids": [123, 456]},
            secrets = {
                "plugins": {
                    "echo": {
                        "api_key": "snapshot-key",
                        "payload": {"items": [{"value": 1}]},
                    }
                }
            },
        )
        sample_context.config  = snapshot.config
        sample_context.secrets = snapshot.secrets
        for name, reader in _readers(
            "echo", PluginSettingsSnapshot(snapshot.config, snapshot.secrets, 0)
        ).items():
            setattr(sample_context, name, reader)
        assert sample_context.default_groups() == [123, 456]
        assert isinstance(sample_context.default_groups(), list)
        assert sample_context.get_secret("api_key") == "snapshot-key"
        payload = sample_context.get_secret("payload")
        assert isinstance(payload, dict)
        assert isinstance(payload["items"], list)
        payload["items"][0]["value"] = 2
        assert snapshot.secrets["plugins"]["echo"]["payload"]["items"][0]["value"] == 1


class TestPluginContextAccess:
    """PluginContext 属性访问测试"""

    def test_config_access(self, sample_context: PluginContext):
        """测试配置访问"""
        assert sample_context.config["bot_name"] == "测试机器人"
        assert sample_context.config["command_prefixes"] == ("/",)

    @pytest.mark.parametrize(
        ("delivery_targets", "expected"),
        [
            (
                (
                    DeliveryTarget("group", 123),
                    DeliveryTarget("group", 456),
                ),
                [123, 456],
            ),
            ((), []),
        ],
    )
    def test_scheduled_default_groups_use_core_resolved_targets(
        self,
        sample_context: PluginContext,
        delivery_targets: tuple[DeliveryTarget, ...],
        expected: list[int],
    ) -> None:
        """定时插件读取 Core 已解析的清单目标，显式空列表也不会回退。"""

        sample_context.config    = {"default_group_ids": (999,)}
        sample_context.principal = PluginPrincipal(
            kind             = "scheduled_system",
            delivery_targets = delivery_targets,
        )

        assert sample_context.default_groups() == expected

    def test_secrets_access(self, sample_context: PluginContext):
        """构造器也必须裁剪全局与其他插件密钥，并冻结当前插件视图。"""
        assert "admin_user_ids" not in sample_context.secrets
        assert "other" not in sample_context.secrets["plugins"]
        assert sample_context.get_secret("api_key") == "plugin-key"
        with pytest.raises(TypeError):
            sample_context.secrets["plugins"]["echo"]["api_key"] = "changed"

    def test_atomic_settings_reader_and_detached_config_access(
        self,
        sample_context: PluginContext,
    ):
        """成组配置读取只消费一代快照，返回值不能反向修改快照。"""
        source = ConfigSnapshot(
            config={
                "plugins": {
                    "echo": {
                        "nested": {"items": [{"value": 1}]},
                    }
                }
            },
            secrets  = {"plugins": {"echo": {"api_key": "current"}}},
            revision = 7,
        )
        settings = PluginSettingsSnapshot(
            config   = source.config,
            secrets  = source.secrets,
            revision = source.revision,
        )
        reads: list[int] = []

        def read_settings() -> PluginSettingsSnapshot:
            reads.append(settings.revision)
            return settings

        sample_context.settings_reader = read_settings

        observed = sample_context.get_settings_snapshot()
        nested   = sample_context.get_config("nested")

        assert observed is settings
        assert reads == [7, 7]
        assert nested == {"items": [{"value": 1}]}
        nested["items"][0]["value"] = 2
        assert source.config["plugins"]["echo"]["nested"]["items"][0]["value"] == 1

    def test_clock_uses_current_settings_timezone(self, sample_context: PluginContext):
        for timezone, offset in (("UTC", 0), ("Asia/Shanghai", 8 * 3600)):
            sample_context.settings_reader = lambda tz=timezone: _settings_generation(
                {"timezone": tz}, {}
            )
            assert sample_context.now().utcoffset().total_seconds() == offset

    def test_secret_reads_follow_the_core_supplied_settings_generation(
        self,
        sample_context: PluginContext,
    ):
        """密钥与配置只经 Core 给的读取器读取，读取器换代后立即读到新一代。"""

        for name, reader in _readers(
            "echo",
            _settings_generation(
                {"plugins": {"echo": {}}},
                {"plugins": {"echo": {"api_key": "your-api-key-placeholder"}}},
                revision=8,
            ),
        ).items():
            setattr(sample_context, name, reader)

        assert sample_context.get_secret("api_key") == "your-api-key-placeholder"
        assert sample_context.get_settings_snapshot().revision == 8

    def test_settings_and_secret_reads_fail_without_core_readers(
        self,
        sample_context: PluginContext,
    ):
        """没有 Core 读取器时报错，不再从自己的 config / secrets 字段回退。"""

        sample_context.settings_reader = None
        sample_context.secret_reader   = None

        with pytest.raises(RuntimeError, match="settings reader unavailable"):
            sample_context.get_settings_snapshot()
        with pytest.raises(RuntimeError, match="settings reader unavailable"):
            sample_context.get_config("api_key")
        with pytest.raises(RuntimeError, match="secret reader unavailable"):
            sample_context.get_secret("api_key")

    def test_settings_snapshot_extracts_only_the_scoped_plugin_namespaces(
        self,
        sample_context: PluginContext,
    ):
        sample_context.settings_reader = lambda: PluginSettingsSnapshot(
            config   = {"plugins": {"echo": {"enabled": True}}},
            secrets  = {"plugins": {"echo": {"api_key": "plugin-key"}}},
            revision = 4,
        )
        settings = sample_context.get_settings_snapshot()

        assert settings.plugin_config("echo") == {"enabled": True}
        assert settings.plugin_secrets("echo") == {"api_key": "plugin-key"}
        assert settings.plugin_config("other") == {}
        assert settings.plugin_secrets("other") == {}

    def test_settings_snapshot_treats_malformed_namespaces_as_absent(self):
        settings = PluginSettingsSnapshot(
            config   = {"plugins": {"echo": "invalid"}},
            secrets  = {"plugins": []},
            revision = 3,
        )

        assert settings.plugin_config("echo") == {}
        assert settings.plugin_secrets("echo") == {}


class TestPluginContextMethods:
    """PluginContext 方法调用测试"""

    def test_mute_control_delegates_exact_group_duration_and_result(
        self,
        sample_context: PluginContext,
    ):
        mute_control                                 = MagicMock()
        mute_control.unmute_group.return_value       = True
        mute_control.get_mute_remaining.return_value = 12.5
        sample_context.mute_control                  = mute_control

        sample_context.mute_group(67890, 30.5)

        mute_control.mute_group.assert_called_once_with(67890, 30.5)
        assert sample_context.unmute_group(67890) is True
        mute_control.unmute_group.assert_called_once_with(67890)
        assert sample_context.get_mute_remaining(67890) == 12.5
        mute_control.get_mute_remaining.assert_called_once_with(67890)

    @pytest.mark.asyncio
    async def test_session_helpers_use_snapshots_and_non_touching_exists(
        self,
        sample_context: PluginContext,
    ):
        manager = SessionManager()
        sample_context.session_manager = manager
        created = await sample_context.create_session({"nested": {"value": 1}})
        before = await manager.peek(12345, 67890)
        assert before is not None

        assert await sample_context.has_session() is True
        after_exists = await manager.peek(12345, 67890)
        assert after_exists is not None
        assert after_exists.updated_at == before.updated_at

        created.data["nested"]["value"] = 2
        read                            = await sample_context.get_session()
        assert read is not None and read.data["nested"]["value"] == 1

        await sample_context.update_session(lambda working: working.set("value", 3))
        read.data["nested"]["value"] = 4
        committed                    = await manager.peek(12345, 67890)
        assert committed is not None
        assert committed.get("value") == 3
        assert committed.data["nested"]["value"] == 1

    @pytest.mark.asyncio
    async def test_expired_session_returns_none_until_explicitly_recreated(
        self,
        sample_context: PluginContext,
    ):
        manager                        = SessionManager()
        sample_context.session_manager = manager
        await sample_context.create_session({"step": 1}, timeout=30)
        stored = manager._sessions[(12345, 67890)]
        stored.updated_at -= 31

        assert await sample_context.get_session() is None
        assert await sample_context.has_session() is False
        assert await manager.peek(12345, 67890) is None

        recreated = await sample_context.create_session({"step": 2})
        assert recreated.get("step") == 2
