"""应用测试共享 fixture、导入和私有 helper。"""

import json
import logging
import re
import shutil
import sys
import threading
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from core.app import (
    XiaoQingApp,
)
from core.app_scheduling import AppSchedulingMixin
from core.interfaces import DeliveryTarget, PluginPrincipal
from core.log import LoggingSettings, setup_logging
from core.onebot import OneBotActionOutcomeUnknown as OneBotActionOutcomeUnknown
from core.plugin_manager_support import LoadedPlugin
from core.scheduled_settlements import ScheduledSettlements
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_manager_test_support import (
    detach_repository_plugin_modules,
    load_plugin,
    load_plugin_dir,
)
from tests.helpers.plugin_probe import PROBE


@pytest.fixture
def temp_app_root(tmp_path: Path) -> Iterator[Path]:
    """建立供真实应用读写的独立目录、配置和插件位置。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir()

    config_file = config_dir / "config.json"
    config_data = {
        "bot_name"             : "小青",
        "command_prefixes"     : ["/"],
        "onebot_http_base"     : "",
        "enable_ws_client"     : False,
        "enable_inbound_server": False,
        "max_concurrency"      : 5,
        "enable_plugin_watcher": False,
        "session_timeout"      : 300,
        "timezone"             : "Asia/Shanghai",
        "default_group_ids"    : [],
        "admin_user_ids"       : [],
        "plugins"              : {},
    }
    config_file.write_text(json.dumps(config_data, ensure_ascii=False), encoding="utf-8")

    secrets_file = config_dir / "secrets.json"
    secrets_data = {
        "admin_user_ids": [12345, 67890],
        "onebot_token"  : "",
        "inbound_token" : "",
    }
    secrets_file.write_text(json.dumps(secrets_data), encoding="utf-8")

    (tmp_path / "plugins").mkdir()
    (tmp_path / "logs").mkdir(exist_ok=True)
    PROBE.reset()

    with patch("core.app.setup_logging"):
        yield tmp_path


# ``setup_logging`` 写出的文件格式：时间 [级别] [request id] 记录器 (文件:行号): 消息
_LOG_LINE = re.compile(
    r"^\S+ \S+ \[(?P<level>\w+)\] \[(?P<request_id>[^\]]*)\] (?P<logger>\S+) "
    r"\((?P<where>[^)]+)\): (?P<message>.*)$"
)


@pytest.fixture
def restore_logging() -> Iterator[None]:
    """``setup_logging`` 会换掉进程根 logger 的全部 handler（连 pytest 的捕获 handler 也关闭），
    ``bootstrap_logging`` 还会换掉进程的未捕获异常出口（pytest 自己也挂在这几个钩子上）。

    用例前记下原来的 handler 对象、所有记录器的级别和这几个钩子，结束时关掉用例装上的 handler，再把原样放回。
    """

    root     = logging.getLogger()
    original = list(root.handlers)
    level    = root.level
    levels   = {
        name: candidate.level
        for name, candidate in logging.root.manager.loggerDict.items()
        if isinstance(candidate, logging.Logger)
    }
    hooks = (sys.excepthook, threading.excepthook, sys.unraisablehook)
    yield
    sys.excepthook, threading.excepthook, sys.unraisablehook = hooks
    for handler in list(root.handlers):
        root.removeHandler(handler)
        if handler not in original:
            handler.close()
    for handler in original:
        root.addHandler(handler)
    root.setLevel(level)
    for name, candidate in list(logging.root.manager.loggerDict.items()):
        if isinstance(candidate, logging.Logger):
            candidate.setLevel(levels.get(name, logging.NOTSET))


# 控制台（以及 stderr 上的出口失败诊断）的格式：时间 [级别] [request id] 记录器: 消息
_CONSOLE_LINE = re.compile(
    r"^\S+ \S+ \[(?P<level>\w+)\] \[(?P<request_id>[^\]]*)\] (?P<logger>\S+): (?P<message>.*)$"
)
_EVENT_FIELD = re.compile(r' (?P<key>[^\s=]+)=(?P<value>"(?:[^"\\]|\\.)*"|\S*)')


def console_lines(output: str) -> list[re.Match[str]]:
    """控制台输出里的日志行，按控制台格式拆开（level、request_id、logger、message）；回溯等续行不算。"""

    matches = (_CONSOLE_LINE.match(line) for line in output.splitlines())
    return [match for match in matches if match is not None]


def event_fields(message: str) -> tuple[str, dict[str, str]]:
    """日志行消息列里的事件：事件名和渲染出来的 ``字段=值``，带引号的值去掉 JSON 引号。"""

    name, _, rest = message.partition(" ")
    fields = {
        match["key"]: json.loads(match["value"])
        if match["value"].startswith('"')
        else match["value"]
        for match in _EVENT_FIELD.finditer(f" {rest}")
    }
    return name, fields


class LoggedLines:
    """``setup_logging`` 真实写出的 ``xiaoqing.log``：按行读取，取出含某段文字的那一行的各列。"""

    def __init__(self, log_dir: Path) -> None:
        self.path = log_dir / "xiaoqing.log"

    def lines(self) -> list[str]:
        for handler in logging.getLogger().handlers:
            handler.flush()
        return self.path.read_text(encoding="utf-8").splitlines()

    def _messages(self, text: str) -> list[re.Match[str]]:
        """消息列含 ``text`` 的行（不含初始化那一行；回溯等续行不是日志行）。"""

        matches = (_LOG_LINE.match(line) for line in self.lines())
        return [
            match
            for match in matches
            if match is not None
            and match.group("logger") != "core.log"
            and text in match.group("message")
        ]

    def line_with(self, text: str) -> re.Match[str]:
        """恰好一行的消息含 ``text``；返回按文件格式拆开的各列（level、request_id、logger、where、message）。"""

        (match,) = self._messages(text)
        return match

    def request_id_of(self, text: str) -> str:
        return self.line_with(text).group("request_id")

    def request_ids_of(self, text: str) -> list[str]:
        """每一行消息含 ``text`` 的 request id，按写入顺序。"""

        return [match.group("request_id") for match in self._messages(text)]


@pytest.fixture
def logged_lines(restore_logging: None, tmp_path: Path) -> LoggedLines:
    """进程日志已经按默认配置写进 ``tmp_path`` 下的文件（不开控制台）。"""

    log_dir = tmp_path / "logs"
    setup_logging(LoggingSettings(console=False), log_dir)
    return LoggedLines(log_dir)


def update_settings_file(path: Path, updates: Mapping[str, Any]) -> None:
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings.update(updates)
    path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")


def set_app_config(app: XiaoQingApp, **updates: Any) -> None:
    config = dict(app.config_manager.config)
    config.update(updates)
    app.config_manager._replace_snapshot(config, app.config_manager._secrets)


def plugin_context_for(
    app: XiaoQingApp,
    plugin_name: str,
    *,
    user_id: int | None                   = None,
    group_id: int | None                  = None,
    principal: PluginPrincipal | None     = None,
    manifest_capabilities: frozenset[str] = frozenset(),
    uses_services: frozenset[str]         = frozenset(),
):
    plugin_dir = app.root / "plugins" / plugin_name
    data_dir   = app.root / "data" / plugin_name
    data_dir.mkdir(parents=True, exist_ok=True)
    return app._build_plugin_context(
        plugin_name,
        plugin_dir,
        data_dir,
        {},
        user_id,
        group_id,
        "capability-test",
        principal,
        manifest_capabilities,
        uses_services,
    )


def command_declaration(
    trigger: str,
    *,
    contexts: tuple[str, ...] = ("private", "group"),
    permission: str           = "public",
) -> dict[str, Any]:
    """``plugin.json`` 里的一条命令声明；命令名、触发词和帮助都取最简值。"""

    return {
        "name"      : trigger,
        "triggers"  : [trigger],
        "help"      : "测试命令",
        "permission": permission,
        "contexts"  : list(contexts),
    }


def service_declaration(
    name: str,
    callback: str,
    callers: tuple[str, ...],
    *,
    required_capability: str | None = None,
) -> dict[str, Any]:
    """``plugin.json`` 里导出的一项插件服务；``callers`` 必须是 Core 为该服务固定的调用方。"""

    declaration: dict[str, Any] = {"name": name, "callback": callback, "callers": list(callers)}
    if required_capability is not None:
        declaration["required_capability"] = required_capability
    return declaration


async def load_test_plugin(
    app: XiaoQingApp,
    name: str,
    source: str,
    **manifest: Any,
) -> LoadedPlugin:
    """在 ``app.plugins_dir`` 下写一个真实的插件目录，经插件管理器的真实加载路径装入。

    ``source`` 是 ``main.py`` 的内容；``manifest`` 里的字段（``commands``、``services``、
    ``schedule``、``capabilities``、``uses_services``、``concurrency``、``enabled`` 等）写进
    ``plugin.json``。同名插件再调一次就是改文件后的热重载。源码里要把观察结果交回测试时，
    ``from tests.helpers.plugin_probe import PROBE``。
    """

    return await load_plugin(app.plugin_manager, name, source, **manifest)


def app_with_plugin_commands(root: Path, plugin: str, handler: Any) -> XiaoQingApp:
    """注册发行命令到临时应用，以真实分发器和请求上下文执行处理器。"""
    (root / "plugins" / plugin).mkdir()
    app = XiaoQingApp(root)
    for spec in shipped_commands(plugin, handler):
        app.router.register(spec)
    return app


async def load_shipped_plugin(app: XiaoQingApp, name: str) -> LoadedPlugin:
    """把仓库里随发行版提供的插件整个复制进 ``app.plugins_dir``，经同一条真实路径加载。"""

    plugin_dir = app.plugins_dir / name
    shutil.copytree(
        REPOSITORY_ROOT / "plugins" / name,
        plugin_dir,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    detach_repository_plugin_modules(app.plugin_manager, name)
    await load_plugin_dir(app.plugin_manager, plugin_dir)
    loaded = app.plugin_manager.get(name)
    assert loaded is not None, f"插件 {name} 没有加载成功（加载失败只写日志）"
    return loaded


UNUSED_COMMAND_SOURCE = """
async def handle(request, _context):
    raise AssertionError("published test command is not executed")
"""

_ECHO_COMMAND_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def handle(request, _context):
    PROBE.log("echo").append(request.event)
    return [{"type": "text", "data": {"text": "test"}}]
"""


async def load_text_command_plugin(app: XiaoQingApp) -> list[dict[str, Any]]:
    """装入提供命令 ``/echo`` 的插件，它回一段文字；返回的列表按顺序收录命令收到的事件。"""

    await load_test_plugin(
        app, "echo", _ECHO_COMMAND_SOURCE, commands=[command_declaration("echo")]
    )
    return PROBE.log("echo")


def user_principal(
    app: XiaoQingApp,
    user_id: int,
    group_id: int | None = None,
    role: str            = "",
):
    """按真实入口给某个发送者签发身份：不给 ``group_id`` 是私聊，``role`` 是群内角色。"""

    sender = {"user_id": user_id, **({"role": role} if role else {})}
    return app.identity_service.issue_user_principal(
        {"sender": sender},
        user_id    = user_id,
        group_id   = group_id,
        is_private = group_id is None,
    )


async def run_targeted_schedule(module: Any, handler: Any, context: Any) -> None:
    """运行真实计划回调、当前插件代的命名回执和持久日志，仅替换 OneBot 传输。"""
    app                       = AppSchedulingMixin()
    app.scheduled_settlements = ScheduledSettlements(context.data_dir)
    app.plugin_manager        = SimpleNamespace(
        get=lambda _: SimpleNamespace(module=module), build_context=lambda *args, **kwargs: context
    )
    app._send_action = context.send_action
    app._tag_action_source = XiaoQingApp._tag_action_source
    app._queue_settlement_retry = lambda _: None
    targets = tuple(DeliveryTarget("group", group_id) for group_id in context.default_groups())
    principal = PluginPrincipal(
        kind="scheduled_system", delivery_targets=targets, schedule_delivery="targeted"
    )
    name = module.__name__.split(".")[-2]
    await app._deliver_schedule_result(await handler(context), name, principal, "scheduled-test")
