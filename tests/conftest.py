"""共享运行环境、配置、消息和调度测试夹具。"""

import asyncio
import fnmatch
import json
import logging
import os
import sys
import tomllib
from types import SimpleNamespace

from tests.helpers.app_test_support import app as app

# Windows 上 torch 必须在 numpy 等依赖之前加载（DLL 搜索顺序问题）
try:
    import torch  # noqa: F401
except ImportError:
    pass
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest

from core.app.config import ConfigManager
from core.runtime.dispatcher import Dispatcher
from core.runtime.identity import AppIdentityService
from core.sdk.address import channel_context
from core.sdk.router import CommandRouter
from core.sdk.session import SessionManager
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.app_test_support import logged_lines as logged_lines
from tests.helpers.app_test_support import restore_logging as restore_logging
from tests.helpers.app_test_support import temp_app_root as temp_app_root
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)

pytest_plugins = ("tests.helpers.server_test_support",)

# 子进程和当前测试使用同一项目根路径。
ROOT = REPOSITORY_ROOT
sys.path.insert(0, str(ROOT))

# 需要详细日志的测试在自身范围内调整级别。
logging.getLogger().setLevel(logging.WARNING)


@pytest.fixture(autouse=True)
def message_channel():
    """模拟一次从测试通道进入的调用。"""
    with channel_context("qq"):
        yield


@pytest.fixture
def config_manager(tmp_path: Path) -> ConfigManager:
    """从独立目录加载真实配置，并允许用例通过管理器的路径修改原文件。"""
    config  = tmp_path / "config.json"
    secrets = tmp_path / "secrets.json"
    config.write_text(
        json.dumps(
            {
                "channels": {"qq": {"type": "onebot"}},
                "bot_name": "测试机器人",
                "plugins" : {"echo": {"enabled": True}},
            }
        ),
        encoding="utf-8",
    )
    secrets.write_text(
        json.dumps(
            {
                "admin_user_ids": ["qq:12345", "qq:67890"],
                "plugins"       : {"echo": {"api_key": "test_key"}},
            }
        ),
        encoding="utf-8",
    )
    return ConfigManager(config, secrets)


@pytest.fixture(autouse=True)
def isolate_plugin_search_path() -> Iterator[None]:
    """临时运行目录会加入插件包的搜索路径，每个用例结束后原地复原。"""
    import plugins

    paths = list(plugins.__path__)
    yield
    plugins.__path__[:] = paths


@pytest.fixture
def sample_private_event() -> dict[str, Any]:
    """私聊消息事件。"""
    return {
        "post_type"   : "message",
        "message_type": "private",
        "time"        : 1234567890,
        "self_id"     : 11111,
        "user_id"     : 12345,
        "message"     : "你好",
        "raw_message" : "你好",
        "sender"      : {"user_id": 12345, "name": "TestUser"},
        "message_id"  : 1,
    }


@pytest.fixture(scope="session")
def event_loop_policy():
    """为 pytest-asyncio 提供平台事件循环策略。"""
    # pytest-asyncio 1.x 通过 get_event_loop() 保存旧循环。先清空主线程的隐式循环，避免在策略生效前分配无人关闭的 Proactor 循环。
    asyncio.set_event_loop(None)
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """CI 中逐条核对跳过原因和平台。"""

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
    """在聊天测试前后清理进程内共享状态。"""
    nodeid = str(getattr(request.node, "nodeid", ""))
    if "xiaoqing_chat" not in nodeid:
        yield
        return

    from plugins.xiaoqing_chat.runtime_state import reset_global_state

    reset_global_state()
    try:
        yield
    finally:
        reset_global_state()


@pytest.fixture
def dispatcher():
    """带真实权限与会话管理的调度器，替换插件、路由和外部投递。"""
    identity = AppIdentityService()
    identity.load_admins({"admin_user_ids": ["qq:12345"]})
    config = {
        "bot_name"                 : "小青",
        "command_prefixes"         : ["/"],
        "require_bot_name_in_group": True,
        "plugins"                  : {"smalltalk_provider": "smalltalk"},
    }
    return Dispatcher(
        router=Mock(spec=CommandRouter, wraps=CommandRouter()),
        config_provider=SimpleNamespace(config=config),
        plugin_registry=Mock(
            get=Mock(return_value=None),
            provider={
                "default_chat": "smalltalk",
                "ambient_chat": "xiaoqing_chat",
                "url"         : "url_parser",
            }.get,
        ),
        identity_service = identity,
        build_context    = lambda plugin, user, group, request, principal: SimpleNamespace(
            principal=principal
        ),
        semaphore       = asyncio.Semaphore(10),
        session_manager = SessionManager(),
        metrics=Mock(record_plugin_execution=AsyncMock()),
    )
