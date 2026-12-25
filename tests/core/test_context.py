"""PluginContext 的配置、会话和静音接口，以及插件主体和投递目标的校验。"""

import asyncio
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from core.runtime.config import freeze_config_mapping
from core.runtime.context import PluginContext
from core.runtime.dispatcher import Dispatcher
from core.sdk.ai import resolve_route_config, route_configured
from core.sdk.interfaces import (
    DeliveryTarget,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from core.sdk.session import SessionManager
from tests.helpers.settings_snapshot import plugin_test_context, settings_snapshot


@pytest.fixture
def sample_context(tmp_path: Path) -> PluginContext:
    """创建示例 PluginContext"""
    return plugin_test_context(
        tmp_path,
        "echo",
        config={"bot_name": "测试机器人", "command_prefixes": ["/"]},
        secrets={"plugins": {"echo": {"api_key": "plugin-key"}, "other": {"hidden": True}}},
        current_user_id=12345,
        current_group_id=67890,
        principal=PluginPrincipal(kind="user", user_id=12345, is_bot_admin=True),
        capabilities=PluginCapabilities(is_bot_admin=True),
        request_id="test_request_001",
    )


class TestPluginContextAccess:
    """PluginContext 属性访问测试"""

    def test_default_groups_of_an_ordinary_call_come_from_the_channel(
        self, sample_context: PluginContext
    ):
        sample_context.channel_groups = (123, 456)
        assert sample_context.default_groups() == [123, 456]

    @pytest.mark.parametrize(
        ("delivery_targets", "expected"),
        [
            (
                (DeliveryTarget("group", 123, "qq"), DeliveryTarget("group", 456, "qq")),
                ["123", "456"],
            ),
            ((), []),
        ],
    )
    def test_scheduled_default_groups_use_core_resolved_targets(
        self,
        sample_context: PluginContext,
        delivery_targets: tuple[DeliveryTarget, ...],
        expected: list[int],
    ):
        """定时插件读取 Core 已解析的清单目标，显式空列表也不会回退。"""

        sample_context.channel_groups = (999,)
        sample_context.principal      = PluginPrincipal(
            kind="scheduled_system", delivery_targets=delivery_targets
        )

        assert sample_context.default_groups() == expected

    def test_atomic_settings_reader_and_detached_config_access(self, sample_context: PluginContext):
        """成组配置读取只消费一代快照，返回值不能反向修改快照。"""
        config = freeze_config_mapping({"plugins": {"echo": {"nested": {"items": [{"value": 1}]}}}})
        settings = settings_snapshot(config=config, revision=7)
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
        assert config["plugins"]["echo"]["nested"]["items"][0]["value"] == 1

    def test_clock_uses_current_settings_timezone(self, sample_context: PluginContext):
        for timezone, offset in (("UTC", 0), ("Asia/Shanghai", 8 * 3600)):
            sample_context.settings_reader = lambda tz=timezone: settings_snapshot(
                config={"timezone": tz}
            )
            assert sample_context.now().utcoffset().total_seconds() == offset

    def test_settings_snapshot_extracts_only_the_scoped_plugin_namespaces(
        self, sample_context: PluginContext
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
            config={"plugins": {"echo": "invalid"}}, secrets={"plugins": []}, revision=3
        )

        assert settings.plugin_config("echo") == {}
        assert settings.plugin_secrets("echo") == {}

    def test_plugin_settings_carry_only_the_ai_routes_the_plugin_may_use(self, tmp_path: Path):
        """插件的配置视图里有模型简称表、全局 route 和它专属的 route，够它解析自己的 route；
        供应商的地址和代理、别的插件专属的 route 不在其中。"""

        relay  = {"api_base": "https://relay.example/v1", "proxy": "http://proxy.example:8080"}
        models = {"fast": "relay/fast-model", "eyes": {"model": "relay/eyes-model", "vision": True}}
        routes = {
            "vision"       : "eyes",
            "echo.chat"    : ["fast", "relay/slow-model@high"],
            "other.summary": "fast",
        }
        context = plugin_test_context(
            tmp_path,
            "echo",
            config  = {"ai": {"providers": {"relay": relay}, "models": models, "routes": routes}},
            secrets = {"ai": {"providers": {"relay": {"api_key": "<RELAY_API_KEY>"}}}},
        )

        settings = context.get_settings_snapshot()

        assert set(settings.config["ai"]) == {"models", "routes"}
        assert settings.config["ai"]["models"] == models
        assert set(settings.config["ai"]["routes"]) == {"vision", "echo.chat"}
        assert "ai" not in settings.secrets
        chat = resolve_route_config(settings.config, "echo", "chat")
        assert chat.model_names == ("fast", "relay/slow-model@high")
        assert route_configured(context, "vision") and not route_configured(context, "summary")


class TestPluginContextMethods:
    """PluginContext 方法调用测试"""

    def test_plugin_mutes_and_unmutes_a_group_through_the_dispatcher(
        self, sample_context: PluginContext, dispatcher: Dispatcher
    ):
        sample_context.mute_control = dispatcher

        sample_context.mute_group(67890, 30)

        assert dispatcher.is_muted(67890)
        assert 29 < sample_context.get_mute_remaining(67890) <= 30
        assert sample_context.unmute_group(67890) is True
        assert sample_context.get_mute_remaining(67890) == 0
        assert sample_context.unmute_group(67890) is False

    async def test_session_helpers_use_isolated_snapshots(self, sample_context: PluginContext):
        manager = SessionManager()
        sample_context.session_manager = manager
        created = await sample_context.create_session({"nested": {"value": 1}})
        before = await manager.peek(12345, 67890)
        assert before is not None

        created.data["nested"]["value"] = 2
        read                            = await sample_context.get_session()
        assert read is not None and read.data["nested"]["value"] == 1

        await sample_context.update_session(lambda working: working.set("value", 3))
        read.data["nested"]["value"] = 4
        committed                    = await manager.peek(12345, 67890)
        assert committed is not None
        assert committed.get("value") == 3
        assert committed.data["nested"]["value"] == 1

    async def test_expired_session_returns_none_until_explicitly_recreated(
        self, sample_context: PluginContext
    ):
        manager                        = SessionManager()
        sample_context.session_manager = manager
        await sample_context.create_session({"step": 1}, timeout=0.02)
        await asyncio.sleep(0.05)

        assert await sample_context.get_session() is None
        assert await manager.peek(12345, 67890) is None

        recreated = await sample_context.create_session({"step": 2})
        assert recreated.get("step") == 2


def test_delivery_target_is_validated_and_immutable():
    private = DeliveryTarget("private", 123, "qq")
    group   = DeliveryTarget("group", 456, "qq")

    assert (private.user_id, private.group_id) == ("123", None)
    assert (group.user_id, group.group_id) == (None, "456")
    with pytest.raises(FrozenInstanceError):
        group.target_id = 789  # type: ignore[misc]
    for invalid in ("", "x\n", True):
        with pytest.raises((TypeError, ValueError)):
            DeliveryTarget("group", invalid)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        DeliveryTarget("broadcast", 1)


def test_plugin_principal_validates_identity_and_group_authority():
    principal = PluginPrincipal(kind="user", user_id=123, group_id=456, group_role="admin")

    assert principal.can_manage_group(456) is True
    assert principal.can_manage_group(True) is False
    assert principal.can_manage_group("456") is True
    for invalid_id in ("", "x\n", True):
        with pytest.raises((TypeError, ValueError)):
            PluginPrincipal(kind="user", user_id=invalid_id)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        PluginPrincipal(kind="unknown")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        PluginPrincipal(kind="user", user_id=1, is_private=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="requires user_id"):
        PluginPrincipal(kind="user")
    with pytest.raises(ValueError, match="must not have group_id"):
        PluginPrincipal(kind="user", user_id=1, group_id=2, is_private=True)
    with pytest.raises(ValueError, match="must not carry user scope"):
        PluginPrincipal(kind="lifecycle", user_id=1)
    # 无人值守只用于替某个人跑他自己的定时任务。
    assert PluginPrincipal(kind="user", user_id=1, is_private=True, unattended=True).unattended
    with pytest.raises(ValueError, match="only user principals may be unattended"):
        PluginPrincipal(kind="scheduled_system", unattended=True)
    with pytest.raises(TypeError):
        PluginPrincipal(kind="user", user_id=1, unattended=1)  # type: ignore[arg-type]
    scheduled = PluginPrincipal(kind="scheduled_system", schedule_delivery="silent")
    assert scheduled.schedule_delivery == "silent"
    with pytest.raises(ValueError, match="only scheduled principals"):
        PluginPrincipal(kind="lifecycle", schedule_delivery="silent")
    with pytest.raises(ValueError, match="delivery mode"):
        PluginPrincipal(
            kind              = "scheduled_system",
            schedule_delivery = "plugin",  # type: ignore[arg-type]
        )
