"""小青的主动素材账本：八个服务回调、``/companion`` 命令和忘掉一个范围。

服务回调都在 Core 签发的上下文里运行，载荷里的 ``caller`` 由 Core 写入。载荷不合约定时回调返回
``{"error": 说明}``，不抛异常：服务回调抛出的异常算进本插件的失败次数，连续失败会熔断，一个递错了
的来源插件就会让所有来源都递不进来。账本的读写是同步文件操作，经 ``run_sync`` 进入插件的执行预算。
本插件不发消息、不调模型、不读聊天记录。``/companion status`` 另外经 Core 向记忆、论文筛选、聊天和
agent 取它们为同一个范围记着的东西，只读、不复制。开关一本账（``/companion on|off`` 和
``companion.switch``）之后经 ``chat.ledger_switched`` 告诉聊天，它马上开始或停止为这个会话记节律；聊天
不在、关着或出错时开关照样生效。配置里的 ``default_on`` 改了不通知：本插件不订阅配置，聊天下一次定时
检查取开着的账本时按新的默认。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from core.clock import now_in_configured_timezone
from core.interfaces import PluginContextProtocol
from core.log import LogEvent
from core.plugin_base import run_sync, segments
from core.router import resolve_context_command_invocation

from . import ledger
from .config import CompanionConfig, load_companion_config, valid_scope

log = logging.getLogger(__name__)

_ROOT_CODE = "xiaoqing_companion.companion"
HELP_TEXT  = """/companion 小青的主动素材账本（私聊管自己的，群里管本群的）
/companion status — 她对你（群里是本群）的了解：记忆页、账本、论文反馈、节律，私聊里还有定时任务和等你点头的事
/companion on — 打开：开始收各插件递来的素材（群里要群主、群管理员或 Bot 管理员）
/companion off — 关上：递来的素材不再收（同上）
Bot 管理员在私聊里可以在后面写范围（u<QQ号> 或 g<群号>）查看或开关任何一本的账本。"""
# 向别的插件取一段摘要、或告诉它一件事最多等几秒：取不到时这一段不显示，告诉不到时只记日志。
_ASK_TIMEOUT_SECONDS = 5.0


def _ledgers(context: Any) -> Path:
    return Path(context.data_dir) / "ledgers"


async def _ask(
    call: Callable[[], Awaitable[dict[str, Any] | None]] | None,
) -> dict[str, Any] | None:
    """向别的插件取一段或告诉它一件事；没签发这项能力、插件不在、关着、超时或出错时为 ``None``。"""

    if call is None:
        return None
    try:
        result = await asyncio.wait_for(call(), _ASK_TIMEOUT_SECONDS)
    except Exception as exc:
        log.info(LogEvent("peer_unavailable", error=exc))
        return None
    return result if isinstance(result, dict) and "error" not in result else None


async def _switch(context: PluginContextProtocol, scope: str, on: bool) -> None:
    """设 ``scope`` 这本账的开关，再告诉聊天：它马上开始或停止为这个会话记节律，告诉不到时开关照样生效。"""

    await run_sync(ledger.switch, _ledgers(context), scope, on, time.time())
    log.info(
        LogEvent("switch", scope=scope, enabled=on, operator_user_id=context.principal.user_id)
    )
    notify = context.capabilities.chat_ledger_switched
    await _ask(None if notify is None else lambda: notify(scope, on))


# ───────────────────────────── 服务回调 ─────────────────────────────


async def _serve(
    work: Callable[[Path, CompanionConfig, dict[str, Any], float], dict[str, Any]],
    payload: dict[str, Any],
    context: PluginContextProtocol,
) -> dict[str, Any]:
    """按当前配置在账本上做一次服务调用；载荷不合约定时返回 ``{"error": 说明}``。"""

    cfg = load_companion_config(context)
    try:
        return await run_sync(work, _ledgers(context), cfg, payload, time.time())
    except ledger.PayloadError as exc:
        return {"error": str(exc)}


async def offer(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.offer``：任何声明了它的插件往一本账里递一条素材，返回收没收下。"""

    return await _serve(ledger.offer, payload, context)


async def retract(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.retract``：任何声明了它的插件撤回自己递的、还没认领的一条，返回撤掉几条。"""

    return await _serve(ledger.retract, payload, context)


async def material(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.material``：xiaoqing_chat 取一本账排好序的素材和开关。"""

    return await _serve(ledger.material, payload, context)


async def claim(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.claim``：xiaoqing_chat 把消息交给传输之前认领要说的素材，返回获准的编号。"""

    return await _serve(ledger.claim, payload, context)


async def report_outcome(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.report_outcome``：xiaoqing_chat 报回说了哪些素材、说了之后的结局、放开哪些认领。"""

    return await _serve(ledger.report_outcome, payload, context)


async def enabled_scopes(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.enabled_scopes``：xiaoqing_chat 列出开着的账本，按它决定主动联系谁。"""

    return await _serve(ledger.enabled_scopes, payload, context)


async def ledger_view(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.ledger``：pendo 看用户主体自己所在范围的那本（Pendo Web 上就是登录的人自己的）。"""

    scope = context.principal.scope
    return await _serve(ledger.view, {**payload, "scope": scope}, context)


async def switch(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.switch``：pendo 开关用户主体自己的那本，``{"on": 真或假}``；返回开关后的样子。"""

    on = payload.get("on")
    if type(on) is not bool:
        return {"error": "companion switch on must be true or false"}
    scope = context.principal.scope
    if not valid_scope(scope):
        return {"error": "companion scope must be u<QQ> or g<group>"}
    await _switch(context, scope, on)
    return await ledger_view({}, context)


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：删掉这本账；范围写错时抛出 ``PayloadError``。"""

    await run_sync(ledger.forget, _ledgers(context), scope)
    log.info(LogEvent("forget", scope=scope))


# ───────────────────────────── /companion status ─────────────────────────────


def _hours_text(hours: list[int]) -> str:
    """连着的几个小时并成一段：``[9, 10, 21, 22, 23]`` → ``9–11 点、21–24 点``。"""

    runs: list[list[int]] = []
    for hour in sorted(hours):
        if runs and hour == runs[-1][1]:
            runs[-1][1] = hour + 1
        else:
            runs.append([hour, hour + 1])
    return "、".join(f"{start}–{end} 点" for start, end in runs)


def _ledger_lines(book: dict[str, Any], cfg: CompanionConfig, scope: str) -> list[str]:
    """账本的几行：开关、还没说的条数、按（来源, 种类）的结局统计，组里缺的那项按 0。"""

    state  = "开着" if ledger.is_on(book, scope, cfg) else "关着"
    origin = "" if "enabled" in book else "（按配置的默认）"
    lines  = [f"账本 {scope}：{state}{origin}，还没说的素材 {len(book['inbox'])} 条"]
    lines.extend(
        f"- {source} · {kind}：说了 {counts.get('spoken', 0)} 次，"
        f"有人接 {counts.get('engaged', 0)} 次，推开 {counts.get('declined', 0)} 次"
        for source, kinds in book["outcomes"].items()
        for kind, counts in kinds.items()
    )
    return lines


async def _status_text(context: PluginContextProtocol, scope: str, own: bool) -> str:
    """``scope`` 的概览。``own`` 时（发命令的人自己所在的范围）另取记忆页、论文反馈、节律，私聊里还有
    定时任务和待批准项；Bot 管理员看别的范围时只有账本：别的插件只按 Core 签发的主体给自己那份。"""

    cfg   = load_companion_config(context)
    now   = time.time()
    book  = await run_sync(ledger.read, _ledgers(context), scope, now)
    lines = _ledger_lines(book, cfg, scope)
    if not own:
        return "\n".join(lines)

    # 四个来源同时取：记忆页、论文反馈、节律、agent（只在私聊里签发）
    capabilities = context.capabilities
    memory, agent = capabilities.memory, capabilities.agent_owner
    page, feedback, rhythm, overview = await asyncio.gather(
        _ask(None if memory is None else lambda: memory.page({})),
        _ask(capabilities.paper_feedback),
        _ask(capabilities.chat_rhythm),
        _ask(None if agent is None else agent.overview),
    )

    # 记忆页原样放在最前，其余各一两行
    blocks = [str(page.get("page") or "记忆页：还没有。")] if page is not None else []
    blocks.append("\n".join(lines))
    if feedback is not None:
        blocks.append(
            f"论文反馈：相关 {feedback.get('relevant', 0)} 篇，不相关 {feedback.get('irrelevant', 0)} 篇"
        )
    if rhythm is not None:
        hours, count = rhythm.get("hours") or [], rhythm.get("messages", 0)
        blocks.append(
            f"节律：通常 {_hours_text(hours)}有人在（按 {count} 条消息）"
            if hours
            else f"节律：消息还不够（{count} 条），按活跃时段"
        )
    if overview is not None:
        schedules = overview.get("schedules") or []
        zone      = now_in_configured_timezone(context).tzinfo
        upcoming  = (
            f"，最近一条 {datetime.fromtimestamp(schedules[0]['next_run_at'], zone):%m-%d %H:%M}"
            if schedules
            else ""
        )
        approvals = len(overview.get("approvals") or [])
        blocks.append(f"定时任务：{len(schedules)} 条{upcoming}\n等你点头的事：{approvals} 件")
    return "\n\n".join(blocks)


# ───────────────────────────── /companion ─────────────────────────────


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> list[dict[str, Any]]:
    del command, event
    invocation = resolve_context_command_invocation(context, _ROOT_CODE, args)
    if invocation is not None and len(invocation.chain) > 1:
        action, named = invocation.chain[1].name, invocation.remainder_after(1).strip()
    elif args.strip():
        return segments(HELP_TEXT)
    else:
        action, named = "status", ""

    # 哪本账：默认是发命令的人所在的那本；写了范围的只给私聊里的 Bot 管理员
    principal = context.principal
    is_admin  = context.capabilities.is_bot_admin
    if named and not (is_admin and principal.is_private):
        return segments("只有 Bot 管理员在私聊里能指定别的账本。")
    scope = named or principal.scope
    if not valid_scope(scope):
        return segments("范围写成 u<QQ号> 或 g<群号>。")

    if action == "status":
        return segments(await _status_text(context, scope, own=scope == principal.scope))

    # 开关：私聊里每个人管自己的；群里的账本由群主、群管理员或 Bot 管理员开关
    if not principal.is_private and not (
        is_admin or principal.can_manage_group(principal.group_id)
    ):
        return segments("群里的账本由群主、群管理员或 Bot 管理员开关。")
    on = action == "on"
    await _switch(context, scope, on)
    if on:
        return segments(f"账本 {scope} 打开了：各插件递来的素材会收进来。")
    return segments(f"账本 {scope} 关上了：递来的素材不再收。")
