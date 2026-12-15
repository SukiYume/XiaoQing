"""发起人自己的定时任务：排一件以后去办的事、让任务过一阵自己醒来接着做、列出和取消。

定时任务存在 Core 的用户日程表里（``context.capabilities.user_schedules``，只在私聊里签发），到点时
Core 以发起人此刻的身份调用 ``agent.run_schedule``，变成一次无人值守的任务（见 ``main.run_schedule``）。
每条的 ``data`` 是 agent 自己的字段：

- ``kind``：``task``（``schedule_task`` 排的）或 ``wake``（``wake_me``，接着同一个办事会话做）；
- ``request_texts``：发起人排这件事的那一轮说的原话和补充（旧→新），到点时照样交给插件核对；
- ``chain``：这一串的第一条（空串表示就是它自己），免问清单按它记；``depth``：这一串叫醒过几次；
- ``on_time``：结果一出来就发给他，不递进账本；``repeat``：once、daily、weekdays、weekly、monthly；
- ``created_by``：排它的任务 ID。

时间按配置时区写成 ``YYYY-MM-DD HH:MM``；排好后的回报写出实际的下一次运行时刻，模型照它交代。
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from core.shared.constants import now_in_configured_timezone

from .approvals import ApprovalStore
from .tools import Tool, ToolEnv, ToolError, ToolResult, object_schema, string_arg

REPEATS = ("once", "daily", "weekdays", "weekly", "monthly")
# 这一串最多接着叫醒自己几次：一件事等不来结果时，到这里就把现状告诉发起人。
MAX_WAKE_DEPTH     = 12
_MAX_WAKE_MINUTES  = 7 * 24 * 60
_MAX_REQUEST_TEXTS = 4
_MAX_REQUEST_CHARS = 300
_AT_FORMATS        = ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M")
_WEEKDAYS          = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_WORDS     = "一二三四五六日"


def configured_zone(context: Any) -> ZoneInfo:
    zone = now_in_configured_timezone(context).tzinfo
    return zone if isinstance(zone, ZoneInfo) else ZoneInfo("UTC")


def parse_at(raw: str, zone: ZoneInfo) -> datetime:
    """模型写的时刻（配置时区的 ``YYYY-MM-DD HH:MM``）；写法不对时说清该怎么写。"""

    for pattern in _AT_FORMATS:
        try:
            return datetime.strptime(raw.strip(), pattern).replace(tzinfo=zone)
        except ValueError:
            continue
    raise ToolError(
        f"at 要写成 YYYY-MM-DD HH:MM（{zone.key} 时间），比如 2026-11-27 09:00；收到的是 {raw!r}"
    )


def trigger_for(at: datetime, repeat: str) -> dict[str, Any]:
    """只办一次的到 ``at`` 那一刻；重复的按 ``at`` 的钟点，每周按那天是周几，每月按那天是几号。"""

    if repeat == "once":
        return {"at": at.timestamp()}
    cron: dict[str, Any] = {"hour": at.hour, "minute": at.minute}
    if repeat == "weekdays":
        cron["day_of_week"] = "mon-fri"
    elif repeat == "weekly":
        cron["day_of_week"] = _WEEKDAYS[at.weekday()]
    elif repeat == "monthly":
        cron["day"] = at.day
    return {"cron": cron}


def repeat_words(entry: dict[str, Any], zone: ZoneInfo) -> str:
    """怎么重复：只办一次的是空串。"""

    repeat = str((entry.get("data") or {}).get("repeat") or "once")
    nxt    = datetime.fromtimestamp(entry["next_run_at"], zone)
    return {
        "once"    : "",
        "daily"   : f"每天 {nxt:%H:%M}",
        "weekdays": f"工作日每天 {nxt:%H:%M}",
        "weekly"  : f"每周{_WEEKDAY_WORDS[nxt.weekday()]} {nxt:%H:%M}",
        "monthly" : f"每月 {nxt.day} 号 {nxt:%H:%M}",
    }.get(repeat, "")


def describe(entry: dict[str, Any], zone: ZoneInfo) -> str:
    """一条定时任务的一行：编号、怎么重复、下一次什么时候、要做的事。"""

    nxt  = datetime.fromtimestamp(entry["next_run_at"], zone)
    when = f"{nxt:%Y-%m-%d %H:%M}（周{_WEEKDAY_WORDS[nxt.weekday()]}）"
    kind = "叫醒自己接着做" if (entry.get("data") or {}).get("kind") == "wake" else "要做"
    rule = repeat_words(entry, zone)
    return f"[{entry['id']}] {rule + '，' if rule else ''}下次 {when}，{kind}：{entry['task']}"


def _person_words(env: ToolEnv) -> list[str]:
    """发起人为排这件事说的原话（旧→新）：这一轮的原话和补充，没人在场的一轮再加上排它时的原话。
    到点时交给插件核对写入出自他的话；会话里前几轮别的请求不算。"""

    unattended = env.task.unattended
    earlier    = unattended.words[:-1] if unattended is not None else ()
    texts      = [*earlier, env.task.request_text, *env.user_updates]
    return [text.strip()[:_MAX_REQUEST_CHARS] for text in texts if text.strip()][
        -_MAX_REQUEST_TEXTS:
    ]


def _service(env: ToolEnv) -> Any:
    service = env.context.capabilities.user_schedules
    if service is None:
        raise ToolError("定时任务只能在和发起人的私聊里排。")
    return service


async def _create(env: ToolEnv, trigger: dict[str, Any], task: str, data: dict[str, Any]) -> Any:
    try:
        return await _service(env).create(trigger, task, data)
    except ValueError as exc:
        raise ToolError(f"没排上：{exc}") from exc


async def _schedule_task(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    zone   = configured_zone(env.context)
    at     = parse_at(string_arg(args, "at"), zone)
    repeat = args.get("repeat") or "once"
    if repeat not in REPEATS:
        raise ToolError(f"repeat 只能是 {'、'.join(REPEATS)} 之一")
    data = {
        "kind"         : "task",
        "request_texts": _person_words(env),
        "chain"        : "",
        "depth"        : 0,
        "on_time"      : args.get("on_time") is True,
        "repeat"       : repeat,
        "created_by"   : env.task.task_id,
    }
    entry = await _create(env, trigger_for(at, repeat), string_arg(args, "task").strip(), data)
    return ToolResult(
        f"排好了：{describe(entry, zone)}。到时候没有人在场：查询照常做，写入和对外的动作会先问他。"
    )


async def _wake_me(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    minutes = args.get("minutes")
    if isinstance(minutes, bool) or not isinstance(minutes, (int, float)) or minutes <= 0:
        raise ToolError("minutes 要是正数")
    if minutes > _MAX_WAKE_MINUTES:
        raise ToolError("最多叫醒到 7 天以后；更久的事用 schedule_task 排")
    unattended = env.task.unattended
    depth      = unattended.depth + 1 if unattended is not None else 0
    if depth > MAX_WAKE_DEPTH:
        raise ToolError(
            f"这件事已经接着叫醒自己 {MAX_WAKE_DEPTH} 次了，不再叫醒：把现在的情况告诉发起人。"
        )
    note = string_arg(args, "note").strip()
    data = {
        "kind"         : "wake",
        "request_texts": _person_words(env),
        "chain"        : unattended.chain if unattended is not None else "",
        "depth"        : depth,
        "on_time"      : True,
        "repeat"       : "once",
        "created_by"   : env.task.task_id,
    }
    entry = await _create(env, {"at": time.time() + float(minutes) * 60}, note, data)
    reply = f"好，{describe(entry, configured_zone(env.context))}。"
    if unattended is not None:
        env.woke_later = True
        reply += "这一轮结束时不发消息给他，醒来那一轮再说；现在就要让他知道的用 send_message。"
    return ToolResult(reply)


async def _list_schedules(env: ToolEnv, _args: dict[str, Any]) -> ToolResult:
    entries = await _service(env).entries()
    if not entries:
        return ToolResult("他现在没有排着的定时任务。")
    zone = configured_zone(env.context)
    return ToolResult("\n".join(describe(entry, zone) for entry in entries))


async def _cancel_schedule(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    schedule_id = string_arg(args, "id").strip().strip("[]")
    if not await cancel_own(_service(env), env.approvals, env.task.chat.owner, schedule_id):
        raise ToolError(f"他没有编号为 {schedule_id} 的定时任务；用 list_schedules 看看现有的。")
    return ToolResult(f"取消了定时任务 [{schedule_id}]。")


def live_chains(entries: list[dict[str, Any]]) -> set[str]:
    """还排着的定时任务各属于哪一串：免问清单只留这些串的。"""

    return {str((entry.get("data") or {}).get("chain") or entry["id"]) for entry in entries}


async def cancel_own(
    service: Any, approvals: ApprovalStore, owner: int | str, schedule_id: str
) -> bool:
    """删掉 ``owner`` 自己的一条定时任务，再去掉已经没有任务的那几串的免问清单；没有这一条时返回假。

    ``service`` 是 Core 为他签发的定时任务能力，``cancel_schedule`` 工具、``/agent schedule cancel``
    和“小青”页上的删除都走这里。
    """

    if not await service.cancel(schedule_id):
        return False
    await approvals.keep_chains(owner, live_chains(await service.entries()))
    return True


def schedule_tools(env: ToolEnv) -> dict[str, Tool]:
    """私聊里才有（Core 只在私聊里签发日程表）；没人在场的运行里不能排新事、不能取消，只能叫醒自己。"""

    if env.context.capabilities.user_schedules is None:
        return {}
    attended = env.task.unattended is None
    tools    = [
        Tool(
            "schedule_task",
            "替发起人排一件以后某个时候去办的事（他说明天、下周一、每天早上帮他办什么时）：到点时你自己去办，"
            "办完告诉他。只是提醒他自己去做某件事时用命令里现成的提醒功能，不用这个。"
            "at 写第一次去办的时刻，格式 YYYY-MM-DD HH:MM，按“当前时间”里的时区。"
            "repeat 不填就是只办一次；要重复写 daily、weekdays、weekly（按 at 那天是周几）或 monthly（按 at 那天是几号）。"
            "task 用一句话写清到时候要做什么、怎么交代给他。on_time 为 true 时结果一出来就发给他"
            "（他点名几点要看到时），不填时结果在他方便的时候说。回报会写出实际的下一次时间，照它告诉发起人。",
            object_schema(
                {
                    "at"     : {"type": "string", "description": "YYYY-MM-DD HH:MM"},
                    "task"   : {"type": "string"},
                    "repeat" : {"type": "string", "enum": list(REPEATS)},
                    "on_time": {"type": "boolean"},
                },
                ["at", "task"],
            ),
            _schedule_task,
        ),
        Tool(
            "wake_me",
            "过一段时间自己醒来，接着这个办事会话做（比如过二十分钟再看作业跑完没有）：minutes 是多少分钟后，"
            "note 写醒来时要接着做什么。醒来时没有人在场：查询照常做；写入、删除、对外发送、运行代码的命令和本机、"
            "服务器、Codex 工具都先记成待批准项，等发起人点头。",
            object_schema(
                {"minutes": {"type": "number"}, "note": {"type": "string"}}, ["minutes", "note"]
            ),
            _wake_me,
        ),
        Tool(
            "list_schedules",
            "列出发起人排着的定时任务：编号、怎么重复、下一次时间和要做的事。",
            object_schema({}),
            _list_schedules,
        ),
        Tool(
            "cancel_schedule",
            "取消发起人的一条定时任务；id 填 list_schedules 给出的编号。",
            object_schema({"id": {"type": "string"}}, ["id"]),
            _cancel_schedule,
        ),
    ]
    held = set() if attended else {"schedule_task", "cancel_schedule"}
    return {tool.name: tool for tool in tools if tool.name not in held}
