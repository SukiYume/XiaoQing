"""提供 Codex 管理命令入口、受限的 sidecar 服务（arXiv 摘要、旅行明信片、agent 任务）和忘掉一个范围。"""

from __future__ import annotations

import asyncio
import hashlib
import re
from typing import Any

from core.sdk.address import parse_scope
from core.sdk.args import FLAG_VALUE, ParsedArgs, parse
from core.sdk.capabilities import service_text, service_timeout
from core.sdk.delivery import CommandOutcome, command_result
from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.sdk.router import CommandCatalogNode, get_context_command_root

from .arxiv_summary import enqueue_arxiv_summary_service as enqueue_arxiv_summary_service
from .config import MAX_INT64, load_plugin_config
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


def agent_session_label(scope: str) -> str:
    """用完整范围计算固定长度会话名，避免长通道地址的公共前缀碰撞。"""
    parse_scope(scope)
    return "agent-" + hashlib.sha256(scope.encode()).hexdigest()[:26]


_POSITIVE_INTEGER_RE = re.compile(r"[1-9][0-9]{0,18}")


async def init(context: PluginContextProtocol) -> None:
    """设置写错时插件在启动时就加载失败，不会带着默认的权限设置运行。"""

    load_plugin_config(context.get_settings_snapshot(), data_dir=context.data_dir)


async def shutdown(context: PluginContextProtocol) -> None:
    await shutdown_existing_manager()


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    manager = asyncio.run_coroutine_threadsafe(get_manager(context), migration.loop).result()
    return manager.migrate_session(
        migration,
        agent_session_label(migration.source_scope),
        agent_session_label(migration.target_scope),
    )


async def forget(scope: str, context: PluginContextProtocol) -> None:
    """Core 的忘掉一个范围（``plugin.json`` 的 ``forget``）：删掉 agent 在这个会话用的 Codex 会话。

    ``scope`` 是私聊或群聊范围，会话名由完整范围生成；里面是这个人或这个群交给
    agent 的编程任务原文和结果。别的会话是管理员自己用 ``/codex`` 建的，不属于哪个范围，不动。
    """

    manager = await get_manager(context)
    await manager.forget_session(agent_session_label(scope))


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
    request: dict[str, Any], context: PluginContextProtocol
) -> asyncio.Task[dict[str, Any]]:
    """xiaoqing_agent 的固定 Codex 入口：提交任务并交回 Task，结束后得到文本与图片路径。

    Codex 任务常要几分钟；在插件执行通道里等待会占住通道，所以只在这里启动。
    """

    user_id, group_id = (context.current_user_id, context.current_group_id)
    prompt  = service_text(request, "prompt")
    timeout = service_timeout(request, 86400)
    cwd     = request.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        raise ValueError("Codex cwd must be a string or None")
    manager = await get_manager(context)
    return manager.start_agent_task(
        agent_session_label(context.principal.scope),
        prompt,
        cwd_text        = (cwd or "").strip() or None,
        timeout_seconds = timeout,
        user_id         = user_id,
        group_id        = group_id,
        context         = context,
    )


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
        parsed, minimum_tokens=2, maximum_tokens=3, allowed_options=frozenset({"cwd", "C"})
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


def _subcommand_name(root: CommandCatalogNode | None, word: str) -> str:
    """``word`` 在 plugin.json 里对应的 ``/codex`` 子命令规范名；不是子命令或别名时返回空串。"""

    node = root.resolve_child(word) if root is not None else None
    return node.name if node is not None else ""


def _parse_job_id(value: str) -> int | None:
    if _POSITIVE_INTEGER_RE.fullmatch(value) is None:
        return None
    job_id = int(value)
    return job_id if job_id <= MAX_INT64 else None


async def _handle_create(
    manager: CodexQueueManager,
    parsed: ParsedArgs,
    root: CommandCatalogNode | None,
    *,
    user_id: int | str | None,
    group_id: int | str | None,
) -> CommandOutcome:
    cwd, error = _cwd_from_args(parsed)
    if error:
        return CommandOutcome(
            "error", result_text=f"{error}\n用法: /codex create <name> [cwd:<path>]"
        )
    if _subcommand_name(root, parsed.second):
        # 任务入口优先把这些词解析为管理命令，用它们命名的会话之后无法提交任务。
        return CommandOutcome(
            "error", result_text=f"会话名 {parsed.second} 是 /codex 的管理命令，请换一个名字。"
        )
    return await manager.create_session(parsed.second, cwd, user_id=user_id, group_id=group_id)


async def _handle_cancel(manager: CodexQueueManager, parsed: ParsedArgs) -> CommandOutcome:
    error = _shape_error(parsed, minimum_tokens=2, maximum_tokens=3)
    if error:
        return CommandOutcome("error", result_text=f"{error}\n用法: /codex cancel <name> [job_id]")
    job_id = None
    if len(parsed.tokens) == 3:
        job_id = _parse_job_id(parsed.get(2))
        if job_id is None:
            return CommandOutcome(
                "error", result_text="job_id 必须是 1 到 9223372036854775807 的 ASCII 十进制整数。"
            )
    return await manager.cancel(parsed.second, job_id)


async def _handle_delete(manager: CodexQueueManager, parsed: ParsedArgs) -> CommandOutcome:
    error = _shape_error(
        parsed,
        minimum_tokens  = 2,
        maximum_tokens  = 2,
        allowed_options = frozenset({"force", "protected"}),
    )
    if error:
        return CommandOutcome(
            "error", result_text=f"{error}\n用法: /codex delete <name> [--force] [--protected]"
        )
    if any(value != FLAG_VALUE for value in parsed.options.values()):
        return CommandOutcome("error", result_text="--force 和 --protected 是无值标志。")
    return await manager.delete_session(
        parsed.second, force=parsed.has("force"), allow_protected=parsed.has("protected")
    )


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    raw  = request.args.strip()
    root = get_context_command_root(context, "codex.codex")
    if not raw or _subcommand_name(root, raw) == "help":
        return command_result(HELP_TEXT)

    # 管理命令按首个参数认，引号包着或后面多出参数时也是；带参数的 help 和其他首词都当会话名
    parsed     = parse(raw)
    subcommand = _subcommand_name(root, parsed.first)
    user_id, group_id = (request.user_id, request.group_id)
    manager = await get_manager(context)

    if subcommand == "create":
        message = await _handle_create(manager, parsed, root, user_id=user_id, group_id=group_id)
        return message.segments()
    if subcommand == "list":
        error = _shape_error(parsed, minimum_tokens=1, maximum_tokens=1)
        return segments(error or await manager.list_sessions())
    if subcommand == "status":
        error = _shape_error(parsed, minimum_tokens=1, maximum_tokens=2)
        return segments(error or await manager.status(parsed.second or None))
    if subcommand == "cancel":
        return (await _handle_cancel(manager, parsed)).segments()
    if subcommand == "clear":
        error = _shape_error(parsed, minimum_tokens=2, maximum_tokens=2)
        return (
            command_result(error, "error")
            if error
            else (await manager.clear_queue(parsed.second)).segments()
        )
    if subcommand == "delete":
        return (await _handle_delete(manager, parsed)).segments()

    task_parts = raw.split(maxsplit=1)
    if len(task_parts) != 2:
        return command_result(f"缺少任务内容。用法: /codex {raw} <任务>", "error")
    label, prompt = task_parts
    return (
        await manager.enqueue(label, prompt, user_id=user_id, group_id=group_id, context=context)
    ).segments()
