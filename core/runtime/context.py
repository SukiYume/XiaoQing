"""插件调用上下文与最小权限配置视图。

本模块把核心能力、请求身份、配置快照和会话状态组合成插件可见的稳定边界，
避免插件直接接触应用内部对象或其他插件的配置与密钥。
"""

from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

import aiohttp

from core.runtime.config import freeze_config_mapping
from core.sdk.address import PeerId, current_channel, format_owner_id
from core.sdk.execution import current_callback_deadline
from core.sdk.interfaces import (
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
    SendAction,
    plugin_namespace,
)
from core.shared.config import lookup_dotted
from core.shared.constants import now_in_configured_timezone

_PLUGIN_PUBLIC_CONFIG_KEYS = (
    "bot_name",
    "persona_file",
    "command_prefixes",
    "timezone",
    "require_bot_name_in_group",
)


def bind_scoped_service(
    invoke: Callable[[object], Awaitable[Any]], identity: Mapping[str, str]
) -> Callable[[Mapping[str, Any]], Awaitable[dict[str, Any] | None]]:
    stamp = MappingProxyType(dict(identity))

    async def call(payload: Mapping[str, Any], /) -> dict[str, Any] | None:
        if not isinstance(payload, Mapping):
            raise TypeError("service payload must be a mapping")
        result = await invoke({**payload, **stamp})
        if result is not None and not isinstance(result, dict):
            raise TypeError("service must return a mapping")
        return result

    return call


@dataclass(frozen=True, slots=True, eq=False)
class _ScopedPluginView(Mapping[str, Any]):
    """不可变视图携带产生它的插件作用域。"""

    value      : Mapping[str, Any]
    plugin_name: str
    kind       : Literal["config", "secrets"]

    def __getitem__(self, key: str) -> Any:
        return self.value[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.value)

    def __len__(self) -> int:
        return len(self.value)

    def __repr__(self) -> str:
        return repr(self.value)


def plugin_view(
    plugin: str, source: Mapping[str, Any], *, secrets: bool = False
) -> Mapping[str, Any]:
    kind: Literal["config", "secrets"] = "secrets" if secrets else "config"
    if isinstance(source, _ScopedPluginView) and (source.plugin_name, source.kind) == (
        plugin,
        kind,
    ):
        return source
    view = (
        {} if secrets else {key: source[key] for key in _PLUGIN_PUBLIC_CONFIG_KEYS if key in source}
    )
    view["plugins"] = {plugin: plugin_namespace(source, plugin)}
    return _ScopedPluginView(freeze_config_mapping(view), plugin, kind)


if TYPE_CHECKING:
    from core.runtime.dispatcher import Dispatcher
    from core.sdk.router import CommandCatalogNode, CommandInvocation
    from core.sdk.session import Session, SessionManager
    from core.shared.log import MetricsCollector


@dataclass
class PluginContext:
    config             : Mapping[str, Any]
    secrets            : Mapping[str, Any]
    plugin_name        : str
    plugin_dir         : Path
    data_dir           : Path
    runtime_root       : Path
    http_session       : aiohttp.ClientSession | None
    send_action        : SendAction
    get_command_catalog: Callable[[], tuple["CommandCatalogNode", ...]]
    list_plugins       : Callable[[], list[str]]
    metrics            : "MetricsCollector | None" = None
    # 会话管理器（用于多轮对话）
    session_manager: "SessionManager | None" = None
    # 当前事件的 user_id 和 group_id（由 dispatcher 注入）
    current_user_id : PeerId | None = None
    current_group_id: PeerId | None = None
    # 静音控制接口
    mute_control: "Dispatcher | None" = None
    settings_reader: Callable[[], PluginSettingsSnapshot] | None = field(default=None, repr=False)
    secret_reader: Callable[[str], Any] | None = field(default=None, repr=False)
    secret_writer: Callable[[str, Any], None] | None = field(default=None, repr=False)
    secret_deleter: Callable[[str], bool] | None = field(default=None, repr=False)
    principal: PluginPrincipal = field(default_factory=lambda: PluginPrincipal(kind="lifecycle"))
    capabilities: PluginCapabilities = field(default_factory=PluginCapabilities)
    request_id: str | None                         = None
    command_invocation: "CommandInvocation | None" = None
    # 代为执行命令时发起人本人的原话（按先后）；只有命令执行器发起的调用才有。
    request_texts: tuple[str, ...] = ()
    state        : dict[str, Any] = field(default_factory=dict)

    channel_id    : str = field(default_factory=current_channel.get)
    platform      : str                = ""
    channel_groups: tuple[PeerId, ...] = ()
    resolve_owner : Callable[[str, PeerId], str] = field(default=format_owner_id, repr=False)

    @property
    def current_channel_id(self) -> str:
        return self.channel_id

    @property
    def services(
        self,
    ) -> Mapping[str, Callable[..., Awaitable[Any]]]:
        return self.capabilities.services

    def __post_init__(self) -> None:
        # 各构造入口统一隔离插件配置与密钥。
        self.config = plugin_view(self.plugin_name, self.config)
        self.secrets = plugin_view(self.plugin_name, self.secrets, secrets=True)

    def default_groups(self) -> list[PeerId]:
        """普通调用使用当前通道默认群。定时调用使用 Core 解析的清单目标，保留显式空列表。"""
        if self.principal.kind == "scheduled_system":
            return [
                target.target_id
                for target in self.principal.delivery_targets
                if target.kind == "group"
            ]
        return list(self.channel_groups)

    def get_secret(self, path: str) -> Any:
        if self.secret_reader is None:
            raise RuntimeError("plugin secret reader unavailable")
        return self.secret_reader(path)

    def get_settings_snapshot(self) -> PluginSettingsSnapshot:
        if self.settings_reader is None:
            raise RuntimeError("plugin settings reader unavailable")
        return self.settings_reader()

    def now(self):
        return now_in_configured_timezone(self)

    def callback_deadline(self) -> float | None:
        """这次回调必须在什么时刻之前返回（``asyncio`` 事件循环时钟，``loop.time()``）。

        Core 按插件的执行时限给每次回调定截止时刻，到时没返回就取消、丢掉结果；要在时限内分头做完、
        留出返回余量的插件读它。插件不限时时为 None。
        """

        return current_callback_deadline()

    def get_config(self, path: str) -> Any:
        settings = self.get_settings_snapshot()
        return lookup_dotted(settings.plugin_config(self.plugin_name), path)

    def set_secret(self, path: str, value: Any) -> None:
        if self.secret_writer is None:
            raise RuntimeError("plugin secret writer unavailable")
        self.secret_writer(path, value)

    def delete_secret(self, path: str) -> bool:
        if self.secret_deleter is None:
            raise RuntimeError("plugin secret deleter unavailable")
        return self.secret_deleter(path)

    def mute_group(self, group_id: int | str, duration_minutes: float) -> None:
        if self.mute_control:
            self.mute_control.mute_group(group_id, duration_minutes)

    def unmute_group(self, group_id: int | str) -> bool:
        return bool(self.mute_control and self.mute_control.unmute_group(group_id))

    def is_group_muted(self, group_id: int | str) -> bool:
        return bool(self.mute_control and self.mute_control.is_muted(group_id))

    def get_mute_remaining(self, group_id: int | str) -> float:
        return self.mute_control.get_mute_remaining(group_id) if self.mute_control else 0

    async def create_session(
        self, initial_data: dict[str, Any] | None = None, timeout: float | None = None
    ) -> "Session":
        """创建当前用户和插件的会话，返回隔离副本。"""
        if not self.session_manager:
            raise RuntimeError("SessionManager not available")
        if self.current_user_id is None:
            raise RuntimeError("No current user context")

        return await self.session_manager.create(
            user_id      = self.current_user_id,
            group_id     = self.current_group_id,
            plugin_name  = self.plugin_name,
            initial_data = initial_data,
            timeout      = timeout,
            channel_id   = self.channel_id,
        )

    async def get_session(self) -> "Session | None":
        """获取隔离副本并刷新空闲超时。"""
        if self.session_manager is None or self.current_user_id is None:
            return None

        return await self.session_manager.get(
            self.current_user_id, self.current_group_id, channel_id=self.channel_id
        )

    async def update_session(self, callback: Callable[["Session"], Any]) -> Any:
        """回调可异步修改会话的私有副本，成功返回才同时提交数据和元信息。异常或取消会回滚。"""
        if self.session_manager is None or self.current_user_id is None:
            return None
        return await self.session_manager.update(
            user_id    = self.current_user_id,
            group_id   = self.current_group_id,
            callback   = callback,
            channel_id = self.channel_id,
        )

    async def end_session(self) -> bool:
        if self.session_manager is None or self.current_user_id is None:
            return False

        return await self.session_manager.delete(
            self.current_user_id, self.current_group_id, channel_id=self.channel_id
        )

    async def has_session(self) -> bool:
        """检查当前用户是否有活跃会话，不刷新空闲超时。"""
        if self.session_manager is None or self.current_user_id is None:
            return False
        return await self.session_manager.exists(
            self.current_user_id, self.current_group_id, channel_id=self.channel_id
        )
