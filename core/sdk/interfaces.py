"""Core 与插件以协议约定最小接口。Core 签发身份快照，并按身份计算本次可用的能力；生产方与消费方共用经过校验的值类型及内部事件键。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Awaitable, Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

from core.sdk.address import (
    PeerId,
    channel_name,
    current_channel,
    format_owner_id,
    format_scope,
    owner_scope,
    parse_owner_id,
    peer_text,
)
from core.shared.atomic_store import keyed_path_lock

if TYPE_CHECKING:
    from core.sdk.capabilities import AIService, SecretAdminService, WebPersonService
    from core.sdk.router import CommandCatalogNode, CommandInvocation
    from core.sdk.session import Session
    from core.sdk.types import CanonicalAction


class ChannelMedia(Protocol):
    sticker_catalog  : Path | None
    builtin_stickers : bool
    proxy_media_hosts: frozenset[str]

    async def get_message(self, message_id: PeerId) -> dict[str, Any]: ...
    async def get_image(
        self, *, file_id: str | None = None, file: str | None = None
    ) -> dict[str, Any]: ...


SendAction = Callable[["CanonicalAction"], Awaitable[bool | None]]

# 定时任务的投递模式：broadcast 把同一结果发到任务的目标群；targeted 由插件逐个给出目标，群目标限在
# 目标群里；reply 由插件逐个给出请求所在的会话（群或私聊），发回那里；silent 不发消息。
ScheduleDeliveryMode = Literal["broadcast", "targeted", "reply", "silent"]
# 发往任务目标群、因而读取目标群配置的模式。
GROUP_TARGET_MODES: frozenset[ScheduleDeliveryMode] = frozenset({"broadcast", "targeted"})

# 代执行命令事件携带发起插件名，处理器可据此辨认工具调用。
COMMAND_RUNNER_EVENT_KEY = "_command_runner"
# 代为执行时发起人本人的原话（按先后，最后一条最新）；只随命令执行器的事件传入。
COMMAND_REQUEST_TEXTS_EVENT_KEY = "_command_request_texts"
MAX_COMMAND_REQUEST_TEXTS       = 16
MAX_COMMAND_REQUEST_TEXT_CHARS  = 4_000


def command_request_texts(event: Mapping[str, Any]) -> tuple[str, ...]:
    """命令执行器事件里的发起人原话；不是执行器发出的事件一律为空。"""

    if not event.get(COMMAND_RUNNER_EVENT_KEY):
        return ()
    texts = event.get(COMMAND_REQUEST_TEXTS_EVENT_KEY)
    if not isinstance(texts, (list, tuple)):
        return ()
    return tuple(text for text in texts if isinstance(text, str) and text.strip())


def plugin_namespace(source: Mapping[str, Any], plugin_name: str) -> Mapping[str, Any]:
    """取出 ``source["plugins"][plugin_name]``；任一层不是映射时返回空映射。"""

    plugins = source.get("plugins")
    if not isinstance(plugins, Mapping):
        return {}
    namespace = plugins.get(plugin_name)
    return namespace if isinstance(namespace, Mapping) else {}


@dataclass(frozen=True, slots=True)
class PluginSettingsSnapshot:
    config        : Mapping[str, Any]
    secrets       : Mapping[str, Any]
    revision      : int
    config_status : str = "valid"
    secrets_status: str = "valid"

    def plugin_config(self, plugin_name: str) -> Mapping[str, Any]:
        return plugin_namespace(self.config, plugin_name)

    def plugin_secrets(self, plugin_name: str) -> Mapping[str, Any]:
        return plugin_namespace(self.secrets, plugin_name)


@dataclass(frozen=True, slots=True)
class DeliveryTarget:
    kind      : Literal["private", "group"]
    target_id : PeerId
    channel_id: str = field(default_factory=channel_name)

    def __post_init__(self) -> None:
        if self.kind not in {"private", "group"}:
            raise ValueError("delivery target kind must be private or group")
        channel_name(self.channel_id or "")
        object.__setattr__(self, "target_id", peer_text(self.target_id))

    @property
    def user_id(self) -> PeerId | None:
        return self.target_id if self.kind == "private" else None

    @property
    def group_id(self) -> PeerId | None:
        return self.target_id if self.kind == "group" else None

    @property
    def scope(self) -> str:
        """返回此通道会话的持久化范围。"""

        return format_scope(self.channel_id, self.kind, self.target_id)


PluginGroupRole = Literal["owner", "admin", "member", "unknown"]


@dataclass(frozen=True, eq=False)
class PluginPrincipal:
    """``eq=False`` 是安全语义：应用用对象身份登记签发记录，复制出字段相同的对象也不能冒充原票据。字段组合在构造时收紧，避免私聊/群聊范围互相矛盾。``unattended`` 为真的用户主体没有入站消息：Core 在这个人自己的定时任务到点时签发，当时没有人在场。"""

    kind             : Literal["user", "scheduled_system", "lifecycle"]
    user_id          : PeerId | None               = None
    group_id         : PeerId | None               = None
    is_bot_admin     : bool                        = False
    is_private       : bool                        = False
    group_role       : PluginGroupRole             = "unknown"
    delivery_targets : tuple[DeliveryTarget, ...]  = ()
    schedule_delivery: ScheduleDeliveryMode | None = None
    unattended       : bool                        = False

    channel_id: str = field(default_factory=current_channel.get)
    person_id : str = ""

    def __post_init__(self) -> None:
        if self.kind == "user" or self.channel_id:
            channel_name(self.channel_id or "")
        if self.kind not in {"user", "scheduled_system", "lifecycle"}:
            raise ValueError("principal kind is invalid")
        for field_name, value in (("user_id", self.user_id), ("group_id", self.group_id)):
            if value is not None:
                object.__setattr__(self, field_name, peer_text(value))
        if any(
            type(flag) is not bool for flag in (self.is_bot_admin, self.is_private, self.unattended)
        ):
            raise TypeError("principal flags must be booleans")
        if self.unattended and self.kind != "user":
            raise ValueError("only user principals may be unattended")
        if self.group_role not in {"owner", "admin", "member", "unknown"}:
            raise ValueError("principal group role is invalid")
        if self.kind == "user":
            if self.user_id is None:
                raise ValueError("user principal requires user_id")
            if not self.person_id:
                object.__setattr__(
                    self, "person_id", format_owner_id(self.channel_id, self.user_id)
                )
            parse_owner_id(self.person_id)
            if self.is_private and self.group_id is not None:
                raise ValueError("private user principal must not have group_id")
            if self.group_id is None and self.group_role != "unknown":
                raise ValueError("principal without group_id must have unknown group role")
        elif (
            self.user_id is not None
            or self.group_id is not None
            or self.is_bot_admin
            or self.is_private
            or self.group_role != "unknown"
        ):
            raise ValueError("non-user principal must not carry user scope")
        if not isinstance(self.delivery_targets, tuple) or any(
            not isinstance(target, DeliveryTarget) for target in self.delivery_targets
        ):
            raise TypeError("delivery_targets must be a tuple of DeliveryTarget values")
        if self.kind == "scheduled_system":
            if self.schedule_delivery not in {*get_args(ScheduleDeliveryMode), None}:
                raise ValueError("scheduled principal delivery mode is invalid")
        elif self.schedule_delivery is not None:
            raise ValueError("only scheduled principals may carry a delivery mode")

    @property
    def is_system(self) -> bool:
        return self.kind == "scheduled_system"

    @property
    def conversation_scope(self) -> str:
        if self.kind != "user":
            return ""
        if self.group_id is not None:
            return format_scope(self.channel_id, "group", self.group_id)
        assert self.user_id is not None
        return format_scope(self.channel_id, "private", self.user_id)

    @property
    def scope(self) -> str:
        """私聊长期数据归属全局身份，群数据归属来源群。"""
        if self.kind == "user" and self.group_id is None and self.person_id:
            return owner_scope(self.person_id)
        return self.conversation_scope

    def can_manage_group(self, target_group_id: PeerId | None) -> bool:
        if self.kind != "user" or self.is_private or type(target_group_id) not in (int, str):
            return False
        return self.group_id == str(target_group_id) and self.group_role in {"owner", "admin"}


@dataclass(frozen=True)
class ForgetOutcome:
    """一次忘掉一个范围里还没清成的插件，都按名字排序，Core 都记下了。

    ``failed`` 是加载着、这次出错或超时的，Core 隔一阵重试；``unloaded`` 是此刻没加载（关着、加载
    失败或正在退出）、数据目录里存过东西的，它加载时清。没加载也没存过数据的插件不在这里。
    """

    failed  : tuple[str, ...] = ()
    unloaded: tuple[str, ...] = ()


@dataclass(frozen=True)
class PluginCapabilities:
    person_services: Mapping[str, Callable[[str], Awaitable[dict[str, Any] | None]]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    services       : Mapping[str, Callable[..., Awaitable[Any]]] = field(default_factory=dict)
    is_bot_admin   : bool                                                    = False
    is_system      : bool                                                    = False
    secret_admin   : SecretAdminService | None                               = None
    identity_link  : Callable[[str, str], Awaitable[tuple[str, str]]] | None = None
    channel_media  : ChannelMedia | None                                     = None
    channel_actions: Callable[..., Awaitable[dict[str, Any] | None]] | None  = None
    inbound_backlog: Callable[[], tuple[dict[str, Any], ...]] | None         = None
    life_context   : SimpleNamespace | None                                  = None
    memory         : SimpleNamespace | None                                  = None
    companion      : SimpleNamespace | None                                  = None
    command_runner : Callable[..., Awaitable[list[dict[str, Any]]]] | None   = None
    local_tools    : Callable[[], None] | None                               = None
    user_schedules : SimpleNamespace | None                                  = None
    scope_forget   : Callable[[], Awaitable[ForgetOutcome]] | None           = None
    web_person     : WebPersonService | None                                 = None
    ai             : AIService | None                                        = None


class PluginContextProtocol(Protocol):
    config : Mapping[str, Any]
    secrets: Mapping[str, Any]

    # 应用拥有并在插件上下文间共享会话；插件只可借用，不能主动关闭。
    http_session       : Any
    send_action        : SendAction
    get_command_catalog: Callable[[], tuple[CommandCatalogNode, ...]]
    list_plugins       : Callable[[], list[str]]

    session_manager   : Any
    resolve_owner     : Callable[[str, PeerId], str]
    current_channel_id: str
    current_user_id   : PeerId | None
    current_group_id  : PeerId | None

    async def create_session(
        self, initial_data: dict[str, Any] | None = None, timeout: float | None = None
    ) -> Session: ...

    async def get_session(self) -> Session | None: ...

    async def update_session(self, callback: Callable[[Session], Any]) -> Any: ...
    async def end_session(self) -> bool: ...

    async def has_session(self) -> bool: ...

    plugin_name       : str
    plugin_dir        : Path
    data_dir          : Path
    runtime_root      : Path
    metrics           : Any
    request_id        : str | None
    command_invocation: CommandInvocation | None
    # 代为执行命令时发起人本人的原话（按先后，最后一条最新）；用户直接发命令时为空。
    request_texts: tuple[str, ...]
    # 同一插件实例在进程内共享这份状态。
    state       : dict[str, Any]
    principal   : PluginPrincipal
    services    : Mapping[str, Callable[..., Awaitable[Any]]]
    capabilities: PluginCapabilities

    def now(self) -> Any: ...

    def callback_deadline(self) -> float | None: ...

    def get_settings_snapshot(self) -> PluginSettingsSnapshot: ...

    def get_config(self, path: str) -> Any: ...

    def get_secret(self, path: str) -> Any: ...

    def default_groups(self) -> list[PeerId]: ...

    def mute_group(self, group_id: int | str, duration_minutes: float) -> None: ...

    def unmute_group(self, group_id: int | str) -> bool: ...

    def is_group_muted(self, group_id: int | str) -> bool: ...

    def get_mute_remaining(self, group_id: int | str) -> float: ...


class ContextFactory(Protocol):
    def __call__(
        self,
        plugin_name: str,
        user_id: PeerId | None            = None,
        group_id: PeerId | None           = None,
        request_id: str | None            = None,
        principal: PluginPrincipal | None = None,
    ) -> Any: ...


class OwnerMigration:
    """插件在持有存储锁期间准备迁移。所有存储检查完成后统一发布文件和 SQLite 修改。"""

    def __init__(
        self,
        conn: sqlite3.Connection,
        alias: str,
        primary: str,
        merge: bool,
        locks: ExitStack,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self.conn                            = conn
        self.alias                           = alias
        self.primary                         = primary
        self.source_scope                    = owner_scope(alias)
        self.target_scope                    = owner_scope(primary)
        self.merge                           = merge
        self.locks                           = locks
        self.loop                            = loop
        self.files: dict[Path, bytes | None] = {}
        self.after: list[Callable[[], None]] = []

    # 合并运行在工作线程。插件的异步存储锁在所属事件循环中获取和归还。
    def hold_async(self, lock: asyncio.Lock) -> None:
        async def acquire() -> None:
            if lock.locked():
                raise ValueError("插件正在处理数据，请稍后重新绑定。")
            await lock.acquire()

        if self.loop is None:
            raise RuntimeError("owner migration requires a running application loop")
        asyncio.run_coroutine_threadsafe(acquire(), self.loop).result()
        self.locks.callback(self.loop.call_soon_threadsafe, lock.release)

    def attach(self, schema: str, path: Path) -> None:
        """参与绑定事务的 SQLite 库统一使用磁盘回滚日志。"""
        if not schema.isidentifier() or not path.is_file():
            raise ValueError("invalid owner data store")
        self.conn.execute(f'ATTACH DATABASE ? AS "{schema}"', (str(path),))
        mode = self.conn.execute(f'PRAGMA "{schema}".journal_mode').fetchone()[0]
        if mode not in {"delete", "truncate", "persist"}:
            raise ValueError(f"{schema} 数据库日志模式不支持跨库提交。")

    def stage(self, path: Path, data: bytes | None) -> None:
        self.locks.enter_context(keyed_path_lock(path))
        self.files[path] = data

    def json(self, path: Path, value: Any, *, backup: bool = False) -> None:
        data = json.dumps(value, ensure_ascii=False, indent=2).encode()
        self.stage(path, data)
        if backup:
            self.stage(path.with_suffix(path.suffix + ".bak"), data)


OwnerHook = Callable[[OwnerMigration], int]
