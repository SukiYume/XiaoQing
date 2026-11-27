"""提供 Codex 管理命令入口、受限的 sidecar 服务（arXiv 摘要、旅行明信片、agent 任务）和忘掉一个范围。"""

from __future__ import annotations

import asyncio
import re
from typing import Any, cast

from core.args import FLAG_VALUE, ParsedArgs, parse
from core.interfaces import PluginContextProtocol
from core.plugin_base import segments

from .arxiv_summary import enqueue_or_replay_arxiv_summary
from .config import MAX_INT64
from .manager import CodexQueueManager, get_manager, shutdown_existing_manager

HELP_TEXT = """Codex 会话队列:
/codex create <name> [cwd:<path>]  创建会话，默认目录由插件配置决定
/codex <name> <任务>              向指定会话追加任务
/codex list                       查看会话
/codex status [name]              查看状态
/codex cancel <name> [job_id]      取消运行中任务，或移除排队任务
/codex clear <name>                清空排队任务
/codex delete <name> [--force] [--protected]  删除会话并归档历史

路径建议统一输入 / 斜杠，例如 C:/workspace/project。插件会按 bot 所在系统解析。"""

# xiaoqing_agent 给每个 QQ 会话用的 Codex 会话名是这个前缀加会话 ID（见 README“小青 agent 任务”）
AGENT_SESSION_PREFIX = "agent-"
_HELP_WORDS          = frozenset({"help", "帮助", "?"})
_SUBCOMMANDS         = {
    **dict.fromkeys(("create", "new", "创建"), "create"),
    **dict.fromkeys(("list", "ls", "列表"), "list"),
    **dict.fromkeys(("status", "状态"), "status"),
    **dict.fromkeys(("cancel", "stop", "取消", "停止"), "cancel"),
    **dict.fromkeys(("clear", "清空"), "clear"),
    **dict.fromkeys(("delete", "del", "remove", "rm", "删除"), "delete"),
}
_POSITIVE_INTEGER_RE = re.compile(r"[1-9][0-9]{0,18}")


def _message(text: str) -> list[dict[str, Any]]:
    """收口 core 消息构造器的动态返回类型。"""

    return cast(list[dict[str, Any]], segments(text))


async def shutdown(_context: PluginContextProtocol | None = None) -> None:
    await shutdown_existing_manager()


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：删掉 agent 在这个会话用的 Codex 会话。

    ``scope`` 是 ``u<QQ号>`` / ``g<群号>``，会话名是 ``agent-<scope>``；里面是这个人或这个群交给
    agent 的编程任务原文和结果。别的会话是管理员自己用 ``/codex`` 建的，不属于哪个范围，不动。
    """

    manager = await get_manager(context)
    await manager.forget_session(f"{AGENT_SESSION_PREFIX}{scope}")


async def enqueue_arxiv_summary_service(
    date: str,
    links: list[str],
    user_id: int | None,
    group_id: int | None,
    context: PluginContextProtocol,
) -> str:
    """codex.enqueue_arxiv_summary 服务入口（manifest 约定 context 放最后）：提交或重放当日 arXiv 摘要任务。"""

    return await enqueue_or_replay_arxiv_summary(
        context, date=date, links=links, user_id=user_id, group_id=group_id
    )


async def travel_postcards_service(request: dict, context: PluginContextProtocol) -> asyncio.Task:
    """在专用会话生成旅行图，成品交回生活插件收录。"""
    manager = await get_manager(context)
    return manager.start_agent_task(
        "life-travel",
        request["prompt"],
        cwd_text         = None,
        timeout_seconds  = 1800,
        user_id          = None,
        group_id         = None,
        context          = context,
        source           = "xiaoqing_life",
        input_images     = request["references"],
        delivery_targets = (),
        model            = manager.config.travel_model,
    )


async def agent_task_service(
    request: dict[str, Any],
    context: PluginContextProtocol,
) -> asyncio.Task[dict[str, Any]]:
    """xiaoqing_agent 的固定 Codex 入口：提交任务并交回 Task，结束后得到文本与图片路径。

    Codex 任务常要几分钟；在插件执行通道里等待会占住通道，所以只在这里启动。
    """

    user_id, group_id = _event_user_group({}, context)
    manager = await get_manager(context)
    return manager.start_agent_task(
        str(request.get("session") or ""),
        str(request.get("prompt") or ""),
        cwd_text        = request.get("cwd") if isinstance(request.get("cwd"), str) else None,
        timeout_seconds = float(request.get("timeout_seconds") or 0) or 600.0,
        user_id         = user_id,
        group_id        = group_id,
        context         = context,
    )


def _positive_id(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def _event_user_group(
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> tuple[int | None, int | None]:
    """优先使用本次事件身份；畸形字段回退到 core 已校验的上下文身份。"""

    user_id = _positive_id(event.get("user_id")) or _positive_id(
        getattr(context, "current_user_id", None)
    )
    group_id = _positive_id(event.get("group_id")) or _positive_id(
        getattr(context, "current_group_id", None)
    )
    return user_id, group_id


def _shape_error(
    parsed: ParsedArgs,
    *,
    minimum_tokens: int,
    maximum_tokens: int,
    allowed_options: frozenset[str] = frozenset(),
) -> str | None:
    unknown = sorted(set(parsed.options) - allowed_options)
    if unknown:
        return f"不支持的选项: {', '.join('--' + item for item in unknown)}"
    if not minimum_tokens <= len(parsed.tokens) <= maximum_tokens:
        return "参数数量不正确。"
    return None


def _cwd_from_args(parsed: ParsedArgs) -> tuple[str | None, str | None]:
    """解析 create 的唯一 cwd 来源，拒绝互相覆盖的多种写法。"""

    error = _shape_error(
        parsed,
        minimum_tokens  = 2,
        maximum_tokens  = 3,
        allowed_options = frozenset({"cwd", "C"}),
    )
    if error:
        return None, error

    values = [parsed.opt(key) for key in ("cwd", "C") if parsed.has(key)]
    if len(parsed.tokens) == 3:
        token   = parsed.tokens[2]
        lowered = token.casefold()
        if lowered.startswith("cwd:") or lowered.startswith("cwd="):
            values.append(token[4:])
        else:
            return None, "工作目录必须使用 cwd:<绝对路径>、--cwd 或 -C。"
    if len(values) > 1:
        return None, "工作目录只能指定一次。"
    if values and (not values[0].strip() or values[0] == FLAG_VALUE):
        return None, "工作目录选项缺少路径。"
    return (values[0] if values else None), None


def _parse_job_id(value: str) -> int | None:
    if _POSITIVE_INTEGER_RE.fullmatch(value) is None:
        return None
    job_id = int(value)
    return job_id if job_id <= MAX_INT64 else None


async def _handle_create(
    manager: CodexQueueManager,
    parsed: ParsedArgs,
    *,
    user_id: int | None,
    group_id: int | None,
) -> str:
    cwd, error = _cwd_from_args(parsed)
    if error:
        return f"{error}\n用法: /codex create <name> [cwd:<path>]"
    if parsed.second.casefold() in _SUBCOMMANDS or parsed.second.casefold() in _HELP_WORDS:
        # 任务入口优先把这些词解析为管理命令，用它们命名的会话之后无法提交任务。
        return f"会话名 {parsed.second} 是 /codex 的管理命令，请换一个名字。"
    return await manager.create_session(
        parsed.second,
        cwd,
        user_id  = user_id,
        group_id = group_id,
    )


async def _handle_list(manager: CodexQueueManager, parsed: ParsedArgs) -> str:
    error = _shape_error(parsed, minimum_tokens=1, maximum_tokens=1)
    return error or await manager.list_sessions()


async def _handle_status(manager: CodexQueueManager, parsed: ParsedArgs) -> str:
    error = _shape_error(parsed, minimum_tokens=1, maximum_tokens=2)
    return error or await manager.status(parsed.second or None)


async def _handle_cancel(manager: CodexQueueManager, parsed: ParsedArgs) -> str:
    error = _shape_error(parsed, minimum_tokens=2, maximum_tokens=3)
    if error:
        return f"{error}\n用法: /codex cancel <name> [job_id]"
    job_id = None
    if len(parsed.tokens) == 3:
        job_id = _parse_job_id(parsed.get(2))
        if job_id is None:
            return "job_id 必须是 1 到 9223372036854775807 的 ASCII 十进制整数。"
    return await manager.cancel(parsed.second, job_id)


async def _handle_clear(manager: CodexQueueManager, parsed: ParsedArgs) -> str:
    error = _shape_error(parsed, minimum_tokens=2, maximum_tokens=2)
    return error or await manager.clear_queue(parsed.second)


async def _handle_delete(manager: CodexQueueManager, parsed: ParsedArgs) -> str:
    error = _shape_error(
        parsed,
        minimum_tokens  = 2,
        maximum_tokens  = 2,
        allowed_options = frozenset({"force", "protected"}),
    )
    if error:
        return f"{error}\n用法: /codex delete <name> [--force] [--protected]"
    if any(value != FLAG_VALUE for value in parsed.options.values()):
        return "--force 和 --protected 是无值标志。"
    return await manager.delete_session(
        parsed.second,
        force           = parsed.has("force"),
        allow_protected = parsed.has("protected"),
    )


async def handle(
    command: str,
    args: str,
    event: dict[str, Any],
    context: PluginContextProtocol,
) -> list[dict[str, Any]]:
    # 未预期异常统一交给 Dispatcher 生成公开错误回复，插件入口不重复包装。
    del command
    raw = (args or "").strip()
    if not raw or raw.lower() in _HELP_WORDS:
        return _message(HELP_TEXT)

    parsed     = parse(raw)
    subcommand = _SUBCOMMANDS.get(parsed.first.casefold())
    user_id, group_id = _event_user_group(event, context)
    manager = await get_manager(context)

    if subcommand == "create":
        message = await _handle_create(
            manager,
            parsed,
            user_id  = user_id,
            group_id = group_id,
        )
        return _message(message)
    if subcommand == "list":
        return _message(await _handle_list(manager, parsed))
    if subcommand == "status":
        return _message(await _handle_status(manager, parsed))
    if subcommand == "cancel":
        return _message(await _handle_cancel(manager, parsed))
    if subcommand == "clear":
        return _message(await _handle_clear(manager, parsed))
    if subcommand == "delete":
        return _message(await _handle_delete(manager, parsed))

    task_parts = raw.split(maxsplit=1)
    if len(task_parts) != 2:
        return _message(f"缺少任务内容。用法: /codex {raw} <任务>")
    label, prompt = task_parts
    return _message(
        await manager.enqueue(
            label,
            prompt,
            user_id  = user_id,
            group_id = group_id,
            context  = context,
        )
    )
