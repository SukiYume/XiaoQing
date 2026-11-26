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

from core.ai import AICompletionResult
from core.interfaces import PluginCapabilities, PluginPrincipal, PluginSettingsSnapshot
from core.user_schedules import UserScheduleBook, UserScheduleLimits

ADMIN_ID  = 10001
GROUP_ID  = 20002
MEMBER_ID = 30003


def tool_call(name: str, arguments: dict[str, Any] | str, call_id: str = "") -> dict[str, Any]:
    return {
        "id"      : call_id or f"call-{name}",
        "type"    : "function",
        "function": {
            "name"     : name,
            "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments),
        },
    }


def ai_response(
    content: str                       = "",
    calls: list[dict[str, Any]] | None = None,
    **extra: Any,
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
        self,
        route: str,
        messages: list[dict[str, Any]],
        **kwargs: Any,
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
        return AICompletionResult(
            response      = item,
            profile       = "fake",
            provider      = "fake",
            model         = "fake-model",
            finish_reason = "stop",
            attempts      = 1,
        )

    def list_models(self, route: str, **_kwargs: Any) -> tuple[Any, ...]:
        return ()


class FakeLocalTools:
    """Core 签发的本机工具授权；``allowed`` 置假模拟撤掉 Bot 管理员。"""

    def __init__(self) -> None:
        self.allowed = True

    def ensure_authorized(self) -> None:
        if not self.allowed:
            raise PermissionError("agent capability is no longer authorized for this user")


class FakeAgentContext:
    def __init__(
        self,
        data_dir: Path,
        *,
        ai: FakeAI | None         = None,
        agent_config: dict | None = None,
        user_id: int              = ADMIN_ID,
        group_id: int | None      = None,
        is_admin: bool            = True,
        group_role: str           = "member",
        plugins: tuple[str, ...]  = ("xiaoqing_agent", "xiaoqing_chat"),
        catalog: tuple[Any, ...]  = (),
        unattended: bool          = False,
        **capabilities: Any,
    ) -> None:
        self.plugin_name                   = "xiaoqing_agent"
        self.data_dir                      = data_dir
        self.runtime_root                  = data_dir.parent.parent
        self.state: dict                   = {}
        self.current_user_id               = user_id
        self.current_group_id              = group_id
        self.request_id                    = "test-request"
        self.command_invocation            = None
        self.actions: list[dict[str, Any]] = []
        self.ai                            = ai or FakeAI()
        self.agent_config                  = {"enabled": True, **(agent_config or {})}
        self.extra_config: dict[str, Any]  = {}
        self._plugins                      = plugins
        self._catalog                      = catalog
        if is_admin:
            capabilities.setdefault("local_tools", FakeLocalTools())
        self.capabilities = PluginCapabilities(is_bot_admin=is_admin, ai=self.ai, **capabilities)
        self.principal = PluginPrincipal(
            kind="user",
            user_id=user_id,
            group_id=group_id,
            is_bot_admin=is_admin,
            is_private=group_id is None,
            group_role=group_role if group_id is not None else "unknown",  # type: ignore[arg-type]
            unattended=unattended,
        )
        self.send_results: list[bool | None] = []

    def get_settings_snapshot(self) -> PluginSettingsSnapshot:
        plugin = {**self.agent_config, **self.extra_config}
        return PluginSettingsSnapshot(
            config={
                "bot_name"        : "小青",
                "timezone"        : "Asia/Shanghai",
                "command_prefixes": ["/"],
                "plugins"         : {"xiaoqing_agent": plugin},
            },
            secrets  = {},
            revision = 0,
        )

    def get_config(self, path: str) -> Any:
        current: Any = self.get_settings_snapshot().config["plugins"]["xiaoqing_agent"]
        for part in path.split("."):
            if not isinstance(current, dict) or part not in current:
                return None
            current = current[part]
        return current

    async def send_action(self, action: dict[str, Any]) -> bool | None:
        self.actions.append(action)
        return self.send_results.pop(0) if self.send_results else True

    def list_plugins(self) -> list[str]:
        return list(self._plugins)

    def get_command_catalog(self) -> tuple[Any, ...]:
        return self._catalog


class FakeUserSchedules:
    """Core 签发的定时任务能力的替身：背后是真实的日程表，所属人固定为 ``owner``，上限用默认值。"""

    def __init__(self, path: Path, owner: int = ADMIN_ID) -> None:
        self.book  = UserScheduleBook(path)
        self.owner = owner

    async def create(
        self, trigger: dict[str, Any], task: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        return self.book.create(
            self.owner,
            trigger,
            task,
            data,
            now      = time.time(),
            limits   = UserScheduleLimits(),
            timezone = "Asia/Shanghai",
        )

    async def entries(self) -> list[dict[str, Any]]:
        return self.book.entries(self.owner)

    async def cancel(self, schedule_id: str) -> bool:
        return self.book.cancel(self.owner, schedule_id)


def sent_texts(context: FakeAgentContext) -> list[str]:
    texts: list[str] = []
    for action in context.actions:
        message = action.get("params", {}).get("message") or []
        texts.append(
            "".join(
                str(segment.get("data", {}).get("text", ""))
                for segment in message
                if segment.get("type") == "text"
            )
        )
    return texts


async def wait_until(predicate: Callable[[], bool], timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.01)


async def run_unattended_schedule(
    app: Any, monkeypatch: Any, owner: int, commands: list[str]
) -> list[Any]:
    """Core 到点替 ``owner`` 跑一条定时任务，交给 ``app`` 里装着的真 agent（配置里要开着）。

    模型边界换成脚本：第一步执行 ``commands``，第二步交代完。等这次运行结束，返回这个人还有效的待批准项。
    """

    script = [
        ai_response(calls=[tool_call("xiaoqing_command", {"commands": commands})]),
        ai_response(calls=[tool_call("final_answer", {"text": "查好了"})]),
    ]

    async def scripted(**_request: Any) -> AICompletionResult:
        return AICompletionResult(
            response      = script.pop(0),
            profile       = "fake",
            provider      = "fake",
            model         = "fake-model",
            finish_reason = "stop",
            attempts      = 1,
        )

    monkeypatch.setattr("core.app_plugin_context.complete_configured_route", scripted)
    monkeypatch.setattr(app, "http_session", SimpleNamespace(closed=False))
    data = {
        "kind"         : "task",
        "request_texts": ["每周一帮我处理一下"],
        "chain"        : "",
        "depth"        : 0,
        "on_time"      : True,
        "repeat"       : "once",
        "created_by"   : "t0",
    }
    entry = app.user_schedules.create(
        owner,
        {"at": time.time() + 3600},
        "每周一帮我处理一下",
        data,
        now      = time.time(),
        limits   = UserScheduleLimits(),
        timezone = "Asia/Shanghai",
    )
    await app._run_user_schedule(entry["id"])
    context = app.plugin_manager.build_context("xiaoqing_agent")
    runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(context)
    await asyncio.gather(*(task.runner for task in list(runtime.running.values())))
    assert not script, "假模型的脚本没有走完"
    return list(await runtime.approvals.pending(owner, time.time()))
