"""小青的主动素材账本：四个服务回调、``/companion`` 命令和忘掉一个范围。

服务回调都在 Core 签发的上下文里运行，载荷里的 ``caller`` 由 Core 写入。载荷不合约定时回调返回
``{"error": 说明}``，不抛异常：服务回调抛出的异常算进本插件的失败次数，连续失败会熔断，一个递错了
的来源插件就会让所有来源都递不进来。账本的读写是同步文件操作，经 ``run_sync`` 进入插件的执行预算。
本插件不发消息、不调模型、不读聊天记录。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from core.interfaces import PluginContextProtocol
from core.log import LogEvent
from core.plugin_base import run_sync, segments
from core.router import resolve_context_command_invocation

from . import ledger
from .config import CompanionConfig, load_companion_config, valid_scope

log = logging.getLogger(__name__)

_ROOT_CODE = "xiaoqing_companion.companion"
HELP_TEXT  = """/companion 小青的主动素材账本（私聊管自己的，群里管本群的）
/companion status — 开关、还没说的素材、各类素材说过几次和有人接了几次
/companion on — 打开：开始收各插件递来的素材（群里要群主、群管理员或 Bot 管理员）
/companion off — 关上：递来的素材不再收（同上）
Bot 管理员在私聊里可以在后面写范围（u<QQ号> 或 g<群号>）查看或开关任何一本。"""


def _ledgers(context: Any) -> Path:
    return Path(context.data_dir) / "ledgers"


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


async def material(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.material``：xiaoqing_chat 取一本账排好序的素材和开关。"""

    return await _serve(ledger.material, payload, context)


async def report_outcome(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.report_outcome``：xiaoqing_chat 报回说了哪些素材、哪些说了之后有人接话。"""

    return await _serve(ledger.report_outcome, payload, context)


async def enabled_scopes(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.enabled_scopes``：xiaoqing_chat 列出开着的账本，按它决定主动联系谁。"""

    return await _serve(ledger.enabled_scopes, payload, context)


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """忘掉一个范围：删掉这本账；范围写错时抛出 ``PayloadError``。"""

    await run_sync(ledger.forget, _ledgers(context), scope)
    log.info(LogEvent("forget", scope=scope))


# ───────────────────────────── /companion ─────────────────────────────


def _status_text(directory: Path, cfg: CompanionConfig, scope: str, now: float) -> str:
    book   = ledger.read(directory, scope, now)
    state  = "开着" if ledger.is_on(book, scope, cfg) else "关着"
    origin = "" if "enabled" in book else "（按配置的默认）"
    offers = ledger.ranked(book, now)
    groups = [
        (source, kind, counts)
        for source, kinds in book["outcomes"].items()
        for kind, counts in kinds.items()
    ]
    lines = [f"账本 {scope}：{state}{origin}", f"还没说的素材：{len(offers)} 条"]
    lines.extend(f"{n}. {item['title']}（{item['source']}）" for n, item in enumerate(offers, 1))
    lines.append("说过的素材：" + ("" if groups else "还没有"))
    lines.extend(
        f"- {source} · {kind}：说了 {counts['spoken']} 次，有人接 {counts['engaged']} 次"
        for source, kind, counts in groups
    )
    return "\n".join(lines)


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
    own       = f"u{principal.user_id}" if principal.is_private else f"g{principal.group_id}"
    if named and not (is_admin and principal.is_private):
        return segments("只有 Bot 管理员在私聊里能指定别的账本。")
    scope = named or own
    if not valid_scope(scope):
        return segments("范围写成 u<QQ号> 或 g<群号>。")

    cfg = load_companion_config(context)
    now = time.time()
    if action == "status":
        return segments(await run_sync(_status_text, _ledgers(context), cfg, scope, now))

    # 开关：私聊里每个人管自己的；群里的账本由群主、群管理员或 Bot 管理员开关
    if not principal.is_private and not (
        is_admin or principal.can_manage_group(principal.group_id)
    ):
        return segments("群里的账本由群主、群管理员或 Bot 管理员开关。")
    on = action == "on"
    await run_sync(ledger.switch, _ledgers(context), scope, on, now)
    log.info(LogEvent("switch", scope=scope, enabled=on, operator_user_id=principal.user_id))
    if on:
        return segments(f"账本 {scope} 打开了：各插件递来的素材会收进来。")
    return segments(f"账本 {scope} 关上了：递来的素材不再收。")
