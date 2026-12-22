"""线程安全的命令注册、索引构建与最长触发词路由。"""

from __future__ import annotations

import threading
from collections.abc import Awaitable, Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core.runtime.context import PluginContext
    from core.runtime.plugin_execution import PluginExecutionGate
    from core.sdk.interfaces import PluginContextProtocol, PluginPrincipal
    from core.sdk.message import PluginRequest

Handler = Callable[["PluginRequest", "PluginContext"], Awaitable[list[dict[str, Any]]]]


class CommandConflictError(ValueError):
    """两条命令以相同的显式优先级占用同一触发词。"""


@dataclass(frozen=True, slots=True)
class CommandCatalogNode:
    """Core 持有的不可变命令目录节点；帮助和导出共享该快照。"""

    code            : str
    plugin          : str
    path            : tuple[str, ...]
    name            : str
    aliases         : tuple[str, ...]
    help_text       : str
    usage           : str
    match_mode      : str                            = "prefix"
    permission      : str                            = "public"
    contexts        : tuple[str, ...]                = ("private", "group")
    examples        : tuple[str, ...]                = ()
    invalid_examples: tuple[str, ...]                = ()
    children        : tuple[CommandCatalogNode, ...] = ()
    # 插件声明的性质（"read" / "write" / "send" / "delete" / "execute"）。叶子命令没写时继承父命令；
    # 带子命令的命令组只算它自己写的，组的处理器可能按参数自行分发，不能借子命令的声明当成查询。
    # None 表示没有声明。
    effect       : str | None = None
    list_in_agent: bool       = True
    # 从第几个参数（空白分隔，从 1 数）起到行尾是凭据（密钥、Cookie、令牌）：替人执行它的调用方不把这一段
    # 留在任何记录里。None 表示参数不带凭据。
    secret_args: int | None = None
    # 顶层快捷词：``/<快捷词> <参数>`` 等同于写出到这个节点的完整路径再接 ``<参数>``。根命令没有。
    shortcuts: tuple[str, ...] = ()

    def walk(self) -> tuple[CommandCatalogNode, ...]:
        """按目录顺序展平自身及全部后代。"""

        descendants = tuple(node for child in self.children for node in child.walk())
        return (self, *descendants)

    def resolve_child(self, token: str) -> CommandCatalogNode | None:
        """按规范名或别名解析一个直接子命令。"""

        normalized = token.casefold()
        for child in self.children:
            if normalized == child.name.casefold() or any(
                normalized == alias.casefold() for alias in child.aliases
            ):
                return child
        return None

    def to_dict(self) -> dict[str, Any]:
        """返回无处理器、可直接 JSON 序列化的公开目录。"""

        return {
            "code"            : self.code,
            "plugin"          : self.plugin,
            "path"            : list(self.path),
            "name"            : self.name,
            "aliases"         : list(self.aliases),
            "help"            : self.help_text,
            "usage"           : self.usage,
            "match"           : self.match_mode,
            "permission"      : self.permission,
            "contexts"        : list(self.contexts),
            "examples"        : list(self.examples),
            "invalid_examples": list(self.invalid_examples),
            "effect"          : self.effect,
            "secret_args"     : self.secret_args,
            "shortcuts"       : list(self.shortcuts),
            "subcommands"     : [child.to_dict() for child in self.children],
        }


def format_command_catalog(root: CommandCatalogNode, *, title: str) -> str:
    """把一个目录子树渲染成可读帮助；命令码和用法始终完整保留。"""

    lines = [title, ""]
    for node in root.walk():
        depth  = max(0, len(node.path) - len(root.path))
        marker = "  " * depth + "•"
        lines.append(f"{marker} [{node.code}] {node.usage}")
        lines.append(f"{'  ' * (depth + 1)}{node.help_text}")
        if node.aliases:
            lines.append(f"{'  ' * (depth + 1)}别名: {', '.join(node.aliases)}")
        if node.shortcuts:
            lines.append(
                f"{'  ' * (depth + 1)}快捷入口: {', '.join(f'/{word}' for word in node.shortcuts)}"
            )
        if node.permission != "public" or node.contexts != ("private", "group"):
            context_label = "/".join(node.contexts)
            lines.append(f"{'  ' * (depth + 1)}权限: {node.permission}; 场景: {context_label}")
    return "\n".join(lines)


@dataclass(frozen=True, slots=True)
class CommandInvocation:
    """Core 对一条输入做出的目录路径解析结果。"""

    root      : CommandCatalogNode
    chain     : tuple[CommandCatalogNode, ...]
    remainders: tuple[str, ...]

    @property
    def node(self) -> CommandCatalogNode:
        return self.chain[-1]

    @property
    def arguments(self) -> str:
        """返回消费完最深命令路径后的业务参数。"""

        return self.remainders[-1]

    def remainder_after(self, depth: int) -> str:
        """返回指定路径深度后的原始余串；根节点深度为零。"""

        if depth < 0 or depth >= len(self.remainders):
            raise IndexError("command invocation depth is out of range")
        return self.remainders[depth]


def command_access(
    node: CommandCatalogNode, principal: PluginPrincipal, *, is_bot_admin: bool | None = None
) -> str | None:
    """全项目唯一的命令权限判断：谁能在哪里用哪条命令，只看 plugin.json 声明的场景与权限。

    能用时返回 ``None``，否则返回原因：``"bot_admin"``、``"group_admin"``（没有权限），或
    ``"context"``（有权限，但当前私聊或群不能用）。先看权限再看场景，所以 ``"context"`` 也
    说明这个人有权限。真人消息、agent 代为执行的命令、会话继续和 agent 工具的授权都走这里。
    ``is_bot_admin`` 给出时代替签发时的快照，供长任务每次调用前按当前配置复核。
    """

    admin = principal.is_bot_admin if is_bot_admin is None else is_bot_admin
    if node.permission == "bot_admin" and not admin:
        return "bot_admin"
    if node.permission == "group_admin" and not (
        admin or principal.can_manage_group(principal.group_id)
    ):
        return "group_admin"
    if ("private" if principal.is_private else "group") not in node.contexts:
        return "context"
    return None


def _effective_command_permission(parent: str, declared: object) -> str:
    """合并父子权限，子命令不能比父命令更宽松。"""

    permission = declared if declared in {"public", "bot_admin", "group_admin"} else parent
    if "bot_admin" in {parent, permission}:
        return "bot_admin"
    if "group_admin" in {parent, permission}:
        return "group_admin"
    return "public"


def build_command_catalog_node(
    plugin_name: str,
    command: Mapping[str, Any],
    *,
    parent_code_path: tuple[str, ...] = (),
    parent_path: tuple[str, ...]      = (),
    parent_permission: str            = "public",
    parent_contexts: tuple[str, ...]  = ("private", "group"),
    parent_effect: str | None         = None,
    root: bool                        = False,
) -> CommandCatalogNode:
    """把已校验的 manifest 命令递归展开成 Core 的不可变公开快照。"""

    code_name = str(command["name"])
    if root:
        triggers = tuple(str(value) for value in command["triggers"])
        name     = triggers[0]
        aliases  = triggers[1:]
    else:
        name    = code_name
        aliases = tuple(str(value) for value in command.get("aliases", ()))

    code_path         = (*parent_code_path, code_name)
    path              = (*parent_path, name)
    permission        = _effective_command_permission(parent_permission, command.get("permission"))
    declared_contexts = command.get("contexts")
    if declared_contexts is None:
        contexts = parent_contexts
    else:
        allowed  = frozenset(str(value) for value in declared_contexts)
        contexts = tuple(value for value in parent_contexts if value in allowed)
    if not contexts:
        raise ValueError(f"command {plugin_name}.{'.'.join(code_path)} has no usable context")

    usage    = command.get("usage") or f"/{' '.join(path)}"
    effect   = command.get("effect") or (None if command.get("subcommands") else parent_effect)
    children = tuple(
        build_command_catalog_node(
            plugin_name,
            child,
            parent_code_path  = code_path,
            parent_path       = path,
            parent_permission = permission,
            parent_contexts   = contexts,
            parent_effect     = effect,
        )
        for child in command.get("subcommands", ())
    )
    return CommandCatalogNode(
        code             = f"{plugin_name}.{'.'.join(code_path)}",
        plugin           = plugin_name,
        path             = path,
        name             = name,
        aliases          = aliases,
        help_text        = str(command["help"]),
        usage            = str(usage),
        match_mode       = str(command.get("match", "prefix")),
        permission       = permission,
        contexts         = contexts,
        examples         = tuple(str(value) for value in command.get("examples", ())),
        invalid_examples = tuple(str(value) for value in command.get("invalid_examples", ())),
        children         = children,
        effect           = effect,
        list_in_agent    = command.get("list_in_agent", True),
        secret_args      = command.get("secret_args"),
        shortcuts        = tuple(str(value) for value in command.get("shortcuts", ())),
    )


def resolve_catalog_invocation(root: CommandCatalogNode, args: str) -> CommandInvocation:
    """从根节点开始最长解析子命令，同时保留每一级之后的参数。"""

    chain      = [root]
    remaining  = str(args or "").strip()
    remainders = [remaining]
    current    = root
    while remaining and current.children:
        parts = remaining.split(maxsplit=1)
        child = current.resolve_child(parts[0])
        if child is None:
            break
        next_remaining = parts[1] if len(parts) > 1 else ""
        if child.match_mode == "exact" and next_remaining:
            break
        remaining = next_remaining
        chain.append(child)
        remainders.append(remaining)
        current = child
    return CommandInvocation(root, tuple(chain), tuple(remainders))


def resolve_command_text(
    catalog: Iterable[CommandCatalogNode], text: str
) -> CommandInvocation | None:
    """按目录解析一条不带前缀的命令文本；第一个词不是任何入口时为 ``None``。

    第一个词可以是根命令的名字或别名，也可以是某个节点的快捷词（都不分大小写）；快捷词解析到的节点和
    写出完整路径时是同一个。
    """

    words = text.split(maxsplit=1)
    if not words:
        return None
    word = words[0].casefold()
    rest = words[1] if len(words) > 1 else ""
    for root in catalog:
        if word in (name.casefold() for name in (root.name, *root.aliases)):
            return resolve_catalog_invocation(root, rest)
        for node in root.walk():
            if word in (shortcut.casefold() for shortcut in node.shortcuts):
                return resolve_catalog_invocation(root, " ".join((*node.path[1:], rest)))
    return None


def get_context_command_root(
    context: PluginContextProtocol, code: str
) -> CommandCatalogNode | None:
    """从一次请求或 Core 快照取得指定根命令，供复杂插件共享解析事实。"""

    invocation = context.command_invocation
    if invocation is not None and invocation.root.code == code:
        return invocation.root
    return next((root for root in context.get_command_catalog() if root.code == code), None)


def resolve_context_command_invocation(
    context: PluginContextProtocol, code: str, args: str
) -> CommandInvocation | None:
    """复用 Dispatcher 解析结果；直接调用处理器时仍从同一目录解析。"""

    invocation = context.command_invocation
    if invocation is not None and invocation.root.code == code:
        return invocation
    root = get_context_command_root(context, code)
    return resolve_catalog_invocation(root, args) if root is not None else None


def resolve_context_subcommand(
    context: PluginContextProtocol, code: str, args: str
) -> tuple[str, str]:
    """返回 Core 为这次调用解析到的一级子命令规范名和它之后的参数；停在根命令时子命令名为空串。

    按子命令分发的处理器用它代替自己分词。Core 只按空白逐级匹配子命令，并按解析到的节点检查
    权限和场景；处理器另按引号、``--``、选项分词，或忽略精确命令后的多余文字，就会进入 Core
    没有检查过的子命令。取不到命令目录时同样返回空子命令名，处理器按未知用法回复。
    """

    invocation = resolve_context_command_invocation(context, code, args)
    if invocation is None or len(invocation.chain) == 1:
        return "", args.strip()
    return invocation.chain[1].name, invocation.remainder_after(1)


def subcommand_name(node: CommandCatalogNode | None, word: str) -> str:
    """``word`` 在 ``node`` 下对应的直接子命令规范名，名字和别名都认；不是子命令或没有目录时返回空串。"""

    child = node.resolve_child(word) if node is not None else None
    return child.name if child is not None else ""


@dataclass
class CommandSpec:
    plugin  : str
    name    : str
    triggers: list[str]
    handler : Handler
    # 这条命令在 plugin.json 里的声明：帮助、用法、谁能在哪里用、有哪些子命令都只看它。
    catalog: CommandCatalogNode = field(repr=False, compare=False)
    # 注册时插件的执行门：命令和插件的其他回调共用它的并发、排队和时限。
    execution_gate : PluginExecutionGate = field(repr=False, compare=False)
    priority       : int        = 0  # 优先级，数字越大越先匹配
    max_args_length: int | None = None

    @classmethod
    def from_manifest(
        cls,
        plugin: str,
        command: Mapping[str, Any],
        handler: Handler,
        execution_gate: PluginExecutionGate,
    ) -> CommandSpec:
        """由 plugin.json 里已校验的一条顶层命令声明建出命令。"""

        return cls(
            plugin   = plugin,
            name     = command.get("name", ""),
            triggers = command.get("triggers", []),
            handler  = handler,
            catalog=build_command_catalog_node(plugin, command, root=True),
            execution_gate  = execution_gate,
            priority        = command.get("priority", 0),
            max_args_length = command.get("max_args_length"),
        )

    def entry_words(self) -> Iterator[tuple[str, str]]:
        """能唤起这条命令的每个顶层词，和用它时省掉的子命令路径：自己的触发词是空串，快捷词是到那个节点的路径。"""

        for trigger in self.triggers:
            yield trigger, ""
        for node in self.catalog.walk():
            for shortcut in node.shortcuts:
                yield shortcut, " ".join(node.path[1:])


class CommandRouter:
    def __init__(self) -> None:
        self._lock                        = threading.Lock()
        self._commands: list[CommandSpec] = []
        # 首字符 → [(命令, 顶层词, 省掉的子命令路径)]
        self._trigger_index: dict[str, list[tuple[CommandSpec, str, str]]] | None = None

    @staticmethod
    def _validate_unambiguous(commands: list[CommandSpec]) -> None:
        owners: dict[tuple[str, int], CommandSpec] = {}
        for spec in commands:
            for trigger, _path in spec.entry_words():
                key      = (trigger, spec.priority)
                previous = owners.get(key)
                if previous is not None:
                    raise CommandConflictError(
                        f"ambiguous command trigger {trigger!r} at priority {spec.priority}: "
                        f"{previous.plugin}.{previous.name} conflicts with {spec.plugin}.{spec.name}"
                    )
                owners[key] = spec

    def _build_trigger_index(self) -> dict[str, list[tuple[CommandSpec, str, str]]]:
        index: dict[str, list[tuple[CommandSpec, str, str]]] = {}
        for spec in self._commands:
            for trigger, path in spec.entry_words():
                if trigger:
                    index.setdefault(trigger[0], []).append((spec, trigger, path))
        for candidates in index.values():
            candidates.sort(key=lambda item: (item[0].priority, len(item[1])), reverse=True)
        return index

    def replace_plugin(self, plugin_name: str, specs: Iterable[CommandSpec]) -> None:
        """把一个插件的命令整批换成 ``specs``；触发词有冲突时抛错并保留原来的命令。"""

        with self._lock:
            replacement = [command for command in self._commands if command.plugin != plugin_name]
            replacement.extend(specs)
            self._validate_unambiguous(replacement)
            self._commands      = replacement
            self._trigger_index = None

    def clear_plugin(self, plugin_name: str) -> None:
        self.replace_plugin(plugin_name, [])

    def resolve(self, text: str) -> tuple[CommandSpec, str] | None:
        """
        解析命令

        排序优先级：
        1. priority 数字越大越优先
        2. 同优先级时，trigger 越长越优先（避免短命令抢匹配）

        匹配规则：
        - trigger 必须是完整的词，不能是其他词的前缀
        - trigger 后面要么是空格（有参数），要么是字符串结束（无参数）
        - 例如：trigger "sh" 只匹配 "sh" 或 "sh arg"，不匹配 "showimg"

        命中子命令的快捷词时，返回的参数前面补上到那个节点的路径，和用户写出完整路径时相同。
        """
        if not text:
            return None

        with self._lock:
            if self._trigger_index is None:
                self._trigger_index = self._build_trigger_index()
            candidates = self._trigger_index.get(text[0], ())
        for spec, trigger, path in candidates:
            if text.startswith(trigger):
                remainder = text[len(trigger) :]
                if not remainder or remainder[0].isspace():
                    return spec, f"{path} {remainder.strip()}".strip()
        return None

    def get_command_catalog(self) -> tuple[CommandCatalogNode, ...]:
        """返回当前已注册命令的完整不可变目录。"""

        with self._lock:
            return tuple(
                sorted(
                    (spec.catalog for spec in self._commands),
                    key=lambda node: (node.plugin, node.code),
                )
            )
