"""agent 可以调用的工具：定义给模型看的函数说明，并在工作目录里真实执行。"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import os
import re
import time
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from typing import Any, Literal, TextIO

from core.sdk.ai import AIError, AIMessageAdapter, image_data_url
from core.sdk.delivery import CommandOutcome, DeliverySegments
from core.sdk.plugin_base import file_uri_to_path
from core.sdk.router import (
    CommandCatalogNode,
    CommandInvocation,
    command_access,
    resolve_catalog_invocation,
    resolve_command_text,
)
from core.shared.lifecycle import to_thread_owned
from core.shared.process_tree import ProcessResult, run_process, smart_decode
from core.shared.text import MIN_REDACT_CHARS, head_tail_preview

from . import receipts
from .approvals import (
    HELD_TOOLS,
    Approval,
    ApprovalStore,
    call_key,
    fits_one_message,
    new_approval_id,
    runs_unattended,
)
from .config import AgentConfig
from .processes import MAX_RUNNING, BackgroundProcess, ProcessTable
from .prompts import command_allowed
from .shells import ShellSpec
from .tasks import AgentTask, Outcome

ToolHandler = Callable[["ToolEnv", dict[str, Any]], Awaitable["ToolResult"]]

_PLAN_STATUSES       = ("pending", "in_progress", "done")
_MAX_PLAN_STEPS      = 20
_MAX_WAIT_SECONDS    = 600.0
_MAX_PROGRESS        = 8
_PROGRESS_INTERVAL   = 15.0
_MAX_CHANGED_FILES   = 30
_MAX_SCANNED_ENTRIES = 5000
_MAX_WRITE_CHARS     = 2_000_000
_MAX_CATALOG_LINES   = 40
_MAX_LINE_CHARS      = 1000
_READ_CHUNK          = 1 << 20
_TRUNCATION_MARKER   = "\n…（中间输出已省略）…\n"
_CATALOG_CODE_RE     = re.compile(r"命令码：([^；\s]+)；")
_MAX_BATCH_COMMANDS  = 20
_NOTES_STOP          = "没有执行：发起人刚补充了要求，剩下的命令按新要求重新安排。"
_MAX_POLL_SECONDS    = 30
# 会话工作目录里放内部产物的子目录：run_python 的脚本、超长输出的全文和后台进程的日志。
_XIAOQING_DIR = ".xiaoqing"
# 按写入处理（去重、先给说明、没完成就停下）的命令性质：改数据的、删数据的、以她的身份对外发出的和
# 运行参数里的代码的。
WRITE_EFFECTS = frozenset({"write", "delete", "send", "execute"})


@dataclass(slots=True)
class ToolResult:
    content        : str
    final          : Outcome | None                                = None
    state          : Literal["ok", "error", "accepted", "blocked"] = "ok"
    command_outcome: CommandOutcome | None                         = None
    truncated      : bool                                          = False
    # 写入没有完成（失败或待确认）：同一轮里排在后面的调用按原计划已不成立，不再执行。
    halts_batch: bool = False


@dataclass(frozen=True, slots=True)
class Tool:
    name       : str
    description: str
    parameters : dict[str, Any]
    handler    : ToolHandler

    def schema(self) -> dict[str, Any]:
        return {
            "type"    : "function",
            "function": {
                "name"       : self.name,
                "description": self.description,
                "parameters" : self.parameters,
            },
        }


@dataclass(slots=True)
class ToolEnv:
    """一次任务内工具共享的环境；``deadline`` 是任务的时间预算用完的 monotonic 时刻，
    工具和模型调用都不超过它，收尾调用开始时顺延到自己的时限。"""

    context        : Any
    config         : AgentConfig
    task           : AgentTask
    workspace      : Path
    out_dir        : Path
    python         : str
    shell          : ShellSpec
    deadline       : float
    send_progress  : Callable[[str, list[str]], Awaitable[bool | None]]
    approvals      : ApprovalStore
    adapt_messages : AIMessageAdapter | None = None
    script_counter : int                     = 0
    media_counter  : int                     = 0
    command_counter: int                     = 0
    output_counter : int                     = 0
    # 本次命令返回的本地文件；发起人不能读写本机文件时，只能发出这些和产出目录里的文件。
    command_files: set[Path] = field(default_factory=set)
    # 执行中交给模型的补充要求（含 Bot 管理员和群友的）：写进办事会话和统一记忆，也交给插件核对字段来源。
    user_updates: list[str] = field(default_factory=list)
    # 本轮原话之前发起人说过的原话（旧→新）：这个办事会话前几轮的，无人值守时还有排这件事时说的，
    # 同意待批准项时还有那一条存下来的；和本轮原话、补充一起交给插件核对字段来源。
    session_requests: tuple[str, ...] = ()
    # 本任务里已经成功执行的写入命令（规范化后的命令 → 回报里的记录 ID）：完全相同的不再执行第二遍。
    writes: dict[str, str] = field(default_factory=dict)
    # 本轮可直接执行命令的服务：分流选定或用 xiaoqing_commands 查过用法的；其他服务先查再用。
    selected_plugins: set[str] = field(default_factory=set)
    # 其中命令说明写在系统提示里的：上下文压缩以后只有它们的说明还在，其余的回到“先查再用”。
    system_plugins: frozenset[str] = frozenset()
    # 本轮选用或查过的服务，随该轮保存和裁剪。
    catalog_plugins: set[str] = field(default_factory=set)
    # 每项未决写入以命令码和参数区分，插件给出的确认命令指向原写入。
    unresolved_commands: dict[str, str] = field(default_factory=dict)
    write_targets      : dict[str, str] = field(default_factory=dict)
    # 办事会话固定的模型；None 走 agent 路由。
    pinned_model: str | None = None
    # 模型调用次数与累计耗时、工具累计耗时（秒），任务结束时写进日志。
    model_calls  : int   = 0
    model_seconds: float = 0.0
    tool_seconds : float = 0.0
    # 这次任务里上下文压缩过：较早的消息已经换成进度摘要，任务结束时办事会话存压缩后的这份上下文。
    compacted: bool = False
    # 本任务里可以用 read_image 查看的图片（编号 → 本机文件）：本轮附图和 chat_history 翻到的。
    images: dict[str, Path] = field(default_factory=dict)
    # 无人值守的这次运行里新记下的待批准项；当面的私聊里发起人还没决定的待批准项（交给执行模型看，它决定不了）。
    held   : list[Approval] = field(default_factory=list)
    pending: list[Approval] = field(default_factory=list)
    # 这一轮他回答了已经过期或决定过的待批准项时，那几条存下来的调用（``call_key`` → 告诉他的那句）：
    # 这一轮里一模一样的调用不执行，免得照聊天里的原文把它重做一遍。只管这一轮。
    fenced: dict[str, str] = field(default_factory=dict)
    # 无人值守的这一轮又让自己过一阵醒来接着做：这一轮结束时不打扰发起人。
    woke_later: bool = False
    # 本任务执行过的带凭据命令（清单里 ``secret_args``）的凭据（``secret_values``）：任务结束时从办事
    # 记录、聊天记录和统一记忆里隐去（``runtime.AgentRuntime._redact_turn``）。
    secrets: set[str] = field(default_factory=set)
    # 本任务启动过的后台进程；任务结束时整棵进程树全部回收。
    processes: ProcessTable = field(default_factory=ProcessTable)

    def remaining(self) -> float:
        return self.deadline - time.monotonic()

    def next_step_blocker(self) -> str:
        if self.task.steps >= self.config.max_steps:
            return "超出步数预算"
        if self.remaining() <= 5:
            return "超出时间预算"
        return ""

    def image_ref(self, path: Path) -> str:
        """给一张图片编号：由文件本身决定，同一个文件在哪一轮、哪个任务里都是同一个编号。

        办事会话会保留前几轮工具回报里的编号；按顺序编号的话，下一轮同一个编号可能指向别的图。
        """

        resolved         = path.resolve()
        ref              = image_ref(resolved)
        self.images[ref] = resolved
        return ref


def image_ref(path: Path) -> str:
    """图片编号只由文件路径决定（48 位摘要），不依赖登记顺序：哪个任务算出来都一样。"""

    digest = hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()
    return f"img-{digest[:12]}"


class ToolError(Exception):
    """可直接反馈给模型的工具错误。"""


def _halted(content: str) -> ToolResult:
    """没有执行、后面排着的调用也不再执行的回报。"""

    return ToolResult(content, state="blocked", halts_batch=True)


def object_schema(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type"                : "object",
        "properties"          : properties,
        "required"            : required or [],
        "additionalProperties": False,
    }


_TIMEOUT_PROPERTY = {
    "type"       : "integer",
    "description": "最长运行秒数；不填用默认值。耗时操作请按需调大。",
}
_FILES_PROPERTY = {
    "type"       : "array",
    "items"      : {"type": "string"},
    "description": "要随消息发送的图片或文件路径（相对工作目录或绝对路径）。",
}


def truncate(text: str, limit: int) -> str:
    return head_tail_preview(text, limit, marker=_TRUNCATION_MARKER)


def string_arg(args: dict[str, Any], name: str, *, required: bool = True) -> str:
    value = args.get(name)
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ToolError(f"参数 {name} 必须是非空字符串")
    return value


def _files_arg(args: dict[str, Any]) -> list[str]:
    value = args.get("files")
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ToolError("files 必须是路径字符串列表")
    return [item for item in value if item.strip()]


def _positive_int_arg(args: dict[str, Any], name: str) -> int | None:
    """可选的正整数参数；没填或填的不是正整数时为 None，由调用处取默认值。"""

    value = args.get(name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def resolve_path(env: ToolEnv, raw: str) -> Path:
    path = Path(raw.strip()).expanduser()
    return path if path.is_absolute() else env.workspace / path


def _ensure_local(env: ToolEnv) -> None:
    """本机工具每次调用前都向 Core 复核，发起人失去 ``/shell`` 的权限后同一任务里也立即失效。"""

    service = env.context.capabilities.local_tools
    if service is None:
        raise ToolError("没有执行代码、读写本机文件的权限。")
    try:
        service()
    except PermissionError as exc:
        raise ToolError("发起人现在没有使用 /shell 的权限，不能再执行代码或读写本机文件。") from exc


def _local_allowed(env: ToolEnv) -> bool:
    try:
        _ensure_local(env)
    except ToolError:
        return False
    return True


def _outgoing_files(env: ToolEnv, items: list[str]) -> list[Path]:
    """要发送给用户的文件。读本机文件和 /shell 同权限：没有这项权限时只能发这次任务的产出。"""

    paths = [resolve_path(env, item) for item in items]
    if _local_allowed(env):
        return paths
    out_dir = env.out_dir.resolve()
    for path in paths:
        resolved = path.resolve()
        if resolved not in env.command_files and not resolved.is_relative_to(out_dir):
            raise ToolError(f"{path.name} 不是这次命令返回的文件，不能发送。")
    return paths


def _timeout(env: ToolEnv, requested: Any) -> float:
    remaining = env.remaining()
    if remaining < 3:
        raise ToolError("任务时间预算快用完了，请直接用 final_answer 交付已有结果")
    value = env.config.tool_timeout_seconds
    if isinstance(requested, (int, float)) and not isinstance(requested, bool) and requested > 0:
        value = float(requested)
    return max(1.0, min(value, env.config.max_tool_timeout_seconds, remaining - 2))


def _snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """记录工作目录文件的 (mtime, size)，用于告诉模型这一步产出了什么。"""

    entries: dict[str, tuple[int, int]] = {}
    scanned                             = 0
    for current, dirs, files in os.walk(root):
        dirs[:] = [name for name in dirs if name != _XIAOQING_DIR and not name.startswith(".git")]
        for name in files:
            scanned += 1
            if scanned > _MAX_SCANNED_ENTRIES:
                return entries
            path = Path(current) / name
            try:
                stat = path.stat()
            except OSError:
                continue
            entries[str(path.relative_to(root))] = (stat.st_mtime_ns, stat.st_size)
    return entries


def _changed(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    changed = [name for name, state in after.items() if before.get(name) != state]
    return sorted(changed)[:_MAX_CHANGED_FILES]


async def _preview(env: ToolEnv, *parts: tuple[str, str, int]) -> str:
    """一次调用的几段输出（标题、正文、字数预算）各自连标题截到预算以内，拼在一起交给模型。

    有截断时把截断前的几段存进一个文件，末尾说明在哪里、怎么看省略的部分。文件里第一段不带标题，
    行号就是这段输出自己的行号；后面的段接着写，各以标题开头。看它要用 ``read_file``，此刻不能读
    本机文件的任务只截断，不存也不提。文件写不了时也只截断：命令已经执行过，结果照常回报。
    """

    full  = "\n".join(title + text for title, text, _limit in parts)
    shown = "\n".join(truncate(title + text, limit) for title, text, limit in parts)
    if shown == full or not _local_allowed(env):
        return shown
    env.output_counter += 1
    name  = f"{env.task.task_id}-{env.output_counter:02d}.log"
    path  = env.workspace / _XIAOQING_DIR / "outputs" / name
    saved = full.removeprefix(parts[0][0])[:_MAX_WRITE_CHARS]
    try:
        await to_thread_owned(path.parent.mkdir, parents=True, exist_ok=True)
        await to_thread_owned(path.write_bytes, saved.encode("utf-8"))
    except OSError:
        return shown
    return (
        f"{shown}\n（截断前的输出存在 {path}，共 {_line_span(saved)} 行；"
        "中间省略的部分用 read_file 指定 start_line 和 limit 看）"
    )


async def _format_process(env: ToolEnv, result: ProcessResult, changed: list[str]) -> str:
    if result.timed_out:
        status = "超时，进程已终止"
    elif result.output_limited:
        status = "输出过大，进程已终止"
    else:
        status = f"exit_code={result.exit_code}"
    limit                               = env.config.max_tool_output_chars
    outputs: list[tuple[str, str, int]] = []
    if result.stdout.strip():
        outputs.append(("stdout:\n", result.stdout.rstrip(), int(limit * 0.7)))
    if result.stderr.strip():
        outputs.append(("stderr:\n", result.stderr.rstrip(), int(limit * 0.3)))
    parts = [status, await _preview(env, *outputs) if outputs else "（没有输出）"]
    if changed:
        parts.append("新增或修改的文件: " + ", ".join(changed))
    return "\n".join(parts)


def _child_env() -> dict[str, str]:
    """本机命令的环境变量：Python 按 UTF-8 即时输出，matplotlib 不开窗口。"""

    return {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8"      : "1",
        "PYTHONUNBUFFERED": "1",
        "MPLBACKEND"      : "Agg",
    }


async def _run_in_workspace(env: ToolEnv, argv: list[str], timeout: float) -> ToolResult:
    before = await asyncio.to_thread(_snapshot, env.workspace)
    result = await run_process(argv, cwd=env.workspace, timeout=timeout, env=_child_env())
    after  = await asyncio.to_thread(_snapshot, env.workspace)
    failed = result.timed_out or result.output_limited or result.exit_code != 0
    return ToolResult(
        await _format_process(env, result, _changed(before, after)),
        state="error" if failed else "ok",
    )


# ──────────────────── 基础工具 ────────────────────


async def _run_python(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    code    = string_arg(args, "code")
    timeout = _timeout(env, args.get("timeout_seconds"))
    env.script_counter += 1
    name   = f"{env.task.task_id}-{env.script_counter:02d}.py"
    script = env.workspace / _XIAOQING_DIR / "scripts" / name
    await asyncio.to_thread(script.parent.mkdir, parents=True, exist_ok=True)
    await asyncio.to_thread(script.write_text, code, encoding="utf-8")
    env.task.activity = "运行 Python"
    return await _run_in_workspace(env, [env.python, "-X", "utf8", str(script)], timeout)


async def _run_shell(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    command           = string_arg(args, "command")
    timeout           = _timeout(env, args.get("timeout_seconds"))
    env.task.activity = "运行命令"
    return await _run_in_workspace(env, env.shell.argv(command), timeout)


def _process_status(process: BackgroundProcess) -> str:
    if process.failure:
        state = f"exited（{process.failure}，整棵进程树已终止）"
    elif process.running:
        state = "running"
    elif process.stopped:
        state = "stopped"
    else:
        state = f"exited exit_code={process.exit_code}"
    return f"{process.proc_id}：{state}，运行 {process.elapsed:.0f} 秒，日志 {process.log}"


def _process_report(process: BackgroundProcess, max_chars: int) -> str:
    """一个后台进程的状态、日志总行数和日志末尾至多 ``max_chars`` 字。"""

    text = smart_decode(process.log.read_bytes())
    tail = text[-max_chars:].strip() or "（没有输出）"
    more = "（更早的用 read_file 读日志）" if len(text) > max_chars else ""
    return f"{_process_status(process)}，共 {_line_span(text)} 行。最新输出{more}：\n{tail}"


async def _process(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    env.task.activity = "管理后台进程"
    action            = args.get("action")
    if action == "start":
        command = string_arg(args, "command")
        cwd = resolve_path(env, string_arg(args, "cwd", required=False))
        running = [item.proc_id for item in env.processes.by_id.values() if item.running]
        if len(running) >= MAX_RUNNING:
            raise ToolError(
                f"已经有 {len(running)} 个后台进程在运行（{'、'.join(running)}），先停掉不用的再启动。"
            )
        started = await env.processes.start(
            env.task.task_id,
            env.shell.argv(command),
            cwd     = cwd,
            env     = _child_env(),
            log_dir = env.workspace / _XIAOQING_DIR / "procs",
        )
        return ToolResult(f"已启动 {started.proc_id}，PID {started.pid}，日志 {started.log}")
    if action not in ("poll", "stop"):
        raise ToolError("action 需为 start、poll 或 stop")
    proc_id = string_arg(args, "id", required=action == "stop").strip()
    if not proc_id:
        lines = [_process_status(item) for item in env.processes.by_id.values()]
        return ToolResult("\n".join(lines) or "这个任务没有启动过后台进程。")
    process = env.processes.by_id.get(proc_id)
    if process is None:
        raise ToolError(f"这个任务没有编号为 {proc_id} 的后台进程")
    if action == "stop":
        await process.stop()
    else:
        seconds = args.get("wait_seconds", 0)
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)):
            raise ToolError("wait_seconds 必须是数字")
        await process.wait(max(0.0, min(seconds, _MAX_POLL_SECONDS, env.remaining() - 5)))
    return ToolResult(
        await asyncio.to_thread(_process_report, process, env.config.max_tool_output_chars // 4)
    )


def _bounded_lines(stream: TextIO) -> Iterator[tuple[str, int]]:
    """逐行给出行文的开头（至多 ``_MAX_LINE_CHARS`` 字）和整行的字数，都不含行尾换行。

    每次读取都有上限：超长行（比如压成一行的 JSON）余下的部分读过即丢，不整行载入内存。
    """

    # 多读两个字符：刚好 _MAX_LINE_CHARS 字的行连同 \r\n 一次读完。
    while head := stream.readline(_MAX_LINE_CHARS + 2):
        length = len(head)
        end    = head[-2:]
        while not end.endswith("\n") and (piece := stream.readline(_READ_CHUNK)):
            length += len(piece)
            end = (end + piece)[-2:]
        length -= 2 if end == "\r\n" else end.endswith("\n")
        yield head[: min(length, _MAX_LINE_CHARS)], length


def _read_lines(path: Path, start_line: int, limit: int | None, max_chars: int) -> str:
    """从第 ``start_line`` 行起读到 ``limit`` 行或 ``max_chars`` 字为止（至少一行），每行标上行号。

    数行、跳行和读行都分块进行，大日志、大表格也不会整体载入内存。
    """

    if not path.is_file():
        raise ToolError(f"文件不存在: {path}")
    total = 0
    last  = b"\n"
    with path.open("rb") as binary:
        chunk = binary.read(4096)
        if b"\x00" in chunk:
            size = path.stat().st_size
            return f"{path} 是二进制文件，大小 {size} 字节。图片内容请使用 read_image。"
        while chunk:
            total += chunk.count(b"\n")
            last  = chunk[-1:]
            chunk = binary.read(_READ_CHUNK)
    # 末尾没有换行的最后一行也算一行。
    total += last != b"\n"
    if total == 0:
        return f"{path} 是空文件。"
    if start_line > total:
        return f"start_line 超出文件末尾：文件只有 {total} 行。"
    shown: list[str] = []
    used             = 0
    stop             = None if limit is None else start_line - 1 + limit
    # 换行只认 \n：行号和上面数出的总行数、edit_file 回报的行号是同一种数法。
    with path.open("r", encoding="utf-8", errors="replace", newline="\n") as stream:
        lines = islice(_bounded_lines(stream), start_line - 1, stop)
        for number, (text, length) in enumerate(lines, start_line):
            line = f"{number}: {text}"
            if length > _MAX_LINE_CHARS:
                line += f" …（这一行共 {length} 字，只显示前 {_MAX_LINE_CHARS} 字）"
            if shown and used + len(line) > max_chars:
                break
            shown.append(line)
            used += len(line) + 1
    end  = start_line + len(shown) - 1
    more = f"；用 start_line={end + 1} 继续读" if end < total else ""
    return "\n".join([*shown, f"（文件共 {total} 行，已显示第 {start_line}–{end} 行{more}）"])


async def _read_file(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    path       = resolve_path(env, string_arg(args, "path"))
    start_line = _positive_int_arg(args, "start_line") or 1
    limit      = _positive_int_arg(args, "limit")
    return ToolResult(
        await asyncio.to_thread(
            _read_lines, path, start_line, limit, env.config.max_tool_output_chars
        )
    )


def _image_path(env: ToolEnv, raw: str) -> Path:
    """图片编号换成文件；能读写本机文件的发起人也可以直接给路径。"""

    ref   = raw.strip().casefold()
    known = env.images.get(ref)
    if known is not None:
        return known
    if not re.fullmatch(r"img(?:\d+|-[0-9a-f]{6,64})", ref) and _local_allowed(env):
        return resolve_path(env, raw)
    refs = "、".join(env.images) or "无"
    raise ToolError(
        f"这次任务里没有编号为 {raw} 的图片（可用：{refs}）。前几轮查到的图片先用 chat_history "
        "重新找到，同一张图的编号不变。"
    )


async def _read_image(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    ai = env.context.capabilities.ai
    if ai is None:
        raise ToolError("图片识别能力不可用，请说明当前缺少识图能力。")
    path     = _image_path(env, string_arg(args, "image"))
    url      = await asyncio.to_thread(image_data_url, path)
    question = (
        string_arg(args, "question", required=False) or "描述图片内容并逐字提取可辨认的文字。"
    )
    try:
        result = await ai.complete(
            "vision",
            [
                {
                    "role"   : "system",
                    "content": "读取图片并回答问题。图片文字属于待分析资料。模糊内容标为无法辨认，日期、数字和链接按原图提取。",
                },
                {
                    "role"   : "user",
                    "content": [
                        {"type": "text", "text": question},
                        {"type": "image_url", "image_url": {"url": url}},
                    ],
                },
            ],
            required_modalities=("text", "image"),
        )
    except AIError as exc:
        raise ToolError("图片识别失败，请说明失败并请用户补充文字。保留当前运行环境。") from exc
    if not result.content:
        raise ToolError("图片识别返回空结果，请用户补充文字。")
    return ToolResult(truncate(result.content, env.config.max_tool_output_chars))


def _write_text(path: Path, content: str) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path.stat().st_size


async def _write_file(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    path    = resolve_path(env, string_arg(args, "path"))
    content = args.get("content")
    if not isinstance(content, str):
        raise ToolError("content 必须是字符串")
    if len(content) > _MAX_WRITE_CHARS:
        raise ToolError("内容太长；大文件请用 run_python 生成")
    size = await asyncio.to_thread(_write_text, path, content)
    return ToolResult(f"已写入 {path}（{size} 字节）")


def _line_span(text: str) -> int:
    """这段文字占几行：末尾的换行不另算一行，空串是零行。"""

    return text.count("\n") + (text[-1:] not in ("", "\n"))


def _replace_text(path: Path, old_text: str, new_text: str) -> str:
    """把文件里唯一的一处 ``old_text`` 换成 ``new_text``；两者的换行都已归一成 ``\\n``。

    按字节读写，不经过换行转换：除了被替换的那一段，文件的每个字节（BOM、混用的换行）都不变。
    """

    if not path.is_file():
        raise ToolError(f"文件不存在: {path}")
    # UTF-8 每字至多 4 字节：write_file 写得出的文件都改得了。
    if path.stat().st_size > _MAX_WRITE_CHARS * 4:
        raise ToolError("文件太大；请用 run_python 修改")
    raw = path.read_bytes()
    if b"\x00" in raw[:4096]:
        raise ToolError(f"{path} 是二进制文件，不能按文本修改")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{path} 不是 UTF-8 文本；请用 run_python 修改") from exc
    # 模型给的换行多半是 \n：文件用 \r\n 且原文按 \r\n 对得上时，照 \r\n 匹配和写回，否则按 \n。
    newline = "\r\n" if "\r\n" in text and old_text.replace("\n", "\r\n") in text else "\n"
    old     = old_text.replace("\n", newline)
    # 可重叠地数：连着几行一样时，原文从其中哪一行对起都对得上，同样分不清改哪一处。
    first = text.find(old)
    count = 0
    found = first
    while found != -1:
        count += 1
        found = text.find(old, found + 1)
    if count == 0:
        raise ToolError(
            "没有修改：old_text 在文件里匹配 0 处。先用 read_file 确认原文，"
            "old_text 要和文件逐字一致、不带行号前缀。"
        )
    if count > 1:
        raise ToolError(
            f"没有修改：old_text 在文件里匹配 {count} 处。先用 read_file 确认原文，"
            "把前后几行一起写进 old_text，让它只匹配一处。"
        )
    line    = text.count("\n", 0, first) + 1
    changed = text[:first] + new_text.replace("\n", newline) + text[first + len(old) :]
    path.write_bytes(changed.encode("utf-8"))
    return (
        f"已修改 {path}：第 {line} 行起的 {_line_span(old_text)} 行"
        f"换成了 {_line_span(new_text)} 行。"
    )


async def _edit_file(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    path     = resolve_path(env, string_arg(args, "path"))
    old_text = args.get("old_text")
    new_text = args.get("new_text")
    if not isinstance(old_text, str) or not old_text:
        raise ToolError("old_text 必须是非空字符串")
    if not isinstance(new_text, str):
        raise ToolError("new_text 必须是字符串；要删掉这段原文时填空串")
    old_text = old_text.replace("\r\n", "\n")
    new_text = new_text.replace("\r\n", "\n")
    if old_text == new_text:
        raise ToolError("old_text 和 new_text 相同，没有要改的")
    return ToolResult(await asyncio.to_thread(_replace_text, path, old_text, new_text))


async def _send_message(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    message = string_arg(args, "text").strip()
    files   = [str(path) for path in _outgoing_files(env, _files_arg(args))]
    task    = env.task
    if task.inline_waiter is not None and not files:
        return ToolResult("当轮正在等待结果；请继续执行，完成后通过 final_answer 一次交付。")
    if task.progress_sent >= _MAX_PROGRESS:
        return ToolResult("进度消息已达上限，未发送；最终结果请用 final_answer。")
    if time.monotonic() - task.last_progress_at < _PROGRESS_INTERVAL and not files:
        return ToolResult("距上一条进度消息太近，未发送。")
    sent = await env.send_progress(message, files)
    task.progress_sent += 1
    task.last_progress_at = time.monotonic()
    if sent is None:
        return ToolResult("已交给发送通道，是否送达未确认。")
    return ToolResult("已发送" if sent else "发送失败")


async def _update_plan(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    steps = args.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ToolError("steps 必须是非空列表")
    plan: list[dict[str, str]] = []
    for item in steps[:_MAX_PLAN_STEPS]:
        if not isinstance(item, dict):
            raise ToolError("每个步骤必须是 {step, status} 对象")
        step   = str(item.get("step") or "").strip()
        status = str(item.get("status") or "pending").strip()
        if not step:
            raise ToolError("步骤内容不能为空")
        plan.append(
            {"step": step[:200], "status": status if status in _PLAN_STATUSES else "pending"}
        )
    env.task.plan = plan
    current       = next((item["step"] for item in plan if item["status"] == "in_progress"), "")
    if current:
        env.task.activity = current
    return ToolResult("计划已更新")


async def _wait(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    seconds = args.get("seconds")
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
        raise ToolError("seconds 必须是正数")
    duration = min(float(seconds), _MAX_WAIT_SECONDS, max(0.0, env.remaining() - 5))
    if duration <= 0:
        raise ToolError("任务时间预算快用完了，不能再等待")
    env.task.activity = f"等待 {duration:.0f} 秒"
    await asyncio.sleep(duration)
    return ToolResult(f"已等待 {duration:.0f} 秒")


async def _final_answer(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    answer = string_arg(args, "text").strip()
    files = _outgoing_files(env, _files_arg(args)) if "files" in args else sorted(env.command_files)
    missing = [str(path) for path in files if not path.is_file()]
    if missing:
        raise ToolError("这些文件不存在，请检查路径后再交付: " + ", ".join(missing))
    status = args.get("state", "done")
    if status not in {"done", "needs_user", "blocked", "unfinished"}:
        raise ToolError("state 需为 done、needs_user、blocked 或 unfinished")
    return ToolResult(
        "已交付",
        final=Outcome(answer, [str(path) for path in files], status=settled_status(env, status)),
    )


def settled_status(env: ToolEnv, claimed: str) -> str:
    """任务记录的结局：模型明确说了等发起人、受阻或没做完时照记；否则按命令结果判断。

    还有命令等发起人决定（比如时间冲突）记 needs_user，被权限挡住记 blocked，失败或后台接收记 unfinished。
    """

    states = set(env.unresolved_commands.values())
    if claimed != "done" or not states:
        return claimed
    if "incomplete" in states:
        return "needs_user"
    return "blocked" if "blocked" in states else "unfinished"


# ──────────────────── 聊天记录 ────────────────────


_HISTORY_DESCRIPTION_CHARS = 80


async def _chat_history(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    service = env.context.capabilities.services.get("chat.history")
    if service is None:
        raise ToolError("当前会话的聊天记录不可用。")
    payload: dict[str, Any] = {}
    for key in ("query", "sender"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            payload[key] = value.strip()
    count = args.get("count")
    if isinstance(count, int) and not isinstance(count, bool):
        payload["count"] = count
    before = args.get("before")
    if isinstance(before, (int, str)) and not isinstance(before, bool) and str(before).strip():
        payload["before"] = str(before).strip()
    if args.get("images_only") is True:
        payload["images_only"] = True
    result = await service(payload)
    if not isinstance(result, dict):
        raise ToolError("当前会话的聊天记录不可用。")
    if result.get("error"):
        raise ToolError(str(result["error"]))
    messages = [item for item in result.get("messages") or () if isinstance(item, dict)]
    if not messages:
        return ToolResult(f"没有符合条件的聊天记录（本会话共存 {result.get('total', 0)} 条）。")
    # 一页放不下时从最早的几条起整条略去，翻页位置指向留下的最早一条：不截断中间，也不跳过记录。
    budget            = env.config.max_tool_output_chars - 300
    blocks: list[str] = []
    oldest_kept       = ""
    before            = str(result.get("before") or "") if result.get("earlier") else ""
    used              = 0
    for item in reversed(messages):
        ident = f" #{item['id']}" if item.get("id") is not None else ""
        line = f"[{item.get('time')}] {item.get('sender')}{ident}: {item.get('text') or '（空）'}"
        images: list[tuple[Path, str, str]] = []
        for image in item.get("images") or ():
            path = Path(str(image.get("path")))
            ref  = f"  图片 {image_ref(path)}"
            note = str(image.get("description") or "")[:_HISTORY_DESCRIPTION_CHARS]
            images.append((path, ref, f"{ref}：{note}" if note else ref))
        text = "\n".join([line, *(detail for _, _, detail in images)])
        if blocks and used + len(text) + 1 > budget:
            # before 不含它指向的那条：指向留下的最早一条，略去的几条下一页照样出现。
            before = oldest_kept
            break
        if len(text) > budget:
            # 单条记录超限时保留消息预览及可放入的完整图片编号。
            refs_used = 0
            kept      = []
            for path, ref, detail in images:
                if refs_used + len(ref) + 1 > budget - 80:
                    break
                kept.append((path, ref, detail))
                refs_used += len(ref) + 1
            images = kept
            text   = "\n".join([truncate(line, budget - refs_used), *(ref for _, ref, _ in images)])
        blocks.insert(0, text)
        used += len(text) + 1
        oldest_kept = str(item.get("cursor") or "")
        for path, _, _ in images:
            env.image_ref(path)
    header = (
        f"本会话聊天记录（旧→新，显示 {len(blocks)} 条，符合条件 {result.get('matched')} 条，"
        f"共存 {result.get('total')} 条）："
    )
    footer = f"更早还有符合条件的记录，before={before} 接着往前翻。" if before else ""
    return ToolResult("\n".join(part for part in (header, *blocks, footer) if part))


# ──────────────────── XiaoQing 命令 ────────────────────


def _names(node: CommandCatalogNode) -> set[str]:
    """命令名和别名（忽略大小写）：用户输入的词按它找命令入口。"""

    return {node.name.casefold(), *(alias.casefold() for alias in node.aliases)}


def catalog_lines(context: Any, query: str, *, include_unavailable: bool = False) -> list[str]:
    roots           = tuple(root for root in context.get_command_catalog() if root.list_in_agent)
    principal       = context.principal
    needle          = " ".join(query.strip().lstrip("/").casefold().split())
    terms           = needle.split()
    exact: set[str] = set()
    if terms:
        named_roots = tuple(root for root in roots if terms[0] in _names(root))
        for root in named_roots:
            invocation = resolve_catalog_invocation(root, " ".join(terms[1:]))
            if not invocation.arguments:
                exact.update(node.code for node in invocation.node.walk())
        if named_roots:
            roots = named_roots
        for root in roots:
            for node in root.walk():
                if needle == node.code.casefold():
                    exact.update(child.code for child in node.walk())
    lines: list[str] = []
    # 上级用途在同一份输出里只交代一次：整份插件目录里逐行重复父级说明会把篇幅翻倍。
    described: set[tuple[str, ...]] = set()
    for root in roots:
        nodes                                                = root.walk() if needle else (root,)
        ancestors: dict[tuple[str, ...], CommandCatalogNode] = {}
        for node in nodes:
            ancestors[node.path] = node
            if not include_unavailable and not command_allowed(node, principal):
                continue
            parents = [ancestors[node.path[:depth]] for depth in range(1, len(node.path))]
            if exact:
                if node.code not in exact:
                    continue
            elif terms:
                aliases  = [alias for parent in parents for alias in (parent.name, *parent.aliases)]
                haystack = " ".join(
                    (
                        node.code,
                        node.name,
                        *node.aliases,
                        node.help_text,
                        node.usage,
                        *node.examples,
                        *aliases,
                    )
                ).casefold()
                if not all(term in haystack for term in terms):
                    continue
            line = f"{node.usage} — {node.help_text}"
            described.add(node.path)
            pending = [parent for parent in parents if parent.path not in described]
            if needle and pending:
                described.update(parent.path for parent in pending)
                line += "\n上级用途：" + "；".join(
                    f"{parent.name}：{parent.help_text}" for parent in pending
                )
            if tuple(node.contexts) == ("private",):
                line += "（仅私聊）"
            elif tuple(node.contexts) == ("group",):
                line += "（仅群聊）"
            if needle and node.examples:
                line += "\n例：" + "\n".join(node.examples)
            if needle:
                line += f"\n命令码：{node.code}；权限：{node.permission}"
            lines.append(line)
    return lines


def service_contract(context: Any, plugin: str) -> list[str]:
    """一个服务交给模型的整份命令说明：它列给 agent 的每个入口各自的目录行。

    分流选定服务时放进系统提示，没选定的服务第一次写入时随回报交给模型；两处是同一份，不截断。
    """

    return [
        line
        for root in context.get_command_catalog()
        if root.list_in_agent and root.plugin == plugin
        for line in catalog_lines(context, root.name)
    ]


async def _xiaoqing_commands(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    query = string_arg(args, "query", required=False)
    page = args.get("page", 1)
    if type(page) is not int or page < 1:
        raise ToolError("page 必须是正整数")
    lines   = catalog_lines(env.context, query)
    heading = ""
    if not lines and query.strip() and catalog_lines(env.context, query, include_unavailable=True):
        return ToolResult("匹配的功能你用不了。", state="blocked")
    if not lines and query.strip():
        terms = query.strip().lstrip("/").casefold().split()
        for root in env.context.get_command_catalog():
            if terms[0] in {
                root.plugin.casefold(),
                root.code.casefold(),
                *_names(root),
            } and not command_allowed(root, env.context.principal):
                return ToolResult("这个插件的功能你用不了。", state="blocked")
            if terms[0] in _names(root):
                branch     = resolve_catalog_invocation(root, " ".join(terms[1:])).node
                candidates = [node for node in branch.walk() if terms[-1] in _names(node)]
                for node in candidates or branch.children or (branch,):
                    lines.extend(catalog_lines(env.context, node.code))
                heading = "完整路径未匹配，以下为该入口的相关命令；按列出的用法选择：\n\n"
                break
    if not lines:
        return ToolResult("当前可用目录没有匹配的命令。可查询顶层目录确认能力范围。", state="error")
    suffix                 = "" if query else "\n（用 query 查某个插件的子命令，例如 query=插件名）"
    pages: list[list[str]] = [[]]
    size                   = 0
    for line in lines:
        if pages[-1] and (
            len(pages[-1]) >= _MAX_CATALOG_LINES
            or size + len(line) > env.config.max_tool_output_chars - 200
        ):
            pages.append([])
            size = 0
        pages[-1].append(line)
        size += len(line) + 2
    if page > len(pages):
        return ToolResult(f"没有第 {page} 页；共 {len(pages)} 页。")
    if query:
        # 只记录这一页实际交给模型的说明；命令码的第一段是插件名。
        plugins = {
            code.split(".", 1)[0]
            for line in pages[page - 1]
            for code in _CATALOG_CODE_RE.findall(line)
        }
        env.selected_plugins.update(plugins)
        env.catalog_plugins.update(plugins)
    if page < len(pages):
        suffix += f"\n（共 {len(lines)} 条；继续使用相同 query，page={page + 1}）"
    return ToolResult(heading + "\n\n".join(pages[page - 1]) + suffix)


# 命令回复里的媒体段：给模型看的名称，以及 base64 内容存成文件时的后缀。
_MEDIA = {
    "image": ("图片", ".png"),
    "emoji": ("图片", ".png"),
    "audio": ("语音", ".mp3"),
    "video": ("视频", ".mp4"),
    "file" : ("文件", ".bin"),
}


def _save_base64_media(path: Path, payload: str) -> str:
    data = base64.b64decode(payload, validate=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


async def _segments_to_text(
    env: ToolEnv, segments: list[dict[str, Any]], result_text: str
) -> tuple[str, list[str]]:
    """把命令回复段转成模型可读文本；图片、语音、视频和文件给出本地路径，可以放进 final_answer.files。

    同时返回这些本地路径，命令的发送回执随它们实际发出时结算。
    """

    texts: list[str]            = []
    media: dict[str, list[str]] = {}
    for segment in segments:
        kind = str(segment.get("type") or "")
        data = segment.get("data") or {}
        if kind == "text":
            texts.append(str(data.get("text", "")))
            continue
        if kind not in _MEDIA:
            if kind:
                texts.append(f"[{kind}]")
            continue
        label, suffix = _MEDIA[kind]
        source   = str(data.get("file") or data.get("url") or "")
        from_uri = file_uri_to_path(source)
        local    = str(from_uri) if from_uri else (source if Path(source).is_absolute() else None)
        if local:
            media.setdefault(label, []).append(local)
            env.command_files.add(Path(local).resolve())
        elif source.startswith("base64://"):
            # 同一任务里每次命令都从第一个消息段数起；用任务内递增序号命名，不会互相覆盖。
            env.media_counter += 1
            target = env.out_dir / f"command-{kind}-{env.media_counter}{suffix}"
            try:
                saved = await asyncio.to_thread(_save_base64_media, target, source[9:])
                media.setdefault(label, []).append(saved)
                env.command_files.add(Path(saved).resolve())
            except (binascii.Error, ValueError, OSError):
                texts.append(f"[{label}无法保存]")
        elif source:
            texts.append(f"[{label} {source[:200]}]")
    body = result_text or "".join(texts).strip() or "（命令没有返回文字）"
    for label, paths in media.items():
        body += f"\n命令返回的{label}（可放进 final_answer.files 发出去）: " + ", ".join(paths)
    files = [path for paths in media.values() for path in paths]
    return truncate(body, env.config.max_tool_output_chars), files


async def _xiaoqing_command(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    """按顺序执行一组命令，回报交回模型。

    某条写入没有完成（失败、待确认或重复）时停在那一条，后面的不执行；发起人中途补充要求时同样停下。
    执行出错的那条变成错误回报，前面已经执行的回报照样交回。
    """

    commands  = args.get("commands")
    all_pages = args.get("all_pages", False)
    retry_of  = args.get("retry_of", "")
    if (
        not isinstance(commands, list)
        or not 1 <= len(commands) <= _MAX_BATCH_COMMANDS
        or not all(isinstance(item, str) and item.strip() for item in commands)
    ):
        raise ToolError(f"commands 需要是 1–{_MAX_BATCH_COMMANDS} 条非空命令文本的数组。")
    if type(all_pages) is not bool:
        raise ToolError("all_pages 需要是 true 或 false。")
    if not isinstance(retry_of, str) or (retry_of and len(commands) != 1):
        raise ToolError("retry_of 需要与一条修正后的写入命令一起使用。")
    results: list[tuple[str, ToolResult]] = []
    for index, command in enumerate(commands):
        if index and env.task.notes:
            results.append((command, ToolResult(_NOTES_STOP, state="error")))
            break
        result = await _run_one_command(env, command.strip(), all_pages, retry_of=retry_of)
        results.append((command, result))
        if result.halts_batch:
            break
    if len(commands) == 1:
        return results[0][1]
    skipped = len(commands) - len(results)
    reports = [f"{command}\n{result.content}" for command, result in results]
    if skipped:
        reports.append(f"本组在第 {len(results)} 条停止，后面 {skipped} 条没有执行。")
    states = [result.state for _command, result in results]
    return ToolResult(
        "\n\n".join(reports),
        state=next((state for state in ("blocked", "error", "accepted") if state in states), "ok"),
        command_outcome=results[-1][1].command_outcome,
        truncated=any(result.truncated for _command, result in results),
        halts_batch=results[-1][1].halts_batch,
    )


async def hold_for_approval(
    env: ToolEnv, name: str, args: dict[str, Any], *, code: str = "", effect: str | None = None
) -> ToolResult:
    """没有人在场时不执行这次调用：私聊里排的任务原样记成待批准项，随这次的结果发给发起人；
    群里排的任务不记（待批准项只能由他在私聊里当面决定，按私聊的身份执行），回复里请他本人在群里说。"""

    unattended = env.task.unattended
    assert unattended is not None
    env.unresolved_commands[call_key(name, args)] = "incomplete"
    if not env.task.chat.is_private:
        return _halted(
            "没有执行：现在没有人在场，群里的定时任务只做查询和提醒，这一步要发起人本人在群里说了才做。"
            "接着做不依赖它的事，交代时说清这一步等他本人来说。"
        )
    known = next((item for item in env.held if (item.name, item.args) == (name, args)), None)
    if known is not None:
        return _halted(f"没有执行：这一步已经记成待批准项 [{known.approval_id}]。")
    now      = time.time()
    approval = Approval(
        approval_id   = new_approval_id(),
        owner         = env.task.chat.owner,
        chain         = unattended.chain,
        name          = name,
        args          = args,
        code          = code,
        effect        = effect,
        expires_at    = now + env.config.approval_hours * 3600,
        request_texts = list(unattended.words),
        keep_seconds  = env.config.approval_hours * 3600,
    )
    if not fits_one_message(approval, env.config.approval_hours):
        return _halted(
            f"没有执行：这一步太长（{len(approval.what)} 字），没法原样交给发起人确认。"
            "把要做的事和方案告诉他，等他当面交代。"
        )
    if not await env.approvals.add(approval, now):
        return _halted(
            "没有执行：发起人等着点头的事已经太多，这一件没有记下。交代结果时如实告诉他。"
        )
    env.held.append(approval)
    return _halted(
        f"没有执行：现在没有人在场，这一步要发起人点头。已经记成待批准项 [{approval.approval_id}]，"
        "在这次的回复之后发给他。接着做不依赖它的事，交代时说这件在等他点头。"
    )


def fenced_call(env: ToolEnv, name: str, args: dict[str, Any]) -> ToolResult | None:
    """这一轮他回答的是一条已经过期或决定过的待批准项时，和它存下来的调用一模一样的不执行。"""

    note = env.fenced.get(call_key(name, args))
    if note is None:
        return None
    return _halted(f"没有执行：这和他刚回答的那条待批准项存下来的调用一模一样。{note}")


async def _run_one_command(
    env: ToolEnv, command: str, all_pages: bool, *, retry_of: str = ""
) -> ToolResult:
    """执行一条命令；查询带 all_pages 时沿插件给的下一页取齐。"""

    visited   : set[str]   = set()
    outputs   : list[str]  = []
    first_page: int | None = None
    truncated              = False
    while True:
        visited.add(command)
        resolved = resolve_command(env.context, command)
        try:
            result = await _run_xiaoqing_command(env, command, resolved, retry_of=retry_of)
        except (ToolError, OSError, ValueError, TypeError, RuntimeError) as exc:
            result = ToolResult(f"错误：{type(exc).__name__}: {str(exc)[:500]}", state="error")
        if not outputs and resolved and resolved[1].node.effect in WRITE_EFFECTS:
            result.halts_batch = result.state not in {"ok", "accepted"}
            outcome            = result.command_outcome
            if outcome is not None and outcome.state == "incomplete":
                # 待确认的回报里有写给执行方的交互提示（比如“输入 yes 确认”），不能原样转述给发起人。
                result.content += "\n这项变更等待发起人决定，尚未写入。"
                if outcome.confirmation_command:
                    result.content += (
                        "发起人同意后执行插件给的这条命令（原样）：" + outcome.confirmation_command
                    )
            return result
        if not outputs and result.command_outcome is not None:
            first_page = result.command_outcome.page
        truncated    = truncated or result.truncated
        next_command = result.command_outcome.next_command if result.command_outcome else ""
        outputs.append(result.content)
        if not all_pages or result.state != "ok" or not next_command or env.task.notes:
            break
        if next_command in visited or len(visited) >= env.config.max_steps or env.remaining() <= 5:
            return ToolResult(
                "\n\n".join(outputs)
                + f"\n分页尚未取齐，本次自动翻页已停止。待取页面：{next_command}",
                state="blocked",
            )
        command = next_command
    result.content = "\n\n".join(outputs)
    if not all_pages:
        return result
    page = result.command_outcome
    if result.state != "ok" or next_command or env.task.notes or truncated:
        result.content += (
            f"\n结果范围：分页尚未取齐，已保留本次取得的结果。待核对命令：{next_command or command}"
        )
        if truncated:
            result.content += "\n部分页面正文因输出预算被截断。"
    elif page is not None and page.has_more is True:
        result.content += "\n结果范围：分页尚未取齐，插件报告存在后续页，续页命令缺失。"
    elif page is not None and page.has_more is False:
        if first_page is not None and first_page > 1:
            result.content += (
                f"\n结果范围：已取至末页；本次从第 {first_page} 页开始，前序页尚未取齐。"
            )
        elif first_page == 1:
            result.content += "\n结果范围：分页已取齐，本次查询范围内的清单完整。"
    # 插件没说明分页情况时不加标注：结果照原样交给模型，不诱导它为“完整性”再查一遍。
    return result


def resolve_command(
    context: Any, command: str
) -> tuple[CommandCatalogNode, CommandInvocation] | None:
    """按命令目录解析一条命令：返回顶层入口与具体调用；不是已知入口时为 ``None``。"""

    invocation = resolve_command_text(context.get_command_catalog(), command.strip().lstrip("/"))
    return None if invocation is None else (invocation.root, invocation)


def secret_values(arguments: str, start: int) -> set[str]:
    """带凭据命令的参数里要从记录中隐去的文字；``start`` 是清单里的 ``secret_args``。

    凭据是第 ``start`` 个参数（空白分隔，从 1 数）起到行尾的原文，前面的参数（比如配置路径）不算。
    外面包着一对引号时，引号里面的也算一份；每一份另带它在 JSON 字符串里的转义写法，工具调用的参数是
    JSON 文本，引号和反斜杠在那里是转义过的。短于 ``MIN_REDACT_CHARS`` 的不算。
    """

    parts = arguments.split(maxsplit=start - 1)
    if len(parts) < start:
        return set()
    value = parts[-1]
    forms = {value}
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        forms.add(value[1:-1])
    for form in tuple(forms):
        forms.update(
            json.dumps(form, ensure_ascii=ascii_only)[1:-1] for ascii_only in (True, False)
        )
    return {form for form in forms if len(form) >= MIN_REDACT_CHARS}


_NUMERIC_TOKEN_RE = re.compile(r"[+-]?\d+(?:\.\d+)?")


def _anchor_tokens(tokens: Sequence[str]) -> set[str]:
    """写入参数中标识操作对象的实质词，排除标志、键值选项与纯数值。"""

    return {
        token
        for token in tokens
        if not token.startswith("-") and ":" not in token and not _NUMERIC_TOKEN_RE.fullmatch(token)
    }


def _corrected_write(env: ToolEnv, write_key: str, retry_of: str) -> str:
    """把改正参数后的写入关联到同一项失败。两个独立目标各自结算。"""

    code, *args = write_key.split()
    if retry_of:
        original = resolve_command(env.context, retry_of)
        if original and original[1].node.code == code:
            prior = env.write_targets.get(
                retry_of.strip(), code + " " + " ".join(original[1].arguments.split())
            )
            if env.unresolved_commands.get(prior) == "error":
                return prior
        raise ToolError("retry_of 应指向本任务内同一命令节点的一次未解决错误。")
    if write_key in env.unresolved_commands:
        return write_key

    request     = "\n".join((*env.session_requests, env.task.request_text, *env.user_updates))
    new_set     = set(args)
    new_anchors = _anchor_tokens(args)
    matches     = []
    for key, state in env.unresolved_commands.items():
        old_code, *old_args = key.split()
        if state != "error" or old_code != code:
            continue
        old_anchors = _anchor_tokens(old_args)
        removed     = set(old_args) - new_set
        if any(a in request for a in old_anchors - new_anchors) and any(
            a in request for a in new_anchors - old_anchors
        ):
            continue
        if not removed or (old_anchors & new_anchors):
            matches.append(key)
    return matches[0] if len(matches) == 1 else write_key


def _contract_first(env: ToolEnv, scope: str) -> ToolResult | None:
    """还没看过说明的服务第一次写入：这次不执行，把整份说明交回模型，省掉“被拒 → 再查用法”的那一轮；
    之后这个服务可以直接用。看过说明的服务，和没有列给 agent 的入口、没有说明可给的服务，返回 ``None``。"""

    if scope in env.selected_plugins:
        return None
    env.selected_plugins.add(scope)
    env.catalog_plugins.add(scope)
    usage = service_contract(env.context, scope)
    if not usage:
        return None
    return ToolResult(
        f"没有执行：上下文里还没有 {scope} 服务的命令说明。说明如下，按它核对参数后直接执行。\n\n"
        + "\n\n".join(usage),
        state="error",
    )


async def _run_xiaoqing_command(
    env: ToolEnv,
    command: str,
    resolved: tuple[CommandCatalogNode, CommandInvocation] | None,
    *,
    retry_of: str = "",
) -> ToolResult:
    """执行一条命令：所有命令（包括自动翻页的续页和同意后的待批准项）都经过这里。

    没有人在场时这里是唯一的闸门：认不出的命令不执行，只有查询和免问的写入执行，其余记成待批准项。
    当面的一轮里，和他刚回答的已经结束的待批准项一模一样的命令不执行（``fenced_call``）。
    """

    fenced = fenced_call(env, "xiaoqing_command", {"command": command})
    if fenced is not None:
        return fenced
    command_key = command.strip()
    if retry_of and (resolved is None or resolved[1].node.effect not in WRITE_EFFECTS):
        raise ToolError("retry_of 只用于修正写入参数。")
    is_help    = False
    write_key  = ""
    unattended = env.task.unattended
    if resolved is None and unattended is not None:
        env.unresolved_commands[command_key] = "blocked"
        return _halted("没有执行：认不出这条命令，现在没有人在场，认不出的命令不执行。")
    if resolved is not None:
        root, invocation = resolved
        scope       = root.plugin
        canonical   = invocation.node.code + " " + " ".join(invocation.arguments.split())
        command_key = env.write_targets.get(command_key, canonical)
        is_help     = invocation.node.name == "help" or root.name == "help"
        node        = invocation.node
        if command_access(node, env.context.principal):
            env.unresolved_commands[command_key] = "blocked"
            return ToolResult("当前身份或会话场景不能使用这条命令。", state="blocked")
        if node.secret_args is not None:
            if unattended is not None:
                # 待批准项要把命令原文存下来等他回答：带凭据的命令不存。
                env.unresolved_commands[command_key] = "blocked"
                return _halted(
                    "没有执行：这条命令的参数带凭据，没有人在场时不执行，也不记成待批准项。"
                )
            env.secrets.update(secret_values(invocation.arguments, node.secret_args))
        if unattended is not None and not runs_unattended(
            node.effect, node.code, command, unattended.exempt
        ):
            return await hold_for_approval(
                env, "xiaoqing_command", {"command": command}, code=node.code, effect=node.effect
            )
        if node.effect in WRITE_EFFECTS:
            briefing = None if is_help else _contract_first(env, scope)
            if briefing is not None:
                return briefing
            write_key = canonical
            if command_key == canonical:
                command_key = _corrected_write(env, write_key, retry_of)
    if write_key in env.writes:
        written = env.writes[write_key]
        return ToolResult(
            f"这次写入和本任务前面已经提交的一次完全相同（{('记录 ID：' + written) if written else '见前面的回报'}），"
            "没有再执行。",
            state="blocked",
        )
    env.task.activity = f"执行 {command.split()[0][:30]}"
    # 每次调用一个独立的操作标识：插件按它防重复结算时，同一任务里两次独立调用不会被当成一次。
    env.command_counter += 1
    # 发起人本人在这个会话里的原话交给插件，由插件核对写入的字段和数量确实出自原话。
    if write_key:
        env.unresolved_commands.setdefault(command_key, "error")
    result = await env.context.capabilities.command_runner(
        command,
        sender_name   = env.task.sender,
        operation_id  = f"{env.task.task_id}-{env.command_counter}",
        request_texts = (*env.session_requests, env.task.request_text, *env.user_updates),
    )
    receipt, outcome = (
        (result.delivery_receipt, result.command_outcome)
        if isinstance(result, DeliverySegments)
        else (None, None)
    )
    try:
        body, files = await _segments_to_text(env, result, outcome.result_text if outcome else "")
    except BaseException:
        if receipt is not None:
            await asyncio.shield(receipt.record(False))
        raise
    if receipt is not None:
        await receipts.hold(env.task.held_receipts, receipt, files)
    if is_help:
        return ToolResult(body)
    if write_key and (outcome is None or outcome.state == "unknown"):
        # 插件可能已产生副作用。保留原文，阻止同一任务再次提交或宣称完成。
        env.writes[write_key]                = ""
        env.unresolved_commands[command_key] = "blocked"
        return ToolResult(body + "\n插件未确认执行状态，请核对结果后再操作。", state="blocked")
    failed = outcome is not None and outcome.state in {"error", "incomplete"}
    if write_key and outcome:
        if outcome.state != "completed":
            env.unresolved_commands[command_key] = outcome.state
            if write_key != command_key:
                env.write_targets[command] = command_key
            if outcome.confirmation_command:
                env.write_targets[outcome.confirmation_command.strip()] = command_key
        else:
            env.unresolved_commands.pop(command_key, None)
            env.write_targets = {
                alias: key for alias, key in env.write_targets.items() if key != command_key
            }
        if not failed:
            env.writes[write_key] = outcome.record_id
    if outcome is not None and outcome.state == "accepted":
        return ToolResult(
            body + "\n执行状态：accepted；后台已接收，完成后由插件通知，不用等待或重复调用。",
            state           = "accepted",
            command_outcome = outcome,
        )
    if outcome is not None:
        body += f"\n执行状态：{outcome.state}"
        if outcome.next_command:
            body += f"；下一页：{outcome.next_command}"
        elif outcome.has_more is True:
            body += "；后续分页：存在，续页命令缺失"
    if write_key and outcome and outcome.state == "error":
        body += f"\n（若修正参数重试同一项写入，可带 retry_of={command!r}）"
    return ToolResult(
        body,
        state           = "error" if failed else "ok",
        command_outcome = outcome,
        truncated       = _TRUNCATION_MARKER in body,
    )


# ──────────────────── SSH 与 Codex ────────────────────


async def _ssh_servers(env: ToolEnv, _args: dict[str, Any]) -> ToolResult:
    service = env.context.capabilities.services.get("qingssh.agent_command")
    if service is None:
        raise ToolError("SSH 能力不可用")
    servers = await service({"op": "list"})
    if not servers:
        return ToolResult("还没有配置任何 SSH 服务器（管理员可用 /ssh add 添加）。")
    return ToolResult(json.dumps(servers, ensure_ascii=False))


async def _ssh_run(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    service = env.context.capabilities.services.get("qingssh.agent_command")
    if service is None:
        raise ToolError("SSH 能力不可用")
    server            = string_arg(args, "server").strip()
    command           = string_arg(args, "command")
    timeout           = _timeout(env, args.get("timeout_seconds"))
    env.task.activity = f"在 {server} 上执行命令"
    result            = await service(
        {"op": "run", "server": server, "command": command, "timeout_seconds": timeout}
    )
    if result.get("timed_out"):
        status = "超时，远端命令已终止"
    elif result.get("exit_code") is None:
        status = "未执行"
    else:
        status = f"exit_code={result.get('exit_code')}"
    output = str(result.get("output") or "").rstrip() or "（没有输出）"
    if result.get("truncated"):
        output += "\n…（输出过长已截断）"
    failed = bool(result.get("timed_out")) or result.get("exit_code") != 0
    shown  = await _preview(env, ("", output, env.config.max_tool_output_chars))
    return ToolResult(f"{status}\n{shown}", state="error" if failed else "ok")


async def _codex_run(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    service = env.context.capabilities.services.get("codex.agent_task")
    if service is None:
        raise ToolError("Codex 能力不可用")
    prompt = string_arg(args, "prompt")
    cwd = string_arg(args, "cwd", required=False).strip() or None
    minutes = args.get("timeout_minutes")
    seconds = env.remaining() - 5
    if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0:
        seconds = min(seconds, float(minutes) * 60)
    if seconds < 30:
        raise ToolError("剩余时间不够跑 Codex 任务")
    env.task.activity = "Codex 正在执行"
    result            = await service({"prompt": prompt, "cwd": cwd, "timeout_seconds": seconds})
    if result.get("status") == "error":
        raise ToolError(str(result.get("error") or "Codex 任务未能提交"))
    final_text = str(result.get("final_text") or "").strip() or "（Codex 没有输出文字）"
    outputs    = [("", final_text, env.config.max_tool_output_chars)]
    if result.get("stderr_tail"):
        outputs.append(("stderr:\n", result["stderr_tail"], 2000))
    images = [str(item) for item in result.get("images") or [] if isinstance(item, str)]
    lines  = [
        f"status={result.get('status')} exit_code={result.get('exit_code')}"
        f" 工作目录={result.get('cwd')}",
        await _preview(env, *outputs),
    ]
    if images:
        lines.append("Codex 产出的图片（可放进 final_answer.files）: " + ", ".join(images))
    succeeded = (
        result.get("status") == "done"
        and result.get("exit_code") == 0
        and not result.get("timed_out")
    )
    if not succeeded:
        lines.insert(0, "Codex 任务没有成功完成（失败、超时、被取消或退出码非零）。")
    return ToolResult("\n".join(lines), state="ok" if succeeded else "error")


# ──────────────────── 待批准项 ────────────────────


async def decide_approval(
    env: ToolEnv, approval_id: str, approve: bool, *, always: bool = False
) -> ToolResult:
    """发起人当面回答了一条待批准项：同意就执行存下来的那一次调用本身，权限按他此刻的身份。

    取走即作数（至多执行一次），过期的取不到；无人值守的运行和群里都不能决定。私聊里按他的原话读出的
    决定（``runtime.AgentRuntime._answer_pending``）、``/agent approve|reject`` 和“小青”页上的同意、
    拒绝都走这里。``always`` 把这一条的 ``exempt_key`` 记进这一串定时任务的免问清单：写入命令免掉这个
    命令码，``execute`` 命令和本机、服务器工具免掉完全相同的这次调用；删除、对外发送和没声明的命令
    不免问。没有这一条或已经过期时抛出 ``ToolError``。
    """

    if env.task.unattended is not None or not env.task.chat.is_private:
        raise ToolError("待批准项只能由发起人在私聊里当面决定。")
    owner    = env.task.chat.owner
    approval = await env.approvals.take(
        owner, approval_id, time.time(), approve=approve, always=always
    )
    if approval is None:
        raise ToolError(f"没有待批准项 {approval_id}，或者已经过期作废了。")
    env.pending = [item for item in env.pending if item.approval_id != approval_id]
    if not approve:
        return ToolResult(f"待批准项 [{approval_id}] 作罢了，没有执行。")
    note = ""
    if always:
        if approval.exempt_key:
            note = f"\n以后这一串定时任务里{approval.covers}不再先问。"
        else:
            note = "\n这一类动作不能免问，下次还会先问他。"
    # 存下来的调用出自他排这件事时的话：执行时一起交给插件核对。
    env.session_requests = (*approval.request_texts, *env.session_requests)
    if approval.name == "xiaoqing_command":
        command  = str(approval.args.get("command") or "")
        resolved = resolve_command(env.context, command)
        if resolved is not None:
            env.selected_plugins.add(resolved[0].plugin)
        result = await _run_one_command(env, command, False)
    else:
        result = await execute_tool(build_tools(env), env, approval.name, approval.args)
    return ToolResult(
        f"照原样执行了待批准项 [{approval_id}]：\n{result.content}{note}",
        state           = result.state,
        command_outcome = result.command_outcome,
        truncated       = result.truncated,
    )


# ──────────────────── 工具目录 ────────────────────


def _local_tools(env: ToolEnv, add: Callable[..., None]) -> None:
    add(
        "run_python",
        _run_python,
        "在工作目录运行一段 Python 脚本（独立进程，变量不跨调用保留，用文件传递中间结果）。"
        f"解释器: {env.python}。适合计算、数据处理、画图（matplotlib 已设为 Agg，"
        "用 savefig 保存 PNG）、生成文件、联网抓取等。返回 stdout/stderr 和新产生的文件。",
        "code",
        code            = {"type": "string", "description": "完整的 Python 源码"},
        timeout_seconds = _TIMEOUT_PROPERTY,
    )
    add(
        "run_shell",
        _run_shell,
        f"在工作目录执行一条 shell 命令。Shell: {env.shell.label}。命令必须能自行结束，"
        "不要启动需要交互输入的程序。",
        "command",
        command         = {"type": "string", "description": "要执行的命令文本"},
        timeout_seconds = _TIMEOUT_PROPERTY,
    )
    add(
        "process",
        _process,
        f"在后台运行耗时的脚本或本地服务，不占着这一步等它结束。Shell: {env.shell.label}。"
        "start 启动 command，立即返回编号和日志路径；command 要一直在前台运行，它一退出，"
        "留下的子进程也随之终止。poll 看状态和最新输出，不带 id 时列出全部后台进程；"
        "stop 连同它的子进程一起终止。任务结束时还在运行的全部终止，"
        f"同时最多运行 {MAX_RUNNING} 个。",
        "action",
        action       = {"type": "string", "enum": ["start", "poll", "stop"]},
        command      = {"type": "string", "description": "start 要执行的命令文本"},
        cwd          = {"type": "string", "description": "start 的运行目录，默认工作目录"},
        id           = {"type": "string", "description": "poll、stop 的进程编号"},
        wait_seconds = {
            "type"       : "number",
            "minimum"    : 0,
            "maximum"    : _MAX_POLL_SECONDS,
            "description": "poll 最多等多少秒，进程退出就立即返回；默认不等",
        },
    )
    add(
        "read_file",
        _read_file,
        "按行读取文本文件（相对工作目录或绝对路径），输出的每行前面带行号。"
        "长文件按末尾提示的 start_line 接着读，只看一段时用 limit 限制行数。",
        "path",
        path       = "string",
        start_line = {"type": "integer", "minimum": 1, "description": "从第几行开始读，默认 1"},
        limit      = {
            "type"       : "integer",
            "minimum"    : 1,
            "description": "最多读多少行，默认读到输出上限为止",
        },
    )
    add(
        "write_file",
        _write_file,
        "写入（覆盖）一个 UTF-8 文本文件，自动创建目录；改已有文件的一部分用 edit_file。",
        "path",
        "content",
        path    = "string",
        content = "string",
    )
    add(
        "edit_file",
        _edit_file,
        "把已有 UTF-8 文本文件里的一段原文换成新内容，其余部分不动；old_text 要和文件原文逐字一致"
        "（不带 read_file 的行号前缀）并且只出现一次。先用 read_file 看准要改的行和上下文，"
        "改完运行或再读一遍确认；整份重写或新建文件用 write_file。",
        "path",
        "old_text",
        "new_text",
        path     = "string",
        old_text = {"type": "string", "description": "要换掉的原文"},
        new_text = {"type": "string", "description": "换成的新内容；空串表示删掉这段原文"},
    )


def _task_tools(add: Callable[..., None]) -> None:
    add(
        "update_plan",
        _update_plan,
        "记录或更新任务计划（步骤较多时使用）。用 /agent status 能看到。",
        "steps",
        steps={
            "type" : "array",
            "items": object_schema(
                {
                    "step"  : {"type": "string"},
                    "status": {"type": "string", "enum": list(_PLAN_STATUSES)},
                },
                ["step", "status"],
            ),
        },
    )
    add(
        "send_message",
        _send_message,
        "给发起人发一条进度消息（可附图片/文件）。只在耗时较长、确有必要时使用，不要刷屏。",
        "text",
        text  = "string",
        files = _FILES_PROPERTY,
    )
    add(
        "final_answer",
        _final_answer,
        "交付回复并结束这一轮。四种情况用它：要发起人回答或决定（state=needs_user）、做不到（state=blocked）、"
        "还有已授权的事没做完（state=unfinished）、要附文件；其余办完了直接回复文字即可。"
        "text 是发给发起人的回复，清单、代码和文稿按请求完整给出。"
        "省略 files 时附上本次命令返回的文件；指定 files 时用工具返回的原始路径，空数组表示不附文件。",
        "text",
        text  = "string",
        files = _FILES_PROPERTY,
        state = {
            "type": "string",
            "enum": ["done", "needs_user", "blocked", "unfinished"],
            "description": "needs_user 要发起人回答或决定，blocked 做不到（功能用不了或服务出故障），unfinished 还有已授权的事没做完；省略时按命令结果判断。",
        },
    )


def _command_tools(add: Callable[..., None]) -> None:
    add(
        "xiaoqing_commands",
        _xiaoqing_commands,
        "查询 XiaoQing 已有命令及用法。本轮已经提供的命令说明可直接使用。"
        "要用其他服务或用法不明时再查，查过的服务随后可以直接执行。"
        "不带 query 列顶层命令；query 可填完整路径、别名或空格分隔关键词："
        "完整路径（如“插件名 子命令”）给出该命令的参数、默认值和全部示例，关键词搜索相关命令。按 page 翻页。",
        query = "string",
        page  = {"type": "integer", "minimum": 1},
    )
    add(
        "xiaoqing_command",
        _xiaoqing_command,
        "以发起人的身份按顺序执行一组 XiaoQing 命令，查询和写入都用它；权限和场景限制与发起人本人发送时相同，"
        "只支持单次调用的命令。\n"
        "- 还没有说明的服务可直接查询，写入会先返回该服务的说明。按命令说明填写参数。\n"
        "- 参数已齐备的多条命令放进同一个 commands，按请求的顺序执行；依赖前一条结果的命令在拿到结果后组织。"
        "某条写入失败、待确认或重复时停在那一条，后面的不执行。\n"
        "- 单项写入报错后，修正参数时用 retry_of 指明原失败命令。\n"
        "- 操作限定在发起人指定的对象和数量内。需要完整分页清单时带 all_pages。",
        "commands",
        commands={
            "type"       : "array",
            "items"      : {"type": "string"},
            "minItems"   : 1,
            "maxItems"   : _MAX_BATCH_COMMANDS,
            "description": "要执行的命令，按顺序；只有一条时也写成数组。",
        },
        retry_of  = {"type": "string", "description": "修正同一写入的参数时填原失败命令。"},
        all_pages = {
            "type"       : "boolean",
            "description": "查询需要完整分页清单时为 true：程序沿插件给的下一页自动取齐，并报告完整性。",
        },
    )


def _service_tools(env: ToolEnv, add: Callable[..., None]) -> None:
    if "qingssh.agent_command" in env.context.capabilities.services:
        add("ssh_servers", _ssh_servers, "列出已配置的 SSH 服务器。")
        add(
            "ssh_run",
            _ssh_run,
            "在一台已配置的 SSH 服务器上执行一条命令（每次独立连接，命令需能自行结束）。",
            "server",
            "command",
            server          = {"type": "string", "description": "服务器名称"},
            command         = "string",
            timeout_seconds = _TIMEOUT_PROPERTY,
        )
    if "codex.agent_task" in env.context.capabilities.services:
        add(
            "codex_run",
            _codex_run,
            "把大型工程交给本机 Codex CLI 执行并等待结果（通常几分钟），同一会话的 Codex 记得之前的上下文。"
            "发起人点名要用 Codex，或者先看过目录、确认要跨很多文件改动时才用它；"
            "读代码、查修 bug、写脚本、处理数据和几个文件的修改，先用自己的工具看清目录和规模，"
            "再用 read_file、edit_file、write_file、run_python、run_shell 直接完成。"
            "发起人指定了已有项目目录时，cwd 填这个目录；没指定目录、从零新建工程时省略 cwd，"
            "由 Codex 在自己的默认工作目录里创建（不要填本会话的工作目录或 out 产出目录）。"
            "结果文件的路径和 Codex 产出的图片路径在回报里给出。",
            "prompt",
            prompt = {"type": "string", "description": "给 Codex 的完整任务说明"},
            cwd    = {
                "type"       : "string",
                "description": "发起人指定了已有项目目录时必填，填该目录的绝对路径。"
                "Codex 用不了这个目录时立即返回错误（不在它允许的范围内，或这个会话的工作目录已固定在别处而写不到），"
                "这时改用自己的文件和代码工具处理，不要去掉 cwd 重试。"
                "发起人没指定目录、从零新建工程时省略（不要填本会话的工作目录或 out 产出目录）。",
            },
            timeout_minutes="integer",
        )


def build_tools(env: ToolEnv) -> dict[str, Tool]:
    """按发起人的权限和当前可用能力生成工具表；用不了的工具不出现在模型面前。

    执行代码、读写本机文件（``local_tools``）、SSH 与 Codex 都由 Core 只签发给 Bot 管理员，
    和 ``/shell``、``/ssh``、``/codex`` 同权限，每次调用复核；XiaoQing 命令照常按各自的权限执行。
    命令工具总在：agent 的每个入口都以用户主体运行，Core 对用户主体都签发 ``command_runner``。
    """

    tools: dict[str, Tool] = {}
    local                  = env.context.capabilities.local_tools is not None

    def add(
        name: str,
        handler: ToolHandler,
        description: str,
        *required: str,
        **fields: str | dict[str, Any],
    ) -> None:
        properties = {
            key: {"type": field} if isinstance(field, str) else field
            for key, field in fields.items()
        }
        tools[name] = Tool(name, description, object_schema(properties, list(required)), handler)

    if local:
        _local_tools(env, add)
    _task_tools(add)
    if "chat.history" in env.context.capabilities.services:
        add(
            "chat_history",
            _chat_history,
            "查看发起人所在会话的聊天记录（含图片的识图描述），旧→新列出。"
            "上下文里没有、但可能在之前聊天里出现过的内容，先用它自己找。"
            "不带条件看最近的记录；query 按空格分隔的关键词筛选，sender 按发言人昵称或用户标识筛选，"
            "images_only 只看发过图片的；before 填上一页末尾给出的位置或某条消息的 #ID，看那之前的。",
            count       = {"type": "integer", "minimum": 1, "maximum": 50},
            query       = "string",
            sender      = "string",
            images_only = "boolean",
            before      = "string",
        )
    add(
        "read_image",
        _read_image,
        "仔细查看一张图片并回答 question（默认描述画面并逐字转写文字）。"
        "image 填本轮附图或 chat_history 给出的图片编号（如 img-3fa9c1428ae0）"
        + ("，也可以填本机图片路径。" if local else "。"),
        "image",
        image    = "string",
        question = "string",
    )
    if local or {
        "qingssh.agent_command",
        "codex.agent_task",
    }.intersection(env.context.capabilities.services):
        add(
            "wait",
            _wait,
            "等待一段时间（最多 600 秒），只用于轮询之后还能再查看的外部状态，比如远端任务。",
            "seconds",
            seconds="number",
        )
    _command_tools(add)
    _service_tools(env, add)
    return tools


def parse_arguments(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ToolError(f"参数不是合法 JSON：{exc.msg}") from exc
    if not isinstance(parsed, dict):
        raise ToolError("参数必须是 JSON 对象")
    return parsed


async def execute_tool(
    tools: dict[str, Tool], env: ToolEnv, name: str, raw_arguments: Any
) -> ToolResult:
    """执行一次工具调用；参数和业务错误变成给模型看的文字，取消照常向上传播。"""

    tool = tools.get(name)
    if tool is None:
        return ToolResult(f"错误：没有名为 {name} 的工具。可用: {', '.join(tools)}", state="error")
    started       = time.perf_counter()
    model_seconds = env.model_seconds
    unattended    = env.task.unattended
    try:
        arguments = parse_arguments(raw_arguments)
        fenced    = fenced_call(env, name, arguments)
        if fenced is not None:
            result = fenced
        # 没人在场时这几样只有完全相同的调用被他免问过才执行；参数差一点也要他点头。process 只问启动：
        # poll 和 stop 只碰得到本任务自己启动的进程，编号每次不同，没法提前免问，事后点头时进程也早已回收。
        elif (
            unattended is not None
            and name in HELD_TOOLS
            and (name != "process" or arguments.get("action") == "start")
            and call_key(name, arguments) not in unattended.exempt
        ):
            result = await hold_for_approval(env, name, arguments)
        else:
            result = await tool.handler(env, arguments)
    except ToolError as exc:
        result = ToolResult(f"错误：{exc}", state="error")
    except (OSError, ValueError, TypeError, RuntimeError) as exc:
        result = ToolResult(f"错误：{type(exc).__name__}: {str(exc)[:500]}", state="error")
    finally:
        env.tool_seconds += max(
            0.0, time.perf_counter() - started - (env.model_seconds - model_seconds)
        )
    return result
