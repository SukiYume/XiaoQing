"""bot_core 插件单元测试。"""

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.interfaces import PluginCapabilities, PluginPrincipal
from core.message import PluginRequest
from core.public_errors import PUBLIC_ERROR_PREFIX
from core.router import CommandCatalogNode
from plugins.bot_core import main as bot_core
from tests.helpers.assertions import logged_events
from tests.helpers.paths import REPOSITORY_ROOT

ROOT = REPOSITORY_ROOT


def _catalog_node(
    code: str,
    plugin: str,
    path: tuple[str, ...],
    help_text: str,
    usage: str,
    *,
    aliases: tuple[str, ...]                 = (),
    children: tuple[CommandCatalogNode, ...] = (),
    permission: str                          = "public",
    contexts: tuple[str, ...]                = ("private", "group"),
    examples: tuple[str, ...]                = (),
    invalid_examples: tuple[str, ...]        = (),
) -> CommandCatalogNode:
    return CommandCatalogNode(
        code             = code,
        plugin           = plugin,
        path             = path,
        name             = path[-1],
        aliases          = aliases,
        help_text        = help_text,
        usage            = usage,
        permission       = permission,
        contexts         = contexts,
        examples         = examples,
        invalid_examples = invalid_examples,
        children         = children,
    )


def _sample_catalog() -> tuple[CommandCatalogNode, ...]:
    help_search = _catalog_node(
        "bot_core.help.search",
        "bot_core",
        ("help", "search"),
        "搜索命令",
        "/help search <关键词>",
        aliases          = ("find", "搜索"),
        examples         = ("/help search 提醒",),
        invalid_examples = ("/help search",),
    )
    return (
        _catalog_node(
            "bot_core.help",
            "bot_core",
            ("help",),
            "查看完整命令目录",
            "/help [关键词]",
            aliases  = ("h", "帮助"),
            children = (help_search,),
        ),
        _catalog_node(
            "bot_core.reload",
            "bot_core",
            ("reload",),
            "查看重启生效说明",
            "/reload",
            aliases=("重载",),
        ),
        _catalog_node(
            "chat.chat",
            "chat",
            ("chat",),
            "与 AI 对话",
            "/chat <消息>",
            aliases=("gpt",),
        ),
    )


@pytest.fixture
def mock_context():
    """模拟插件上下文"""

    class MockContext:
        def __init__(self):
            self.plugin_dir = ROOT / "plugins" / "bot_core"
            self.data_dir   = self.plugin_dir / "data"
            self.secrets    = {"plugins": {"bot_core": {}}}
            self.metrics    = None
            self.principal  = PluginPrincipal(
                kind         = "user",
                user_id      = 12345,
                is_bot_admin = True,
                is_private   = True,
            )
            secret_admin = MagicMock()
            values       = {
                "plugins": {
                    "signin": {
                        "yingshijufeng": {"sid": "test_sid_12345"},
                    },
                },
                "admin_user_ids": [12345, 67890],
            }

            def get_secret(path):
                current = values
                for part in path.split("."):
                    if not isinstance(current, dict) or part not in current:
                        raise KeyError(path)
                    current = current[part]
                return current

            secret_admin.get.side_effect = get_secret
            self.capabilities            = PluginCapabilities(
                is_bot_admin = True,
                secret_admin = secret_admin,
            )
            self.send_action = AsyncMock(return_value=True)
            self.mute_group = MagicMock()
            self.unmute_group = MagicMock(return_value=True)
            self.get_mute_remaining = MagicMock(return_value=0)

        def get_command_catalog(self):
            """返回 Core 发布的结构化命令快照。"""

            return _sample_catalog()

        def list_plugins(self):
            """返回插件列表"""
            return ["bot_core", "chat", "echo", "choice"]

    return MockContext()


@pytest.fixture
def mock_event():
    """模拟群消息事件"""
    return {"user_id": 12345, "group_id": 54321, "message": "test", "message_type": "group"}


@pytest.fixture
def mock_private_event():
    """模拟私聊消息事件"""
    return {"user_id": 12345, "message": "test", "message_type": "private"}


@pytest.fixture
def mock_context_with_mute():
    """模拟有静音状态的上下文"""

    class MockContext:
        def __init__(self):
            self.plugin_dir = ROOT / "plugins" / "bot_core"
            self.data_dir   = self.plugin_dir / "data"
            self.get_mute_remaining = MagicMock(return_value=5.0)
            self.unmute_group = MagicMock(return_value=True)

        def get_command_catalog(self):
            return ()

    return MockContext()


@pytest.fixture
def mock_context_with_metrics():
    """模拟带metrics的上下文"""

    class MockMetrics:
        async def get_summary(self):
            return {
                "uptime_seconds": 3600,
                "global"        : {
                    "total_calls" : 1000,
                    "success_rate": 0.95,
                    "avg_time"    : 0.123,
                    "slow_calls"  : 5,
                    "errors"      : 50,
                },
                "top_slow_plugins": [
                    {"plugin": "xiaoqing_chat", "avg_time": 1.5},
                    {"plugin": "arxiv_filter", "avg_time": 0.8},
                ],
            }

    class MockContext:
        def __init__(self):
            self.plugin_dir = ROOT / "plugins" / "bot_core"
            self.data_dir   = self.plugin_dir / "data"
            self.metrics    = MockMetrics()

        def get_command_catalog(self):
            return ()

    return MockContext()


class TestHelpCommand:
    """测试帮助命令"""

    @pytest.mark.asyncio
    async def test_help_all_commands(self, mock_context):
        """默认帮助只显示插件级功能导航。"""
        result = await bot_core.handle(
            PluginRequest(command="help", args="", event={}), mock_context
        )
        result_text = result[0]["data"]["text"]
        assert "XiaoQing 功能导航" in result_text
        assert "bot_core（Core）" in result_text
        assert "/help" in result_text
        assert "/reload" in result_text
        assert "chat" in result_text
        assert "查看插件：/help pendo" in result_text
        assert "code:" not in result_text
        assert "bot_core.help.search" not in result_text

    @pytest.mark.asyncio
    async def test_help_exact_leaf_shows_metadata_only_on_detail_page(self, mock_context):
        result = await bot_core.handle(
            PluginRequest(command="help", args="help search", event={}), mock_context
        )

        result_text = result[0]["data"]["text"]
        assert result_text.startswith("📘 命令详情")
        assert "/help search <关键词>" in result_text
        assert "✓ /help search 提醒" in result_text
        assert "✗ /help search" in result_text
        assert "命令码：bot_core.help.search" in result_text
        assert "返回上级：/help help" in result_text

    @pytest.mark.asyncio
    async def test_help_json_without_query_keeps_complete_flat_catalog(self, mock_context):
        """自动化依赖的 JSON 全量目录不随人类首页分层而改变。"""

        result = await bot_core.handle(
            PluginRequest(command="help", args="json page 1", event={}), mock_context
        )
        payload = json.loads(result[0]["data"]["text"])

        assert payload["commands"][0]["subcommands"] == ["bot_core.help.search"]
        assert [command["code"] for command in payload["commands"]] == [
            "bot_core.help",
            "bot_core.help.search",
            "bot_core.reload",
            "chat.chat",
        ]


@pytest.mark.asyncio
async def test_reload_explains_when_changes_take_effect(mock_context):
    result = await bot_core.handle(PluginRequest(command="reload", args="", event={}), mock_context)
    assert "重启" in str(result)


class TestPluginsCommand:
    """测试插件列表命令"""

    @pytest.mark.asyncio
    async def test_plugins_list(self, mock_context):
        """测试显示插件列表"""
        result = await bot_core.handle(
            PluginRequest(command="plugins", args="", event={}), mock_context
        )
        result_text = str(result)
        # 应该包含插件列表信息
        assert "插件" in result_text or "plugin" in result_text.lower()


class TestMuteCommand:
    """测试静音命令"""

    @pytest.mark.asyncio
    async def test_mute_custom_minutes(self, mock_context, mock_event):
        """测试自定义分钟数"""
        result = await bot_core.handle(
            PluginRequest(command="闭嘴", args="30", event=mock_event), mock_context
        )
        result_text = str(result)
        # 应该显示30分钟
        assert "30" in result_text
        mock_context.mute_group.assert_called_once_with(54321, 30)

    @pytest.mark.asyncio
    async def test_mute_private_chat(self, mock_context, mock_private_event):
        """测试私聊不支持静音"""
        result = await bot_core.handle(
            PluginRequest(command="闭嘴", args="", event=mock_private_event), mock_context
        )
        result_text = str(result)
        assert "不支持" in result_text or "私聊" in result_text
        mock_context.mute_group.assert_not_called()

    @pytest.mark.parametrize("value", ["invalid", "-1"])
    @pytest.mark.asyncio
    async def test_mute_rejects_invalid_duration_without_using_default(
        self, mock_context, mock_event, value
    ):
        result = await bot_core.handle(
            PluginRequest(command="闭嘴", args=value, event=mock_event), mock_context
        )

        assert "时长格式错误" in str(result)
        mock_context.mute_group.assert_not_called()


class TestUnmuteCommand:
    """测试解除静音命令"""

    @pytest.mark.asyncio
    async def test_unmute_when_muted(self, mock_context_with_mute, mock_event):
        """测试静音时解除"""
        result = await bot_core.handle(
            PluginRequest(command="说话", args="", event=mock_event), mock_context_with_mute
        )
        result_text = str(result)
        # 应该确认解除静音
        assert "可以说话" in result_text or "解除" in result_text or "😊" in result_text
        mock_context_with_mute.get_mute_remaining.assert_called_once_with(54321)
        mock_context_with_mute.unmute_group.assert_called_once_with(54321)


class TestSetSecretCommand:
    """测试设置密钥命令"""

    @pytest.mark.asyncio
    async def test_set_secret_without_admin_capability(self, mock_context):
        mock_context.capabilities = PluginCapabilities()
        result                    = await bot_core.handle(
            PluginRequest(command="set_secret", args="path value", event={}), mock_context
        )
        result_text = str(result)
        assert "不可用" in result_text or "❌" in result_text

    @pytest.mark.asyncio
    async def test_set_secret_redacts_command_log_before_handler(self, mock_context, caplog):
        with caplog.at_level(logging.DEBUG, logger=bot_core.logger.name):
            await bot_core.handle(
                PluginRequest(
                    command = "set_secret",
                    args    = "plugins.signin.yingshijufeng.sid CANARY-secret",
                    event   = {"user_id": 1, "group_id": None},
                ),
                mock_context,
            )

        assert "CANARY-secret" not in caplog.text
        (command_log,) = logged_events(caplog, "command.run")
        assert dict(command_log.fields) == {
            "command_name": "set_secret",
            "args_length" : len("plugins.signin.yingshijufeng.sid CANARY-secret"),
        }

    @pytest.mark.asyncio
    async def test_set_secret_path_matches_core_hyphen_contract(self, mock_context):
        result = await bot_core.handle(
            PluginRequest(command="set_secret", args="plugins.my-plugin.api-key value", event={}),
            mock_context,
        )

        assert "已更新" in str(result)
        mock_context.capabilities.secret_admin.set.assert_called_once_with(
            "plugins.my-plugin.api-key", "value"
        )

    @pytest.mark.asyncio
    async def test_set_secret_handles_authorization_revocation(self, mock_context):
        mock_context.capabilities.secret_admin.set.side_effect = PermissionError("revoked")

        result = await bot_core.handle(
            PluginRequest(command="set_secret", args="plugins.test.value secret", event={}),
            mock_context,
        )

        assert "全局管理员" in str(result)
        assert PUBLIC_ERROR_PREFIX not in str(result)


class TestGetSecretCommand:
    """测试查看密钥命令"""

    @pytest.mark.asyncio
    async def test_get_secret_path(self, mock_context):
        """测试查看路径"""
        result = await bot_core.handle(
            PluginRequest(command="get_secret", args="plugins", event={}), mock_context
        )
        result_text = str(result)
        # 应该显示plugins下的键
        assert "plugins" in result_text.lower() or "signin" in result_text

    @pytest.mark.asyncio
    async def test_get_secret_rejects_invalid_path_before_capability(self, mock_context):
        result = await bot_core.handle(
            PluginRequest(command="get_secret", args="plugins.bad path", event={}), mock_context
        )

        assert "路径格式错误" in str(result)
        mock_context.capabilities.secret_admin.get.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_secret_handles_authorization_revocation(self, mock_context):
        mock_context.capabilities.secret_admin.get.side_effect = PermissionError("revoked")

        result = await bot_core.handle(
            PluginRequest(command="get_secret", args="plugins", event={}), mock_context
        )

        assert "全局管理员" in str(result)
        assert PUBLIC_ERROR_PREFIX not in str(result)


class TestMetricsCommand:
    """测试运行指标命令"""

    @pytest.mark.asyncio
    async def test_metrics_success(self, mock_context_with_metrics):
        """测试成功获取指标"""
        result = await bot_core.handle(
            PluginRequest(command="metrics", args="", event={}), mock_context_with_metrics
        )
        result_text = str(result)
        # 应该包含指标信息
        assert "指标" in result_text or "📈" in result_text or "运行" in result_text

    @pytest.mark.asyncio
    async def test_metrics_sanitizes_malformed_numeric_and_plugin_fields(self):
        metrics = SimpleNamespace(
            get_summary=AsyncMock(
                return_value={
                    "uptime_seconds": float("nan"),
                    "global"        : {
                        "total_calls" : True,
                        "success_rate": 2.0,
                        "avg_time"    : -1,
                        "slow_calls"  : "many",
                        "errors"      : float("inf"),
                    },
                    "top_slow_plugins": [
                        None,
                        {"plugin": " bad\nname ", "avg_time": float("nan")},
                    ],
                }
            )
        )

        result = await bot_core.handle(
            PluginRequest(command="metrics", args="", event={}), SimpleNamespace(metrics=metrics)
        )
        result_text = str(result)

        assert PUBLIC_ERROR_PREFIX not in result_text
        assert "成功率: n/a" in result_text
        assert "bad name: n/a" in result_text


class TestUnknownCommand:
    """测试未知命令处理"""

    @pytest.mark.asyncio
    async def test_unknown_command(self, mock_context):
        """测试未知命令"""
        result = await bot_core.handle(
            PluginRequest(command="unknown_command", args="", event={}), mock_context
        )
        result_text = str(result)
        assert "未知" in result_text or "不认识" in result_text or "❌" in result_text


class TestStructuredCommandCatalog:
    def test_plugin_and_branch_menus_only_show_direct_children(self):
        grandchild = _catalog_node(
            "demo.demo.section.run",
            "demo",
            ("demo", "section", "run"),
            "执行操作",
            "/demo section run <参数>",
            examples         = ("/demo section run value",),
            invalid_examples = ("/demo section run",),
        )
        section = _catalog_node(
            "demo.demo.section",
            "demo",
            ("demo", "section"),
            "分组操作",
            "/demo section <操作>",
            children=(grandchild,),
        )
        root = _catalog_node(
            "demo.demo",
            "demo",
            ("demo",),
            "演示插件",
            "/demo <功能>",
            children=(section,),
        )

        plugin_menu = bot_core._format_plugin_menu((root,), page=1)
        branch_menu = bot_core._format_branch_menu(section, page=1)

        assert "/demo section" in plugin_menu
        assert "/demo section run" not in plugin_menu
        assert "命令码：" not in plugin_menu
        assert "正确示例" not in plugin_menu
        assert "/demo section run" in branch_menu
        assert "/demo section run <参数>" not in branch_menu
        assert "继续查看：/help demo section run" in branch_menu

    def test_select_by_stable_code_returns_subtree(self):
        result = bot_core._select_catalog_nodes(_sample_catalog(), "bot_core.help")

        assert tuple(node.code for node in result) == (
            "bot_core.help",
            "bot_core.help.search",
        )
