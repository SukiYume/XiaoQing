"""Protocol interfaces for decoupling core components.

Protocol 描述 Core 与插件之间的最小结构契约，不承担运行时适配；文件里的
``PluginPrincipal``、``DeliveryTarget``、``PluginSettingsSnapshot`` 是这些契约直接引用的
带校验的值类型，``command_request_texts`` 和事件里的内部键常量也放在这里，让生产方和
消费方共用同一份名字。Principal 是 Core 签发的身份快照，Capabilities 是由 Core 按该身份
重新计算的窄权限集合；插件不得从事件原文自行扩权。两者分开保留是为了同时表达“谁在调用”
和“本次允许做什么”。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

if TYPE_CHECKING:
    from .ai import AICompletionResult, AIMessageAdapter, AIModelInfo
    from .router import CommandCatalogNode, CommandInvocation
    from .session import Session


class AdminCheck(Protocol):
    def is_admin(self, user_id: int | None) -> bool: ...


class ConfigProvider(Protocol):
    @property
    def config(self) -> Mapping[str, Any]: ...


class PluginRegistry(Protocol):
    def get(self, name: str) -> Any: ...


class MuteControl(Protocol):
    def mute_group(self, group_id: int, duration_minutes: float) -> None: ...

    def unmute_group(self, group_id: int) -> bool: ...

    def is_muted(self, group_id: int | None) -> bool: ...

    def get_mute_remaining(self, group_id: int) -> float:
        """Return the remaining mute duration in minutes."""
        ...


SendAction = Callable[[dict[str, Any]], Awaitable[bool | None]]

# 定时任务的投递模式：broadcast 把同一结果发到任务的目标群；targeted 由插件逐个给出目标，群目标限在
# 目标群里；reply 由插件逐个给出请求所在的会话（群或私聊），发回那里；silent 不发消息。
ScheduleDeliveryMode = Literal["broadcast", "targeted", "reply", "silent"]
# 发往任务目标群、因而读取目标群配置的模式。
GROUP_TARGET_MODES: frozenset[ScheduleDeliveryMode] = frozenset({"broadcast", "targeted"})

# Action metadata is an in-process Core/plugin contract, not a OneBot field.
# Keep the names here so producers and consumers cannot drift on magic keys.
ACTION_BYPASS_SINK_KEY       = "_bypass_sink"
ACTION_RESULT_MESSAGE_ID_KEY = "_result_message_id"
# 入站事件由哪条通道送进来（``upstream_ws`` / ``inbound_http`` / ``inbound_ws``）。
EVENT_SOURCE_KEY = "_source"
# Command-runner events carry the calling plugin's name so handlers can tell a
# tool call from a person typing the same command.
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
    """One atomic, plugin-scoped view of public config and private settings."""

    config        : Mapping[str, Any]
    secrets       : Mapping[str, Any]
    revision      : int
    config_status : str = "valid"
    secrets_status: str = "valid"

    def plugin_config(self, plugin_name: str) -> Mapping[str, Any]:
        """Return this generation's public namespace for one plugin."""

        return plugin_namespace(self.config, plugin_name)

    def plugin_secrets(self, plugin_name: str) -> Mapping[str, Any]:
        """Return this generation's private namespace for one plugin."""

        return plugin_namespace(self.secrets, plugin_name)


@dataclass(frozen=True, slots=True)
class DeliveryTarget:
    """A core-validated immutable private or group delivery destination."""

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
    """Core-issued identity snapshot propagated across plugin calls.

    ``eq=False`` 是安全语义：应用用对象身份登记签发记录，复制出字段相同的对象也不
    能冒充原票据。字段组合在构造时收紧，避免私聊/群聊范围互相矛盾。``unattended`` 为真的
    用户主体没有入站消息：Core 在这个人自己的定时任务到点时签发，当时没有人在场。
    """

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


class SecretAdminCapability(Protocol):
    def get(self, path: str) -> Any: ...

    def set(self, path: str, value: Any) -> None: ...


class OneBotMediaCapability(Protocol):
    async def get_message(self, message_id: int | str) -> dict[str, Any]: ...

    async def get_image(
        self,
        *,
        file_id: str | None = None,
        file: str | None    = None,
    ) -> dict[str, Any]: ...


class OneBotActionsCapability(Protocol):
    """Bot 管理员经 ``/qq`` 直接调用 OneBot 动作，取回实现端的原始响应。

    没有可用连接或结果未知时返回 ``None``。
    """

    async def call(
        self,
        action: str,
        params: Mapping[str, Any] | None = None,
    ) -> dict[str, Any] | None: ...


class InboundBacklogCapability(Protocol):
    """当前事件的发送者在本会话里已经到达、还没开始处理的消息。"""

    def waiting(self) -> tuple[dict[str, Any], ...]: ...


class PluginConfigSubscription(Protocol):
    def subscribe(
        self,
        callback: Callable[[Mapping[str, Any]], Any],
    ) -> Callable[[], None]: ...


class CodexArxivSummaryCapability(Protocol):
    """Narrow, core-issued bridge from arxiv_filter to the Codex sidecar."""

    async def enqueue_or_replay(
        self,
        *,
        date: str,
        links: list[str],
    ) -> str: ...


class VoiceSynthesisCapability(Protocol):
    async def synthesize_text(self, text: str) -> list[dict[str, Any]] | None: ...


class ChatReplyCapability(Protocol):
    async def reply(
        self,
        text: str,
        event: dict[str, Any],
    ) -> list[dict[str, Any]]: ...


class AgentTurnCapability(Protocol):
    """xiaoqing_chat 把叫小青的一轮交给 xiaoqing_agent；``None`` 表示照常聊天。"""

    async def handle_turn(self, turn: dict[str, Any]) -> dict[str, Any] | None: ...

    async def report_delivery(self, task_id: str, delivered: bool | None) -> None:
        """当轮回复发出后告诉 agent 结果：``True`` 发出、``False`` 失败、``None`` 未知。"""

    async def schedules(self) -> list[dict[str, Any]]:
        """这位私聊对象自己排着的定时任务（``task`` 和下次运行的 Unix 秒 ``next_run_at``）；群里为空。"""


class LifeContextCapability(Protocol):
    """xiaoqing_chat 向 xiaoqing_life 取小青自己的网上生活；``None`` 表示没有可用内容。"""

    async def turn_context(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def export_memes(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...


class MemoryCapability(Protocol):
    """小青的统一记忆（xiaoqing_memory）。

    载荷里的 ``caller``（调用方插件名）、``principal_kind`` 和 ``principal_scope``（用户主体所在的
    ``g<群号>`` / ``u<QQ号>``，系统主体为空）由 Core 写入，调用方填的同名字段无效。哪一项没有在
    ``uses_services`` 里声明，调用它就抛出 ``RuntimeError``。
    """

    async def record(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def recall(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def search(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def page(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """用户主体所在范围的页面：私聊里是他本人的人物页，群里是群页。"""


class CompanionCapability(Protocol):
    """小青的主动素材账本（xiaoqing_companion）。

    ``offer`` 和 ``retract`` 给任何在 ``uses_services`` 里声明了它们的插件递素材、撤回自己递的；
    ``material``、``claim``、``report_outcome`` 和 ``enabled_scopes`` 只给 xiaoqing_chat；``ledger`` 和
    ``switch`` 只给 pendo，看和开关用户主体自己所在范围的那本。载荷里的 ``caller``（调用方插件名）由
    Core 写入，调用方填的同名字段无效。哪一项没有在 ``uses_services`` 里声明，调用它就抛出 ``RuntimeError``。
    """

    async def offer(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def retract(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def material(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def context(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def claim(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def report_outcome(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def enabled_scopes(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def ledger(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...

    async def switch(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...


class AgentOwnerCapability(Protocol):
    """这个人自己的 agent 状态（xiaoqing_agent），只签发给他本人当面的私聊主体。

    ``overview`` 是他私聊里在跑的和最近的任务、等他点头的事和排着的定时任务；``decide_approval``
    批准（照存下来的原样执行）或拒绝一条待批准项；``cancel_schedule`` 删一条定时任务。哪一项没有在
    ``uses_services`` 里声明，调用它就抛出 ``RuntimeError``。
    """

    async def overview(self) -> dict[str, Any] | None: ...

    async def decide_approval(self, approval_id: str, approve: bool) -> dict[str, Any] | None: ...

    async def cancel_schedule(self, schedule_id: str) -> dict[str, Any] | None: ...


class ScopeSummaryCapability(Protocol):
    """别的插件为调用方的用户主体所在范围给出的一段只读摘要；范围由所有者插件按主体判断。"""

    async def __call__(self) -> dict[str, Any] | None: ...


class PersonSummaryCapability(Protocol):
    """xiaoqing_companion 取某个私聊对象 ``u<QQ号>`` 的一段只读摘要（论文反馈、agent 的条数），调用方的主体是谁
    都可以（聊天的定时任务是系统主体）。Core 以他此刻在私聊里的无人值守主体调用所有者插件，所有者照旧按主体
    给他本人的那份；范围不是 ``u<QQ号>`` 时抛出 ``ValueError``。"""

    async def __call__(self, scope: str) -> dict[str, Any] | None: ...


class LedgerSwitchedCapability(Protocol):
    """xiaoqing_companion 告诉 xiaoqing_chat 一本账（``u<QQ号>`` / ``g<群号>``）刚开关了：聊天马上开始或
    停止为这个会话记节律，已记下的不删。"""

    async def __call__(self, scope: str, on: bool) -> None: ...


class UrgentOfferCapability(Protocol):
    """xiaoqing_companion 告诉 xiaoqing_chat 一本账（``u<QQ号>`` / ``g<群号>``）刚收下一条高优或快到期的素材
    （编号 ``offer_id``）：聊天尽快为这个会话做一次主动检查，开不开口仍按它自己的规则。"""

    async def __call__(self, scope: str, offer_id: str) -> None: ...


class PendoDaySummaryCapability(Protocol):
    """xiaoqing_companion 向 pendo 查询某个私聊范围 ``u<QQ号>`` 今天的日程与待办负荷摘要（只读）。"""

    async def __call__(self, scope: str) -> dict[str, Any] | None: ...


@dataclass(frozen=True)
class ForgetOutcome:
    """一次忘掉一个范围里还没清成的插件，都按名字排序，Core 都记下了。

    ``failed`` 是加载着、这次出错或超时的，Core 隔一阵重试；``unloaded`` 是此刻没加载（关着、加载
    失败或正在重载）、数据目录里存过东西的，它加载时清。没加载也没存过数据的插件不在这里。
    """

    failed  : tuple[str, ...] = ()
    unloaded: tuple[str, ...] = ()


class ScopeForgetCapability(Protocol):
    """xiaoqing_chat 的 ``/xc 重置``：让 Core 忘掉用户主体所在会话的范围（私聊 ``u<QQ号>``，群里
    ``g<群号>``）。权限和 ``/xc 重置``（群里是 ``/xc 重置 确认``）相同，每次调用前复核。"""

    async def forget(self) -> ForgetOutcome:
        """通知磁盘上每个声明了 ``forget`` 的插件，返回这次还没清成的（见 ``ForgetOutcome``）。"""


class WebPersonCapability(Protocol):
    """Pendo Web 登录的人：在他此刻于私聊里的身份下使用 Pendo 的能力。"""

    async def run(self, user_id: int, work: Callable[[PluginCapabilities], Awaitable[Any]]) -> Any:
        """Core 按 ``user_id`` 此刻在私聊里的当面身份签发 Pendo 的能力，交给 ``work`` 并返回它的结果。

        可以从 Web 服务自己的事件循环里调用：``work`` 在 Bot 的事件循环上执行，调用方断开时也照样做完。
        """


class ChatHistoryCapability(Protocol):
    """发起人所在会话的聊天记录（xiaoqing_chat），只读。

    载荷里的 ``chat``（``g<群号>`` / ``u<QQ号>``）由 Core 按用户主体写入，调用方填的无效。
    """

    async def read(self, payload: dict[str, Any]) -> dict[str, Any] | None: ...


class CodexAgentTaskCapability(Protocol):
    """xiaoqing_agent 提交一个 Codex 任务并等待其文本与图片结果。"""

    async def run_task(
        self,
        *,
        session: str,
        prompt: str,
        cwd: str | None,
        timeout_seconds: float,
    ) -> dict[str, Any]: ...


class TravelPostcardsCapability(Protocol):
    """xiaoqing_life 的定时任务请 Codex 画当天的旅行明信片，等任务结束取回文本与图片。"""

    async def __call__(self, prompt: str, references: tuple[str, ...]) -> dict[str, Any]: ...


class SSHAgentCommandCapability(Protocol):
    """xiaoqing_agent 列出 QingSSH 服务器，或在其中一台上执行一次性命令。"""

    async def list_servers(self) -> list[dict[str, Any]]: ...

    async def run(
        self,
        *,
        server: str,
        command: str,
        timeout_seconds: float,
    ) -> dict[str, Any]: ...


class CommandRunnerCapability(Protocol):
    """以发起人身份执行一条已发布的 XiaoQing 命令并取回其回复段。"""

    async def run(
        self,
        command_text: str,
        *,
        sender_name: str               = "",
        operation_id: str              = "",
        request_texts: tuple[str, ...] = (),
    ) -> list[dict[str, Any]]:
        """执行一条命令；返回的回复段若带发送回执（``DeliverySegments``），调用方负责结算。

        ``sender_name`` 是发起人在原消息里的显示名，只用于命令里显示是谁，不参与权限判断；
        ``operation_id`` 标识这一次调用，插件据此区分独立的两次调用和同一次调用的重试。
        ``request_texts`` 是发起人本人这次说的原话（按先后，最后一条最新），插件从
        ``context.request_texts`` 读取，用来核对写入的字段和数量确实出自原话。
        ``DeliverySegments.command_outcome`` 原样保留执行状态；accepted 表示后台已接收，
        后续完成通知由原插件负责。next_command 携带原查询条件并指向下一页结果。
        has_more 为 None 表示分页完整性未知，False 明确标记末页；page 标记当前页码。
        """


class LocalToolsCapability(Protocol):
    """agent 在本机执行代码、读写文件前的授权确认；和 ``/shell`` 一样按该命令的声明判权。"""

    def ensure_authorized(self) -> None:
        """发起人此刻已无权使用 ``/shell`` 时抛出 ``PermissionError``。"""


class UserSchedulesCapability(Protocol):
    """私聊里这个人自己的定时任务（Core 的用户日程表）：建、列、删都只针对他本人。

    ``trigger`` 是 ``{"at": Unix 秒}``（到那时跑一次）或 ``{"cron": {...}}``（APScheduler 的 cron
    字段，按配置时区重复）；``task`` 是一句话说要做什么；``data`` 是调用方自己的 JSON 数据，Core
    原样保存、到点原样交回。条数、间隔或格式不合规定时 ``create`` 抛出 ``ValueError``，说明可以
    直接转述。每一项是 ``{"id", "trigger", "task", "data", "created_at", "last_run_at",
    "next_run_at"}``。
    """

    async def create(
        self,
        trigger: Mapping[str, Any],
        task: str,
        data: Mapping[str, Any],
    ) -> dict[str, Any]: ...

    async def entries(self) -> list[dict[str, Any]]: ...

    async def cancel(self, schedule_id: str) -> bool:
        """删掉这个人的一条定时任务；没有这一条（或不是他的）时返回 ``False``。"""


class AICapability(Protocol):
    async def transcribe(self, route: str, audio: bytes, *, audio_format: str = "mp3") -> str: ...

    async def complete(
        self,
        route: str,
        messages: list[dict[str, Any]],
        *,
        required_modalities: tuple[str, ...]    = ("text",),
        pinned_model: str | None                = None,
        temperature: float | None               = None,
        top_p: float | None                     = None,
        max_tokens: int | None                  = None,
        timeout_seconds: float | None           = None,
        total_timeout_seconds: float | None     = None,
        max_retry: int | None                   = None,
        retry_interval_seconds: float | None    = None,
        tools: list[dict[str, Any]] | None      = None,
        tool_choice: Any                        = None,
        extra_payload: Mapping[str, Any] | None = None,
        adapt_messages: AIMessageAdapter | None = None,
    ) -> AICompletionResult: ...

    def list_models(
        self,
        route: str,
        *,
        required_modalities: tuple[str, ...] = ("text",),
    ) -> tuple[AIModelInfo, ...]: ...


@dataclass(frozen=True)
class PluginCapabilities:
    is_bot_admin        : bool                               = False
    is_system           : bool                               = False
    secret_admin        : SecretAdminCapability | None       = None
    onebot_media        : OneBotMediaCapability | None       = None
    onebot_actions      : OneBotActionsCapability | None     = None
    inbound_backlog     : InboundBacklogCapability | None    = None
    config_subscription : PluginConfigSubscription | None    = None
    codex_arxiv_summary : CodexArxivSummaryCapability | None = None
    voice_synthesis     : VoiceSynthesisCapability | None    = None
    chat_reply          : ChatReplyCapability | None         = None
    agent_turn          : AgentTurnCapability | None         = None
    life_context        : LifeContextCapability | None       = None
    memory              : MemoryCapability | None            = None
    companion           : CompanionCapability | None         = None
    chat_history        : ChatHistoryCapability | None       = None
    codex_agent         : CodexAgentTaskCapability | None    = None
    travel_postcards    : TravelPostcardsCapability | None   = None
    ssh_agent           : SSHAgentCommandCapability | None   = None
    command_runner      : CommandRunnerCapability | None     = None
    local_tools         : LocalToolsCapability | None        = None
    user_schedules      : UserSchedulesCapability | None     = None
    agent_owner         : AgentOwnerCapability | None        = None
    paper_feedback      : ScopeSummaryCapability | None      = None
    chat_rhythm         : ScopeSummaryCapability | None      = None
    paper_feedback_for  : PersonSummaryCapability | None     = None
    agent_summary_for   : PersonSummaryCapability | None     = None
    chat_ledger_switched: LedgerSwitchedCapability | None    = None
    chat_urgent_offer   : UrgentOfferCapability | None       = None
    pendo_day_summary   : PendoDaySummaryCapability | None   = None
    scope_forget        : ScopeForgetCapability | None       = None
    web_person          : WebPersonCapability | None         = None
    ai                  : AICapability | None                = None


class PluginConfig(Protocol):
    config : Mapping[str, Any]
    secrets: Mapping[str, Any]


class PluginRuntime(Protocol):
    # 应用拥有并在插件上下文间共享会话；插件只可借用，不能主动关闭。
    http_session       : Any
    send_action        : SendAction
    reload_config      : Callable[[], Any]
    reload_plugins     : Callable[[], Any]
    get_command_catalog: Callable[[], tuple[CommandCatalogNode, ...]]
    list_plugins       : Callable[[], list[str]]


class SessionAccess(Protocol):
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


class PluginContextProtocol(PluginConfig, PluginRuntime, SessionAccess, Protocol):
    plugin_name       : str
    plugin_dir        : Path
    data_dir          : Path
    runtime_root      : Path
    metrics           : Any
    request_id        : str | None
    command_invocation: CommandInvocation | None
    # 代为执行命令时发起人本人的原话（按先后，最后一条最新）；用户直接发命令时为空。
    request_texts: tuple[str, ...]
    # One dictionary is shared by events for the current plugin generation.
    # Unload/reload or process restart discards it.
    state       : dict[str, Any]
    principal   : PluginPrincipal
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
