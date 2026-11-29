"""Typed models for core data structures."""

import json
import keyword
import unicodedata
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .interfaces import GROUP_TARGET_MODES, ScheduleDeliveryMode
from .message import normalize_inbound_message, validate_message_segments
from .plugin_execution import PluginConcurrency

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
)


def canonical_relative_path(raw: str, *, description: str = "path") -> str:
    """Validate the portable relative paths accepted in plugin manifests."""

    if type(raw) is not str or not raw or "\x00" in raw or "\\" in raw:
        raise ValueError(f"{description} must be a non-empty POSIX relative path")
    path         = PurePosixPath(raw)
    windows_path = PureWindowsPath(raw)
    if path.is_absolute() or windows_path.is_absolute() or windows_path.drive:
        raise ValueError(f"{description} must be relative")
    if path.as_posix() != raw or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError(f"{description} must use one canonical POSIX spelling")
    if any(
        ":" in part
        or part.endswith((" ", "."))
        or any(ord(character) < 32 or character in '<>"|?*' for character in part)
        or part.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES
        for part in path.parts
    ):
        raise ValueError(f"{description} contains an invalid path component")
    return raw


def canonical_python_module_part(part: str) -> bool:
    return (
        type(part) is str
        and part.isidentifier()
        and not keyword.iskeyword(part)
        and unicodedata.normalize("NFKC", part) == part
    )


def canonical_plugin_name(raw: str) -> str:
    name = canonical_relative_path(raw, description="plugin name")
    if (
        "/" in name
        or not name.isascii()
        or name.casefold() != name
        or not canonical_python_module_part(name)
    ):
        raise ValueError("plugin name must be one lowercase ASCII Python identifier")
    return name


def canonical_python_entry(raw: str) -> str:
    entry = canonical_relative_path(raw, description="plugin entry")
    path = PurePosixPath(entry)
    if path.suffix != ".py":
        raise ValueError("plugin entry must name a lowercase .py source file")
    parents      = tuple(part.casefold() for part in path.parts[:-1])
    module_parts = (*path.parts[:-1], path.stem)
    if (
        (parents and parents[0] == "data")
        or "__pycache__" in parents
        or path.stem.casefold() == "__init__"
        or any(not canonical_python_module_part(part) for part in module_parts)
    ):
        raise ValueError("plugin entry must map to one canonical Python module name")
    return entry


def canonical_plugin_watch_file(raw: str) -> str:
    relative = canonical_relative_path(raw, description="plugin watch file")
    path    = PurePosixPath(relative)
    parents = tuple(part.casefold() for part in path.parts[:-1])
    if path.suffix != ".json":
        raise ValueError("plugin watch file must be a lowercase .json file")
    if (parents and parents[0] == "data") or "__pycache__" in parents:
        raise ValueError("plugin watch file uses a reserved runtime directory")
    return relative


class OneBotEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    time        : int | None = Field(default=None, description="事件时间戳")
    self_id     : int | None = Field(default=None, description="机器人 QQ 号")
    post_type   : str | None = Field(default=None, description="事件类型")
    message_type: str | None                        = None
    sub_type    : str | None                        = None
    message_id  : int | None                        = None
    user_id     : int | None                        = None
    group_id    : int | None                        = None
    message     : list[dict[str, Any]] | str | None = None
    raw_message : str | None                        = None

    @field_validator("message", mode="before")
    @classmethod
    def _coerce_message(cls, v: Any) -> list[dict[str, Any]] | str | None:
        """处理 message 字段的各种格式，某些 OneBot 实现可能发送空字符串而非列表"""
        if v is None:
            return None
        if v == "":
            return ""
        if isinstance(v, str):
            # JSON segment arrays use the strict structured contract. Other
            # strings, including ordinary JSON-looking text, remain text.
            try:
                parsed = json.loads(v)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, list) and (
                not parsed or any(isinstance(item, dict) and "type" in item for item in parsed)
            ):
                return validate_message_segments(parsed)

            return [{"type": "text", "data": {"text": v}}]
        if isinstance(v, list):
            return validate_message_segments(v)
        raise ValueError("message must be text or a valid OneBot segment list")

    @model_validator(mode="after")
    def _fill_message_from_raw_message(self) -> "OneBotEvent":
        normalized = normalize_inbound_message(
            {"message": self.message, "raw_message": self.raw_message}
        )
        self.message = normalized["message"]
        return self


CommandContext    = Literal["private", "group"]
CommandPermission = Literal["public", "bot_admin", "group_admin"]
# 命令做的是什么：read 只查询、只在当前会话回话；write 新增或修改数据和状态（记录、设置、外部设备或
# 服务），标完成、标取消、编辑和开关都算；delete 删掉本人用普通命令找不回来的数据、记录或凭证（删一条
# 记录、清空列表、退出登录、覆盖密钥、忘掉、重置）；send 以小青的身份往当前会话以外发出（别的会话、
# 别的人或外部服务）；execute 运行参数里给的代码或命令（Python、Shell、服务器命令、交给编程助手或
# 设备去办的一段要求），做什么由参数决定。叶子命令省略时继承父命令；带子命令的命令组只算它自己写的，
# 省略就是没有声明（无人值守时每次都先问）。
CommandEffect = Literal["read", "write", "send", "delete", "execute"]


def _default_command_contexts() -> list[CommandContext]:
    return ["private", "group"]


_MAX_COMMAND_TOKEN_CHARS   = 64
_MAX_COMMAND_TEXT_CHARS    = 2_000
_MAX_COMMAND_EXAMPLE_CHARS = 5_000


def _validate_command_token(value: str, *, description: str) -> str:
    """校验用户可见的命令词；允许中文和连字符，但禁止层级分隔符与空白。"""

    if type(value) is not str:
        raise ValueError(f"{description} must be a string")
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > _MAX_COMMAND_TOKEN_CHARS
        or normalized != value
        or "." in normalized
        or any(character.isspace() or ord(character) < 32 for character in normalized)
    ):
        raise ValueError(
            f"{description} must be a non-empty token without dots, whitespace, or controls"
        )
    return normalized


def _validate_command_text(value: str, message: str) -> str:
    """命令的 help / usage：必须是非空且不超长的字符串，返回去掉首尾空白的结果。"""

    if type(value) is not str or not value.strip() or len(value) > _MAX_COMMAND_TEXT_CHARS:
        raise ValueError(message)
    return value.strip()


def _validate_command_contexts(values: list[CommandContext]) -> list[CommandContext]:
    """命令可用的场景：非空且不重复。"""

    if not values or len(values) != len(set(values)):
        raise ValueError("command contexts must be non-empty and unique")
    return values


def _validate_command_examples(values: list[str]) -> list[str]:
    """Validate the shared bounded example-list contract for command manifests."""

    if any(
        type(value) is not str or not value.strip() or len(value) > _MAX_COMMAND_EXAMPLE_CHARS
        for value in values
    ):
        raise ValueError("command examples must be non-empty bounded strings")
    if len(values) != len(set(values)):
        raise ValueError("command examples must not contain duplicates")
    return values


def _validate_command_children(
    children: list["PluginCommandNodeManifest"],
) -> list["PluginCommandNodeManifest"]:
    """保证同级规范名和别名唯一，避免帮助目录与真实解析产生歧义。"""

    claimed: dict[str, str] = {}
    for child in children:
        for token in (child.name, *child.aliases):
            normalized = token.casefold()
            previous   = claimed.get(normalized)
            if previous is not None:
                raise ValueError(
                    f"command token {token!r} conflicts with sibling command {previous!r}"
                )
            claimed[normalized] = child.name
    return children


class PluginCommandNodeManifest(BaseModel):
    """一个可递归查询的用户命令节点，不包含处理器实现。"""

    model_config = ConfigDict(extra="forbid")

    name   : str
    aliases: list[str] = Field(default_factory=list, max_length=32)
    help   : str
    usage  : str
    match  : Literal["prefix", "exact"] = "prefix"
    # 省略时继承父命令；Core 发布目录时会展开为最终有效值。
    permission: CommandPermission | None  = None
    contexts: list[CommandContext] | None = None
    examples: list[str] = Field(default_factory=list, max_length=16)
    invalid_examples: list[str] = Field(default_factory=list, max_length=16)
    effect: CommandEffect | None = None
    subcommands: list["PluginCommandNodeManifest"] = Field(default_factory=list, max_length=128)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _validate_command_token(value, description="command name")

    @field_validator("aliases")
    @classmethod
    def _validate_aliases(cls, values: list[str]) -> list[str]:
        normalized = [
            _validate_command_token(value, description="command alias") for value in values
        ]
        if len({value.casefold() for value in normalized}) != len(normalized):
            raise ValueError("command aliases must not contain duplicates")
        return normalized

    @field_validator("help", "usage")
    @classmethod
    def _validate_required_text(cls, value: str) -> str:
        return _validate_command_text(
            value, "command help and usage must be non-empty bounded strings"
        )

    @field_validator("contexts")
    @classmethod
    def _validate_contexts(
        cls,
        values: list[CommandContext] | None,
    ) -> list[CommandContext] | None:
        return None if values is None else _validate_command_contexts(values)

    @field_validator("examples", "invalid_examples")
    @classmethod
    def _validate_examples(cls, values: list[str]) -> list[str]:
        return _validate_command_examples(values)

    @field_validator("subcommands")
    @classmethod
    def _validate_subcommands(
        cls,
        values: list["PluginCommandNodeManifest"],
    ) -> list["PluginCommandNodeManifest"]:
        return _validate_command_children(values)

    @model_validator(mode="after")
    def _validate_own_aliases(self) -> "PluginCommandNodeManifest":
        if self.name.casefold() in {alias.casefold() for alias in self.aliases}:
            raise ValueError("command aliases must not repeat the canonical name")
        return self


class PluginCommandManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name            : str
    triggers        : list[str]
    help            : str
    admin_only      : bool              = False
    priority        : int               = 0
    usage           : str | None        = None
    permission      : CommandPermission = "public"
    contexts        : list[CommandContext] = Field(default_factory=_default_command_contexts)
    examples        : list[str] = Field(default_factory=list, max_length=16)
    invalid_examples: list[str] = Field(default_factory=list, max_length=16)
    effect          : CommandEffect | None = None
    subcommands     : list[PluginCommandNodeManifest] = Field(default_factory=list, max_length=128)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _validate_command_token(value, description="command name")

    @field_validator("triggers")
    @classmethod
    def _validate_triggers(cls, values: list[str]) -> list[str]:
        normalized = [
            _validate_command_token(value, description="command trigger") for value in values
        ]
        # 顶层路由当前区分大小写；例如 qingssh 明确同时接受 ``ssh`` 与 ``SSH``。
        if not normalized or len(set(normalized)) != len(normalized):
            raise ValueError("command triggers must be non-empty and unique")
        return normalized

    @field_validator("contexts")
    @classmethod
    def _validate_contexts(cls, values: list[CommandContext]) -> list[CommandContext]:
        return _validate_command_contexts(values)

    @field_validator("help")
    @classmethod
    def _validate_help(cls, value: str) -> str:
        return _validate_command_text(value, "command help must be a non-empty bounded string")

    @field_validator("usage")
    @classmethod
    def _validate_usage(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_command_text(value, "command usage must be a non-empty bounded string")

    @field_validator("examples", "invalid_examples")
    @classmethod
    def _validate_examples(cls, values: list[str]) -> list[str]:
        return _validate_command_examples(values)

    @field_validator("subcommands")
    @classmethod
    def _validate_subcommands(
        cls,
        values: list[PluginCommandNodeManifest],
    ) -> list[PluginCommandNodeManifest]:
        return _validate_command_children(values)

    @model_validator(mode="after")
    def _normalize_permission(self) -> "PluginCommandManifest":
        if self.admin_only:
            self.permission = "bot_admin"
        return self


class PluginScheduleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handler    : str
    cron       : dict[str, Any]
    id         : str | None           = None
    delivery   : ScheduleDeliveryMode = "broadcast"
    group_ids  : list[int] | None     = None
    description: str | None           = None
    enabled    : bool                 = True

    @field_validator("group_ids", mode="before")
    @classmethod
    def _reject_boolean_group_ids(cls, value: Any) -> Any:
        if isinstance(value, list) and any(isinstance(item, bool) for item in value):
            raise ValueError("schedule group_ids must not contain booleans")
        return value

    @field_validator("group_ids")
    @classmethod
    def _validate_group_ids(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if any(isinstance(item, bool) or item <= 0 for item in value):
            raise ValueError("schedule group_ids must contain positive integers")
        if len(value) != len(set(value)):
            raise ValueError("schedule group_ids must not contain duplicates")
        return value

    @model_validator(mode="after")
    def _validate_delivery_contract(self) -> "PluginScheduleManifest":
        # silent 不发消息，reply 发回请求所在的会话：都没有目标群
        if self.delivery not in GROUP_TARGET_MODES and self.group_ids is not None:
            raise ValueError(f"{self.delivery} schedules must not declare group_ids")
        return self


class PluginDependencyManifest(BaseModel):
    """A Python module dependency checked before the plugin is imported."""

    model_config = ConfigDict(extra="forbid")

    name       : str
    required   : bool       = True
    description: str | None = None


PluginServiceName = Literal[
    "voice.synthesize_text",
    "chat.reply",
    "codex.enqueue_arxiv_summary",
    "core.observe_outgoing_action",
    "agent.handle_turn",
    "agent.report_delivery",
    "agent.schedules",
    "agent.run_schedule",
    "agent.overview",
    "agent.summary",
    "agent.decide_approval",
    "agent.cancel_schedule",
    "codex.agent_task",
    "codex.travel_postcards",
    "qingssh.agent_command",
    "life.turn_context",
    "life.export_memes",
    "memory.record",
    "memory.recall",
    "memory.search",
    "memory.page",
    "chat.history",
    "chat.rhythm",
    "chat.ledger_switched",
    "chat.urgent_offer",
    "arxiv.feedback",
    "pendo.day_summary",
    "companion.offer",
    "companion.retract",
    "companion.material",
    "companion.context",
    "companion.claim",
    "companion.report_outcome",
    "companion.enabled_scopes",
    "companion.ledger",
    "companion.switch",
]

PluginCapabilityName = Literal[
    "command_runner",
    "config_subscription",
    "execution_timeout_exempt",
    "forget_scope",
    "inbound_backlog",
    "local_tools",
    "onebot_actions",
    "onebot_media",
    "secret_admin",
    "user_schedules",
    "web_person",
]


class PluginServiceManifest(BaseModel):
    """One narrowly declared inter-plugin service export.

    Service names are intentionally closed over the small set of bridges
    maintained by the core.  Adding a bridge therefore requires an explicit
    core/schema change instead of making an arbitrary module attribute
    remotely callable.  A closed service lists exactly the callers fixed by
    the core; an open service omits ``callers`` and accepts every plugin that
    declares it in ``uses_services``.
    """

    model_config = ConfigDict(extra="forbid")

    name               : PluginServiceName
    callback           : str
    callers            : list[str] | None                      = None
    required_capability: Literal["codex_arxiv_summary"] | None = None

    @field_validator("callback")
    @classmethod
    def _validate_callback(cls, value: str) -> str:
        if not value.isidentifier() or value.startswith("_"):
            raise ValueError("service callback must be a public Python identifier")
        return value

    @field_validator("callers")
    @classmethod
    def _validate_callers(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if not value:
            raise ValueError("service callers must not be empty")
        if any(not item.isidentifier() or item.startswith("_") for item in value):
            raise ValueError("service callers must be public plugin identifiers")
        if len(value) != len(set(value)):
            raise ValueError("service callers must not contain duplicates")
        return value


# 每项服务的（所有者, 调用方, 所需 capability）。调用方为 None 的是开放服务：任何在自己的
# uses_services 里声明了它的插件都能调用，所有者导出时不写 callers。
_SERVICE_CONTRACTS: dict[
    PluginServiceName,
    tuple[str, frozenset[str] | None, str | None],
] = {
    "voice.synthesize_text"      : ("voice", frozenset({"smalltalk"}), None),
    "chat.reply"                 : ("chat", frozenset({"smalltalk"}), None),
    "codex.enqueue_arxiv_summary": (
        "codex",
        frozenset({"arxiv_filter"}),
        "codex_arxiv_summary",
    ),
    "core.observe_outgoing_action": (
        "xiaoqing_chat",
        frozenset({"core"}),
        None,
    ),
    # 小青 agent 的桥：聊天把一轮交给 agent、回报当轮回复是否发出、取私聊对象排着的定时任务，
    # agent 再借用 Codex 与 SSH；用户的定时任务到点时由 Core 交给 agent 去跑。
    "agent.handle_turn"    : ("xiaoqing_agent", frozenset({"xiaoqing_chat"}), None),
    "agent.report_delivery": ("xiaoqing_agent", frozenset({"xiaoqing_chat"}), None),
    "agent.schedules"      : ("xiaoqing_agent", frozenset({"xiaoqing_chat"}), None),
    "agent.run_schedule"   : ("xiaoqing_agent", frozenset({"core"}), None),
    # 一个人自己的 agent 状态：/companion status 和 Pendo Web 看在跑的和最近的任务、待批准项和定时任务，
    # Pendo Web 还能当面批准或拒绝待批准项、删定时任务。都只在他本人当面的私聊主体下签发。账本汇总状态快照时
    # 另取他排着几条定时任务、几件等他点头的事（只有条数），Core 以他此刻在私聊里的无人值守主体调用。
    "agent.overview"        : ("xiaoqing_agent", frozenset({"xiaoqing_companion", "pendo"}), None),
    "agent.summary"         : ("xiaoqing_agent", frozenset({"xiaoqing_companion"}), None),
    "agent.decide_approval" : ("xiaoqing_agent", frozenset({"pendo"}), None),
    "agent.cancel_schedule" : ("xiaoqing_agent", frozenset({"pendo"}), None),
    "codex.agent_task"      : ("codex", frozenset({"xiaoqing_agent"}), None),
    "codex.travel_postcards": ("codex", frozenset({"xiaoqing_life"}), None),
    "qingssh.agent_command" : ("qingssh", frozenset({"xiaoqing_agent"}), None),
    # 小青的网上生活：聊天每轮取用相关经历与用语，并定期导入收集到的梗图。
    "life.turn_context": ("xiaoqing_life", frozenset({"xiaoqing_chat"}), None),
    "life.export_memes": ("xiaoqing_life", frozenset({"xiaoqing_chat"}), None),
    # 小青的统一记忆：三个插件经同一套接口读写，/companion status 和 Pendo Web 看用户主体所在范围的页面；
    # 调用方名字和用户主体的范围由 Core 写进载荷。
    "memory.record": (
        "xiaoqing_memory",
        frozenset({"xiaoqing_chat", "xiaoqing_agent", "xiaoqing_life"}),
        None,
    ),
    "memory.recall": ("xiaoqing_memory", frozenset({"xiaoqing_chat", "xiaoqing_agent"}), None),
    "memory.search": ("xiaoqing_memory", frozenset({"xiaoqing_chat"}), None),
    "memory.page"  : ("xiaoqing_memory", frozenset({"xiaoqing_companion", "pendo"}), None),
    # 发起人所在会话的聊天记录：agent 自己往前翻；会话由 Core 按用户主体写进载荷。
    "chat.history": ("xiaoqing_chat", frozenset({"xiaoqing_agent"}), None),
    # /companion status 的两行摘要：主体所在会话的节律、这本账的论文反馈；范围由所有者按主体判断。账本汇总
    # 私聊对象的状态快照时，Core 以他此刻在私聊里的无人值守主体调用 arxiv.feedback。
    "chat.rhythm"   : ("xiaoqing_chat", frozenset({"xiaoqing_companion"}), None),
    "arxiv.feedback": ("arxiv_filter", frozenset({"xiaoqing_companion"}), None),
    # 某个私聊对象今天的日程与待办负荷摘要（只读）：供账本汇总状态快照给聊天主动开口参考。
    "pendo.day_summary": ("pendo", frozenset({"xiaoqing_companion"}), None),
    # 一本账刚开关：聊天马上开始或停止为这个会话记节律，不等下一次定时检查；范围和开关后的状态在载荷里。
    "chat.ledger_switched": ("xiaoqing_chat", frozenset({"xiaoqing_companion"}), None),
    # 账本刚收下一条高优或快到期的素材：聊天尽快为这个会话做一次主动检查，不等下一次定时检查；范围和编号在载荷里。
    "chat.urgent_offer": ("xiaoqing_chat", frozenset({"xiaoqing_companion"}), None),
    # 小青的主动素材账本：任何插件都能递素材、撤回自己递的；聊天列出开着的账本、取排好序的素材与状态快照、发出前
    # 认领并回报结局；Pendo Web 看和开关登录的人自己的那本。调用方名字由 Core 写进载荷。
    "companion.offer"         : ("xiaoqing_companion", None, None),
    "companion.retract"       : ("xiaoqing_companion", None, None),
    "companion.material"      : ("xiaoqing_companion", frozenset({"xiaoqing_chat"}), None),
    "companion.context"       : ("xiaoqing_companion", frozenset({"xiaoqing_chat"}), None),
    "companion.claim"         : ("xiaoqing_companion", frozenset({"xiaoqing_chat"}), None),
    "companion.report_outcome": ("xiaoqing_companion", frozenset({"xiaoqing_chat"}), None),
    "companion.enabled_scopes": ("xiaoqing_companion", frozenset({"xiaoqing_chat"}), None),
    "companion.ledger"        : ("xiaoqing_companion", frozenset({"pendo"}), None),
    "companion.switch"        : ("xiaoqing_companion", frozenset({"pendo"}), None),
}

_CAPABILITY_CONTRACTS: dict[PluginCapabilityName, frozenset[str]] = {
    "command_runner"          : frozenset({"xiaoqing_agent"}),
    "config_subscription"     : frozenset({"pendo"}),
    "execution_timeout_exempt": frozenset({"codex", "jupyter", "qingssh", "shell"}),
    # /xc 重置：让 Core 通知每个声明了 forget 的插件忘掉这个会话的范围。
    "forget_scope": frozenset({"xiaoqing_chat"}),
    # 同一个人连着发的几条消息：聊天等他说完再回。
    "inbound_backlog": frozenset({"xiaoqing_chat"}),
    "local_tools"    : frozenset({"xiaoqing_agent"}),
    # Bot 管理员经 /qq 直接操作 QQ：查群、查成员、撤回和其他 OneBot 动作。
    "onebot_actions": frozenset({"xiaoqing_chat"}),
    "onebot_media"  : frozenset({"xiaoqing_chat"}),
    "secret_admin"  : frozenset({"bot_core"}),
    # 私聊里的人给自己排定时任务：只有 agent 能建、列、删。
    "user_schedules": frozenset({"xiaoqing_agent"}),
    # Pendo Web 登录的人：Core 按他此刻在私聊里的身份签发 Pendo 的能力，网页上看他自己的。
    "web_person": frozenset({"pendo"}),
}


class PluginManifest(BaseModel):
    """Versioned, strict manifest for a plugin's runtime contract.

    `description` and `author` supply operational metadata at load time.
    `dependencies` lists Python modules that the plugin must be able to import.
    `forget` names the entry-module callback ``async def forget(scope, context)`` of a plugin that
    keeps data per person (``u<QQ>``) or per group (``g<group>``); Core calls it when that scope is
    forgotten (see ``core/app_forget.py``).
    """

    model_config = ConfigDict(extra="forbid")

    name          : str
    schema_version: Literal[1] = 1
    version       : str        = "0.0.0"
    description   : str | None = None
    author        : str | None = None
    entry         : str        = "main.py"
    commands      : list[PluginCommandManifest] = Field(default_factory=list, max_length=128)
    schedule      : list[PluginScheduleManifest] = Field(default_factory=list)
    dependencies  : list[PluginDependencyManifest] = Field(default_factory=list)
    services      : list[PluginServiceManifest] = Field(default_factory=list)
    uses_services : list[PluginServiceName] = Field(default_factory=list)
    capabilities  : list[PluginCapabilityName] = Field(default_factory=list)
    forget        : str | None = None
    watch_files   : list[str] = Field(default_factory=list, max_length=64)
    concurrency   : PluginConcurrency = "parallel"
    enabled       : bool              = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return canonical_plugin_name(value)

    @field_validator("forget")
    @classmethod
    def _validate_forget(cls, value: str | None) -> str | None:
        if value is not None and (not value.isidentifier() or value.startswith("_")):
            raise ValueError("forget callback must be a public Python identifier")
        return value

    @field_validator("watch_files")
    @classmethod
    def _validate_watch_files(cls, value: list[str]) -> list[str]:
        normalized = [canonical_plugin_watch_file(item) for item in value]
        if len(normalized) != len(set(normalized)):
            raise ValueError("plugin watch_files must not contain duplicates")
        return normalized

    @field_validator("entry")
    @classmethod
    def _validate_entry(cls, value: str) -> str:
        return canonical_python_entry(value)

    @model_validator(mode="after")
    def _validate_service_contracts(self) -> "PluginManifest":
        command_names = [command.name.casefold() for command in self.commands]
        if len(command_names) != len(set(command_names)):
            raise ValueError("plugin commands must not contain duplicate stable names")

        command_count                                                              = 0
        stack: list[tuple[PluginCommandManifest | PluginCommandNodeManifest, int]] = [
            (command, 1) for command in self.commands
        ]
        while stack:
            command, depth = stack.pop()
            command_count += 1
            if command_count > 512:
                raise ValueError("plugin command catalog must not exceed 512 nodes")
            if depth > 8:
                raise ValueError("plugin command catalog must not exceed 8 levels")
            stack.extend((child, depth + 1) for child in command.subcommands)

        names = [service.name for service in self.services]
        if len(names) != len(set(names)):
            raise ValueError("plugin services must not contain duplicate names")
        for service in self.services:
            owner, callers, required_capability = _SERVICE_CONTRACTS[service.name]
            if self.name != owner:
                raise ValueError(f"service {service.name} may only be exported by {owner}")
            declared = None if service.callers is None else frozenset(service.callers)
            if declared != callers:
                expected = (
                    "omitted (open service)" if callers is None else ", ".join(sorted(callers))
                )
                raise ValueError(f"service {service.name} callers must be exactly: {expected}")
            if service.required_capability != required_capability:
                raise ValueError(
                    f"service {service.name} required_capability must be {required_capability!r}"
                )
        if len(self.uses_services) != len(set(self.uses_services)):
            raise ValueError("plugin uses_services must not contain duplicates")
        for service_name in self.uses_services:
            _owner, callers, _required_capability = _SERVICE_CONTRACTS[service_name]
            if callers is not None and self.name not in callers:
                raise ValueError(f"plugin {self.name} may not consume service {service_name}")
        if len(self.capabilities) != len(set(self.capabilities)):
            raise ValueError("plugin capabilities must not contain duplicates")
        for capability in self.capabilities:
            allowed_plugins = _CAPABILITY_CONTRACTS[capability]
            if self.name not in allowed_plugins:
                raise ValueError(f"plugin {self.name} may not request capability {capability}")
        return self
