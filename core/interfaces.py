"""Core 与插件以协议约定最小接口。Core 签发身份快照，并按身份计算本次可用的能力；生产方与消费方共用经过校验的值类型及内部事件键。"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

if TYPE_CHECKING:
    from .capabilities import (
        AIService,
        OneBotMediaService,
        SecretAdminService,
        WebPersonService,
    )
    from .router import CommandCatalogNode, CommandInvocation
    from .session import Session


MEMORY_METHODS    = ("record", "recall", "search", "page")
COMPANION_METHODS = (
    "offer",
    "retract",
    "material",
    "context",
    "claim",
    "report_outcome",
    "enabled_scopes",
    "ledger",
    "switch",
)

SendAction = Callable[[dict[str, Any]], Awaitable[bool | None]]

# 定时任务的投递模式：broadcast 把同一结果发到任务的目标群；targeted 由插件逐个给出目标，群目标限在
# 目标群里；reply 由插件逐个给出请求所在的会话（群或私聊），发回那里；silent 不发消息。
ScheduleDeliveryMode = Literal["broadcast", "targeted", "reply", "silent"]
# 发往任务目标群、因而读取目标群配置的模式。
GROUP_TARGET_MODES: frozenset[ScheduleDeliveryMode] = frozenset({"broadcast", "targeted"})

# Core 和插件共用的进程内动作元数据。
ACTION_BYPASS_SINK_KEY       = "_bypass_sink"
ACTION_RESULT_MESSAGE_ID_KEY = "_result_message_id"
# 入站事件由哪条通道送进来（``upstream_ws`` / ``inbound_http`` / ``inbound_ws``）。
EVENT_SOURCE_KEY = "_source"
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
    kind     : Literal["private", "group"]
    target_id: int

    def __post_init__(self) -> None:
        if self.kind not in {"private", "group"}:
            raise ValueError("delivery target kind must be private or group")
        if isinstance(self.target_id, bool) or not isinstance(self.target_id, int):
            raise TypeError("delivery target id must be an integer")
        if self.target_id <= 0:
            raise ValueError("delivery target id must be positive")

    @property
    def user_id(self) -> int | None:
        return self.target_id if self.kind == "private" else None

    @property
    def group_id(self) -> int | None:
        return self.target_id if self.kind == "group" else None

    @property
    def scope(self) -> str:
        """这个会话的范围写法：群 ``g<群号>``，私聊 ``u<QQ号>``，和统一记忆、主动素材账本相同。"""

        return f"{'g' if self.kind == 'group' else 'u'}{self.target_id}"


PluginGroupRole = Literal["owner", "admin", "member", "unknown"]


@dataclass(frozen=True, eq=False)
class PluginPrincipal:
    """``eq=False`` 是安全语义：应用用对象身份登记签发记录，复制出字段相同的对象也不能冒充原票据。字段组合在构造时收紧，避免私聊/群聊范围互相矛盾。``unattended`` 为真的用户主体没有入站消息：Core 在这个人自己的定时任务到点时签发，当时没有人在场。"""

    kind             : Literal["user", "scheduled_system", "lifecycle"]
    user_id          : int | None                  = None
    group_id         : int | None                  = None
    is_bot_admin     : bool                        = False
    is_private       : bool                        = False
    group_role       : PluginGroupRole             = "unknown"
    delivery_targets : tuple[DeliveryTarget, ...]  = ()
    schedule_delivery: ScheduleDeliveryMode | None = None
    unattended       : bool                        = False

    def __post_init__(self) -> None:
        if self.kind not in {"user", "scheduled_system", "lifecycle"}:
            raise ValueError("principal kind is invalid")
        for field_name, value in (("user_id", self.user_id), ("group_id", self.group_id)):
            if value is not None and (type(value) is not int or value <= 0):
                raise ValueError(f"{field_name} must be a positive integer or None")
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
    def scope(self) -> str:
        """用户主体所在会话的范围：群里 ``g<群号>``，私聊 ``u<QQ号>``；不是用户主体时为空串。

        和统一记忆、主动素材账本、忘掉一个范围用的是同一种写法。
        """

        if self.kind != "user":
            return ""
        return f"g{self.group_id}" if self.group_id is not None else f"u{self.user_id}"

    def can_manage_group(self, target_group_id: int | None) -> bool:
        if (
            self.kind != "user"
            or self.is_private
            or type(target_group_id) is not int
            or target_group_id <= 0
        ):
            return False
        return self.group_id == target_group_id and self.group_role in {"owner", "admin"}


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
    services: Mapping[str, Callable[[Mapping[str, Any]], Awaitable[dict[str, Any] | None]]] = field(
        default_factory=dict
    )
    is_bot_admin        : bool                                                               = False
    is_system           : bool                                                               = False
    secret_admin        : SecretAdminService | None                                          = None
    onebot_media        : OneBotMediaService | None                                          = None
    onebot_actions      : Callable[..., Awaitable[dict[str, Any] | None]] | None             = None
    inbound_backlog     : Callable[[], tuple[dict[str, Any], ...]] | None                    = None
    codex_arxiv_summary : Callable[..., Awaitable[str]] | None                               = None
    voice_synthesis     : Callable[[str], Awaitable[list[dict[str, Any]] | None]] | None     = None
    chat_reply          : Callable[[str], Awaitable[list[dict[str, Any]]]] | None            = None
    agent_turn          : SimpleNamespace | None                                             = None
    life_context        : SimpleNamespace | None                                             = None
    memory              : SimpleNamespace | None                                             = None
    companion           : SimpleNamespace | None                                             = None
    codex_agent         : SimpleNamespace | None                                             = None
    travel_postcards    : Callable[[str, tuple[str, ...]], Awaitable[dict[str, Any]]] | None = None
    ssh_agent           : SimpleNamespace | None                                             = None
    command_runner      : Callable[..., Awaitable[list[dict[str, Any]]]] | None              = None
    local_tools         : Callable[[], None] | None                                          = None
    user_schedules      : SimpleNamespace | None                                             = None
    agent_owner         : SimpleNamespace | None                                             = None
    paper_feedback      : Callable[[], Awaitable[dict[str, Any] | None]] | None              = None
    chat_rhythm         : Callable[[], Awaitable[dict[str, Any] | None]] | None              = None
    paper_feedback_for  : Callable[[str], Awaitable[dict[str, Any] | None]] | None           = None
    agent_summary_for   : Callable[[str], Awaitable[dict[str, Any] | None]] | None           = None
    chat_ledger_switched: Callable[[str, bool], Awaitable[None]] | None                      = None
    chat_urgent_offer   : Callable[[str, str], Awaitable[None]] | None                       = None
    pendo_day_summary   : Callable[[str], Awaitable[dict[str, Any] | None]] | None           = None
    scope_forget        : Callable[[], Awaitable[ForgetOutcome]] | None                      = None
    web_person          : WebPersonService | None                                            = None
    ai                  : AIService | None                                                   = None


class PluginContextProtocol(Protocol):
    config : Mapping[str, Any]
    secrets: Mapping[str, Any]

    # 应用拥有并在插件上下文间共享会话；插件只可借用，不能主动关闭。
    http_session       : Any
    send_action        : SendAction
    get_command_catalog: Callable[[], tuple[CommandCatalogNode, ...]]
    list_plugins       : Callable[[], list[str]]

    session_manager : Any
    current_user_id : int | None
    current_group_id: int | None

    async def create_session(
        self,
        initial_data: dict[str, Any] | None = None,
        timeout: float | None               = None,
    ) -> Session: ...

    async def get_session(self) -> Session | None: ...

    async def update_session(
        self,
        callback: Callable[[Session], Any],
    ) -> Any: ...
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
    services    : Mapping[str, Callable[[Mapping[str, Any]], Awaitable[dict[str, Any] | None]]]
    capabilities: PluginCapabilities

    def now(self) -> Any: ...

    def callback_deadline(self) -> float | None: ...

    def get_settings_snapshot(self) -> PluginSettingsSnapshot: ...

    def get_config(self, path: str) -> Any: ...

    def get_secret(self, path: str) -> Any: ...

    def default_groups(self) -> list[int]: ...

    def mute_group(self, group_id: int, duration_minutes: float) -> None: ...

    def unmute_group(self, group_id: int) -> bool: ...

    def is_group_muted(self, group_id: int) -> bool: ...

    def get_mute_remaining(self, group_id: int) -> float: ...


class ContextFactory(Protocol):
    def __call__(
        self,
        plugin_name: str,
        user_id: int | None               = None,
        group_id: int | None              = None,
        request_id: str | None            = None,
        principal: PluginPrincipal | None = None,
    ) -> Any: ...
