"""主动素材账本的命令和服务。各插件通过 Core 声明的能力交接素材及投递结果。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from core.sdk.address import is_private_scope
from core.sdk.delivery import CommandOutcome, DeliverySegments
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, run_sync, segments
from core.sdk.public_errors import command_error
from core.sdk.router import resolve_context_command_invocation
from core.shared.constants import now_in_configured_timezone
from core.shared.log import LogEvent

from . import ledger
from .config import CompanionConfig, load_companion_config, valid_scope

log = logging.getLogger(__name__)

_ROOT_CODE = "xiaoqing_companion.companion"
HELP_TEXT  = """/companion 小青的主动素材账本（私聊管自己的，群里管本群的）
/companion status — 她对你（群里是本群）的了解：记忆页、账本、论文反馈、节律，私聊里还有定时任务和等你点头的事
/companion on — 打开：开始收各插件递来的素材（群里要群主、群管理员或 Bot 管理员）
/companion off — 关上：递来的素材不再收（同上）
Bot 管理员在私聊里可以在后面写会话范围（如 u-4-demo-gezdg、g-4-demo-gq2tm）查看或开关任何一本的账本。"""
# 向别的插件取一段摘要、或告诉它一件事最多等几秒：取不到时这一段不显示，告诉不到时只记日志。
# 状态快照每段只等两秒：聊天起草和回复时等着它。
_ASK_TIMEOUT_SECONDS     = 5.0
_CONTEXT_TIMEOUT_SECONDS = 2.0
# 收下的素材够急就马上告诉聊天：重要度不低于这个数，或到期时间在此刻起这么久之内（含已经过了、还没过期的）。
_URGENT_IMPORTANCE  = 0.9
_URGENT_DUE_SECONDS = 30 * 60
# 正在告诉聊天的后台任务记在插件状态里的这个键下：事件循环只弱引用任务，不留着会在半途被回收。
_URGENT_TASKS_KEY = "urgent_notifications"


async def shutdown(context: PluginContextProtocol) -> None:
    tasks = tuple(context.state.get(_URGENT_TASKS_KEY, ()))
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def _ledgers(context: Any) -> Path:
    return Path(context.data_dir) / "ledgers"


async def _ask(
    call: Callable[[], Awaitable[dict[str, Any] | None]] | None,
    timeout: float = _ASK_TIMEOUT_SECONDS,
) -> dict[str, Any] | None:
    """向别的插件取一段或告诉它一件事，至多等 ``timeout`` 秒；没签发这项能力、插件不在、关着、超时或出错
    时为 ``None``（后四种记一条 INFO）。"""

    if call is None:
        return None
    try:
        result = await asyncio.wait_for(call(), timeout)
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
    notify = context.capabilities.services.get("chat.ledger_switched")
    await _ask(None if notify is None else lambda: notify({"scope": scope, "on": on}))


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
    """``companion.offer``：任何声明了它的插件往一本账里递一条素材，返回收没收下。

    收下的够急时（重要度至少 ``_URGENT_IMPORTANCE``，或 ``_URGENT_DUE_SECONDS`` 之内到期）另起一个任务经
    ``chat.urgent_offer`` 告诉聊天，不等它、不重试，聊天不在、关着、超时或出错时只记一条 INFO。
    """

    answer = await _serve(ledger.offer, payload, context)
    notify = context.capabilities.services.get("chat.urgent_offer")
    if not answer.get("accepted") or notify is None:
        return answer

    # 收下时已经核对过这两项
    due_at = payload.get("due_at")
    urgent = payload.get("importance", ledger.DEFAULT_IMPORTANCE) >= _URGENT_IMPORTANCE or (
        due_at is not None and due_at <= time.time() + _URGENT_DUE_SECONDS
    )
    if urgent:
        scope, offer_id = str(payload["scope"]), str(answer["id"])
        task    = asyncio.create_task(_ask(lambda: notify({"scope": scope, "offer_id": offer_id})))
        pending = context.state.setdefault(_URGENT_TASKS_KEY, set())
        pending.add(task)
        task.add_done_callback(pending.discard)
    return answer


async def retract(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.retract``：任何声明了它的插件撤回自己递的、还没认领的一条，返回撤掉几条。"""

    return await _serve(ledger.retract, payload, context)


async def material(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any]:
    """``companion.material``：xiaoqing_chat 取一本账排好序的素材和开关。"""

    return await _serve(ledger.material, payload, context)


def _format_schedule_summary(schedule: dict[str, Any]) -> str:
    """把 Pendo 的今日日程与待办负荷压缩成一句可读状态。"""

    parts: list[str] = []
    event_count      = int(schedule.get("event_count") or 0)
    upcoming         = schedule.get("upcoming") or []
    if event_count:
        next_items = "、".join(
            f"{item.get('time', '')} {item.get('title', '')}".strip()
            for item in upcoming[:3]
            if isinstance(item, dict) and item.get("title")
        )
        parts.append(
            f"今天有 {event_count} 项日程（接下来：{next_items}）"
            if next_items
            else f"今天有 {event_count} 项日程（其余已过）"
        )
    open_tasks    = int(schedule.get("open_tasks") or 0)
    overdue_tasks = int(schedule.get("overdue_tasks") or 0)
    if open_tasks or overdue_tasks:
        overdue = f"，其中逾期 {overdue_tasks} 项" if overdue_tasks else ""
        parts.append(f"未完成待办 {open_tasks} 项{overdue}")
    return "；".join(parts)


def _format_engagement_summary(outcomes: dict[str, dict[str, dict[str, int]]]) -> str:
    """把近 30 天有明确接话或推开的素材类别总结成一行提示。"""

    notes: list[str] = []
    for source, kinds in outcomes.items():
        for kind, counts in kinds.items():
            spoken   = int(counts.get("spoken", 0))
            engaged  = int(counts.get("engaged", 0))
            declined = int(counts.get("declined", 0))
            if not spoken or (not engaged and not declined):
                continue
            detail = []
            if engaged:
                detail.append(f"接话 {engaged}/{spoken}")
            if declined:
                detail.append(f"推开 {declined}/{spoken}")
            notes.append(f"{source}·{kind}（{'，'.join(detail)}）")
    return "近期主动话题反馈：" + "；".join(notes[:6]) if notes else ""


def _feedback_line(feedback: dict[str, Any]) -> str:
    """论文反馈的一行：这本账标了几篇相关、几篇不相关。"""

    return f"论文反馈：相关 {feedback.get('relevant', 0)} 篇，不相关 {feedback.get('irrelevant', 0)} 篇"


async def context_snapshot(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any]:
    """``companion.context``：这个范围此刻的跨插件状态快照，供 xiaoqing_chat 主动开口和私聊回复时感知对方状态。

    返回 ``{"enabled", "busy_now", "summary", "schedule", "paper_feedback", "agent", "engagement"}``。私聊范围里
    ``schedule`` 来自 ``pendo.day_summary``、``paper_feedback`` 来自 ``arxiv.feedback``、``agent``（定时任务和
    待批准项的条数）来自 ``agent.summary``：三段并发取，每段至多等 ``_CONTEXT_TIMEOUT_SECONDS``，哪个插件
    不在、关着、超时或出错那一段就是 None，别的段照常；群里这三段都是 None。``busy_now`` 照 Pendo 的判断
    （此刻有日程在进行或下一场快开始了），没有日程这一段时为假。``engagement`` 是近 30 天按（来源插件, 种类）
    的结局统计，``summary`` 把这些写成几行字。账本关着时是一份空快照。
    """

    try:
        scope = ledger.ledger_scope(payload)
    except ledger.PayloadError as exc:
        return {"error": str(exc)}
    cfg  = load_companion_config(context)
    book = await run_sync(ledger.read, _ledgers(context), scope, time.time())
    if not ledger.is_on(book, scope, cfg):
        return {
            "enabled"       : False,
            "busy_now"      : False,
            "summary"       : "",
            "schedule"      : None,
            "paper_feedback": None,
            "agent"         : None,
            "engagement"    : {},
        }

    # 私聊里三段同时取：Pendo 今日日程、论文反馈、agent 的条数；群里都没有
    capabilities = context.capabilities
    pendo, papers, agent = (
        (
            capabilities.services.get("pendo.day_summary"),
            capabilities.person_services.get("arxiv.feedback"),
            capabilities.person_services.get("agent.summary"),
        )
        if is_private_scope(scope)
        else (None, None, None)
    )
    schedule, feedback, tasks = await asyncio.gather(
        _ask(None if pendo is None else lambda: pendo({"scope": scope}), _CONTEXT_TIMEOUT_SECONDS),
        _ask(None if papers is None else lambda: papers(scope), _CONTEXT_TIMEOUT_SECONDS),
        _ask(None if agent is None else lambda: agent(scope), _CONTEXT_TIMEOUT_SECONDS),
    )

    # 摘要：今日日程和忙不忙一行，agent 的条数、论文反馈、近 30 天的互动倾向各一行；没有内容的不写
    busy  = schedule is not None and schedule.get("busy_now") is True
    lines = []
    if schedule is not None:
        minutes = schedule.get("next_event_in_minutes")
        day     = [_format_schedule_summary(schedule)]
        if busy:
            day.append("此刻可能较忙（有日程在进行或快开始了）")
        if type(minutes) is int:
            day.append(f"下一场日程 {minutes} 分钟后开始")
        lines.append("；".join(part for part in day if part))
    if tasks is not None and (tasks.get("schedules") or tasks.get("approvals")):
        schedules, approvals = tasks.get("schedules", 0), tasks.get("approvals", 0)
        lines.append(f"定时任务 {schedules} 条，等对方点头的待批准项 {approvals} 件")
    if feedback is not None and (feedback.get("relevant") or feedback.get("irrelevant")):
        lines.append(_feedback_line(feedback))
    lines.append(_format_engagement_summary(book["outcomes"]))
    return {
        "enabled"       : True,
        "busy_now"      : busy,
        "summary"       : "\n".join(line for line in lines if line),
        "schedule"      : schedule,
        "paper_feedback": feedback,
        "agent"         : tasks,
        "engagement"    : book["outcomes"],
    }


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
        return {"error": "companion scope must be private or group"}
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
        f"- {source} · {kind}：说了 {counts['spoken']} 次，"
        f"有人接 {counts['engaged']} 次，推开 {counts['declined']} 次"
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

    # 五个来源同时取：记忆页、论文反馈、节律、agent（私聊）、Pendo 今日日程（私聊）
    capabilities = context.capabilities

    async def lookup(name: str, **payload: str) -> dict[str, Any] | None:
        call = capabilities.services.get(name)
        return await _ask(None if call is None else lambda: call(payload))

    page, feedback, rhythm, overview, schedule = await asyncio.gather(
        lookup("memory.page"),
        lookup("arxiv.feedback"),
        lookup("chat.rhythm"),
        lookup("agent.overview"),
        lookup("pendo.day_summary", scope=scope) if is_private_scope(scope) else _ask(None),
    )

    # 记忆页放在最前，其余各一两行
    profile = (page or {}).get("page") or {}
    blocks  = [profile["brief"]] if profile.get("brief") else []
    for section in profile.get("sections", []):
        items = "\n".join(f"- {item['text']}" for item in section["items"])
        blocks.append(f"〔{section['title']}〕\n{items}")
    blocks.append("\n".join(lines))
    if schedule is not None:
        if sched_line := _format_schedule_summary(schedule):
            blocks.append(f"今日日程：{sched_line}")
    if feedback is not None:
        blocks.append(_feedback_line(feedback))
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
        next_run  = (
            schedules[0].get("next_run_at")
            if schedules and isinstance(schedules[0], dict)
            else None
        )
        upcoming = (
            f"，最近一条 {datetime.fromtimestamp(float(next_run), zone):%m-%d %H:%M}"
            if isinstance(next_run, (int, float)) and not isinstance(next_run, bool)
            else ""
        )
        approvals = len(overview.get("approvals") or [])
        blocks.append(f"定时任务：{len(schedules)} 条{upcoming}\n等你点头的事：{approvals} 件")
    return "\n\n".join(blocks)


# ───────────────────────────── /companion ─────────────────────────────


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    invocation = resolve_context_command_invocation(context, _ROOT_CODE, request.args)
    if invocation is not None and len(invocation.chain) > 1:
        action, named = invocation.chain[1].name, invocation.remainder_after(1).strip()
    elif request.args.strip():
        return segments(HELP_TEXT)
    else:
        action, named = "status", ""

    # 哪本账：默认是发命令的人所在的那本；写了范围的只给私聊里的 Bot 管理员
    principal = context.principal
    is_admin  = context.capabilities.is_bot_admin
    if named and not (is_admin and principal.is_private):
        return command_error("只有 Bot 管理员在私聊里能指定别的账本。")
    scope = named or principal.scope
    if not valid_scope(scope):
        return command_error(
            "范围写成私聊或群聊的完整标识，例如 u-4-demo-gezdg 或 g-4-demo-gq2tm。"
        )

    if action == "status":
        return segments(await _status_text(context, scope, own=scope == principal.scope))

    # 开关：私聊里每个人管自己的；群里的账本由群主、群管理员或 Bot 管理员开关
    if not principal.is_private and not (
        is_admin or principal.can_manage_group(principal.group_id)
    ):
        return command_error("群里的账本由群主、群管理员或 Bot 管理员开关。")
    on = action == "on"
    await _switch(context, scope, on)
    status = "打开了：各插件递来的素材会收进来。" if on else "关上了：递来的素材不再收。"
    return DeliverySegments(segments(f"账本 {scope} {status}"), outcome=CommandOutcome("completed"))


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    return ledger.migrate_owner(_ledgers(context), migration)
