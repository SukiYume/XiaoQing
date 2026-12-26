"""真实应用的测试夹具和入口：临时运行目录、日志读取、写入并装载插件、发命令、跑定时任务、网页登录。"""

import json
import logging
import re
import shutil
import sys
import threading
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from core.app import XiaoQingApp
from core.app.scheduling import AppSchedulingMixin, ScheduledSettlements
from core.app.web import WebHost
from core.runtime.identity import AppIdentityService, IdentityRegistry
from core.runtime.plugin_execution import PluginExecutionGate
from core.runtime.plugin_manager import LoadedPlugin
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import DeliveryTarget, PluginPrincipal
from core.shared.log import LoggingSettings, setup_logging
from tests.helpers import REPOSITORY_ROOT, declared_files
from tests.helpers.plugin_manager_test_support import (
    PROBE,
    detach_repository_plugin_modules,
    load_plugin,
    shipped_commands,
)


@pytest.fixture
def user_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """用户主目录换成临时位置（还没建），开发机主目录里的东西（比如 agent 共用的技能）不影响测试。"""

    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.fixture
def temp_app_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, user_home: Path) -> Path:
    """建立供真实应用读写的独立目录、配置、插件位置和用户主目录。"""
    config_dir = tmp_path / "config"
    config_dir.mkdir()

    config = {
        "channels": {
            "qq": {
                "type"                 : "onebot",
                "enable_ws_client"     : False,
                "enable_inbound_server": False,
                "default_group_ids"    : [],
            }
        },
        "bot_name"        : "小青",
        "command_prefixes": ["/"],
        "max_concurrency" : 5,
        "session_timeout" : 300,
        "timezone"        : "Asia/Shanghai",
        "admin_user_ids"  : [],
        "web"             : {"enabled": False},
        "plugins"         : {},
    }
    secrets = {
        "admin_user_ids": ["qq:12345", "qq:67890"],
        "channels"      : {"qq": {"onebot_token": "", "inbound_token": ""}},
    }
    for filename, data in (("config.json", config), ("secrets.json", secrets)):
        (config_dir / filename).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "plugins").mkdir()
    (tmp_path / "logs").mkdir(exist_ok=True)

    # 日志用例会再次替换同一入口，共用 monkeypatch 可按相反顺序还原两次替换。
    monkeypatch.setattr("core.app.setup_logging", lambda *_: None)
    return tmp_path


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
            and match.group("logger") != "core.shared.log"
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


async def say(
    app: XiaoQingApp, text: str, user_id: int, group_id: int | None = None, role: str = "member"
) -> str:
    """以 ``user_id`` 的身份发一条命令（群里带上群内身份），返回回复的文字。"""

    reply = await app.dispatcher.run_command_text(
        text, user_id=user_id, group_id=group_id, request_id=None, group_role=role
    )
    return "".join(str(segment["data"].get("text", "")) for segment in reply)


def update_settings_file(path: Path, updates: Mapping[str, Any]) -> None:
    settings = json.loads(path.read_text(encoding="utf-8"))
    settings.update(updates)
    path.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")


def configured_app(
    root: Path,
    *,
    default_group_ids: Sequence[object] = (),
    secrets: Mapping[str, Any] | None   = None,
    **config: Any,
) -> XiaoQingApp:
    """把给出的设置写进 ``root`` 的配置和密钥文件，再用它们建应用。"""

    path = root / "config/config.json"
    channels = json.loads(path.read_text(encoding="utf-8"))["channels"]
    channels["qq"]["default_group_ids"] = list(default_group_ids)
    update_settings_file(path, {"channels": channels, **config})
    update_settings_file(root / "config/secrets.json", secrets or {})
    return XiaoQingApp(root)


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
    if principal is not None and user_id is None and group_id is None:
        user_id, group_id = principal.user_id, principal.group_id
    plugin_dir = app.root / "plugins" / plugin_name
    data_dir   = app.root / "data" / plugin_name
    data_dir.mkdir(parents=True, exist_ok=True)
    return app.plugin_context.build(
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
    trigger: str, *, contexts: tuple[str, ...] = ("private", "group"), permission: str = "public"
) -> dict[str, Any]:
    """``plugin.json`` 里的一条命令声明；命令名、触发词和帮助都取最简值。"""

    return {
        "name"      : trigger,
        "triggers"  : [trigger],
        "help"      : "测试命令",
        "permission": permission,
        "contexts"  : list(contexts),
    }


async def load_test_plugin(
    app: XiaoQingApp, name: str, source: str, **manifest: Any
) -> LoadedPlugin:
    """写入测试插件并经应用的真实插件管理器加载。"""

    return await load_plugin(app.plugin_manager, name, source, **manifest)


def app_with_plugin_commands(root: Path, plugin: str, handler: Any) -> XiaoQingApp:
    """注册发行命令到临时应用，以真实分发器和请求上下文执行处理器。"""
    (root / "plugins" / plugin).mkdir()
    app = XiaoQingApp(root)
    app.router.replace_plugin(plugin, shipped_commands(plugin, handler))
    return app


async def load_shipped_plugin(app: XiaoQingApp, name: str) -> LoadedPlugin:
    """用发行清单在隔离目录构建插件，调用正式加载入口。"""
    plugin_dir = app.plugins_dir / name
    plugin_dir.mkdir()
    for path in declared_files(name):
        destination = plugin_dir / path.relative_to("plugins", name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPOSITORY_ROOT / path, destination)
    detach_repository_plugin_modules(app.plugin_manager, name)
    await app.plugin_manager.load_plugin(plugin_dir)
    loaded = app.plugin_manager.get(name)
    assert loaded is not None, f"插件 {name} 没有加载成功（加载失败只写日志）"
    return loaded


UNUSED_COMMAND_SOURCE = """
async def handle(request, _context):
    raise AssertionError("published test command is not executed")
"""

_ECHO_COMMAND_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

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


def identity_service(*admins: str, path: Path = Path("absent.sqlite3")) -> AppIdentityService:
    """真实身份服务。默认没有自助绑定，``path`` 给出时可以执行 /link。"""

    service = AppIdentityService(IdentityRegistry(path, {}))
    service.load_admins({"admin_user_ids": admins})
    return service


def web_host(root: Path, **settings: Any) -> WebHost:
    """网页服务：不启动机器人，也不占端口。登录会话和账号绑定存在 ``root``。"""

    defaults = {"enabled": True, "host": "127.0.0.1", "port": 12001, "secure_cookie": False}
    identity = identity_service(path=root / "identity.sqlite3")
    return WebHost(SimpleNamespace(identity_service=identity, config={"web": defaults | settings}))


def log_in(client: TestClient, host: WebHost, account: str) -> dict[str, str]:
    """让这个浏览器换成 ``account`` 登录，返回写请求要带的请求头。"""

    response = client.post("/session", json={"code": host.logins.issue_code(account)})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["data"]["csrf_token"]}


def user_principal(app: XiaoQingApp, user_id: int, group_id: int | None = None, role: str = ""):
    """按真实入口给某个发送者签发身份：不给 ``group_id`` 是私聊，``role`` 是群内角色。"""

    sender = {"user_id": user_id, **({"role": role} if role else {})}
    return app.identity_service.issue_user_principal(
        {"sender": sender}, user_id=user_id, group_id=group_id, is_private=group_id is None
    )


async def run_schedule(app: XiaoQingApp, plugin: str, schedule_id: str) -> None:
    """让 ``plugin`` 的这条定时任务现在到点。应用启动后才装的插件没有排进调度器，所以直接执行。"""

    loaded = app.plugin_manager.get(plugin)
    assert loaded is not None
    (entry,) = [item for item in loaded.definition.schedule if item.id == schedule_id]
    await app._run_job(loaded, entry)


async def run_user_schedule(app: XiaoQingApp, schedule_id: str) -> None:
    """让用户自己的这条定时任务现在到点。"""

    await app.scheduler.ensure_started().get_job(f"user.{schedule_id}").func()


def schedule_delivery_app(module: Any, context: Any, send: Any) -> AppSchedulingMixin:
    """真实调度结算绑定本次插件上下文，传输由调用方提供。"""
    app                       = AppSchedulingMixin()
    app.identity_service      = identity_service()
    app.scheduled_settlements = ScheduledSettlements(context.data_dir)
    # 和生产一样，执行门按应用的身份服务把副账号换成主账号；测试可能事后换掉 identity_service。
    gate = PluginExecutionGate(
        "parallel", resolve_owner=lambda owner: app.identity_service.resolve(owner)
    )
    app.plugin_manager = SimpleNamespace(
        get=lambda _: SimpleNamespace(module=module, execution_gate=gate),
        build_context=lambda *args, **kwargs: context,
    )
    app.send_action = send
    return app


async def deliver_schedule(
    app: AppSchedulingMixin,
    plugin: str,
    deliveries: list[ScheduledDelivery],
    principal: PluginPrincipal,
) -> None:
    """把 ``plugin`` 的定时任务交回的消息交给 Core 确认、发送和结算。"""

    await app._deliver_schedule_result(deliveries, plugin, principal, "scheduled-test")


async def run_targeted_schedule(module: Any, handler: Any, context: Any) -> None:
    """运行真实计划回调，并按调用时签发的群组范围投递。"""
    app       = schedule_delivery_app(module, context, context.send_action)
    targets   = tuple(DeliveryTarget("group", group_id) for group_id in context.default_groups())
    principal = PluginPrincipal(
        kind="scheduled_system", delivery_targets=targets, schedule_delivery="targeted"
    )
    await deliver_schedule(app, module.__name__.split(".")[-2], await handler(context), principal)


def attach_test_channel(app):
    """安装真实的通道适配器。测试自行提供要验证的套接字或 HTTP 传输。"""
    from core.channels.onebot.adapter import Adapter

    adapter = Adapter(
        "qq",
        app.config["channels"]["qq"],
        app.config_manager.channel_credentials.get("qq", {}),
        app.channel_runtime(app.http_session),
    )
    app.channel_manager.adapters["qq"] = adapter
    app.channel_manager.accepting      = True
    return adapter


@pytest.fixture
async def app(temp_app_root):
    return XiaoQingApp(temp_app_root)
