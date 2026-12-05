"""为插件测试构造配置和密钥的同一版本快照。"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, TypeVar
from unittest.mock import AsyncMock

from core.context import PluginContext, plugin_view
from core.interfaces import PluginSettingsSnapshot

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


def with_settings_reader(context: T, *, revision: int = 0) -> T:
    """读取夹具当前的配置与密钥。"""

    def read_settings() -> PluginSettingsSnapshot:
        config  = getattr(context, "config", {})
        secrets = getattr(context, "secrets", {})
        return settings_snapshot(
            config   = config if isinstance(config, Mapping) else {},
            secrets  = secrets if isinstance(secrets, Mapping) else {},
            revision = revision,
        )

    context.get_settings_snapshot = read_settings
    return context


def plugin_test_context(
    root: Path, name: str, *, config=None, secrets=None, data_dir=None, **fields
) -> PluginContext:
    """在临时目录构建 Core 插件上下文，每次读取配置时重新生成当前插件的隔离视图。"""
    config  = {} if config is None else config
    secrets = {} if secrets is None else secrets

    def read_settings():
        return settings_snapshot(
            config=plugin_view(name, config), secrets=plugin_view(name, secrets, secrets=True)
        )

    defaults = {
        "plugin_dir"         : root / "plugins" / name,
        "http_session"       : None,
        "send_action"        : AsyncMock(return_value=True),
        "get_command_catalog": tuple,
        "list_plugins"       : lambda: [name],
        "settings_reader"    : read_settings,
    }
    return PluginContext(
        config       = config,
        secrets      = secrets,
        plugin_name  = name,
        data_dir     = data_dir or root / "data" / name,
        runtime_root = root,
        **(defaults | fields),
    )
