"""
Pytest configuration and shared fixtures for XiaoQing tests
"""

import asyncio
import fnmatch
import inspect
import json
import logging
import os
import sys
import tomllib

# Windows 上 torch 必须在 numpy 等依赖之前加载（DLL 搜索顺序问题）
try:
    import torch  # noqa: F401
except ImportError:
    pass
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from core.capabilities import AppIdentityService
from core.config import ConfigManager
from core.dispatcher import (
    AdjustableSemaphore,
    Dispatcher,
    MessageContext,
)
from core.router import CommandRouter
from tests.helpers.app_test_support import logged_lines as logged_lines
from tests.helpers.app_test_support import restore_logging as restore_logging
from tests.helpers.app_test_support import temp_app_root as temp_app_root
from tests.helpers.paths import REPOSITORY_ROOT

pytest_plugins = ("tests.helpers.server_test_support",)

# Add project root to path
ROOT = REPOSITORY_ROOT
sys.path.insert(0, str(ROOT))

# Suppress logging during tests unless explicitly enabled
logging.getLogger().setLevel(logging.WARNING)


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    """创建配置文件"""
    config_path = tmp_path / "config.json"
    config_data = {
        "bot_name"                 : "测试机器人",
        "command_prefixes"         : ["/", "!"],
        "require_bot_name_in_group": True,
        "plugins"                  : {
            "echo"  : {"enabled": True},
            "choice": {"enabled": False},
        },
    }
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config_data, f, indent=2, ensure_ascii=False)
    return config_path


@pytest.fixture
def secrets_file(tmp_path: Path) -> Path:
    """创建密钥文件"""
    secrets_path = tmp_path / "secrets.json"
    secrets_data = {
        "admin_user_ids": [12345, 67890],
        "plugins"       : {
            "echo"  : {"api_key": "test_key"},
            "choice": {},
        },
    }
    with open(secrets_path, "w", encoding="utf-8") as f:
        json.dump(secrets_data, f, indent=2, ensure_ascii=False)
    return secrets_path


@pytest.fixture
def config_manager(config_file: Path, secrets_file: Path) -> ConfigManager:
    """创建 ConfigManager 实例"""
    return ConfigManager(config_file, secrets_file)


@pytest.fixture(autouse=True)
def isolate_process_global_import_hooks() -> Iterator[None]:
    """Keep plugin import guards and dependency stubs from leaking between tests."""
    from core import plugin_manager as plugin_manager_module

    original_meta_path    = list(sys.meta_path)
    original_owners       = dict(plugin_manager_module._PLUGIN_NAMESPACE_OWNERS)
    plugins_package       = sys.modules.get("plugins")
    original_plugins_path = (
        list(plugins_package.__path__)
        if plugins_package is not None and hasattr(plugins_package, "__path__")
        else None
    )
    dependency_modules  = {name: sys.modules.get(name) for name in ("fastapi", "fastapi.responses")}
    dependency_presence = {name: name in sys.modules for name in dependency_modules}
    try:
        yield
    finally:
        sys.meta_path[:] = original_meta_path
        plugin_manager_module._PLUGIN_NAMESPACE_OWNERS.clear()
        plugin_manager_module._PLUGIN_NAMESPACE_OWNERS.update(original_owners)
        if original_plugins_path is not None and plugins_package is not None:
            plugins_package.__path__[:] = original_plugins_path
        for name, module in dependency_modules.items():
            if dependency_presence[name]:
                sys.modules[name] = module
            else:
                sys.modules.pop(name, None)


@pytest.fixture
def sample_private_event() -> dict[str, Any]:
    """Sample private message event"""
    return {
        "post_type"   : "message",
        "message_type": "private",
        "time"        : 1234567890,
        "self_id"     : 11111,
        "user_id"     : 12345,
        "message"     : "你好",
        "raw_message" : "你好",
        "font"        : 0,
        "sender"      : {
            "user_id" : 12345,
            "nickname": "TestUser",
            "sex"     : "unknown",
            "age"     : 0,
        },
        "message_id": 1,
    }


# ============================================================
# Mock Fixtures
# ============================================================


@pytest.fixture
def mock_context_factory():
    """Mock context factory"""

    def _factory(
        name: str,
        plugin_dir: Path,
        data_dir: Path,
        state: dict[str, Any] | None = None,
        user_id: int | None          = None,
        group_id: int | None         = None,
        request_id: str | None       = None,
    ):
        from core.config import lookup_dotted
        from core.context import PluginContext
        from tests.helpers.settings_snapshot import settings_snapshot

        # Core 给插件上下文的两个读取器：同一代配置里读设置与密钥。
        settings = settings_snapshot(config={"bot_name": "测试"}, secrets={"plugins": {}})

        return PluginContext(
            config              = settings.config,
            secrets             = settings.secrets,
            settings_reader     = lambda: settings,
            secret_reader       = lambda path: lookup_dotted(settings.plugin_secrets(name), path),
            plugin_name         = name,
            plugin_dir          = plugin_dir,
            data_dir            = data_dir,
            runtime_root        = data_dir.parent.parent,
            http_session        = None,
            send_action         = lambda x: None,
            reload_config       = lambda: None,
            reload_plugins      = lambda: None,
            get_command_catalog = lambda: (),
            list_plugins        = lambda: ["core", "echo"],
            current_user_id     = user_id,
            current_group_id    = group_id,
            request_id          = request_id,
            state               = state or {},
        )

    return _factory


@pytest.fixture
def mock_plugin_registry():
    """Mock plugin registry"""
    mock = MagicMock()
    mock.get = Mock(return_value=None)
    return mock


# ============================================================
# Async Fixtures
# ============================================================


@pytest.fixture(scope="session")
def event_loop_policy():
    """Provide pytest-asyncio a policy without replacing the global policy."""
    # pytest-asyncio 1.x snapshots the previous loop with get_event_loop().
    # Mark the main thread as having no implicit loop so that snapshotting does
    # not allocate an unowned Proactor loop before the selected policy is active.
    asyncio.set_event_loop(None)
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def pytest_collection_modifyitems(config, items):
    """Modify test collection to add markers dynamically"""
    for item in items:
        # Mark async tests
        if asyncio.iscoroutinefunction(item.function):
            item.add_marker(pytest.mark.asyncio)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Turn every non-allowlisted CI skip into a failing test session."""

    config = session.config
    if os.environ.get("XIAOQING_CI") != "1" or hasattr(config, "workerinput"):
        return
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        raise RuntimeError("terminal reporter is required for CI skip enforcement")
    reports  = reporter.stats.get("skipped", ())
    platform = "windows" if os.name == "nt" else "posix"
    with (ROOT / "tests" / "ci_skip_allowlist.toml").open("rb") as stream:
        allowances = tomllib.load(stream)["allow"]
    violations = []
    for report in reports:
        detail = report.longrepr
        reason = str(detail[2] if isinstance(detail, tuple) else detail).removeprefix("Skipped: ")
        if not any(
            ("all" in entry["platforms"] or platform in entry["platforms"])
            and fnmatch.fnmatchcase(report.nodeid, entry["nodeid"])
            and fnmatch.fnmatchcase(reason, entry["reason"])
            for entry in allowances
        ):
            violations.append(f"{report.nodeid}: {reason}")
    if not violations:
        return
    reporter.write_sep("=", "UNEXPECTED CI SKIPS")
    for violation in violations:
        reporter.write_line(violation, red=True)
    session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def reset_xiaoqing_chat_runtime_state(request):
    """Keep xiaoqing_chat singleton runtime state isolated between tests."""
    nodeid = str(getattr(request.node, "nodeid", ""))
    if "xiaoqing_chat" not in nodeid and "reply_checker" not in nodeid:
        yield
        return

    try:
        from plugins.xiaoqing_chat.runtime_state import reset_global_state
    except Exception:
        yield
        return

    reset_global_state()
    try:
        yield
    finally:
        reset_global_state()


@pytest.fixture
def mock_config_provider():
    """模拟配置提供者"""
    mock        = MagicMock()
    mock.config = {
        "bot_name"                 : "小青",
        "command_prefixes"         : ["/"],
        "require_bot_name_in_group": True,
        "plugins"                  : {
            "smalltalk_provider": "smalltalk",
        },
    }
    return mock


@pytest.fixture
def mock_router():
    """模拟路由器"""
    mock = MagicMock(spec=CommandRouter)
    mock.resolve = Mock(return_value=None)  # 默认未匹配任何命令，防止 MagicMock 被误解包
    return mock


@pytest.fixture
def identity_service() -> AppIdentityService:
    service = AppIdentityService()
    service.load_admins({"admin_user_ids": [12345]})
    return service


@pytest.fixture
def mock_session_manager():
    """模拟会话管理器"""
    mock = MagicMock()
    mock.get = AsyncMock(return_value=None)

    mock.peek = AsyncMock(side_effect=mock.get)
    mock.exists = AsyncMock(return_value=False)

    async def update(user_id, group_id, callback):
        session = await mock.get(user_id, group_id)
        if session is None:
            return None
        result = callback(session)
        if inspect.isawaitable(result):
            return await result
        return result

    mock.update = AsyncMock(side_effect=update)
    return mock


@pytest.fixture
def sample_message_context() -> MessageContext:
    """创建示例消息上下文"""
    return MessageContext(
        request_id         = "test_001",
        text               = "/echo hello",
        clean_text         = "echo hello",
        user_id            = 12345,
        group_id           = 67890,
        is_private         = False,
        has_bot_name       = False,
        has_prefix         = True,
        has_command_prefix = True,
        is_only_bot_name   = False,
        is_at_me           = False,
        is_url_only        = False,
        event              = {},
    )


@pytest.fixture
def dispatcher(
    mock_router: MagicMock,
    mock_config_provider: MagicMock,
    mock_plugin_registry: MagicMock,
    identity_service: AppIdentityService,
    mock_session_manager: MagicMock,
):
    """创建 Dispatcher 实例"""

    def build_context(plugin_name, user_id, group_id, request_id, principal):
        return MagicMock(principal=principal)

    return Dispatcher(
        router           = mock_router,
        config_provider  = mock_config_provider,
        plugin_registry  = mock_plugin_registry,
        identity_service = identity_service,
        build_context    = build_context,
        semaphore        = AdjustableSemaphore(10),
        session_manager  = mock_session_manager,
        metrics=MagicMock(record_plugin_execution=AsyncMock()),
    )
