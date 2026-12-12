import keyword
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator, model_validator

from core.runtime.plugin_execution import PluginConcurrency
from core.sdk.address import parse_owner_id
from core.sdk.interfaces import GROUP_TARGET_MODES, ScheduleDeliveryMode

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
    """校验清单中可跨平台使用的相对路径。"""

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
    def _validate_contexts(cls, values: list[CommandContext] | None) -> list[CommandContext] | None:
        return None if values is None else _validate_command_contexts(values)

    _validate_examples = field_validator("examples", "invalid_examples")(_validate_command_examples)

    _validate_subcommands = field_validator("subcommands")(_validate_command_children)

    @model_validator(mode="after")
    def _validate_own_aliases(self) -> "PluginCommandNodeManifest":
        if self.name.casefold() in {alias.casefold() for alias in self.aliases}:
            raise ValueError("command aliases must not repeat the canonical name")
        return self


class PluginCommandManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name            : str
    triggers        : list[str]
    list_in_agent   : bool = Field(default=True, strict=True)
    help            : str
    priority        : int = 0
    max_args_length : int | None = Field(default=None, gt=0, strict=True)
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

    _validate_examples = field_validator("examples", "invalid_examples")(_validate_command_examples)

    _validate_subcommands = field_validator("subcommands")(_validate_command_children)


class PluginScheduleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handler    : str
    cron       : dict[str, Any]
    id         : str | None             = None
    delivery   : ScheduleDeliveryMode   = "broadcast"
    group_ids  : list[StrictStr] | None = None
    description: str | None             = None
    enabled    : bool                   = True

    @field_validator("group_ids")
    @classmethod
    def _validate_group_ids(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        for item in value:
            parse_owner_id(item)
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
    model_config = ConfigDict(extra="forbid")

    name       : str
    required   : bool       = True
    description: str | None = None


class PluginServiceManifest(BaseModel):
    """提供方声明回调，自定义服务可限制调用方。内置服务遵循核心授权策略。"""

    model_config = ConfigDict(extra="forbid")

    name    : str
    callback: str
    callers : list[str] | None = None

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


@dataclass(frozen=True, slots=True)
class ServiceRule:
    """可信授权上限。服务实现、参数和返回值归插件，主体及权限由 Core 固定。"""

    owner   : str
    callers : tuple[str, ...] | None = None
    required: str | None             = None
    subject : Literal[
        "any", "user", "present", "private", "system", "user_or_system", "person_only"
    ] = "any"
    command       : str                                                 = ""
    stamp         : Literal["", "caller", "principal", "scope", "chat"] = ""
    group         : str                                                 = ""
    text          : bool                                                = False
    deferred      : bool                                                = False
    person_summary: bool                                                = False


# 保留跨插件共享的名字和特权调用。普通插件可直接在自己的命名空间声明服务。
_SERVICE_RULES = {
    "voice.synthesize_text"      : ServiceRule("voice", ("smalltalk",), text=True),
    "chat.reply"                 : ServiceRule("chat", ("smalltalk",), text=True),
    "codex.enqueue_arxiv_summary": ServiceRule(
        "codex",
        ("arxiv_filter",),
        required = "codex_arxiv_summary",
        subject  = "user_or_system",
        command  = "codex.codex",
    ),
    "core.observe_outgoing_action": ServiceRule("xiaoqing_chat", ("core",)),
    "agent.handle_turn": ServiceRule("xiaoqing_agent", ("xiaoqing_chat",), subject="user"),
    "agent.report_delivery": ServiceRule("xiaoqing_agent", ("xiaoqing_chat",), subject="user"),
    "agent.schedules": ServiceRule("xiaoqing_agent", ("xiaoqing_chat",), subject="user"),
    "agent.run_schedule": ServiceRule("xiaoqing_agent", ("core",), subject="user"),
    "agent.overview": ServiceRule(
        "xiaoqing_agent", ("pendo", "xiaoqing_companion"), subject="present"
    ),
    "agent.summary": ServiceRule(
        "xiaoqing_agent", ("xiaoqing_companion",), subject="person_only", person_summary=True
    ),
    "agent.decide_approval": ServiceRule("xiaoqing_agent", ("pendo",), subject="present"),
    "agent.cancel_schedule": ServiceRule("xiaoqing_agent", ("pendo",), subject="present"),
    "codex.agent_task"     : ServiceRule(
        "codex", ("xiaoqing_agent",), subject="user", command="codex.codex", deferred=True
    ),
    "codex.travel_postcards": ServiceRule(
        "codex", ("xiaoqing_life",), subject="system", deferred=True
    ),
    "qingssh.agent_command": ServiceRule(
        "qingssh", ("xiaoqing_agent",), subject="user", command="qingssh.ssh", deferred=True
    ),
    "life.turn_context": ServiceRule("xiaoqing_life", ("xiaoqing_chat",), group="life_context"),
    "life.export_memes": ServiceRule("xiaoqing_life", ("xiaoqing_chat",), group="life_context"),
    "memory.record"    : ServiceRule(
        "xiaoqing_memory",
        ("xiaoqing_agent", "xiaoqing_chat", "xiaoqing_life"),
        stamp = "principal",
        group = "memory",
    ),
    "memory.recall": ServiceRule(
        "xiaoqing_memory", ("xiaoqing_agent", "xiaoqing_chat"), stamp="principal", group="memory"
    ),
    "memory.search": ServiceRule(
        "xiaoqing_memory", ("xiaoqing_chat",), stamp="principal", group="memory"
    ),
    "memory.page": ServiceRule(
        "xiaoqing_memory", ("pendo", "xiaoqing_companion"), stamp="principal", group="memory"
    ),
    "chat.history": ServiceRule("xiaoqing_chat", ("xiaoqing_agent",), subject="user", stamp="chat"),
    "chat.rhythm": ServiceRule("xiaoqing_chat", ("xiaoqing_companion",), subject="user"),
    "arxiv.feedback": ServiceRule(
        "arxiv_filter", ("xiaoqing_companion",), subject="user", person_summary=True
    ),
    "pendo.current_items": ServiceRule(
        "pendo", ("xiaoqing_memory",), subject="private", stamp="scope"
    ),
    "pendo.day_summary"   : ServiceRule("pendo", ("xiaoqing_companion",)),
    "chat.ledger_switched": ServiceRule("xiaoqing_chat", ("xiaoqing_companion",)),
    "chat.urgent_offer"   : ServiceRule("xiaoqing_chat", ("xiaoqing_companion",)),
    "companion.offer"     : ServiceRule("xiaoqing_companion", stamp="caller", group="companion"),
    "companion.retract"   : ServiceRule("xiaoqing_companion", stamp="caller", group="companion"),
    "companion.material"  : ServiceRule(
        "xiaoqing_companion", ("xiaoqing_chat",), stamp="caller", group="companion"
    ),
    "companion.context": ServiceRule(
        "xiaoqing_companion", ("xiaoqing_chat",), stamp="caller", group="companion"
    ),
    "companion.claim": ServiceRule(
        "xiaoqing_companion", ("xiaoqing_chat",), stamp="caller", group="companion"
    ),
    "companion.report_outcome": ServiceRule(
        "xiaoqing_companion", ("xiaoqing_chat",), stamp="caller", group="companion"
    ),
    "companion.enabled_scopes": ServiceRule(
        "xiaoqing_companion", ("xiaoqing_chat",), stamp="caller", group="companion"
    ),
    "companion.ledger": ServiceRule(
        "xiaoqing_companion", ("pendo",), stamp="caller", group="companion"
    ),
    "companion.switch": ServiceRule(
        "xiaoqing_companion", ("pendo",), stamp="caller", group="companion"
    ),
}

_RESERVED_NAMESPACES = {name.partition(".")[0] for name in _SERVICE_RULES}


def service_rule(name: str) -> ServiceRule:
    if name in _SERVICE_RULES:
        return _SERVICE_RULES[name]
    owner, _, method = name.partition(".")
    if owner in _RESERVED_NAMESPACES or not method.isidentifier() or method.startswith("_"):
        raise ValueError(f"invalid or reserved service name: {name}")
    return ServiceRule(canonical_plugin_name(owner))


_CAPABILITY_CONTRACTS = {
    "command_runner"          : ("xiaoqing_agent",),
    "execution_timeout_exempt": ("codex", "jupyter", "qingssh", "shell"),
    "forget_scope"            : ("xiaoqing_chat",),
    "inbound_backlog"         : ("xiaoqing_chat",),
    "local_tools"             : ("xiaoqing_agent",),
    "channel_actions"         : ("xiaoqing_chat",),
    "channel_media"           : ("xiaoqing_chat",),
    "identity_link"           : ("bot_core",),
    "secret_admin"            : ("bot_core",),
    "user_schedules"          : ("xiaoqing_agent",),
    "web_person"              : ("pendo",),
}

CAPABILITY_COMMANDS = {
    "channel_actions": "xiaoqing_chat.channel",
    "secret_admin"   : "bot_core.set_secret",
    "local_tools"    : "shell.shell",
    "forget_scope"   : "xiaoqing_chat.xc.reset",
    "forget_group"   : "xiaoqing_chat.xc.reset.confirm",
}


class PluginManifest(BaseModel):
    """清单记录插件元数据、必需的 Python 模块和供 Core 调用的入口。保存个人或群数据的插件通过 forget 声明异步清除回调。"""

    message_roles: frozenset[Literal["default_chat", "ambient_chat", "url"]] = frozenset()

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
    uses_services : list[str] = Field(default_factory=list)
    capabilities  : list[str] = Field(default_factory=list)
    owner_data    : str | None        = None
    forget        : str | None        = None
    concurrency   : PluginConcurrency = "parallel"
    enabled       : bool              = True

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return canonical_plugin_name(value)

    @field_validator("forget", "owner_data")
    @classmethod
    def _validate_storage_hook(cls, value: str | None) -> str | None:
        if value is not None and (not value.isidentifier() or value.startswith("_")):
            raise ValueError("storage callback must be a public Python identifier")
        return value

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
            rule = service_rule(service.name)
            if self.name != rule.owner:
                raise ValueError(f"service {service.name} may only be exported by {rule.owner}")
            if service.name in _SERVICE_RULES and service.callers is not None:
                raise ValueError(f"service {service.name} has a fixed access policy")
        if len(self.uses_services) != len(set(self.uses_services)):
            raise ValueError("plugin uses_services must not contain duplicates")
        for service_name in self.uses_services:
            callers = service_rule(service_name).callers
            if callers is not None and self.name not in callers:
                raise ValueError(f"plugin {self.name} may not consume service {service_name}")
        if len(self.capabilities) != len(set(self.capabilities)):
            raise ValueError("plugin capabilities must not contain duplicates")
        for capability in self.capabilities:
            allowed_plugins = _CAPABILITY_CONTRACTS.get(capability, ())
            if self.name not in allowed_plugins:
                raise ValueError(f"plugin {self.name} may not request capability {capability}")
        return self
