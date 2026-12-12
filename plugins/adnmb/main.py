"""A 岛公开浏览与个人匿名订阅命令。"""

import logging
import time
import uuid as uuidlib
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from core.sdk.address import channel_name, scoped_owner
from core.sdk.args import FLAG_VALUE, ParsedArgs, parse, parse_int
from core.sdk.delivery import command_result
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import (
    PluginContextProtocol,
    Segments,
    gather_bounded,
    image,
    segments,
    text,
)
from core.sdk.router import CommandInvocation, resolve_context_command_invocation
from core.shared.log import LogEvent

from .adapi import AdnmbClient, Post

log = logging.getLogger(__name__)

MAX_CACHED_CLIENTS      = 128
CLIENT_IDLE_TTL_SECONDS = 60 * 60


@dataclass
class _ClientEntry:
    client   : AdnmbClient
    last_used: float


def _prune_clients(registry: OrderedDict[str, _ClientEntry], now: float) -> None:
    """关闭闲置超时的客户端，并把缓存数量限制在 MAX_CACHED_CLIENTS 以内。"""

    expired = [
        key for key, entry in registry.items() if now - entry.last_used >= CLIENT_IDLE_TTL_SECONDS
    ]
    for key in expired:
        entry = registry.pop(key)
        entry.client.close()

    while len(registry) > MAX_CACHED_CLIENTS:
        _key, entry = registry.popitem(last=False)
        entry.client.close()


def _get_client(
    context: PluginContextProtocol, cache_dir: Path, user_id: str | None = None
) -> AdnmbClient:
    runtime_state                            = context.state.setdefault("adnmb_runtime", {})
    owner_key                                = str(user_id or "")
    cache_key                                = f"client:{owner_key}" if owner_key else "client"
    registry: OrderedDict[str, _ClientEntry] = runtime_state.setdefault("clients", OrderedDict())
    now                                      = time.monotonic()
    _prune_clients(registry, now)
    cached_entry    = registry.get(cache_key)
    plugin_cfg      = context.get_settings_snapshot().plugin_secrets("adnmb")
    configured_uuid = str(plugin_cfg.get("uuid", "") or "")
    # 订阅 UUID 按用户派生，互不可见；未配置时以缓存目录作为种子
    seed = configured_uuid or str(cache_dir.resolve())
    if owner_key:
        effective_uuid = str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, f"{seed}:{owner_key}"))
    else:
        effective_uuid = configured_uuid or str(uuidlib.uuid5(uuidlib.NAMESPACE_URL, seed))
    if cached_entry is not None:
        cached_client = cached_entry.client
        if (
            cached_client.session is context.http_session
            and cached_client.cache_dir == cache_dir
            and cached_client.uuid == effective_uuid
            and not cached_client.closed
        ):
            cached_entry.last_used = now
            registry.move_to_end(cache_key)
            return cached_client
        registry.pop(cache_key, None)
        cached_client.close()

    client = AdnmbClient(context.http_session, cache_dir, uuid=effective_uuid)
    registry[cache_key] = _ClientEntry(client=client, last_used=now)
    registry.move_to_end(cache_key)
    _prune_clients(registry, now)
    return client


# ============================================================
# 插件生命周期
# ============================================================


async def shutdown(context: PluginContextProtocol) -> None:
    """释放本次插件加载持有的客户端缓存。"""
    runtime_state = context.state.pop("adnmb_runtime", {})
    for entry in runtime_state.get("clients", {}).values():
        entry.client.close()


# ============================================================
# 消息格式化
# ============================================================


async def format_posts(posts: list[Post], client: AdnmbClient) -> Segments:
    """最多同时下载三张图，并按帖子原顺序发送文字和图片。"""
    if not posts:
        return segments("暂无内容")

    async def download(post: Post) -> Path | None:
        return await client.download_image(post.img) if post.img else None

    paths = await gather_bounded((download(post) for post in posts), limit=3)
    result: Segments = []
    for post, path in zip(posts, paths, strict=True):
        if result:
            result.append(text("\n\n"))
        result.append(text(post.format_text()))
        if path:
            result.append(image(str(path)))
    return result


# ============================================================
# 命令处理
# ============================================================


_VALUE_OPTION_SPECS = (
    (("m", "showforum"), "m", "请指定板块名称，如: /adnmb -m 综合版1"),
    (("c", "chuan"), "c", "请指定串号，如: /adnmb -c 12345678"),
    (("r", "ref"), "r", "请指定回复号，如: /adnmb -r 12345678"),
    (("p", "page"), "p", "请指定页码，如: /adnmb -t -p 2"),
)
_ACTIVE_OPTION_GROUPS = {
    "t": ("t", "timeline"),
    "f": ("f", "forumlist"),
    "m": ("m", "showforum"),
    "c": ("c", "chuan"),
    "r": ("r", "ref"),
}
_ACTIVE_OPTIONS = frozenset(name for aliases in _ACTIVE_OPTION_GROUPS.values() for name in aliases)
_HELP_OPTIONS   = frozenset({"h", "help", "l", "list"})
_PAGE_OPTIONS   = frozenset({"p", "page"})
# 登录、回复等用户功能已禁用，只返回提示
_DISABLED_OPTION_MESSAGES = (
    (("v", "verify"), "⚠️ 验证码功能已禁用"),
    (("i", "login"), "⚠️ 登录功能已禁用"),
    (("k", "cookie"), "⚠️ 饼干列表功能已禁用"),
    (("w", "switchcookie"), "⚠️ 切换饼干功能已禁用"),
    (("y", "reply"), "⚠️ 回复功能已禁用"),
    (("o", "logout"), "⚠️ 退出登录功能已禁用"),
)
_DISABLED_OPTIONS   = frozenset(name for names, _ in _DISABLED_OPTION_MESSAGES for name in names)
_PAGE_ACTIONS       = frozenset({"t", "m", "c"})
_NUMERIC_ID_ACTIONS = frozenset({"c", "r"})
# feed 下的三个子命令及其用法；Core 停在 feed 上时回复全部三行
_FEED_USAGES = {
    "list": "/adnmb feed list [-p 页码]",
    "add" : "/adnmb feed add <串号>",
    "del" : "/adnmb feed del <串号>",
}


def _read_value_options(parsed: ParsedArgs) -> tuple[dict[str, str], str | None]:
    """读取必须带值的选项，并识别通用解析器产生的无值标记。"""
    values: dict[str, str] = {}
    for names, canonical_name, missing_message in _VALUE_OPTION_SPECS:
        present_values = [parsed.opt(name).strip() for name in names if parsed.has(name)]
        if not present_values:
            continue
        if len(present_values) > 1:
            return {}, f"同一选项不能同时使用短名称和长名称: -{names[0]}/--{names[1]}"
        # core.sdk.args 为无值选项写入 FLAG_VALUE；该值不能进入业务 API。
        value = next((item for item in present_values if item and item != FLAG_VALUE), "")
        if not value:
            return {}, missing_message
        values[canonical_name] = value
    return values, None


def _has_any_option(parsed: ParsedArgs, names: Iterable[str]) -> bool:
    return any(parsed.has(name) for name in names)


def _selected_action(parsed: ParsedArgs) -> tuple[str | None, str | None]:
    """返回唯一操作；重复别名或并列操作都作为语法错误处理。"""

    selected: list[str] = []
    for canonical, aliases in _ACTIVE_OPTION_GROUPS.items():
        present = [alias for alias in aliases if parsed.has(alias)]
        if len(present) > 1:
            return None, f"同一操作不能同时使用 -{aliases[0]} 和 --{aliases[1]}"
        if present:
            selected.append(canonical)
    if len(selected) > 1:
        return None, "一次只能执行一种 A 岛操作"
    return (selected[0] if selected else None), None


def _request_error(parsed: ParsedArgs) -> tuple[str | None, str | None]:
    """验证通用选项组合，并阻止多余参数在业务分支中被静默忽略。"""

    known_options = _ACTIVE_OPTIONS | _HELP_OPTIONS | _DISABLED_OPTIONS | _PAGE_OPTIONS
    unknown       = sorted(set(parsed.options) - known_options)
    if unknown:
        return None, f"未知选项: {'-' if len(unknown[0]) == 1 else '--'}{unknown[0]}"
    if parsed.tokens:
        if len(parsed.tokens) == 1 and parsed.first.casefold() in {"help", "帮助"}:
            if parsed.options:
                return None, "帮助命令不接受其他选项"
            return "help", None
        return None, f"未知位置参数: {parsed.first}"

    action, action_error = _selected_action(parsed)
    if action_error:
        return None, action_error

    help_options = [name for name in _HELP_OPTIONS if parsed.has(name)]
    if help_options:
        if len(help_options) > 1 or len(parsed.options) > 1:
            return None, "帮助命令不接受其他选项"
        if parsed.opt(help_options[0]) != FLAG_VALUE:
            return None, "帮助选项不接受参数"
        return "help", None

    page_options = [name for name in _PAGE_OPTIONS if parsed.has(name)]
    if page_options and all(parsed.opt(name) == FLAG_VALUE for name in page_options):
        return None, "请指定页码，如: /adnmb -t -p 2"

    if action in {"t", "f"}:
        aliases        = _ACTIVE_OPTION_GROUPS[action]
        selected_alias = next(alias for alias in aliases if parsed.has(alias))
        if parsed.opt(selected_alias) != FLAG_VALUE:
            return None, f"-{aliases[0]}/--{aliases[1]} 不接受参数"

    has_page = _has_any_option(parsed, _PAGE_OPTIONS)
    if has_page and action not in _PAGE_ACTIONS:
        return None, "-p/--page 只能配合时间线、板块或串使用"
    if action is None and not _has_any_option(parsed, _DISABLED_OPTIONS):
        return ("help", None) if not parsed.options else (None, "请指定一个 A 岛操作")
    return action, None


def _event_client(context: PluginContextProtocol, user_id: int | str | None) -> AdnmbClient:
    """取发消息的人的客户端；参数校验通过后才调用，图片缓存目录在这时创建。"""

    cache_dir = Path(context.data_dir) / "images"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return _get_client(context, cache_dir, user_id=str(user_id) if user_id is not None else None)


async def _handle_feed(
    invocation: CommandInvocation, user_id: int | str | None, context: PluginContextProtocol
) -> Segments:
    """执行 Core 解析到的订阅子命令；``parse`` 只用于子命令之后的串号和页码。"""

    action = invocation.node.name if len(invocation.chain) > 2 else ""
    if action not in _FEED_USAGES:
        return command_result("用法:\n" + "\n".join(_FEED_USAGES.values()), "error")
    if user_id is None:
        return command_result("无法识别当前用户，不能访问个人订阅", "error")
    parsed = parse(invocation.arguments)

    if action == "list":
        if parsed.tokens or set(parsed.options) - _PAGE_OPTIONS:
            return command_result(f"❌ 用法: {_FEED_USAGES[action]}", "error")
        option_values, value_error = _read_value_options(parsed)
        if value_error:
            return command_result(value_error, "error")
        page = parse_int(option_values.get("p", "1"), minimum=1)
        if page is None:
            return segments("页码必须是正整数，如: /adnmb feed list -p 2")
        client = _event_client(context, user_id)
        posts  = await client.get_feed(page)
        if not posts:
            return segments("暂无订阅或订阅列表为空")
        return await format_posts(posts[:10], client)

    # add 和 del 只接受一个串号
    if not parsed:
        target = "订阅" if action == "add" else "取消订阅"
        return command_result(f"请指定要{target}的串号，如: /adnmb feed {action} 12345678", "error")
    thread_id = parsed.first
    if (
        parsed.options
        or len(parsed) != 1
        or len(thread_id) > 20
        or parse_int(thread_id, minimum=1) is None
    ):
        return command_result(
            f"❌ 只接受一个串号，串号是正整数\n用法: {_FEED_USAGES[action]}", "error"
        )
    client = _event_client(context, user_id)
    if action == "add":
        return command_result(f"订阅结果: {await client.add_feed(thread_id)}", "unknown")
    return command_result(f"取消订阅结果: {await client.del_feed(thread_id)}", "unknown")


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """命令处理入口：订阅交给 Core 解析到的 feed 子命令，其余参数都是根命令的浏览选项。"""
    # 根命令下只有 feed 一组子命令。Core 停在根命令时（包括引号或 -- 包着的 feed）只浏览，
    # 浏览的选项顺序随意，不会改动订阅。
    owner = scoped_owner(channel_name(), request.user_id) if request.user_id is not None else None
    invocation = resolve_context_command_invocation(context, "adnmb.adnmb", request.args)
    if invocation is not None and len(invocation.chain) > 1:
        return await _handle_feed(invocation, owner, context)

    parsed = parse(request.args)

    selected_action, request_error = _request_error(parsed)
    if request_error:
        return segments(f"❌ {request_error}\n使用 /adnmb -h 查看用法")

    option_values, value_error = _read_value_options(parsed)
    if value_error:
        return segments(value_error)

    page = parse_int(option_values["p"], minimum=1) if "p" in option_values else 1
    if page is None:
        return segments("页码必须是正整数，如: /adnmb -t -p 2")

    # 帮助和已经禁用的用户功能不需要创建缓存目录或 API 客户端。
    if selected_action == "help":
        return segments(_HELP_TEXT)
    for option_names, message in _DISABLED_OPTION_MESSAGES:
        if _has_any_option(parsed, option_names):
            return segments(message)

    if selected_action in _NUMERIC_ID_ACTIONS:
        identifier = option_values[selected_action]
        if len(identifier) > 20 or parse_int(identifier, minimum=1) is None:
            return segments("编号必须是正整数")

    client = _event_client(context, owner)

    # 时间线
    if selected_action == "t":
        threads = await client.get_timeline(page)
        log.info(LogEvent("timeline.fetched", page=page, thread_count=len(threads)))
        return await format_posts([thread.main_post for thread in threads[:10]], client)

    # 板块列表
    if selected_action == "f":
        forum_list = await client.get_forum_list()
        lines      = [
            "A岛板块列表",
            "=" * 20,
            *(f"  {name} (ID: {fid})" for name, fid in forum_list.items()),
        ]
        return segments("\n".join(lines))

    # 板块内容
    if selected_action == "m":
        forum_name = option_values["m"]
        threads    = await client.get_forum(forum_name, page)
        log.info(LogEvent("forum.fetched", query=forum_name, page=page, thread_count=len(threads)))
        if not threads:
            return segments("该板块不存在或暂无内容")
        return await format_posts([thread.main_post for thread in threads[:10]], client)

    # 串内容
    if selected_action == "c":
        thread_id = option_values["c"]
        thread    = await client.get_thread(thread_id, page)
        log.info(
            LogEvent(
                "thread.fetched",
                thread_id   = thread_id,
                page        = page,
                found       = bool(thread),
                reply_count = len(thread.replies) if thread else None,
            )
        )
        if not thread:
            return segments("该串不存在")
        return await format_posts([thread.main_post, *thread.replies], client)

    # 单条回复
    if selected_action == "r":
        ref_id = option_values["r"]
        post   = await client.get_ref(ref_id)
        if not post:
            return segments("该回复不存在")
        return await format_posts([post], client)

    return segments(_HELP_TEXT)


_HELP_TEXT = """A岛匿名版 (adnmb) v2.0.0
══════════════════════════

📖 浏览功能:
  -t, --timeline      查看时间线
  -f, --forumlist     查看板块列表
  -m, --showforum     查看板块内容
  -c, --chuan         查看串内容
  -r, --ref           查看单条回复

📌 订阅功能:
  feed list [-p 页码]  查看订阅列表
  feed add <串号>      添加订阅
  feed del <串号>      删除订阅

⚙️ 通用选项:
  -p, --page          指定页码 (默认 1)，仅配合 -t/-m/-c 和 feed list
  -h, --help          显示帮助

📝 使用示例:
  /adnmb -t                 查看时间线第一页
  /adnmb -t -p 2            查看时间线第二页
  /adnmb -f                 查看所有板块
  /adnmb -m 综合版1         查看综合版1
  /adnmb -c 12345678        查看指定串
  /adnmb feed add 12345678  订阅指定串

⚠️ 用户功能 (登录/回复等) 已禁用"""
