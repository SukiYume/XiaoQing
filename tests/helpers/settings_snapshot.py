"""插件测试的上下文：配置和密钥快照、Core 插件上下文、调用主体和假模型。"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar
from unittest.mock import AsyncMock, Mock

from core.runtime.context import PluginContext, plugin_view
from core.runtime.dispatcher import Dispatcher
from core.sdk.address import parse_scope
from core.sdk.interfaces import PluginPrincipal, PluginSettingsSnapshot, plugin_namespace
from core.sdk.session import SessionManager
from core.shared.config import lookup_dotted
from core.shared.log import MetricsCollector

T = TypeVar("T")


def settings_snapshot(
    *,
    config: Mapping[str, Any] | None  = None,
    secrets: Mapping[str, Any] | None = None,
    revision: int                     = 0,
) -> PluginSettingsSnapshot:
    return PluginSettingsSnapshot(
        {} if config is None else config, {} if secrets is None else secrets, revision
    )


def with_settings_reader(context: T) -> T:
    """给 ``context`` 装上 ``get_settings_snapshot``：每次按它当时的 ``config`` 和 ``secrets`` 生成快照。"""

    def read_settings() -> PluginSettingsSnapshot:
        config  = getattr(context, "config", {})
        secrets = getattr(context, "secrets", {})
        return settings_snapshot(
            config  = config if isinstance(config, Mapping) else {},
            secrets = secrets if isinstance(secrets, Mapping) else {},
        )

    context.get_settings_snapshot = read_settings
    return context


def plugin_test_context(
    root: Path, name: str, *, config=None, secrets=None, data_dir=None, **fields
) -> PluginContext:
    """在临时目录构建 Core 插件上下文。

    ``config`` 和 ``secrets`` 写整份配置，原样挂在上下文上；每次读配置都按它们此刻的内容重新生成
    当前插件的隔离视图，测试可以中途改写其中一项或整份换掉。
    """

    def read_settings() -> PluginSettingsSnapshot:
        return settings_snapshot(
            config=plugin_view(name, context.config),
            secrets=plugin_view(name, context.secrets, secrets=True),
        )

    defaults = {
        "plugin_dir": root / "plugins" / name,
        "http_session": None,
        "send_action": AsyncMock(return_value=True),
        "get_command_catalog": tuple,
        "list_plugins": lambda: [name],
        "metrics": MetricsCollector(),
        "session_manager": SessionManager(),
        "mute_control": Mock(spec=Dispatcher),
        "settings_reader": read_settings,
        "secret_reader": lambda path: lookup_dotted(plugin_namespace(context.secrets, name), path),
        "secret_writer": Mock(),
        "secret_deleter": Mock(),
    }
    context = PluginContext(
        config       = {} if config is None else config,
        secrets      = {} if secrets is None else secrets,
        plugin_name  = name,
        data_dir     = data_dir or root / "data" / name,
        runtime_root = root,
        **(defaults | fields),
    )
    return context


def principal_in(scope: str) -> PluginPrincipal:
    """``scope`` 里有人发起时的主体，群里随便取一位成员；空范围是定时任务。"""

    if not scope:
        return PluginPrincipal(kind="scheduled_system")
    address = parse_scope(scope)
    group   = address.target_id if address.kind == "group" else None
    return PluginPrincipal(
        kind       = "user",
        user_id    = "1" if group else address.target_id,
        group_id   = group,
        is_private = group is None,
        channel_id = address.channel_id,
    )


def settings_context(**fields):
    return with_settings_reader(SimpleNamespace(**fields))


class FakeAI:
    """记录调用的假 ``capabilities.ai``；回复按队列给出。"""

    def __init__(self, *replies: Any) -> None:
        self.replies                                       = list(replies)
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []

    async def complete(self, route: str, messages: list[dict[str, Any]], **_: Any) -> Any:
        return SimpleNamespace(content=await self.complete_text(route, messages))

    async def complete_text(self, route: str, messages: list[dict[str, Any]]) -> str:
        self.calls.append((route, messages))
        reply = self.replies.pop(0) if self.replies else ""
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)
