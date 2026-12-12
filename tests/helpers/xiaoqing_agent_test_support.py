"""xiaoqing_agent 测试共享的假模型、假上下文和响应构造。"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from core.runtime.context import PluginContext
from core.sdk.ai import AICompletionResult
from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from tests.helpers.assertions import message_parts, text_segments_text
from tests.helpers.asyncio_tools import wait_until as wait_until
from tests.helpers.settings_snapshot import plugin_test_context

ADMIN_ID  = 10001
GROUP_ID  = 20002
MEMBER_ID = 30003


def tool_call(name: str, arguments: dict[str, Any] | str, call_id: str = "") -> dict[str, Any]:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {
        "id"      : call_id or f"call-{name}",
        "type"    : "function",
        "function": {"name": name, "arguments": args},
    }


def ai_response(
    content: str = "", calls: list[dict[str, Any]] | None = None, **extra: Any
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content, **extra}
    if calls:
        message["tool_calls"] = calls
    return {"choices": [{"message": message, "finish_reason": "stop"}]}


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
        return AICompletionResult(item, "fake", "fake", "fake-model", "stop", 1)

    def list_models(self, route: str, **_kwargs: Any) -> tuple[Any, ...]:
        return ()


def agent_context(
    data_dir: Path,
    *,
    ai           = None,
    agent_config = None,
    user_id      = ADMIN_ID,
    group_id     = None,
    is_admin     = True,
    group_role   = "member",
    plugins      = ("xiaoqing_agent", "xiaoqing_chat"),
    catalog      = (),
    unattended   = False,
    **capabilities,
):
    """以当前用户权限运行真实插件上下文，记录测试传输的交付。"""
    options = {"enabled": True, **(agent_config or {})}
    model   = ai or FakeAI()
    if is_admin:
        capabilities.setdefault("local_tools", Mock(return_value=None))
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
        group_role   = group_role if group_id is not None else "unknown",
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
            "plugins"         : {"xiaoqing_agent": options},
        },
        get_command_catalog = lambda: catalog,
        list_plugins        = lambda: list(plugins),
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


async def run_unattended_schedule(
    app: Any, monkeypatch: Any, owner: int, commands: list[str]
) -> list[Any]:
    """Core 到点替 ``owner`` 跑一条定时任务，交给 ``app`` 里装着的真 agent（配置里要开着）。

    模型边界换成脚本：第一步执行 ``commands``，第二步交代完。等这次运行结束，返回这个人还有效的待批准项。
    """

    model = FakeAI(
        [
            ai_response(calls=[tool_call("xiaoqing_command", {"commands": commands})]),
            ai_response(calls=[tool_call("final_answer", {"text": "查好了"})]),
        ]
    )

    async def scripted(**request: Any) -> AICompletionResult:
        return await model.complete(request["route_name"], request["messages"])

    monkeypatch.setattr("core.app.plugin_context.complete_configured_route", scripted)
    monkeypatch.setattr(app, "http_session", SimpleNamespace(closed=False))
    task  = "每周一帮我处理一下"
    entry = await app._create_user_schedule(
        f"qq:{owner}",
        {"at": time.time() + 3600},
        task,
        {"kind": "task", "request_texts": [task], "on_time": True},
    )
    await app._run_user_schedule(entry["id"])
    context = app.plugin_manager.build_context("xiaoqing_agent")
    runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(context)
    await asyncio.gather(*(task.runner for task in list(runtime.running.values())))
    assert not model.script, "假模型的脚本没有走完"
    return list(await runtime.approvals.pending(f"qq:{owner}", time.time()))
