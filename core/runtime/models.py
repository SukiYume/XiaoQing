"""plugin.json 的数据模型：字段、默认值和加载前的全部校验。"""

import re
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictStr,
    ValidationInfo,
    field_validator,
    model_validator,
)

from core.runtime.plugin_execution import PluginConcurrency
from core.sdk.address import parse_owner_id
from core.sdk.interfaces import GROUP_TARGET_MODES, ScheduleDeliveryMode

CommandContext    = Literal["private", "group"]
CommandPermission = Literal["public", "bot_admin", "group_admin"]
# 命令做的是什么：read 只查询、只在当前会话回话；write 新增或修改数据和状态（记录、设置、外部设备或
# 服务），标完成、标取消、编辑和开关都算；delete 删掉本人用普通命令找不回来的数据、记录或凭证（删一条
# 记录、清空列表、退出登录、覆盖密钥、忘掉、重置）；send 以小青的身份往当前会话以外发出（别的会话、
# 别的人或外部服务）；execute 运行参数里给的代码或命令（Python、Shell、服务器命令、交给编程助手或
# 设备去办的一段要求），做什么由参数决定。叶子命令省略时继承父命令；带子命令的命令组只算它自己写的，
# 省略就是没有声明（无人值守时每次都先问）。
CommandEffect = Literal["read", "write", "send", "delete", "execute"]


def canonical_plugin_name(raw: str) -> str:
    """插件名：小写 ASCII 的 Python 标识符，和目录名、模块名、数据目录名一致。"""

    if not (raw.isascii() and raw.isidentifier() and raw == raw.lower()):
        raise ValueError("plugin name must be one lowercase ASCII Python identifier")
    return raw


def _validate_command_token(value: str, *, description: str) -> str:
    """校验用户可见的命令词；允许中文和连字符，但禁止层级分隔符与空白。"""

    if not value or "." in value or any(character.isspace() for character in value):
        raise ValueError(f"{description} must be a non-empty token without dots or whitespace")
    return value


class _CommandManifest(BaseModel):
    """顶层命令和子命令共有的字段与校验。"""

    model_config = ConfigDict(extra="forbid")

    name            : str
    help            : str
    usage           : str | None                  = None
    contexts        : list[CommandContext] | None = None
    examples        : list[str] = Field(default_factory=list, max_length=16)
    invalid_examples: list[str] = Field(default_factory=list, max_length=16)
    effect          : CommandEffect | None              = None
    subcommands     : list["PluginCommandNodeManifest"] = []
    # 从第几个参数（空白分隔，从 1 数）起到行尾是凭据；不带凭据的命令不写。
    secret_args: int | None = Field(default=None, ge=1, strict=True)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        return _validate_command_token(value, description="command name")

    @field_validator("help", "usage")
    @classmethod
    def _validate_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("command help and usage must not be empty")
        return value.strip()

    @field_validator("contexts")
    @classmethod
    def _validate_contexts(cls, values: list[CommandContext] | None) -> list[CommandContext] | None:
        if values is not None and not values:
            raise ValueError("command contexts must not be empty")
        return values

    @field_validator("examples", "invalid_examples")
    @classmethod
    def _validate_examples(cls, values: list[str]) -> list[str]:
        if any(not value.strip() for value in values):
            raise ValueError("command examples must not be empty")
        return values

    @field_validator("subcommands")
    @classmethod
    def _validate_subcommands(
        cls, children: list["PluginCommandNodeManifest"]
    ) -> list["PluginCommandNodeManifest"]:
        """同级的规范名和别名不能重复，帮助目录和实际解析才对得上。"""

        claimed: dict[str, str] = {}
        for child in children:
            for token in (child.name, *child.aliases):
                previous = claimed.get(token.casefold())
                if previous is not None:
                    raise ValueError(
                        f"command token {token!r} conflicts with sibling command {previous!r}"
                    )
                claimed[token.casefold()] = child.name
        return children


class PluginCommandNodeManifest(_CommandManifest):
    """一个可递归查询的用户命令节点，不包含处理器实现。"""

    aliases: list[str] = []
    # 顶层快捷词：``/<快捷词> <参数>`` 等同于写出到这个节点的完整路径再接 ``<参数>``。
    shortcuts: list[str] = []
    usage    : str
    match    : Literal["prefix", "exact"] = "prefix"
    # 省略时继承父命令；Core 发布目录时会展开为最终有效值。
    permission: CommandPermission | None = None

    @field_validator("aliases", "shortcuts")
    @classmethod
    def _validate_words(cls, values: list[str], info: ValidationInfo) -> list[str]:
        for value in values:
            _validate_command_token(value, description=f"command {info.field_name}")
        if len({value.casefold() for value in values}) != len(values):
            raise ValueError(f"command {info.field_name} must not contain duplicates")
        return values

    @model_validator(mode="after")
    def _validate_own_aliases(self) -> "PluginCommandNodeManifest":
        if self.name.casefold() in {alias.casefold() for alias in self.aliases}:
            raise ValueError("command aliases must not repeat the canonical name")
        return self


class PluginCommandManifest(_CommandManifest):
    triggers       : list[str]
    list_in_agent  : bool = Field(default=True, strict=True)
    priority       : int = 0
    max_args_length: int | None = Field(default=None, gt=0, strict=True)
    permission     : CommandPermission = "public"
    contexts       : list[CommandContext] = Field(default_factory=lambda: ["private", "group"])

    @field_validator("triggers")
    @classmethod
    def _validate_triggers(cls, values: list[str]) -> list[str]:
        for value in values:
            _validate_command_token(value, description="command trigger")
        # 顶层路由当前区分大小写；例如 qingssh 明确同时接受 ``ssh`` 与 ``SSH``。
        if not values or len(set(values)) != len(values):
            raise ValueError("command triggers must be non-empty and unique")
        return values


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
    """提供方声明一项给其他插件调用的服务，以及谁、以什么身份能调用。Core 在每次调用前核对。"""

    model_config = ConfigDict(extra="forbid")

    name    : str
    callback: str
    # 能调用的插件；省略时是开放服务，声明了 uses_services 就能调用
    callers: list[str] | None = None
    # 调用时的身份：user 是有人发起的，present 是本人此刻在私聊里，private 是某人的私聊范围，
    # system 是定时任务，person_only 只能经 person_services 按私聊范围读取。
    subject: Literal[
        "any", "user", "present", "private", "system", "user_or_system", "person_only"
    ] = "any"
    command       : str | None = None  # 发起人还要能用这条命令（``插件.命令``）
    deferred      : bool       = False  # 可以交回 Future，耗时的等待留在提供方的执行通道之外
    person_summary: bool       = False  # 也能经 person_services 按私聊范围读某个人的一份

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        namespace, _, method = value.partition(".")
        if not all(part.isidentifier() and part[0] != "_" for part in (namespace, method)):
            raise ValueError("service name must be two public identifiers joined by a dot")
        return value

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
        return value


# 登录站点里由 Core 自己使用的位置。
_RESERVED_WEB_PATHS = frozenset({"/session", "/shared"})


class PluginWebManifest(BaseModel):
    """插件的网页。写 ``path`` 和 ``title`` 的挂在登录站点里；写 ``public`` 的不用登录，在配置的端口上单独公开。"""

    model_config = ConfigDict(extra="forbid")

    app   : str  # 入口模块里的函数：``create(context)`` 返回 ASGI 应用
    path  : str | None = None  # 登录站点里的位置，例如 ``/`` 或 ``/xiaoqing``
    public: bool       = False  # 公开站点，端口取 plugins.<插件>.web_port
    title : str        = ""  # 其他登录站点的导航里显示的名字
    hint  : str        = ""  # 导航里名字下面的一句说明

    @field_validator("app")
    @classmethod
    def _validate_app(cls, value: str) -> str:
        if not value.isidentifier() or value.startswith("_"):
            raise ValueError("web app must be a public Python identifier")
        return value

    @field_validator("path")
    @classmethod
    def _validate_path(cls, value: str | None) -> str | None:
        if value is not None and (
            not re.fullmatch(r"/|/[a-z][a-z0-9-]*", value) or value in _RESERVED_WEB_PATHS
        ):
            raise ValueError("web path must be / or one free lowercase segment")
        return value

    @model_validator(mode="after")
    def _validate_kind(self) -> "PluginWebManifest":
        if (self.path is None) != self.public or bool(self.path) != bool(self.title):
            raise ValueError("web needs either a path with a title or public: true")
        return self


# Core 自己的特权能力只发给这里写明的插件。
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

    name         : str
    version      : str        = "0.0.0"
    description  : str | None = None
    author       : str | None = None
    entry        : str        = "main.py"
    commands     : list[PluginCommandManifest] = Field(default_factory=list)
    schedule     : list[PluginScheduleManifest] = Field(default_factory=list)
    dependencies : list[PluginDependencyManifest] = Field(default_factory=list)
    services     : list[PluginServiceManifest] = Field(default_factory=list)
    uses_services: list[str] = Field(default_factory=list)
    capabilities : list[str] = Field(default_factory=list)
    web          : PluginWebManifest | None = None
    owner_data   : str | None               = None
    forget       : str | None               = None
    concurrency  : PluginConcurrency        = "parallel"
    enabled      : bool                     = True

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
        """入口是 ``.py`` 源文件的 POSIX 相对路径，每一层都是 ASCII 标识符，对应一个模块名。"""

        parts = value.removesuffix(".py").split("/")
        if (
            not value.endswith(".py")
            or not all(part.isascii() and part.isidentifier() for part in parts)
            or (len(parts) > 1 and parts[0].lower() == "data")
            or parts[-1] == "__init__"
        ):
            raise ValueError("plugin entry must map to one canonical Python module name")
        return value

    @model_validator(mode="after")
    def _validate_service_contracts(self) -> "PluginManifest":
        command_names = [command.name.casefold() for command in self.commands]
        if len(command_names) != len(set(command_names)):
            raise ValueError("plugin commands must not contain duplicate stable names")

        nodes                                                                      = 0
        stack: list[tuple[PluginCommandManifest | PluginCommandNodeManifest, int]] = [
            (command, 1) for command in self.commands
        ]
        while stack:
            command, depth = stack.pop()
            nodes += 1
            if nodes > 512:
                raise ValueError("plugin command catalog must not exceed 512 nodes")
            if depth > 8:
                raise ValueError("plugin command catalog must not exceed 8 levels")
            stack.extend((child, depth + 1) for child in command.subcommands)

        names = [service.name for service in self.services]
        if len(names) != len(set(names)):
            raise ValueError("plugin services must not contain duplicate names")
        for capability in self.capabilities:
            allowed_plugins = _CAPABILITY_CONTRACTS.get(capability, ())
            if self.name not in allowed_plugins:
                raise ValueError(f"plugin {self.name} may not request capability {capability}")
        return self
