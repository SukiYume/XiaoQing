"""小青 agent：有人叫小青时，判断是否需要动手，并在后台用工具把事情做完。

权限只有一套：agent 能做的就是发起人自己能做的。XiaoQing 命令以发起人身份执行，
照常按各自的权限与场景检查；执行代码、读写本机文件和 ``/shell`` 同权限，SSH、Codex
和 ``/ssh``、``/codex`` 同权限，都只给 Bot 管理员。本插件再检查 ``enabled`` 开关；
关闭或判断为普通聊天时返回 ``None``，xiaoqing_chat 照常回复。
"""

from __future__ import annotations

import contextlib
import logging
import time
from dataclasses import asdict
from typing import Any

from core.sdk.ai import AIConfigError
from core.sdk.capabilities import service_text
from core.sdk.delivery import CommandOutcome, CommandState, command_result
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest, sender_display_name
from core.sdk.plugin_base import Segments, segments
from core.sdk.router import resolve_context_command_invocation
from core.shared.log import LogEvent

from .config import load_agent_config
from .loop import AGENT_ROUTE
from .prompts import configured_bot_name, configured_persona
from .runtime import NOTHING_RUNNING, AgentRuntime, tell
from .schedules import cancel_own, describe, repeat_words, user_schedules, where_words
from .tasks import Actor, AgentTask, ChatRef, Unattended
from .tools import ToolError
from .triage import MAX_TASK_ID, TRIAGE_ACTIONS, TriageDecision, service_list, triage_turn

log = logging.getLogger(__name__)

_RUNTIME_KEY = "xiaoqing_agent.runtime"
_ROOT_CODE   = "xiaoqing_agent.agent"
# 聊天侧交来的材料上限：最近聊天保留几条、人设与近况各取多少字、每类图片收几张。
_MAX_HISTORY       = 20
_MAX_HANDOFF_CHARS = 12000
_MAX_IMAGES        = 6
# 分流看发起人办事会话里最近几轮的请求和回复，判断这句话是不是接着那件事说。
_TRIAGE_SESSION_TURNS = 2
_DISABLED_TIP         = "agent 没有开启：把 config.plugins.xiaoqing_agent.enabled 设为 true 后再试。"
# 给他本人看的概览里列几条最近结束的任务、每条结果留多少字。
_OVERVIEW_TASKS        = 10
_OVERVIEW_RESULT_CHARS = 300

HELP_TEXT = """🛠 小青 agent

开启后，小青会按你的请求调用可用工具，办完告诉你。普通聊天照旧。
插件命令沿用你自己的权限。
跑代码、读写文件、SSH、Codex 只有 Bot 管理员能用。任务进行中可以直接补充要求，
比如“换成红色”。接着前面的事说（“刚才那个改一下”“添加”）会接上前面办过的事，
隔久了或用 /agent new 就从头开始。群里的任务大家都能看，只有发起人和 Bot 管理员能停止或补充。

/agent run <任务>        跳过判断，直接执行
/agent status [任务ID]   查看运行中的任务和计划
/agent stop [任务ID|all] 停止运行中的任务（有多个时需指明）
/agent history           本会话最近的任务
/agent result <任务ID>   重新发送某个已结束任务的结果
/agent new               开始新的办事会话
/agent undo [轮数]       撤回最近几轮办事的对话记忆，不填是 1 轮
/agent model [模型标识|reset]  看、固定或恢复这段办事会话用的模型（Bot 管理员）
/agent schedule          你排着的定时任务（群里只列在这个群排的）和等你点头的事（私聊）
/agent schedule cancel <编号>  取消一条定时任务
/agent approve <编号>    照原样做一件等你点头的事（私聊）
/agent reject <编号>     不做这件事（私聊）
/agent help              显示本帮助

私聊和群里都可以让小青以后再办（“明天下午三点提醒我…”“每周一早上看看…”），到点她回到原来的会话去办，
群里会 @ 你。那时没有人在场：查询和提醒照常做；写入、删除、运行代码和对外的动作，私聊里排的会先发给你，
回“好”或发 /agent approve 才照原样做，群里排的不做，等你本人在群里说。"""


def get_runtime(context: Any) -> AgentRuntime:
    state   = context.state
    runtime = state.get(_RUNTIME_KEY)
    if not isinstance(runtime, AgentRuntime):
        runtime             = AgentRuntime(context.data_dir)
        state[_RUNTIME_KEY] = runtime
    return runtime


async def init(context: PluginContextProtocol) -> None:
    runtime     = get_runtime(context)
    interrupted = await runtime.store.mark_interrupted()
    if interrupted:
        log.info(LogEvent("tasks.interrupted", count=interrupted))


async def shutdown(context: PluginContextProtocol) -> None:
    runtime = context.state.get(_RUNTIME_KEY)
    if isinstance(runtime, AgentRuntime):
        await runtime.shutdown()


def _string_list(value: Any, limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()][:limit]


def _bounded_text(value: Any) -> str:
    return value.strip()[:_MAX_HANDOFF_CHARS] if isinstance(value, str) else ""


def _history(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)][-_MAX_HISTORY:]


def _stopped_text(stopped: list[AgentTask] | str, *, empty: str) -> str:
    if isinstance(stopped, str):
        return stopped
    if not stopped:
        return empty
    return "已停止: " + ", ".join(task.task_id for task in stopped)


def _actor(context: Any, chat: ChatRef) -> Actor:
    """这一轮说话的人；Bot 管理员身份由 Core 按当前配置签发。"""

    return Actor(chat.owner, admin=context.capabilities.is_bot_admin)


async def _start_and_wait(
    context: Any,
    chat: ChatRef,
    *,
    persona: str = "",
    **request: Any,
) -> tuple[list[dict[str, Any]], AgentTask | None, str]:
    """启动并等待当轮结果；``request`` 是 ``AgentRuntime.start`` 的请求字段。返回（这一轮的回复，任务，
    当轮等到的结局）。

    当轮等不到结果时任务转到后台，由执行阶段发送进度和最终结果；这一轮回复模型动手时顺带说的那句话，
    没说就不回，结局为空串。任务可能已经有了结局、还在写记录，那时等待到点也算转到后台。
    """

    config  = load_agent_config(context)
    runtime = get_runtime(context)
    started = runtime.start(
        context,
        config,
        chat,
        admin   = _actor(context, chat).admin,
        persona = persona or configured_persona(context),
        **request,
    )
    if isinstance(started, str):
        return segments(started), None, ""
    outcome = await runtime.wait_inline(context, started, config.inline_wait_seconds)
    if outcome is not None:
        return await runtime.inline_reply(context, started, outcome), started, outcome.status
    return (segments(started.preface) if started.preface else []), started, ""


def _handled(message: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    """交回聊天侧的接手结果。"""

    return {"handled": True, "segments": message, **extra}


# ──────────────────── xiaoqing_chat 服务入口 ────────────────────


def _decision_from(raw: Any) -> TriageDecision | None:
    """``act`` 阶段带回 ``decide`` 给出的判断；字段不对就当没有判断。"""

    if not isinstance(raw, dict):
        return None
    action = str(raw.get("action") or "")
    if action not in TRIAGE_ACTIONS:
        return None
    return TriageDecision(
        action,
        task_id = str(raw.get("task_id") or "")[:MAX_TASK_ID],
        plugins = service_list(raw.get("plugins")),
    )


async def handle_turn(
    turn: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any] | None:
    """xiaoqing_chat 交来的一轮叫小青的消息；返回 ``None`` 表示交回去照常聊天。

    ``phase`` 把一轮拆成两步，聊天侧可以一边判断一边生成闲聊回复：``decide`` 只做判断，
    要接手时返回判断结果；``act`` 带着这个结果去执行。不带 ``phase`` 时一次做完。
    任何内部失败都退回普通聊天，不能让 agent 的问题打断小青原本的回复。
    """

    try:
        config = load_agent_config(context)
        if not config.enabled:
            return None
        text = str(turn.get("text") or "").strip()
        if not text or context.current_user_id is None:
            return None
        chat    = ChatRef(context.current_user_id, context.current_group_id)
        runtime = get_runtime(context)
        if not runtime.accepting:
            return None
        phase    = str(turn.get("phase") or "")
        history  = _history(turn.get("history"))
        decision = _decision_from(turn.get("decision")) if phase == "act" else None
        if decision is None:
            if phase == "act":
                return None
            decision = await _triage(context, chat, turn, text, history)
            if decision.action == "conversation":
                return None
            if phase == "decide":
                return {"handled": True, "decision": asdict(decision)}
        return await _act(context, chat, turn, text, history, decision)
    except Exception as exc:
        log.warning(LogEvent("turn.fallback", error=exc))
        return None


async def _triage(
    context: Any,
    chat: ChatRef,
    turn: dict[str, Any],
    text: str,
    history: list[dict[str, Any]],
) -> TriageDecision:
    config  = load_agent_config(context)
    runtime = get_runtime(context)
    running = runtime.running_in(chat)
    started = time.perf_counter()
    session = await runtime.sessions.load(chat, idle_seconds=config.session_idle_minutes * 60)
    pending  = await runtime.approvals.pending(chat.owner, time.time()) if chat.is_private else []
    decision = await triage_turn(
        context,
        bot_name = str(turn.get("bot_name") or "") or configured_bot_name(context),
        text     = text,
        history  = history,
        running  = running,
        recent   = await runtime.recent_records(chat, config.history_tasks),
        session  = session.turns[-_TRIAGE_SESSION_TURNS:] if session is not None else [],
        quoted   = str(turn.get("quoted_text") or ""),
        images   = len(_string_list(turn.get("images"), _MAX_IMAGES))
        + len(_string_list(turn.get("image_files"), _MAX_IMAGES)),
        initiator = chat.user_id,
        pending   = [item.what for item in pending],
    )
    log.info(
        LogEvent(
            "triage",
            chat      = chat.key,
            action    = decision.action,
            running   = len(running),
            elapsed_s = round(time.perf_counter() - started, 2),
        )
    )
    return decision


async def _act(
    context: Any,
    chat: ChatRef,
    turn: dict[str, Any],
    text: str,
    history: list[dict[str, Any]],
    decision: TriageDecision,
) -> dict[str, Any]:
    runtime = get_runtime(context)
    actor   = _actor(context, chat)
    sender  = str(turn.get("sender_name") or "")
    if decision.action == "status":
        return _handled(segments(runtime.spoken_status(chat, decision.task_id, actor)))
    if decision.action == "cancel":
        stopped = await runtime.stop(chat, decision.task_id, actor)
        return _handled(
            segments(
                "好，停下了"
                if isinstance(stopped, list) and stopped
                else _stopped_text(stopped, empty=NOTHING_RUNNING)
            )
        )
    if decision.action == "update":
        note = runtime.add_note(
            chat,
            decision.task_id,
            text,
            actor,
            sender,
            image_files=_string_list(turn.get("image_files"), _MAX_IMAGES),
        )
        return _handled(segments(note))

    message, task, status = await _start_and_wait(
        context,
        chat,
        request_text                = text,
        source                      = "chat",
        sender                      = sender,
        plugins                     = decision.plugins,
        history                     = history,
        images                      = _string_list(turn.get("images"), _MAX_IMAGES),
        image_files                 = _string_list(turn.get("image_files"), _MAX_IMAGES),
        image_description_available = turn.get("image_description_available") is True,
        quoted_text                 = str(turn.get("quoted_text") or ""),
        persona                     = _bounded_text(turn.get("persona")),
        recent_self                 = _bounded_text(turn.get("recent_self")),
        style_note                  = _bounded_text(turn.get("style_note")),
    )
    return _handled(
        message,
        task_id=task.task_id if task is not None else "",
        # 当轮做完时的结局（needs_user 是在等发起人回答）；转入后台的任务还没有结局。
        status=status,
    )


async def report_delivery(report: dict[str, Any], context: PluginContextProtocol) -> None:
    """xiaoqing_chat 回报当轮回复是否发出；只改交付状态，结果没发出时历史里会标出来。"""

    runtime   = context.state.get(_RUNTIME_KEY)
    delivered = report.get("delivered")
    if delivered is not None and type(delivered) is not bool:
        raise TypeError("invalid delivery result")
    task_id = service_text(report, "task_id")
    if isinstance(runtime, AgentRuntime):
        await runtime.report_delivery(task_id, delivered)


async def schedules(
    _payload: dict[str, Any], context: PluginContextProtocol
) -> list[dict[str, Any]]:
    """xiaoqing_chat 取说话人在这个会话里排着的定时任务：要做的事、下一次的 Unix 秒和怎么重复。

    agent 关着时为空：这些任务到点不会去办，不能拿来撑她答应的事。
    """

    if not load_agent_config(context).enabled:
        return []
    zone = context.timezone()
    return [
        {
            "task"       : entry["task"],
            "next_run_at": entry["next_run_at"],
            "repeat"     : repeat_words(entry, zone),
        }
        for entry in await user_schedules(context).entries()
    ]


async def run_schedule(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any] | None:
    """Core 交来一条到点的定时任务：以发起人此刻的身份，在排它的那个会话（私聊或群）里起一次没人
    在场的任务。

    主体是 Core 此刻签发的无人值守主体，权限按现在的配置算；agent 关着或正在关闭时这一次不跑。
    名额满了时在那个会话里说一声这次没办。``payload`` 是 Core 日程表里的这一条（见 schedules.py）。
    """

    principal = context.principal
    config    = load_agent_config(context)
    runtime   = get_runtime(context)
    if not (config.enabled and runtime.accepting and principal.unattended) or not principal.user_id:
        return None
    data       = payload["data"]
    words      = tuple(data["request_texts"])
    kind       = data["kind"]
    unattended = Unattended(
        schedule_id  = payload["id"],
        chain        = data["chain"] or payload["id"],
        kind         = kind,
        task         = payload["task"],
        scheduled_at = payload["scheduled_at"],
        on_time      = data["on_time"],
        depth        = data["depth"],
        words        = words,
    )
    chat    = ChatRef(principal.user_id, principal.group_id)
    started = runtime.start(
        context,
        config,
        chat,
        request_text = words[-1],
        source       = "wake" if kind == "wake" else "schedule",
        admin        = _actor(context, chat).admin,
        persona      = configured_persona(context),
        unattended   = unattended,
    )
    if isinstance(started, str):
        await tell(context, chat, f"到点该办“{unattended.task}”了，这次没办成：{started}")
        return None
    return {"task_id": started.task_id}


# ──────────────────── 他本人的：/companion status 与“小青”页 ────────────────────


def _owner(context: PluginContextProtocol) -> str:
    """校验 Core 签发的当面私聊主体，返回其生效的所有者标识。

    所有者服务和 /agent approve、reject 共用此校验，操作人须以本人身份当面私聊。
    """

    principal = context.principal
    if principal.kind != "user" or not principal.is_private or principal.unattended:
        raise PermissionError("agent owner services need the owner in person in private chat")
    return principal.person_id


async def overview(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any] | None:
    """``agent.overview``：他私聊里在跑的和最近结束的任务、等他点头的事、排着的定时任务。

    agent 关着时为 ``None``。时间都是 Unix 秒；``repeat`` 是怎么重复（只办一次的为空串），``where`` 是
    群里排的那条到点在哪个群办（私聊里排的为空串）。
    """

    del payload
    owner = _owner(context)
    if not load_agent_config(context).enabled:
        return None
    runtime = get_runtime(context)
    assert context.principal.user_id is not None
    chat      = ChatRef(context.principal.user_id, None)
    zone      = context.timezone()
    schedules = await user_schedules(context).entries()
    approvals = await runtime.approvals.pending(owner, time.time())
    return {
        "running": [
            {
                "id"        : task.task_id,
                "request"   : task.request_text,
                "activity"  : task.activity,
                "steps"     : task.steps,
                "started_at": task.created_at,
            }
            for task in runtime.running_in(chat)
        ],
        "recent": [
            {
                "id"         : record["task_id"],
                "request"    : record["request_text"],
                "status"     : record["status"],
                "source"     : record["source"],
                "result"     : (record["result"] or record["error"])[:_OVERVIEW_RESULT_CHARS],
                "finished_at": record["finished_at"],
            }
            for record in reversed(await runtime.recent_records(chat, _OVERVIEW_TASKS))
        ],
        "approvals": [
            {"id": item.approval_id, "what": item.what, "expires_at": item.expires_at}
            for item in approvals
        ],
        "schedules": [
            {
                "id"         : entry["id"],
                "task"       : entry["task"],
                "next_run_at": entry["next_run_at"],
                "repeat"     : repeat_words(entry, zone),
                "where"      : where_words(entry),
            }
            for entry in schedules
        ],
    }


async def summary(payload: dict[str, Any], context: PluginContextProtocol) -> dict[str, Any] | None:
    """``agent.summary``：他排着几条定时任务、几件等他点头的事，只有条数，不带内容。

    xiaoqing_companion 汇总状态快照时取；Core 以他此刻在私聊里的无人值守主体调用，主体是谁就数谁的。
    agent 关着时为 ``None``。
    """

    del payload
    principal = context.principal
    if principal.kind != "user" or not principal.is_private or principal.user_id is None:
        raise PermissionError("agent summary needs the person's private principal")
    if not load_agent_config(context).enabled:
        return None
    schedules = await user_schedules(context).entries()
    approvals = await get_runtime(context).approvals.pending(
        principal.person_id,
        time.time(),
    )
    return {"schedules": len(schedules), "approvals": len(approvals)}


async def decide_approval(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any]:
    """``agent.decide_approval``：他在“小青”页上同意（``approve`` 为真）或不要一条待批准项。

    和他在私聊里当面回答一样：同一次取走（执行至多一次、过期作废），同意的照存下来的原样执行，权限按
    Core 此刻为他签发的当面主体；网页上不提供“以后不用问”。返回 ``{"state", "text"}``；没有这一条、
    已经过期或 agent 关着时返回 ``{"error": 说明}``。
    """

    _owner(context)
    config  = load_agent_config(context)
    runtime = get_runtime(context)
    if not (config.enabled and runtime.accepting):
        return {"error": "agent 没有开启或正在关闭。"}
    approval_id, approve = service_text(payload, "id"), payload.get("approve")
    if type(approve) is not bool:
        raise TypeError("approve must be True or False")
    try:
        result = await runtime.decide_in_person(
            context,
            config,
            approval_id,
            approve,
            source       = "web",
            request_text = f"在“小青”页上{'同意' if approve else '不要'}待批准项 [{approval_id}]",
        )
    except ToolError as exc:
        return {"error": str(exc)}
    log.info(LogEvent("approval.decided", via="web", approve=approve, state=result.state))
    return {"state": result.state, "text": result.content}


async def cancel_schedule(
    payload: dict[str, Any], context: PluginContextProtocol
) -> dict[str, Any]:
    """``agent.cancel_schedule``：他在“小青”页上删掉自己的一条定时任务，返回 ``{"cancelled": 删没删}``。"""

    _owner(context)
    service   = user_schedules(context)
    approvals = get_runtime(context).approvals
    assert context.principal.user_id is not None
    chat = ChatRef(context.principal.user_id, None)
    return {"cancelled": await cancel_own(service, approvals, chat, service_text(payload, "id"))}


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：agent 为这个会话记下的一切都删掉。

    私聊（``私聊范围``）和群（``群聊范围``）都是：在跑的任务停下，任务记录、执行记录、办事会话和工作目录
    整份删掉；私聊还删掉这个人的待批准项、墓碑和免问清单。见 ``AgentRuntime.forget_scope``。他的定时
    任务在 Core 的日程表里，由 Core 删。
    """

    await get_runtime(context).forget_scope(scope)
    log.info(LogEvent("scope.forgotten", scope=scope))


# ──────────────────── /agent 命令 ────────────────────


def _route(args: str, context: Any, depth: int = 1) -> tuple[str, str]:
    """第 ``depth`` 级子命令的规范名（按目录认别名）和它后面的参数。"""

    invocation = resolve_context_command_invocation(context, _ROOT_CODE, args)
    if invocation is not None and len(invocation.chain) > depth:
        return invocation.chain[depth].name, invocation.remainder_after(depth).strip()
    words = args.strip().split()
    if len(words) < depth:
        return ("help" if depth == 1 else ""), ""
    rest = args.strip().split(maxsplit=depth)
    return words[depth - 1].casefold(), (rest[depth].strip() if len(rest) > depth else "")


async def _undo_command(
    context: Any, runtime: AgentRuntime, chat: ChatRef, count: str
) -> CommandOutcome:
    """``/agent undo [轮数]``：撤掉发起人自己的办事会话里最近几轮，不填是 1 轮。"""

    if count and not (count.isdecimal() and int(count)):
        return CommandOutcome("error", result_text="用法: /agent undo [轮数]")
    if any(task.chat.owner == chat.owner for task in runtime.running_in(chat)):
        return CommandOutcome("error", result_text="你还有任务在跑，先用 /agent stop 停下再撤回。")
    asked        = int(count or 1)
    idle_seconds = load_agent_config(context).session_idle_minutes * 60
    undone, left = await runtime.sessions.undo(chat, asked, idle_seconds=idle_seconds)
    if not undone:
        return CommandOutcome(
            "error", result_text="没有可以撤回的轮次：办事会话是空的，或者隔久了已经从头开始。"
        )
    absorbed = "（更早的几轮已经并进撤掉的那轮的进度摘要，一起撤了）" if undone > asked else ""
    emptied  = (
        ""
        if left
        else "这段办事会话撤空了，下一件事和 /agent new 之后一样从头开始，最近的聊天和任务记录我还看得到。"
    )
    return CommandOutcome(
        "completed",
        result_text=f"好，撤回了最近 {undone} 轮{absorbed}，还剩 {left} 轮。{emptied}"
        "只撤回了对话记忆，已经写入磁盘的文件或执行过的外部操作不会自动撤销。",
    )


async def _model_command(
    context: Any, runtime: AgentRuntime, chat: ChatRef, target: str
) -> CommandOutcome:
    """``/agent model``：看发起人的办事会话用哪个模型；带模型标识时固定它，``reset`` 恢复 agent 路由。

    固定之前按配置核对一遍（不发请求），用不了的不写进会话。
    """

    if len(target.split()) > 1:
        return CommandOutcome("error", result_text="用法: /agent model [模型标识|reset]")
    ai           = context.capabilities.ai
    idle_minutes = load_agent_config(context).session_idle_minutes
    if target.casefold() in {"reset", "default"}:
        await runtime.sessions.pin_model(chat, "", idle_seconds=idle_minutes * 60)
        return CommandOutcome("completed", result_text="好，下一件事起按 agent 路由选模型。")
    if target:
        if not idle_minutes:
            return CommandOutcome(
                "error",
                result_text="办事会话已关闭（session_idle_minutes 为 0），固定不了模型。",
            )
        try:
            ai.list_models(AGENT_ROUTE, pinned_model=target)
        except AIConfigError as exc:
            return CommandOutcome(
                "error",
                result_text=f"固定不了 {target}：{exc}。能固定的是 config.ai.models 里登记的简称，"
                "末尾可以带 @思考档位；现在可用的见 /agent model。",
            )
        await runtime.sessions.pin_model(chat, target, idle_seconds=idle_minutes * 60)
        return CommandOutcome(
            "completed",
            result_text=f"好，下一件事起这段办事会话固定用 {target}。/agent model reset 恢复默认，"
            f"/agent new，或者从现在起隔 {idle_minutes:g} 分钟没办事，也会恢复。",
        )
    session = await runtime.sessions.load(chat, idle_seconds=idle_minutes * 60)
    if session is not None and session.model:
        current = f"这段办事会话固定用 {session.model}。"
    else:
        try:
            route   = "、".join(model.name for model in ai.list_models(AGENT_ROUTE))
            current = f"没有固定模型，按 agent 路由依次用：{route}。"
        except AIConfigError as exc:
            current = f"没有固定模型，agent 路由现在没有可用的模型：{exc}。"
    usable = []
    for alias in context.get_settings_snapshot().config.get("ai", {}).get("models", {}):
        with contextlib.suppress(AIConfigError):
            ai.list_models(AGENT_ROUTE, pinned_model=alias)
            usable.append(alias)
    return CommandOutcome(
        "completed",
        result_text=f"{current}\n可以固定的简称：{'、'.join(usable) or '无'}（末尾可以带思考档位，如 @high）",
    )


async def _schedule_command(
    context: Any, runtime: AgentRuntime, chat: ChatRef, args: str
) -> CommandOutcome:
    """``/agent schedule``：列出本人在这个会话里看得到的定时任务，私聊里还有等他点头的事；
    ``cancel <编号>`` 取消一条。"""

    service = user_schedules(context)
    action, target = _route(args, context, depth=2)
    if action == "cancel":
        if not target or len(target.split()) > 1:
            return CommandOutcome("error", result_text="用法: /agent schedule cancel <编号>")
        if not await cancel_own(service, runtime.approvals, chat, target):
            return CommandOutcome("error", result_text=f"你没有编号为 {target} 的定时任务。")
        return CommandOutcome("completed", result_text=f"取消了定时任务 [{target}]。")
    if action:
        return CommandOutcome("error", result_text="用法: /agent schedule [cancel <编号>]")
    zone    = context.timezone()
    entries = await service.entries()
    # 待批准项只在私聊里给他看：里面可能是私聊里排的事。
    pending = await runtime.approvals.pending(chat.owner, time.time()) if chat.is_private else []
    blocks  = [
        "你排着的定时任务：\n" + "\n".join(describe(entry, zone) for entry in entries)
        if entries
        else "你现在没有排着的定时任务。"
    ]
    if pending:
        blocks.append("等你点头的事：\n" + "\n".join(item.what for item in pending))
    return CommandOutcome("completed", result_text="\n\n".join(blocks))


async def _answer_command(
    context: Any, runtime: AgentRuntime, approve: bool, target: str
) -> CommandOutcome:
    """``/agent approve|reject <编号>``：他本人在私聊里明确同意或不要一条待批准项，不经过模型。

    和“小青”页上的按钮走同一处（``decide_in_person``）：只取他自己的、还有效的，至多执行一次。
    """

    verb = "approve" if approve else "reject"
    if not target or len(target.split()) > 1:
        return CommandOutcome("error", result_text=f"用法: /agent {verb} <编号>")
    _owner(context)
    config = load_agent_config(context)
    if not config.enabled:
        return CommandOutcome("error", result_text=_DISABLED_TIP)
    approval_id = target.strip("[]")
    try:
        result = await runtime.decide_in_person(
            context,
            config,
            approval_id,
            approve,
            source       = "command",
            request_text = f"/agent {verb} {approval_id}",
        )
    except ToolError as exc:
        return CommandOutcome("error", result_text=str(exc))
    log.info(LogEvent("approval.decided", via="command", approve=approve, state=result.state))
    states: dict[str, CommandState] = {
        "ok"      : "completed",
        "error"   : "error",
        "accepted": "accepted",
        "blocked" : "unknown",
    }
    return CommandOutcome(states[result.state], result_text=result.content)


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    if request.user_id is None:
        return command_result("无法确定当前会话。", "error")
    chat    = ChatRef(request.user_id, request.group_id)
    runtime = get_runtime(context)
    action, rest = _route(request.args, context)
    if action == "help":
        return segments(HELP_TEXT)
    if action == "status":
        if len(rest.split()) > 1:
            return segments("用法: /agent status [任务ID]")
        return segments(runtime.status_text(chat, rest, _actor(context, chat)))
    if action == "stop":
        if len(rest.split()) > 1:
            return command_result("用法: /agent stop [任务ID|all]", "error")
        stopped = await runtime.stop(chat, rest, _actor(context, chat))
        return command_result(
            _stopped_text(stopped, empty="没有可以停止的任务。"),
            "completed" if isinstance(stopped, list) and stopped else "error",
        )
    if action == "history":
        if rest:
            return segments("用法: /agent history")
        return segments(await runtime.history_text(chat))
    if action == "new":
        if rest:
            return command_result("用法: /agent new", "error")
        await runtime.sessions.clear(chat)
        return command_result("好，前面办过的事先放下，下一件从头开始。")
    if action == "undo":
        return (await _undo_command(context, runtime, chat, rest)).segments()
    if action == "model":
        return (await _model_command(context, runtime, chat, rest)).segments()
    if action == "schedule":
        return (await _schedule_command(context, runtime, chat, request.args)).segments()
    if action in {"approve", "reject"}:
        return (await _answer_command(context, runtime, action == "approve", rest)).segments()
    if action == "result":
        if not rest or len(rest.split()) > 1:
            return segments("用法: /agent result <任务ID>")
        result = await runtime.result_message(context, chat, rest)
        return segments(result) if isinstance(result, str) else result
    if action == "run":
        if not rest:
            return command_result("用法: /agent run <任务>", "error")
        config = load_agent_config(context)
        if not config.enabled:
            return command_result(_DISABLED_TIP, "error")
        message, task, status = await _start_and_wait(
            context,
            chat,
            request_text = rest,
            source       = "command",
            sender       = sender_display_name(request.event.get("sender")),
        )
        return (
            runtime.command_reply(task, message, status)
            if task is not None
            else command_result(message, "error")
        )
    return command_result(f"未知子命令: {action}\n\n{HELP_TEXT}", "error")


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    return get_runtime(context).migrate_owner(migration)
