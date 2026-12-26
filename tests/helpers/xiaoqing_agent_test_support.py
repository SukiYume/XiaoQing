"""xiaoqing_agent 测试共享的假模型、假上下文和响应构造。"""

from __future__ import annotations

import asyncio
import copy
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

from core.runtime.context import PluginContext
from core.sdk.ai import AICompletionResult
from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from plugins.xiaoqing_agent.shells import resolve_shell
from tests.helpers.app_test_support import run_user_schedule
from tests.helpers.assertions import message_parts, text_segments_text
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.settings_snapshot import plugin_test_context

ADMIN_ID  = 10001
GROUP_ID  = 20002
MEMBER_ID = 30003


def tool_call(name: str, arguments: dict[str, Any] | str) -> dict[str, Any]:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {
        "id"      : f"call-{name}",
        "type"    : "function",
        "function": {"name": name, "arguments": args},
    }


def ai_response(
    content: str                       = "",
    calls: list[dict[str, Any]] | None = None,
    *,
    finish_reason: str = "stop",
    **extra: Any,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content, **extra}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message, "finish_reason": finish_reason}]}


Scripted = dict[str, Any] | Exception | Callable[[str, list[dict[str, Any]], dict[str, Any]], Any]


class FakeAI:
    """按脚本依次返回响应；脚本项可以是响应、异常或可等待的回调。"""

    def __init__(self, script: list[Scripted] | None = None) -> None:
        self.script                                                        = list(script or [])
        self.calls: list[tuple[str, list[dict[str, Any]], dict[str, Any]]] = []

    async def complete(
        self, route: str, messages: list[dict[str, Any]], **kwargs: Any
    ) -> AICompletionResult:
        self.calls.append((route, copy.deepcopy(messages), kwargs))
        if not self.script:
            raise AssertionError("FakeAI script exhausted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(route, messages, kwargs)
            if asyncio.iscoroutine(item):
                item = await item
        return AICompletionResult(item, "fake", item["choices"][0]["finish_reason"])


def agent_context(
    data_dir: Path,
    *,
    ai           = None,
    agent_config = None,
    routes       = None,
    user_id      = ADMIN_ID,
    group_id     = None,
    is_admin     = True,
    catalog      = (),
    unattended   = False,
    **capabilities,
):
    """以当前用户权限运行真实插件上下文，记录测试传输的交付。``routes`` 是主配置的 ``ai.routes``。"""
    options = {"enabled": True, **(agent_config or {})}
    model   = ai or FakeAI()
    if is_admin:
        capabilities.setdefault("local_tools", Mock(return_value=None))
    # Core 给每个用户主体都签发执行命令和定时任务的能力；默认是没有回复的命令和一份空的日程表。
    capabilities.setdefault("command_runner", AsyncMock(return_value=[]))
    capabilities.setdefault("user_schedules", SimpleNamespace(entries=AsyncMock(return_value=[])))
    history  = capabilities.pop("chat_history", None)
    services = capabilities.pop("services", {})
    if history:
        services["chat.history"] = history.read
    principal = PluginPrincipal(
        kind         = "user",
        user_id      = user_id,
        group_id     = group_id,
        is_bot_admin = is_admin,
        is_private   = group_id is None,
        group_role   = "member" if group_id is not None else "unknown",
        unattended   = unattended,
    )
    context = plugin_test_context(
        data_dir.parent.parent,
        "xiaoqing_agent",
        data_dir         = data_dir,
        current_user_id  = user_id,
        current_group_id = group_id,
        config           = {
            "bot_name"        : "小青",
            "timezone"        : "Asia/Shanghai",
            "command_prefixes": ["/"],
            "ai"              : {"routes": routes or {}},
            "plugins"         : {"xiaoqing_agent": options},
        },
        get_command_catalog = lambda: catalog,
        principal           = principal,
        capabilities        = PluginCapabilities(
            is_bot_admin=is_admin, ai=model, services=services, **capabilities
        ),
        request_id="test-request",
    )
    context.ai           = model
    context.agent_config = options
    context.actions      = []
    context.send_results = []

    async def send(action):
        context.actions.append(action)
        return context.send_results.pop(0) if context.send_results else True

    context.send_action = send
    return context


def sent_texts(context: PluginContext) -> list[str]:
    return [text_segments_text(message_parts(action)) for action in context.actions]


def shell_python(script: Path) -> str:
    """agent 的默认 shell 里用当前解释器运行 ``script`` 的命令文本。"""

    call = "& " if resolve_shell().label == "PowerShell" else ""
    return f'{call}"{Path(sys.executable).as_posix()}" "{script.as_posix()}"'


# 父进程先起一个不占输出管道的子进程；两个进程各自不停地往心跳文件追加，一分钟后自己结束。
_HEARTBEATS = """\
import subprocess, sys, time
name = sys.argv[1] if sys.argv[1:] else "parent"
if name == "parent":
    quiet = subprocess.DEVNULL
    subprocess.Popen([sys.executable, __file__, "child"], stdin=quiet, stdout=quiet, stderr=quiet)
end = time.monotonic() + 60
while time.monotonic() < end:
    with open(f"{__file__}.{name}", "a") as beats:
        beats.write("x")
    time.sleep(0.02)
"""


class ProcessTreeProbe:
    """一棵父子两层的真实进程树：``command`` 启动它，按心跳文件还在不在增长判断两个进程的死活。"""

    def __init__(self, directory: Path) -> None:
        self.script = directory / "heartbeats.py"
        self.script.write_text(_HEARTBEATS, encoding="utf-8")
        self.command = shell_python(self.script)

    def _beats(self) -> list[int]:
        files = [Path(f"{self.script}.{name}") for name in ("parent", "child")]
        return [path.stat().st_size if path.exists() else 0 for path in files]

    async def started(self) -> None:
        await wait_until(lambda: all(self._beats()), timeout=30)

    async def gone(self) -> bool:
        before = self._beats()
        await asyncio.sleep(0.3)
        return self._beats() == before


def script_model(app: Any, monkeypatch: Any, script: list[Scripted]) -> FakeAI:
    """把真实应用 ``app`` 的模型边界换成按 ``script`` 依次回答的假模型，返回它。"""

    model = FakeAI(script)

    async def scripted(**request: Any) -> AICompletionResult:
        return await model.complete(request.pop("route_name"), request.pop("messages"), **request)

    monkeypatch.setattr("core.app.plugin_context.complete_configured_route", scripted)
    monkeypatch.setattr(app, "http_session", SimpleNamespace(closed=False))
    return model


async def run_unattended_schedule(
    app: Any, monkeypatch: Any, owner: int, commands: list[str], group_id: int | None = None
) -> list[Any]:
    """Core 到点替 ``owner`` 跑一条定时任务，交给 ``app`` 里装着的真 agent（配置里要开着）；
    给了 ``group_id`` 时这条是他在那个群里排的。

    模型边界换成脚本：第一步执行 ``commands``，第二步交代完。等这次运行结束，返回这个人还有效的待批准项。
    """

    model = script_model(
        app,
        monkeypatch,
        [
            ai_response(calls=[tool_call("xiaoqing_command", {"commands": commands})]),
            ai_response(calls=[tool_call("final_answer", {"text": "查好了"})]),
        ],
    )
    task = "每周一帮我处理一下"
    data = {
        "kind"         : "task",
        "request_texts": [task],
        "chain"        : "",
        "depth"        : 0,
        "on_time"      : True,
        "repeat"       : "once",
    }
    group = (
        {"channel_id": "qq", "group_id": str(group_id), "user_id": str(owner)}
        if group_id is not None
        else None
    )
    entry = await app.create_user_schedule(
        f"qq:{owner}", {"at": time.time() + 3600}, task, data, group
    )
    await run_user_schedule(app, entry["id"])
    context = app.plugin_manager.build_context("xiaoqing_agent")
    runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(context)
    await asyncio.gather(*(task.runner for task in list(runtime.running.values())))
    assert not model.script, "假模型的脚本没有走完"
    return list(await runtime.approvals.pending(f"qq:{owner}", time.time()))
