"""拟人智能对话插件的生命周期、命令路由、Core 观察入口、忘掉一个范围、给 ``/companion status`` 的节律、
账本开关和高优素材的通知，以及定时任务交出的消息由 Core 按名字调用的发前确认（``confirm_delivery``）和结算
（``settle_delivery``）。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from core.sdk.delivery import ScheduledDelivery, command_result
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY, OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.sdk.public_errors import log_public_error
from core.sdk.router import (
    CommandCatalogNode,
    format_command_catalog,
    get_context_command_root,
    resolve_context_command_invocation,
)
from core.shared.log import LogEvent

from .channel_admin import handle_channel
from .chat_event import COMMAND_FORCED_EVENT_KEY
from .chat_history import read_history  # noqa: F401 - agent 经 chat.history 服务调用
from .chat_runtime import (
    ai_route_context,
    chat_lock,
    configured_bot_name,
    llm_call_config,
    load_runtime,
)
from .commands import (
    handle_config,
    handle_expression,
    handle_internal,
    handle_jargon,
    handle_memory,
    handle_provider,
    reset_chat_session,
)
from .handlers import (
    call_bot_name_only,  # noqa: F401 - Core 在只喊名字、只 @ 时调用
    handle_smalltalk,
    observe_message,  # noqa: F401 - Core 按名称调用观察入口
    observe_outgoing_action,  # noqa: F401
)
from .life import proactive
from .life.daily_life import ensure_today
from .life.online import probe_online_life, sync_life_memes
from .life.proactive_private import consider_private
from .life.watch_requests import report_watched, run_followups, waiting_for
from .media.loading import run_media_blocking
from .memory.client import outbox_for
from .memory.client import sync_all as sync_memory
from .runtime_state import bound_state
from .runtime_state import get_state as _state

log = logging.getLogger(__name__)
confirm_delivery = partial(proactive.confirm_delivery, waiting_for=waiting_for)
settle_delivery = partial(proactive.settle_delivery, report_watched=report_watched)

CommandHandler = Callable[[str, dict[str, Any], Any], Awaitable[Segments]]


_COMMAND_ROOT = "xiaoqing_chat.xc"

# 子命令只在这里绑定业务处理器；名称、别名、权限和帮助以 manifest 目录为准，
# 目录暂不可用时才按这里的键认子命令。
_HANDLERS: dict[str, CommandHandler] = {
    "reset"     : lambda rest, ev, ctx: handle_internal("重置", rest, ev, ctx),
    "stats"     : lambda rest, ev, ctx: handle_internal("统计", rest, ev, ctx),
    "brain"     : lambda rest, ev, ctx: handle_internal("深度对话", rest, ev, ctx),
    "config"    : handle_config,
    "memory"    : handle_memory,
    "expression": handle_expression,
    "jargon"    : handle_jargon,
    "model"     : handle_provider,
}


def _catalog_root(context: Any) -> CommandCatalogNode | None:
    """优先复用 Dispatcher 注入的快照，直接调用时再查同一 Core 目录。"""

    return get_context_command_root(context, _COMMAND_ROOT)


def _help_text(context: Any) -> str:
    root  = _catalog_root(context)
    title = f"💬 {configured_bot_name(context)}智能对话"
    if root is None:
        return f"{title}\n\n完整命令目录暂不可用，请使用 /help xiaoqing_chat"
    return format_command_catalog(root, title=f"{title} · 完整命令目录")


async def init(context: PluginContextProtocol) -> None:
    state = bound_state(context)
    state.start_accepting_background_tasks()
    await run_media_blocking(state.media_store.load)
    log.info(LogEvent("plugin.init.done"))


def _route_subcommand(args: str, raw_args: str, context) -> tuple[str, str] | str:
    """解析 ``(子命令, 剩余参数)``；子命令为空表示当作聊天内容，参数错误时返回提示文本。"""
    raw_parts = raw_args.split(maxsplit=1)
    catalog_root = _catalog_root(context)
    first_node   = catalog_root.resolve_child(raw_parts[0]) if catalog_root else None
    if len(raw_parts) > 1 and (
        (first_node is not None and first_node.name == "help")
        or raw_parts[0].casefold() in {"help", "帮助", "?"}
    ):
        usage = first_node.usage if first_node is not None else "/xc help"
        return f"❌ help 子命令不接受额外参数\n用法: {usage}"

    invocation = resolve_context_command_invocation(context, _COMMAND_ROOT, args)
    if invocation is None:
        candidate = raw_parts[0].casefold()
        action    = candidate if candidate in {*_HANDLERS, "help"} else ""
        return action, raw_parts[1] if len(raw_parts) > 1 else ""
    if len(invocation.chain) > 1:
        return invocation.chain[1].name, invocation.remainder_after(1)
    candidate_node = invocation.root.resolve_child(raw_parts[0])
    if (
        candidate_node is not None
        and candidate_node.name != "help"
        and candidate_node.match_mode == "exact"
        and len(raw_parts) > 1
    ):
        return f"❌ 用法: {candidate_node.usage}"
    return "", ""


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """命令处理入口：``/channel`` 交给通道管理模块，其余是 ``/xc``，子命令从 ``args`` 解析。"""
    if request.command == "channel":
        return await handle_channel(request.args, request.event, context)
    raw_args = request.args.strip()
    if not raw_args:
        return segments(_help_text(context))
    routed = _route_subcommand(request.args, raw_args, context)
    if isinstance(routed, str):
        return command_result(routed, "error")
    action, rest = routed
    if action == "help":
        return segments(_help_text(context))

    handler = _HANDLERS.get(action)
    if handler is not None:
        return await handler(rest, request.event, context)

    # 未匹配子命令 → 当作聊天内容（使用 args 而非 raw_message，避免带上 /xc 前缀）
    if request.event.get(COMMAND_RUNNER_EVENT_KEY):
        # 插件调用命令不是有人在说话：不能写进聊天记忆，也不能再转回 agent 形成循环。
        return command_result("/xc 的聊天入口只接受真人消息，不能作为工具调用。", "error")
    # 显式 /xc 命令 → 标记强制回复，跳过概率判断
    request.event[COMMAND_FORCED_EVENT_KEY] = True
    return await handle_smalltalk(replace(request, text=raw_args), context)


async def _flush_shutdown_state(context: Any, state: Any) -> None:
    """把所有可能仍在防抖窗口内的数据完整落盘。"""
    flushers = (
        ("memory_store", state.memory_store.persist_all),
        ("media_store", state.media_store.flush),
        ("proactive_state", state.proactive_state.flush),
        ("memory_outbox", outbox_for(context.data_dir).flush),
    )
    for component, flush in flushers:
        try:
            await asyncio.to_thread(flush)
        except Exception as exc:
            log_public_error(context, exc, component=f"xiaoqing_chat.shutdown.{component}")

    try:
        if state.memory_db.is_dirty():
            await asyncio.to_thread(state.memory_db.save)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.shutdown.memory_db")


async def shutdown(context: PluginContextProtocol) -> None:
    """停止新后台工作，完整落盘，再取消后台任务并做最终落盘。"""

    log.info(LogEvent("plugin.shutdown.start"))
    state = _state()
    state.stop_accepting_background_tasks()

    # Core 的总关闭预算由所有插件共享，防抖和后台学习直接进入取消收尾。
    pending = state.background_tasks()

    # 必须在取消任务前保存：防抖写入本身也可能位于 pending 集合中。
    await _flush_shutdown_state(context, state)
    if pending:
        log.warning(LogEvent("plugin.shutdown.cancel_tasks", count=len(pending)))
        for task in pending:
            task.cancel()
        _done, pending = await asyncio.wait(pending, timeout=2.0)
        if pending:
            # 清理任务仍持有旧模块状态时，生命周期调用必须向上报告失败。
            raise TimeoutError(f"XiaoQing Chat shutdown: {len(pending)} tasks still running")
        # 任务的 finally 块可能在取消过程中产生最后一批状态变更。
        await _flush_shutdown_state(context, state)

    log.info(LogEvent("plugin.shutdown.done"))


async def scheduled_daily_life(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每天早上安排角色今天的生活小事。"""

    try:
        runtime = load_runtime(context)
        if not runtime.cfg.life.enable_daily_life:
            return []
        card = runtime.cfg.personality.card
        await ensure_today(
            store   = bound_state(context).daily_life,
            persona = card.facts(configured_bot_name(context)),
            routine = card.routine,
            secrets = ai_route_context(context),
            llm=llm_call_config(runtime.cfg, foreground=False),
            online_life=await probe_online_life(context, runtime),
        )
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.daily_life")
    return []


async def scheduled_life_memes(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """把 xiaoqing_life 收集的梗图同步进表情库；开关关闭或能力缺失时什么也不做。"""

    try:
        runtime = load_runtime(context)
        if not runtime.cfg.life.enable_life_memes:
            return []
        await sync_life_memes(context, runtime)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.life_memes")
    return []


async def scheduled_memory_sync(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """把各会话近期历史里还没推给统一记忆的消息推过去（首次启动的种子、推送失败后的补推）。"""

    try:
        pushed = await sync_memory(
            context, bound_state(context), bot_name=configured_bot_name(context)
        )
        if pushed:
            log.info(LogEvent("memory.sync.done", chats=pushed))
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.memory_sync")
    return []


async def scheduled_proactive(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """定时检查冷群，以群友身份主动开口；``proactive.enabled`` 关闭时什么也不做。"""

    try:
        return await proactive.run_proactive(context, consider_private)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.proactive")
        return []


async def scheduled_urgent_proactive(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """每分钟一次的高优检查：被高优素材唤醒（``urgent_offer``）的会话按定时检查同样的流程马上看一次；没有被
    唤醒的会话时什么也不做。"""

    try:
        return await proactive.run_woken(context, consider_private)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.proactive")
        return []


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    from .memory.ownership import migrate

    return migrate(migration, context.data_dir, bound_state(context))


async def forget(scope: str, context) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：这个会话在聊天插件里的状态全部清掉。

    ``scope`` 就是会话 ID（私聊或群聊范围）。先停下这个会话还没做完的持久化，再在会话锁里
    清（``reset_chat_session``），不和正在进行的这一轮交错。有一份没写成时抛出，Core 记下这个范围没清成、
    之后重试，重置的人看到的也是没清成。
    """

    state   = bound_state(context)
    pending = state.pop_persist_task(scope)
    if pending is not None and not pending.done():
        pending.cancel()
    async with chat_lock(scope):
        await reset_chat_session(state, scope, Path(context.data_dir))
    log.info(LogEvent("session.forgotten", chat_id=scope))


async def rhythm(payload: dict[str, Any], context) -> dict[str, Any]:
    """``chat.rhythm``：调用方的用户主体所在会话的节律摘要。

    ``{"messages": 记下的消息条数, "hours": [通常有人说话的小时]}``；记下的还不够时 ``hours`` 为空。
    节律只在这个会话的账本开着时记（见 ``life/proactive_state.py``）。
    """

    del payload
    table = bound_state(context).proactive_state.get(context.principal.scope).rhythm
    return {"messages": sum(sum(row) for row in table), "hours": proactive.usual_hours(table)}


async def ledger_switched(payload: dict[str, Any], context) -> None:
    """``chat.ledger_switched``：xiaoqing_companion 刚开关了 ``payload["scope"]`` 这本账（``payload["on"]``
    是开关后的状态）。这个会话马上开始或停止记节律，不等下一次定时检查；关上时已记下的节律留着。"""

    scope, on = payload["scope"], payload["on"]
    bound_state(context).proactive_state.count_rhythm_for(scope, on)
    log.info(LogEvent("proactive.rhythm_switched", chat_id=scope, counting=on))


async def urgent_offer(payload: dict[str, Any], context) -> None:
    """``chat.urgent_offer``：xiaoqing_companion 刚往 ``payload["scope"]`` 这本账收下一条高优或快到期的素材
    （``payload["offer_id"]``）。这个会话记进下一次高优检查（``scheduled_urgent_proactive``）；5 分钟内记过、
    或正在检查的不再记。只改内存，立即返回。"""

    scope = payload["scope"]
    queued = bound_state(context).proactive_state.wake(scope, now=time.time())
    log.info(
        LogEvent("proactive.woken", chat_id=scope, offer_id=payload["offer_id"], queued=queued)
    )


async def scheduled_life_followups(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """朋友请她看的视频看完了：她醒着时回那个会话说一两句；``life.enable_watch_requests`` 关闭时什么也不做。"""

    try:
        return await run_followups(context)
    except Exception as exc:
        log_public_error(context, exc, component="xiaoqing_chat.life_followups")
        return []
