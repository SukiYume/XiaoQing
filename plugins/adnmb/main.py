"""
A岛匿名版插件 (adnmb)

功能：
- 查看时间线
- 浏览板块列表和板块内容
- 查看串和回复
- 订阅管理（添加/删除/查看）

用法：
  /adnmb -h               查看帮助
  /adnmb -t               查看时间线
  /adnmb -f               查看板块列表
  /adnmb -m <板块名>       查看板块内容
  /adnmb -c <串号>         查看串内容
  /adnmb -r <回复号>       查看单条回复
  /adnmb -p <页码>         指定页码（配合 -t、-m、-c 和 feed list）
  /adnmb feed list        查看订阅
  /adnmb feed add <串号>   添加订阅
  /adnmb feed del <串号>   删除订阅

根命令的选项只浏览；订阅的查看、添加和删除各是 Core 解析到的 feed 子命令，处理器按解析结果分发。
注意：用户登录/回复功能已禁用，仅保留浏览功能。
"""

import logging
import time
import uuid as uuidlib
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from core.args import FLAG_VALUE, ParsedArgs, parse, parse_int
from core.log import LogEvent
from core.plugin_base import (
    PluginContextProtocol,
    Segments,
    ensure_dir,
    gather_bounded,
    image,
    segments,
    text,
)
from core.public_errors import public_error_response
from core.router import CommandInvocation, resolve_context_command_invocation

from .adapi import AdnmbClient, Post, Thread

log = logging.getLogger(__name__)

MAX_CACHED_CLIENTS      = 128
CLIENT_IDLE_TTL_SECONDS = 60 * 60


@dataclass
class _ClientEntry:
    client   : AdnmbClient
    last_used: float


def _get_plugin_runtime_state(
    context: PluginContextProtocol | None,
    *,
    create: bool = True,
) -> dict[str, Any]:
    """取得当前插件代际的缓存根；不把客户端状态泄漏到全局模块。"""

    state = getattr(context, "state", None)
    if isinstance(state, dict):
        runtime_state = state.get("adnmb_runtime")
        if isinstance(runtime_state, dict):
            return cast(dict[str, Any], runtime_state)
        if create:
            created: dict[str, Any] = {}
            state["adnmb_runtime"]  = created
            return created
    return {}


def _close_client(client: object) -> None:
    """Release plugin-owned state without closing the shared HTTP session."""
    close = getattr(client, "close", None)
    if callable(close):
        close()


def _client_registry(runtime_state: dict[str, Any]) -> OrderedDict[str, _ClientEntry]:
    """按最近使用排序的客户端缓存，键为 ``client:<user_id>``。"""

    raw_registry = runtime_state.get("clients")
    if isinstance(raw_registry, OrderedDict):
        return cast(OrderedDict[str, _ClientEntry], raw_registry)

    registry: OrderedDict[str, _ClientEntry] = OrderedDict()
    runtime_state["clients"]                 = registry
    return registry


def _prune_clients(registry: OrderedDict[str, _ClientEntry], now: float) -> None:
    """关闭闲置超时的客户端，并把缓存数量限制在 MAX_CACHED_CLIENTS 以内。"""

    expired = [
        key for key, entry in registry.items() if now - entry.last_used >= CLIENT_IDLE_TTL_SECONDS
    ]
    for key in expired:
        entry = registry.pop(key)
        _close_client(entry.client)

    while len(registry) > MAX_CACHED_CLIENTS:
        _key, entry = registry.popitem(last=False)
        _close_client(entry.client)


def _get_client(
    context: PluginContextProtocol,
    cache_dir: Path,
    user_id: str | None = None,
) -> AdnmbClient:
    runtime_state = _get_plugin_runtime_state(context)
    owner_key     = str(user_id or getattr(context, "current_user_id", "") or "")
    cache_key     = f"client:{owner_key}" if owner_key else "client"
    registry      = _client_registry(runtime_state)
    now           = time.monotonic()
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
    if isinstance(cached_entry, _ClientEntry) and isinstance(cached_entry.client, AdnmbClient):
        cached_client = cached_entry.client
        if (
            cached_client.session is context.http_session
            and cached_client.cache_dir == cache_dir
            and cached_client.uuid == effective_uuid
            and not getattr(cached_client, "closed", False)
        ):
            cached_entry.last_used = now
            registry.move_to_end(cache_key)
            return cached_client
        registry.pop(cache_key, None)
        _close_client(cached_client)

    client = AdnmbClient(context.http_session, cache_dir, uuid=effective_uuid)
    registry[cache_key] = _ClientEntry(client=client, last_used=now)
    registry.move_to_end(cache_key)
    _prune_clients(registry, now)
    return client


# ============================================================
# 插件生命周期
# ============================================================


async def shutdown(context: PluginContextProtocol | None = None) -> None:
    """Release all cached client wrappers during plugin shutdown/reload."""
    runtime_state = _get_plugin_runtime_state(context, create=False)
    registry = runtime_state.get("clients")
    if isinstance(registry, OrderedDict):
        for entry in tuple(registry.values()):
            if isinstance(entry, _ClientEntry):
                _close_client(entry.client)
        registry.clear()
    runtime_state.clear()
    if context is not None and isinstance(getattr(context, "state", None), dict):
        context.state.pop("adnmb_runtime", None)


# ============================================================
# 消息格式化
# ============================================================


async def format_posts(
    posts: list[Post],
    client: AdnmbClient,
    max_items: int        = 10,
    download_images: bool = True,
) -> Segments:
    """将帖子格式化为消息段；图片最多 3 个并发下载，按帖子顺序组装。"""
    if not posts:
        return segments("暂无内容")

    selected_posts                 = posts[:max_items]
    image_paths: list[Path | None] = [None] * len(selected_posts)

    async def download_image(index: int, post: object) -> None:
        image_path = getattr(post, "img", "")
        if not download_images or not image_path:
            return
        image_paths[index] = await client.download_image(image_path)

    await gather_bounded(
        (download_image(index, post) for index, post in enumerate(selected_posts)),
        limit=3,
    )

    result: Segments = []
    for index, (post, img_path) in enumerate(zip(selected_posts, image_paths, strict=True)):
        result.append(text(post.format_text()))
        if img_path:
            result.append(image(str(img_path)))
        if index + 1 < len(selected_posts):
            result.append(text("\n\n"))

    return result


async def format_threads(
    threads: list[Thread],
    client: AdnmbClient,
    max_items: int                 = 10,
    show_replies: bool             = True,
    replies_per_thread: int | None = 3,
) -> Segments:
    """将串及其回复展开为帖子后格式化；replies_per_thread 为 None 时显示本页全部回复。"""
    if not threads:
        return segments("暂无内容")

    all_posts: list[Post] = []
    for thread in threads[:max_items]:
        all_posts.append(thread.main_post)
        if show_replies:
            # 列表预览每串只看前几条；串详情要显示本页全部回复，否则 -p 翻页永远看不到其余回复。
            replies = (
                thread.replies
                if replies_per_thread is None
                else thread.replies[:replies_per_thread]
            )
            all_posts.extend(replies)

    return await format_posts(all_posts, client, max_items=len(all_posts))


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
        # core.args 为无值选项写入 FLAG_VALUE；该值不能进入业务 API。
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


def _event_client(context: PluginContextProtocol, event: dict[str, Any]) -> AdnmbClient:
    """取发消息的人的客户端；参数校验通过后才调用，图片缓存目录在这时创建。"""

    cache_dir = Path(context.data_dir) / "images"
    ensure_dir(cache_dir)
    return _get_client(context, cache_dir, user_id=str(event.get("user_id", "") or ""))


async def _handle_feed(
    invocation: CommandInvocation,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> Segments:
    """执行 Core 解析到的订阅子命令；``parse`` 只用于子命令之后的串号和页码。"""

    action = invocation.node.name if len(invocation.chain) > 2 else ""
    if action not in _FEED_USAGES:
        return segments("用法:\n" + "\n".join(_FEED_USAGES.values()))
    parsed = parse(invocation.arguments)

    if action == "list":
        if parsed.tokens or set(parsed.options) - _PAGE_OPTIONS:
            return segments(f"❌ 用法: {_FEED_USAGES[action]}")
        option_values, value_error = _read_value_options(parsed)
        if value_error:
            return segments(value_error)
        page = parse_int(option_values.get("p", "1"), minimum=1)
        if page is None:
            return segments("页码必须是正整数，如: /adnmb feed list -p 2")
        client = _event_client(context, event)
        posts  = await client.get_feed(page)
        if not posts:
            return segments("暂无订阅或订阅列表为空")
        return await format_posts(posts, client)

    # add 和 del 只接受一个串号
    if not parsed:
        target = "订阅" if action == "add" else "取消订阅"
        return segments(f"请指定要{target}的串号，如: /adnmb feed {action} 12345678")
    thread_id = parsed.first
    if (
        parsed.options
        or len(parsed) != 1
        or len(thread_id) > 20
        or parse_int(thread_id, minimum=1) is None
    ):
        return segments(f"❌ 只接受一个串号，串号是正整数\n用法: {_FEED_USAGES[action]}")
    client = _event_client(context, event)
    if action == "add":
        return segments(f"订阅结果: {await client.add_feed(thread_id)}")
    return segments(f"取消订阅结果: {await client.del_feed(thread_id)}")


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> Segments:
    """命令处理入口：订阅交给 Core 解析到的 feed 子命令，其余参数都是根命令的浏览选项。"""
    try:
        # 根命令下只有 feed 一组子命令。Core 停在根命令时（包括引号或 -- 包着的 feed）只浏览，
        # 浏览的选项顺序随意，不会改动订阅。
        invocation = resolve_context_command_invocation(context, "adnmb.adnmb", args)
        if invocation is not None and len(invocation.chain) > 1:
            return await _handle_feed(invocation, event, context)

        parsed = parse(args)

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

        client = _event_client(context, event)

        # 时间线
        if selected_action == "t":
            threads = await client.get_timeline(page)
            log.info(LogEvent("timeline.fetched", page=page, thread_count=len(threads)))
            return await format_threads(threads, client, show_replies=False)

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
            log.info(
                LogEvent("forum.fetched", query=forum_name, page=page, thread_count=len(threads))
            )
            if not threads:
                return segments("该板块不存在或暂无内容")
            return await format_threads(threads, client, show_replies=False)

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
            return await format_threads(
                [thread], client, show_replies=True, replies_per_thread=None
            )

        # 单条回复
        if selected_action == "r":
            ref_id = option_values["r"]
            post   = await client.get_ref(ref_id)
            if not post:
                return segments("该回复不存在")
            return await format_posts([post], client)

        return segments(_HELP_TEXT)

    except Exception as exc:
        return public_error_response(context, exc, component="adnmb.handle")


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
