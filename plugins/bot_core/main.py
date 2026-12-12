"""核心命令插件：帮助目录、重启提示、群静音、全局密钥管理与运行指标。"""

import json
import logging
import math
import re
import unicodedata
from collections.abc import Mapping
from typing import Any, NoReturn, TypeVar

from core.sdk.args import parse_int
from core.sdk.delivery import command_result
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, run_sync, segments, send_sensitive_private
from core.sdk.router import CommandCatalogNode, resolve_catalog_invocation
from core.shared.log import LogEvent

logger    = logging.getLogger(__name__)
_PageItem = TypeVar("_PageItem")

# ============================================================
# 常量配置
# ============================================================

DEFAULT_MUTE_MINUTES      = 10  # 默认静音时长（分钟）
MAX_MUTE_MINUTES          = 1440  # 最长静音时长（分钟，24小时）
SECRET_MASK_CHAR          = "*"  # 密钥遮罩字符
METRICS_SEPARATOR         = "─" * 20  # 指标显示分隔线
MAX_DISPLAYED_SECRET_KEYS = 20
# JSON 导出沿用原分页大小；面向手机的文本目录单独使用更小页面。
HELP_PAGE_SIZE                     = 12
HELP_TEXT_PAGE_SIZE                = 8
HELP_PLUGIN_PAGE_SIZE              = 6
MAX_HELP_QUERY_LENGTH              = 128
MAX_PLUGIN_OVERVIEW_SUMMARY_LENGTH = 32
MAX_HELP_MENU_SUMMARY_LENGTH       = 32
HELP_MOBILE_LINE_WIDTH             = 34
_NO_ARGUMENT_USAGE                 = {
    "reload" : "/reload",
    "plugins": "/plugins",
    "说话"     : "/说话",
    "metrics": "/metrics",
}

_SECRET_PATH_PATTERN = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\Z")
_DURATION_PATTERN    = re.compile(
    r"(?P<value>(?:\d+(?:\.\d*)?|\.\d+))(?P<unit>h|小时|m|min|分钟)?\Z", flags=re.IGNORECASE
)


# ============================================================
# 通用数据保护与指标格式化
# ============================================================


def mask_secret(value: Any) -> str:
    """遮罩敏感信息的显示"""
    if isinstance(value, str):
        if len(value) < 12:
            return SECRET_MASK_CHAR * 4
        # 固定遮罩长度，避免长密钥制造巨型日志或泄露原始长度。
        return value[:2] + SECRET_MASK_CHAR * 4 + value[-2:]
    if isinstance(value, (int, float)):
        return SECRET_MASK_CHAR * 4
    if isinstance(value, list):
        return f"[<{len(value)} values>]"
    if isinstance(value, dict):
        return f"{{<{len(value)} keys>}}"
    return "[hidden]"


def _reject_json_constant(constant: str) -> NoReturn:
    """拒绝 JSON 标准之外的 NaN/Infinity。"""

    raise ValueError(f"non-standard JSON constant: {constant}")


def _metric_number(
    values: Mapping[str, Any], key: str, *, maximum: float | None = None
) -> float | None:
    """从指标映射读取有限非负数；损坏字段显示为未知而非零。"""

    value = values.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number < 0 or (maximum is not None and number > maximum):
        return None
    return number


def _format_metric(value: float | None, spec: str, suffix: str = "") -> str:
    return "n/a" if value is None else f"{format(value, spec)}{suffix}"


# ============================================================
# 命令分发入口
# ============================================================


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """命令处理入口"""
    logger.info(
        LogEvent("command.run", command_name=request.command, args_length=len(request.args))
    )

    usage = _NO_ARGUMENT_USAGE.get(request.command)
    if usage is not None and request.args.strip():
        return command_result(f"❌ 该命令不接受参数\n用法: {usage}", "error")

    if request.command in {"link", "unlink"}:
        link = context.capabilities.identity_link
        if link is None or request.user_id is None or COMMAND_RUNNER_EVENT_KEY in request.event:
            return command_result("请本人在私聊中操作账号绑定。", "error")
        try:
            message, code = await link(request.command, request.args)
        except ValueError as exc:
            return command_result(str(exc), "error")
        if code:
            sent = await send_sensitive_private(context, request.user_id, segments(code))
            if sent is not True:
                return command_result("认领码投递未获确认，请重新签发。", "unknown")
        return command_result(message)

    if request.command == "help":
        return _handle_help(request.args, context)

    if request.command == "reload":
        return command_result("请重启小青以应用插件和配置文件的更改。", "error")

    if request.command == "plugins":
        return _handle_plugins(context)

    if request.command == "闭嘴":
        return _handle_mute(request.args, request.group_id, context)

    if request.command == "说话":
        return _handle_unmute(request.group_id, context)

    if request.command == "set_secret":
        return await _handle_set_secret(request.args, context)

    if request.command == "get_secret":
        return _handle_get_secret(request.args, context)

    if request.command == "metrics":
        return await _handle_metrics(context)

    logger.warning(LogEvent("command.unknown", command_name=request.command))
    return command_result("❌ 未知命令", "error")


# ============================================================
# 子命令处理函数
# ============================================================


def _handle_help(keyword: str, context: PluginContextProtocol) -> list[dict[str, Any]]:
    """从 Core 的结构化快照查询、分页或导出完整命令目录。"""

    try:
        catalog = context.get_command_catalog()
        if not catalog:
            logger.warning(LogEvent("help.empty"))
            return segments("❌ 暂无命令")

        output_format, query, page = _parse_help_request(keyword)
        if output_format == "text" and not query:
            groups = _group_catalog_by_plugin(catalog)
            plugin_groups, total_pages = _page_slice(groups, page, HELP_PLUGIN_PAGE_SIZE)
            return segments(
                _format_plugin_overview(
                    plugin_groups,
                    page          = page,
                    total_pages   = total_pages,
                    total_plugins = len(groups),
                    total_nodes   = len(_flatten_catalog(catalog)),
                )
            )

        if output_format == "json":
            selected = _select_catalog_nodes(catalog, query)
            if not selected:
                return _help_not_found(query)
            page_nodes, total_pages = _page_slice(selected, page, HELP_PAGE_SIZE)
            return segments(_format_catalog_json(page_nodes, query, page, total_pages))

        plugin_roots = _find_plugin_roots(catalog, query)
        if plugin_roots:
            return segments(_format_plugin_menu(plugin_roots, page=page))

        exact_nodes = _find_exact_catalog_nodes(catalog, query)
        if len(exact_nodes) == 1:
            node = exact_nodes[0]
            if node.children:
                return segments(_format_branch_menu(node, page=page))
            if page != 1:
                raise ValueError("页码超出范围，共 1 页")
            return segments(_format_command_detail(node))

        selected = _select_catalog_nodes(catalog, query)
        if not selected:
            return _help_not_found(query)
        page_nodes, total_pages = _page_slice(selected, page, HELP_TEXT_PAGE_SIZE)
        return segments(
            _format_search_results(
                page_nodes,
                query       = query,
                page        = page,
                total_pages = total_pages,
                total_nodes = len(selected),
            )
        )

    except ValueError as exc:
        return segments(
            f"❌ {exc}\n"
            "用法：/help [page N]\n"
            "      /help <插件名|命令路径|命令码|关键词> [page N]\n"
            "      /help json [查询] [page N]"
        )


def _help_not_found(query: str) -> list[dict[str, Any]]:
    logger.info(LogEvent("help.not_found", query=query))
    return segments(
        f"❌ 未找到与“{query}”相关的命令\n查看插件：/help <插件名>\n搜索功能：/help search <关键词>"
    )


def _parse_help_request(raw: str) -> tuple[str, str, int]:
    """解析帮助查询：``json`` 前缀选择导出格式，``page N`` 翻页，其余词作为查询。"""

    tokens        = raw.strip().split()
    output_format = "text"
    if tokens and tokens[0].casefold() in {"json", "export", "导出"}:
        output_format = "json"
        tokens.pop(0)

    page = 1
    if tokens and tokens[0].casefold() in {"page", "list", "all", "页", "全部"}:
        action = tokens.pop(0).casefold()
        # list/all 是 page 的别名；其后的单个数字表示页码，而不是搜索词。
        implicit_page = parse_int(tokens[0], minimum=1) if len(tokens) == 1 else None
        if action == "page" or implicit_page is not None:
            if tokens:
                page = implicit_page or _parse_page_number(tokens[0])
                tokens.pop(0)
        if tokens:
            raise ValueError("分页命令只接受一个页码")
        return output_format, "", page

    if tokens and tokens[0].casefold() in {"search", "find", "show", "搜索", "查找"}:
        tokens.pop(0)
        if not tokens:
            raise ValueError("请提供插件名、命令码或关键词")

    if len(tokens) >= 2 and tokens[-2].casefold() in {"page", "页"}:
        page = _parse_page_number(tokens[-1])
        del tokens[-2:]
    query = " ".join(tokens)
    if len(query) > MAX_HELP_QUERY_LENGTH:
        raise ValueError(f"查询词不能超过 {MAX_HELP_QUERY_LENGTH} 个字符")
    return output_format, query, page


def _parse_page_number(raw: str) -> int:
    page = parse_int(raw, minimum=1)
    if page is None:
        raise ValueError("页码必须是正整数")
    return page


def _flatten_catalog(catalog: tuple[CommandCatalogNode, ...]) -> tuple[CommandCatalogNode, ...]:
    return tuple(node for root in catalog for node in root.walk())


def _group_catalog_by_plugin(
    catalog: tuple[CommandCatalogNode, ...],
) -> tuple[tuple[str, tuple[CommandCatalogNode, ...]], ...]:
    """按插件聚合顶层命令；Core 始终放在功能导航最前面。"""

    grouped: dict[str, list[CommandCatalogNode]] = {}
    for root in catalog:
        grouped.setdefault(root.plugin, []).append(root)
    plugin_names = sorted(
        grouped, key=lambda plugin: (plugin.casefold() != "bot_core", plugin.casefold())
    )
    return tuple((plugin, tuple(grouped[plugin])) for plugin in plugin_names)


def _page_slice(
    items: tuple[_PageItem, ...], page: int, page_size: int
) -> tuple[tuple[_PageItem, ...], int]:
    """返回第 ``page`` 页的条目和总页数（至少 1 页）；页码越界抛 ``ValueError``。"""

    total_pages = max(1, math.ceil(len(items) / page_size))
    if page > total_pages:
        raise ValueError(f"页码超出范围，共 {total_pages} 页")
    start = (page - 1) * page_size
    return items[start : start + page_size], total_pages


def _primary_catalog_root(roots: tuple[CommandCatalogNode, ...]) -> CommandCatalogNode:
    """优先选择子命令最完整的规范入口，而不是兼容快捷入口。"""

    return max(enumerate(roots), key=lambda item: (len(item[1].walk()), -item[0]))[1]


def _overview_usage(root: CommandCatalogNode) -> str:
    usage = root.usage.strip()
    if usage:
        return usage.split(maxsplit=1)[0]
    return f"/{root.name}"


def _char_width(char: str) -> int:
    return 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1


def _display_width(value: str) -> int:
    return sum(_char_width(char) for char in value)


def _truncate_display_text(value: str, max_width: int) -> str:
    if _display_width(value) <= max_width:
        return value
    retained: list[str] = []
    width               = 0
    budget              = max(1, max_width - 1)
    for char in value:
        char_width = _char_width(char)
        if width + char_width > budget:
            break
        retained.append(char)
        width += char_width
    return "".join(retained).rstrip() + "…"


def _overview_summary(root: CommandCatalogNode) -> str:
    normalized = re.sub(r"\s+", " ", root.help_text)
    summary = re.split(r"[|；;]", normalized, maxsplit=1)[0].strip().rstrip("。；;")
    if not summary:
        return "查看该插件的命令目录"
    return _truncate_display_text(summary, MAX_PLUGIN_OVERVIEW_SUMMARY_LENGTH)


def _format_plugin_overview_entry(plugin: str, roots: tuple[CommandCatalogNode, ...]) -> str:
    primary    = _primary_catalog_root(roots)
    entrypoint = _overview_usage(primary)
    if plugin == "bot_core":
        preferred  = ("/help", "/plugins", "/reload")
        available  = {_overview_usage(root) for root in roots}
        entrypoint = " · ".join(usage for usage in preferred if usage in available)
    elif len(roots) > 1:
        entrypoint += f"（另有{len(roots) - 1}个入口）"
    node_count = sum(len(root.walk()) for root in roots)
    label      = "bot_core（Core）" if plugin == "bot_core" else plugin
    return "\n".join(
        (f"• {label} · {node_count}个命令", f"  {entrypoint}", f"  {_overview_summary(primary)}")
    )


def _format_plugin_overview(
    groups: tuple[tuple[str, tuple[CommandCatalogNode, ...]], ...],
    *,
    page: int,
    total_pages: int,
    total_plugins: int,
    total_nodes: int,
) -> str:
    lines = [
        f"🧭 XiaoQing 功能导航  {page}/{total_pages}",
        f"{total_plugins} 个插件 · {total_nodes} 个命令",
        "",
    ]
    for plugin, roots in groups:
        lines.extend((_format_plugin_overview_entry(plugin, roots), ""))

    if page > 1:
        lines.append(f"⬅️ 上一页：/help page {page - 1}")
    if page < total_pages:
        lines.append(f"➡️ 下一页：/help page {page + 1}")
    lines.extend(
        ("查看插件：/help pendo", "搜索功能：/help search <关键词>", "JSON 导出：/help json page 1")
    )
    return "\n".join(lines).rstrip()


def _normalized_help_query(query: str) -> str:
    return query.casefold().strip().lstrip("/")


def _find_plugin_roots(
    catalog: tuple[CommandCatalogNode, ...], query: str
) -> tuple[CommandCatalogNode, ...]:
    """只在完整插件名命中时返回其顶层入口。"""

    normalized = _normalized_help_query(query)
    return tuple(root for root in catalog if root.plugin.casefold() == normalized)


def _catalog_exact_terms(node: CommandCatalogNode) -> frozenset[str]:
    path  = tuple(part.casefold() for part in node.path)
    terms = {
        node.code.casefold(),
        " ".join(path),
        "/".join(path),
        node.name.casefold(),
        *(alias.casefold() for alias in node.aliases),
    }
    for alias in node.aliases:
        alias_path = (*path[:-1], alias.casefold())
        terms.add(" ".join(alias_path))
        terms.add("/".join(alias_path))
    return frozenset(terms)


def _find_exact_catalog_nodes(
    catalog: tuple[CommandCatalogNode, ...], query: str
) -> tuple[CommandCatalogNode, ...]:
    normalized = _normalized_help_query(query)
    tokens     = normalized.replace("/", " ").split()
    if not tokens:
        return ()
    for root in catalog:
        if tokens[0] in {root.name.casefold(), *(alias.casefold() for alias in root.aliases)}:
            invocation = resolve_catalog_invocation(root, " ".join(tokens[1:]))
            if not invocation.arguments:
                return (invocation.node,)
    return tuple(
        node for node in _flatten_catalog(catalog) if normalized in _catalog_exact_terms(node)
    )


def _select_catalog_nodes(
    catalog: tuple[CommandCatalogNode, ...], query: str
) -> tuple[CommandCatalogNode, ...]:
    """精确查询优先；命中父节点时返回其完整子树。"""

    nodes      = _flatten_catalog(catalog)
    normalized = _normalized_help_query(query)
    if not normalized:
        return nodes

    if _find_plugin_roots(catalog, query):
        return tuple(node for node in nodes if node.plugin.casefold() == normalized)

    exact_nodes = _find_exact_catalog_nodes(catalog, query)
    if exact_nodes:
        return _deduplicate_catalog_nodes(
            [descendant for node in exact_nodes for descendant in node.walk()]
        )

    matches = []
    for node in nodes:
        searchable = "\n".join(
            (
                node.code,
                node.plugin,
                " ".join(node.path),
                node.name,
                " ".join(node.aliases),
                node.help_text,
                node.usage,
            )
        ).casefold()
        if normalized in searchable:
            matches.append(node)
    return tuple(matches)


def _deduplicate_catalog_nodes(nodes: list[CommandCatalogNode]) -> tuple[CommandCatalogNode, ...]:
    unique: dict[str, CommandCatalogNode] = {}
    for node in nodes:
        unique.setdefault(node.code, node)
    return tuple(unique.values())


def _compact_help_summary(value: str) -> str:
    summary = re.sub(r"\s+", " ", value).strip().rstrip("。；;")
    if not summary:
        return "查看命令详情"
    return _truncate_display_text(summary, MAX_HELP_MENU_SUMMARY_LENGTH)


def _wrap_help_tokens(
    value: str, *, first_prefix: str = "", subsequent_prefix: str = "  "
) -> list[str]:
    """按手机可读宽度在参数边界换行，不拆开命令 token。"""

    tokens = value.split()
    if not tokens:
        return [first_prefix.rstrip()]
    lines: list[str] = []
    current          = first_prefix
    for token in tokens:
        separator = "" if current == first_prefix else " "
        candidate = f"{current}{separator}{token}"
        if current != first_prefix and _display_width(candidate) > HELP_MOBILE_LINE_WIDTH:
            lines.append(current.rstrip())
            current = f"{subsequent_prefix}{token}"
        else:
            current = candidate
    lines.append(current.rstrip())
    return lines


def _help_query_for_node(node: CommandCatalogNode) -> str:
    return " ".join(node.path)


def _format_menu_entries(nodes: tuple[CommandCatalogNode, ...]) -> list[str]:
    lines: list[str] = []
    for index, node in enumerate(nodes):
        marker = "▸" if node.children else "•"
        lines.extend(_wrap_help_tokens(f"/{' '.join(node.path)}", first_prefix=f"{marker} "))
        lines.append(f"  {_compact_help_summary(node.help_text)}")
        if index + 1 < len(nodes):
            lines.append("")
    return lines


def _append_text_page_navigation(
    lines: list[str], *, query: str, page: int, total_pages: int
) -> None:
    if page > 1:
        lines.append(f"⬅️ 上一页：/help {query} page {page - 1}")
    if page < total_pages:
        lines.append(f"➡️ 下一页：/help {query} page {page + 1}")


def _append_menu_footer(
    lines: list[str],
    query: str,
    page: int,
    total_pages: int,
    page_nodes: tuple[CommandCatalogNode, ...],
    *,
    back: str,
) -> None:
    """菜单底部：翻页提示、继续查看的示例和返回入口。"""

    _append_text_page_navigation(lines, query=query, page=page, total_pages=total_pages)
    example = next(
        (node for node in page_nodes if node.children), page_nodes[0] if page_nodes else None
    )
    if example is not None:
        lines.append(f"继续查看：/help {_help_query_for_node(example)}")
    lines.append(back)


def _plugin_menu_nodes(roots: tuple[CommandCatalogNode, ...]) -> tuple[CommandCatalogNode, ...]:
    primary             = _primary_catalog_root(roots)
    compatibility_roots = tuple(root for root in roots if root is not primary)
    if primary.children:
        return (*primary.children, *compatibility_roots)
    return roots


def _format_plugin_menu(roots: tuple[CommandCatalogNode, ...], *, page: int) -> str:
    primary    = _primary_catalog_root(roots)
    menu_nodes = _plugin_menu_nodes(roots)
    if len(roots) == 1 and not primary.children:
        if page != 1:
            raise ValueError("页码超出范围，共 1 页")
        return _format_command_detail(primary)

    page_nodes, total_pages = _page_slice(menu_nodes, page, HELP_TEXT_PAGE_SIZE)
    total_nodes = sum(len(root.walk()) for root in roots)
    lines       = [
        f"📦 {primary.plugin}  {page}/{total_pages}",
        f"{total_nodes} 个命令 · 本层 {len(menu_nodes)} 个入口",
        _overview_usage(primary),
        _overview_summary(primary),
        "",
        *_format_menu_entries(page_nodes),
        "",
    ]
    _append_menu_footer(
        lines, primary.plugin, page, total_pages, page_nodes, back="返回总览：/help"
    )
    return "\n".join(lines).rstrip()


def _format_branch_menu(node: CommandCatalogNode, *, page: int) -> str:
    page_nodes, total_pages = _page_slice(node.children, page, HELP_TEXT_PAGE_SIZE)
    query = _help_query_for_node(node)
    lines = [
        f"📂 /{query}  {page}/{total_pages}",
        f"{len(node.walk())} 个命令 · 本层 {len(node.children)} 个操作",
        _compact_help_summary(node.help_text),
        "",
        *_format_menu_entries(page_nodes),
        "",
    ]
    parent_query = " ".join(node.path[:-1]) or node.plugin
    _append_menu_footer(
        lines, query, page, total_pages, page_nodes, back=f"返回上级：/help {parent_query}"
    )
    return "\n".join(lines).rstrip()


_PERMISSION_LABELS = {"public": "公开", "bot_admin": "Bot 管理员", "group_admin": "群管理员"}
_CONTEXT_LABELS    = {"private": "私聊", "group": "群聊"}


def _format_command_detail(node: CommandCatalogNode) -> str:
    lines = ["📘 命令详情", "", "用法", *_wrap_help_tokens(node.usage), node.help_text]
    if node.aliases:
        lines.extend(("", f"别名：{'、'.join(node.aliases)}"))
    if node.examples:
        lines.extend(("", "正确示例"))
        for example in node.examples:
            lines.extend(_wrap_help_tokens(example, first_prefix="✓ "))
    if node.invalid_examples:
        lines.extend(("", "错误示例"))
        for example in node.invalid_examples:
            lines.extend(_wrap_help_tokens(example, first_prefix="✗ "))
    lines.extend(
        (
            "",
            f"适用：{_PERMISSION_LABELS.get(node.permission, node.permission)} · {'、'.join(_CONTEXT_LABELS.get(value, value) for value in node.contexts)}",
            f"命令码：{node.code}",
        )
    )
    if len(node.path) > 1:
        lines.append(f"返回上级：/help {' '.join(node.path[:-1])}")
    return "\n".join(lines)


def _format_search_results(
    nodes: tuple[CommandCatalogNode, ...],
    *,
    query: str,
    page: int,
    total_pages: int,
    total_nodes: int,
) -> str:
    lines = [
        f"🔎 “{query}”  {page}/{total_pages}",
        f"{total_nodes} 条结果",
        "",
        *_format_menu_entries(nodes),
        "",
    ]
    # 搜索翻页保留显式 search：查询词是 list、page、json 这类帮助语法词时也能继续翻页。
    _append_text_page_navigation(lines, query=f"search {query}", page=page, total_pages=total_pages)
    if nodes:
        lines.append(f"查看详情：/help {_help_query_for_node(nodes[0])}")
    lines.append("返回总览：/help")
    return "\n".join(lines).rstrip()


def _format_catalog_json(
    nodes: tuple[CommandCatalogNode, ...], query: str, page: int, total_pages: int
) -> str:
    records = []
    for node in nodes:
        record                = node.to_dict()
        record["subcommands"] = [child.code for child in node.children]
        records.append(record)
    payload = {
        "query"      : query or None,
        "page"       : page,
        "total_pages": total_pages,
        "commands"   : records,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _handle_plugins(context: PluginContextProtocol) -> list[dict[str, Any]]:
    """列出已加载的插件"""
    plugins = context.list_plugins()
    if not plugins:
        logger.warning(LogEvent("plugins.empty"))
        return segments("❌ 暂无插件")

    header = f"🔌 已加载插件 ({len(plugins)}):\n"
    body   = "\n".join(f"  • {name}" for name in plugins)
    logger.info(LogEvent("plugins.list", count=len(plugins)))
    return segments(header + body)


def _handle_mute(
    args: str, group_id: int | str | None, context: PluginContextProtocol
) -> list[dict[str, Any]]:
    """/闭嘴 [时长]：默认静音 10 分钟，支持 30、30m、1h、1.5h。"""
    # 私聊不支持静音
    if group_id is None:
        logger.info(LogEvent("mute.skip.private"))
        return command_result("❌ 私聊不支持此命令", "error")

    # 只有空参数使用默认值；畸形、非有限或非正数不能静默变成 10 分钟。
    duration_text = args.strip()
    duration: float
    if not duration_text:
        duration = DEFAULT_MUTE_MINUTES
    else:
        parsed_duration = _parse_duration(duration_text)
        if parsed_duration is None or parsed_duration <= 0:
            return command_result("❌ 时长格式错误，请输入有限正数，例如 30m 或 1.5h", "error")
        duration = parsed_duration

    # 限制最大时长
    if duration > MAX_MUTE_MINUTES:
        logger.warning(LogEvent("mute.too_long", minutes=duration, max_minutes=MAX_MUTE_MINUTES))
        return command_result(f"❌ 静音时长过长，最多支持 {MAX_MUTE_MINUTES // 60} 小时", "error")

    # 执行静音
    context.mute_group(group_id, duration)

    time_str = f"{duration / 60:g} 小时" if duration >= 60 else f"{duration:g} 分钟"

    logger.info(LogEvent("mute.set", group_id=group_id, minutes=duration))
    return command_result(f"🤐 好的，我会安静 {time_str}")


def _handle_unmute(
    group_id: int | str | None, context: PluginContextProtocol
) -> list[dict[str, Any]]:
    """/说话：解除当前群的静音。"""
    if group_id is None:
        logger.info(LogEvent("unmute.skip.private"))
        return command_result("❌ 私聊不支持此命令", "error")

    # 检查是否在静音中
    remaining = context.get_mute_remaining(group_id)
    if remaining <= 0:
        logger.info(LogEvent("unmute.not_muted", group_id=group_id))
        return command_result("😊 我本来就没闭嘴啊~")

    # 解除静音
    context.unmute_group(group_id)
    logger.info(LogEvent("unmute.done", group_id=group_id, remaining_minutes=round(remaining, 1)))
    return command_result("😊 好的，我又可以说话啦！")


async def _handle_set_secret(args: str, context: PluginContextProtocol) -> list[dict[str, Any]]:
    """/set_secret <路径> <值>：值能按 JSON 解析时保存为对应类型，否则作为字符串。"""
    parts = args.strip().split(maxsplit=1)
    if len(parts) != 2:
        return command_result(
            "❌ 用法: /set_secret <路径> <值>\n\n"
            "示例:\n"
            "  /set_secret plugins.signin.yingshijufeng.sid YZ123456\n"
            '  /set_secret admin_user_ids ["qq:123456","telegram:789012"]\n\n'
            "💡 提示: 使用 /get_secret 查看现有配置路径",
            "error",
        )

    path, value = parts

    try:
        # 验证路径格式
        if _SECRET_PATH_PATTERN.fullmatch(path) is None:
            return command_result("❌ 路径格式错误，请使用 . 分隔，如: plugins.signin.sid", "error")

        # 尝试解析为 JSON（支持设置数字、布尔值等）
        try:
            parsed_value = json.loads(value, parse_constant=_reject_json_constant)
        except ValueError:
            # 如果不是有效 JSON，就作为字符串处理
            parsed_value = value

        capability = context.capabilities.secret_admin
        if capability is None:
            logger.warning(LogEvent("secret.set.denied"))
            return command_result("❌ 只有 Bot 全局管理员可在私聊中管理密钥", "error")

        await run_sync(capability.set, path, parsed_value)

        masked_value = mask_secret(parsed_value)
        logger.info(LogEvent("secret.set.done", config_name=path))
        return command_result(f"✅ 已更新 {path}\n新值: {masked_value}")
    except KeyError:
        # 路径不存在。没对上任何配置项的路径是未经核对的输入（可能是贴错位置的密钥），不进日志。
        logger.warning(LogEvent("secret.set.missing"))
        return command_result(
            "❌ 配置路径不存在\n\n💡 提示: 使用 /get_secret 查看现有配置路径", "error"
        )
    except ValueError:
        # 路径类型错误；理由同上，路径不进日志。
        logger.warning(LogEvent("secret.set.type_error"))
        return command_result("❌ 配置路径或值格式错误", "error")
    except PermissionError:
        logger.warning(LogEvent("secret.set.unauthorized"))
        return command_result("❌ 只有 Bot 全局管理员可在私聊中管理密钥", "error")


def _handle_get_secret(args: str, context: PluginContextProtocol) -> list[dict[str, Any]]:
    """/get_secret <路径>：目录只列键名，叶子值打码后显示。"""
    path = args.strip()
    if not path:
        return segments(
            "❌ 用法: /get_secret <路径>\n\n"
            "示例:\n"
            "  /get_secret plugins.signin.yingshijufeng.sid\n"
            "  /get_secret admin_user_ids\n\n"
            "💡 提示: 使用 /get_secret plugins 查看插件配置列表"
        )

    try:
        if _SECRET_PATH_PATTERN.fullmatch(path) is None:
            return segments("❌ 路径格式错误，请使用 . 分隔，如: plugins.signin.sid")

        capability = context.capabilities.secret_admin
        if capability is None:
            logger.warning(LogEvent("secret.get.denied"))
            return segments("❌ 只有 Bot 全局管理员可在私聊中管理密钥")

        current = capability.get(path)

        if isinstance(current, dict):
            keys_list = [str(key) for key in current]
            hidden    = len(keys_list) - MAX_DISPLAYED_SECRET_KEYS
            suffix    = f", ... 还有 {hidden} 个" if hidden > 0 else ""
            logger.info(LogEvent("secret.get.dir", config_name=path, keys=len(keys_list)))
            return segments(
                f"🔑 {path} 包含以下键:\n  {', '.join(keys_list[:MAX_DISPLAYED_SECRET_KEYS])}{suffix}"
            )

        logger.info(LogEvent("secret.get.value", config_name=path))
        return segments(f"🔑 {path} = {mask_secret(current)}")
    except KeyError:
        logger.info(LogEvent("secret.get.missing"))
        return segments(f"❌ 路径 {path} 不存在")
    except PermissionError:
        logger.warning(LogEvent("secret.get.unauthorized"))
        return segments("❌ 只有 Bot 全局管理员可在私聊中管理密钥")


async def _handle_metrics(context: PluginContextProtocol) -> list[dict[str, Any]]:
    """/metrics：全局调用统计与最慢的 5 个插件。"""
    metrics = context.metrics
    if metrics is None:
        logger.warning(LogEvent("metrics.disabled"))
        return segments("❌ Metrics 未启用")

    summary = await metrics.get_summary()
    if not isinstance(summary, Mapping) or not summary:
        logger.warning(LogEvent("metrics.unavailable"))
        return segments("❌ 无法获取 Metrics 数据")

    raw_global_stats = summary.get("global", {})
    global_stats     = raw_global_stats if isinstance(raw_global_stats, Mapping) else {}
    uptime_seconds   = _metric_number(summary, "uptime_seconds")
    total_calls      = _metric_number(global_stats, "total_calls")
    success_rate = _metric_number(global_stats, "success_rate", maximum=1.0)
    avg_time   = _metric_number(global_stats, "avg_time")
    slow_calls = _metric_number(global_stats, "slow_calls")
    errors     = _metric_number(global_stats, "errors")
    lines      = [
        "📈 运行指标",
        METRICS_SEPARATOR,
        f"⏱️ 运行时间: {_format_metric(uptime_seconds, '.0f', 's')}",
        f"📦 总调用: {_format_metric(total_calls, '.0f')}",
        ("✅ 成功率: n/a" if success_rate is None else f"✅ 成功率: {success_rate * 100:.1f}%"),
        f"⏳ 平均耗时: {_format_metric(avg_time, '.3f', 's')}",
        f"🐢 慢调用: {_format_metric(slow_calls, '.0f')}",
        f"❌ 错误: {_format_metric(errors, '.0f')}",
    ]

    top_slow = summary.get("top_slow_plugins", [])
    if isinstance(top_slow, list) and top_slow:
        slow_lines = []
        for item in top_slow[:5]:  # 限制显示5个
            if not isinstance(item, Mapping):
                continue
            raw_name    = item.get("plugin")
            plugin_name = (
                " ".join(raw_name.split())[:64]
                if isinstance(raw_name, str) and raw_name.strip()
                else "-"
            )
            plugin_avg_time = _metric_number(item, "avg_time")
            slow_lines.append(f"  • {plugin_name}: {_format_metric(plugin_avg_time, '.3f', 's')}")
        if slow_lines:
            lines.extend((METRICS_SEPARATOR, "⚠️ 最慢插件:", *slow_lines))

    logger.info(LogEvent("metrics.shown"))
    return segments("\n".join(lines))


def _parse_duration(text: str) -> float | None:
    """解析时长为分钟：10、30m -> 分钟，1h、1.5h -> 小时；畸形或非有限值返回 None。"""
    match = _DURATION_PATTERN.fullmatch(text.strip())
    if match is None:
        return None

    value = float(match.group("value"))
    if not math.isfinite(value):
        return None
    unit = (match.group("unit") or "").casefold()
    return value * 60 if unit in {"h", "小时"} else value
