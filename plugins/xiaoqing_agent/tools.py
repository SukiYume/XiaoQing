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
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from core.ai import AIError, AIMessageAdapter
from core.ai_images import image_data_url
from core.delivery import CommandOutcome, DeliverySegments
from core.plugin_base import file_uri_to_path, head_tail_preview
from core.process_tree import ProcessResult, run_process
from core.router import CommandCatalogNode, command_access, resolve_catalog_invocation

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
from .prompts import command_allowed
from .shells import ShellSpec
from .tasks import AgentTask, Outcome

ToolHandler = Callable[["ToolEnv", dict[str, Any]], Awaitable["ToolResult"]]

_PLAN_STATUSES        = ("pending", "in_progress", "done")
_MAX_PLAN_STEPS       = 20
_MAX_WAIT_SECONDS     = 600.0
_MAX_PROGRESS         = 8
_PROGRESS_INTERVAL    = 15.0
_MAX_CHANGED_FILES    = 30
_MAX_SCANNED_ENTRIES  = 5000
_MAX_WRITE_CHARS      = 2_000_000
_MAX_CATALOG_LINES    = 40
_READ_SKIP_CHARS      = 1 << 20
_TRUNCATION_MARKER    = "\n…（中间输出已省略）…\n"
_CATALOG_CODE_RE      = re.compile(r"命令码：([^；\s]+)；")
_MAX_BATCH_COMMANDS   = 20
_NOTES_STOP           = "没有执行：发起人刚补充了要求，剩下的命令按新要求重新安排。"
_AGENT_DIR            = ".agent"
_CODEX_SESSION_PREFIX = "agent-"
# 这两个工具同一调用得到相同结果时提醒一次，第三次收尾：重复不会得到不同结果。
_REPEAT_CHECKED_TOOLS = frozenset({"xiaoqing_command", "xiaoqing_commands"})
# 按写入处理（去重、先给说明、没完成就停下）的命令性质：改数据的、删数据的、以她的身份对外发出的和
# 运行参数里的代码的。
WRITE_EFFECTS = frozenset({"write", "delete", "send", "execute"})
# 命令回报里的记录 ID（UUID、32 位或 8 位十六进制）：判断重复调用时不算差异。
_RECORD_ID_RE = re.compile(
    r"\b(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32}|[0-9a-f]{8})\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class ToolResult:
    content        : str
    final          : Outcome | None                                = None
    state          : Literal["ok", "error", "accepted", "blocked"] = "ok"
    command_outcome: CommandOutcome | None                         = None
    truncated      : bool                                          = False
    # 写入没有完成（失败或待确认）：同一轮里排在后面的调用按原计划已不成立，不再执行。
    halts_batch: bool = False
    # 非空时执行循环就此收尾：同一调用反复得到相同结果，再试也不会不同。
    stop: str = ""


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
    """一次任务内工具共享的环境；``deadline`` 是任务结束的 monotonic 时刻。"""

    context        : Any
    config         : AgentConfig
    task           : AgentTask
    workspace      : Path
    out_dir        : Path
    python         : str
    shell          : ShellSpec
    deadline       : float
    send_progress  : Callable[[str, list[str]], Awaitable[bool | None]]
    adapt_messages : AIMessageAdapter | None = None
    script_counter : int                     = 0
    media_counter  : int                     = 0
    command_counter: int                     = 0
    # 本次命令返回的本地文件；发起人不能读写本机文件时，只能发出这些和产出目录里的文件。
    command_files: set[Path] = field(default_factory=set)
    # 执行中交给模型的补充要求（含 Bot 管理员和群友的）：写进办事会话和统一记忆，也交给插件核对字段来源。
    user_updates: list[str] = field(default_factory=list)
    # 发起人在这个办事会话前几轮说的原话（旧→新）；和本轮原话、补充一起交给插件核对字段来源。
    session_requests: tuple[str, ...] = ()
    # 同一调用（工具、参数和去掉记录 ID 的结果）出现的次数。
    repeats: dict[str, int] = field(default_factory=dict)
    # 本任务里已经成功执行的写入命令（规范化后的命令 → 回报里的记录 ID）：完全相同的不再执行第二遍。
    writes: dict[str, str] = field(default_factory=dict)
    # 本轮可直接执行命令的服务：分流选定或用 xiaoqing_commands 查过用法的；其他服务先查再用。
    selected_plugins: set[str] = field(default_factory=set)
    # 本轮实际提供了命令说明的服务，随该轮保存和裁剪。
    catalog_plugins: set[str] = field(default_factory=set)
    # 失败、待确认、被权限挡住或后台接收、还没有后续成功结果的命令（命令码 → 状态）。
    unresolved_commands: dict[str, str] = field(default_factory=dict)
    # 模型调用次数与累计耗时、工具累计耗时（秒），任务结束时写进日志。
    model_calls  : int   = 0
    model_seconds: float = 0.0
    tool_seconds : float = 0.0
    # 本任务里可以用 read_image 查看的图片（编号 → 本机文件）：本轮附图和 chat_history 翻到的。
    images: dict[str, Path] = field(default_factory=dict)
    # 待批准项与免问清单（见 approvals.py）；无人值守的这次运行里新记下的待批准项；
    # 当面的私聊里发起人还没决定的待批准项（交给执行模型看，它决定不了）。
    approvals: ApprovalStore | None = None
    held     : list[Approval] = field(default_factory=list)
    pending  : list[Approval] = field(default_factory=list)
    # 这一轮他回答了已经过期或决定过的待批准项时，那几条存下来的调用（``call_key`` → 告诉他的那句）：
    # 这一轮里一模一样的调用不执行，免得照聊天里的原文把它重做一遍。只管这一轮。
    fenced: dict[str, str] = field(default_factory=dict)
    # 无人值守的这一轮又让自己过一阵醒来接着做：这一轮结束时不打扰发起人。
    woke_later: bool = False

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


def resolve_path(env: ToolEnv, raw: str) -> Path:
    path = Path(raw.strip()).expanduser()
    return path if path.is_absolute() else env.workspace / path


def _ensure_local(env: ToolEnv) -> None:
    """本机工具每次调用前都向 Core 复核，发起人失去 ``/shell`` 的权限后同一任务里也立即失效。"""

    service = getattr(env.context.capabilities, "local_tools", None)
    if service is None:
        raise ToolError("没有执行代码、读写本机文件的权限。")
    try:
        service.ensure_authorized()
    except PermissionError as exc:
        raise ToolError("发起人现在没有使用 /shell 的权限，不能再执行代码或读写本机文件。") from exc


def _local_allowed(env: ToolEnv) -> bool:
    try:
        _ensure_local(env)
    except ToolError:
        return False
    return True


def _outgoing_files(env: ToolEnv, items: list[str]) -> list[Path]:
    """要发到 QQ 的文件。读本机文件和 /shell 同权限：没有这项权限时只能发这次任务的产出。"""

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
        dirs[:] = [name for name in dirs if name != _AGENT_DIR and not name.startswith(".git")]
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


def _format_process(result: ProcessResult, limit: int, changed: list[str]) -> str:
    if result.timed_out:
        status = "超时，进程已终止"
    elif result.output_limited:
        status = "输出过大，进程已终止"
    else:
        status = f"exit_code={result.exit_code}"
    parts = [status]
    if result.stdout.strip():
        parts.append("stdout:\n" + truncate(result.stdout.rstrip(), int(limit * 0.7)))
    if result.stderr.strip():
        parts.append("stderr:\n" + truncate(result.stderr.rstrip(), int(limit * 0.3)))
    if not result.stdout.strip() and not result.stderr.strip():
        parts.append("（没有输出）")
    if changed:
        parts.append("新增或修改的文件: " + ", ".join(changed))
    return "\n".join(parts)


def _process_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "PYTHONIOENCODING": "utf-8",
            "PYTHONUTF8"      : "1",
            "PYTHONUNBUFFERED": "1",
            "MPLBACKEND"      : "Agg",
        }
    )
    return env


async def _run_in_workspace(env: ToolEnv, argv: list[str], timeout: float) -> ToolResult:
    before = await asyncio.to_thread(_snapshot, env.workspace)
    result = await run_process(argv, cwd=env.workspace, timeout=timeout, env=_process_env())
    after  = await asyncio.to_thread(_snapshot, env.workspace)
    failed = result.timed_out or result.output_limited or result.exit_code != 0
    return ToolResult(
        _format_process(result, env.config.max_tool_output_chars, _changed(before, after)),
        state="error" if failed else "ok",
    )


# ──────────────────── 基础工具 ────────────────────


async def _run_python(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    code    = string_arg(args, "code")
    timeout = _timeout(env, args.get("timeout_seconds"))
    env.script_counter += 1
    script = (
        env.workspace / _AGENT_DIR / "scripts" / f"{env.task.task_id}-{env.script_counter:02d}.py"
    )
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


def _read_text(path: Path, offset: int, limit: int) -> str:
    """按字符分段读取；只把请求的那一段读进内存，大日志、大表格也不会整体载入。"""

    if not path.is_file():
        raise ToolError(f"文件不存在: {path}")
    size = path.stat().st_size
    with path.open("rb") as binary:
        head = binary.read(4096)
    if b"\x00" in head:
        return f"{path} 是二进制文件，大小 {size} 字节。图片内容请使用 read_image。"
    with path.open("r", encoding="utf-8", errors="replace") as stream:
        skipped = 0
        while skipped < offset:
            piece = stream.read(min(_READ_SKIP_CHARS, offset - skipped))
            if not piece:
                break
            skipped += len(piece)
        chunk = stream.read(limit)
        more  = bool(stream.read(1))
    if skipped < offset:
        return f"offset 超出文件末尾：文件只有 {skipped} 个字符。"
    if not chunk:
        return "（已经读到文件末尾）"
    end = offset + len(chunk)
    if more:
        chunk += f"\n…（文件 {size} 字节，已显示第 {offset}–{end} 个字符；用 offset={end} 继续读）"
    return chunk


async def _read_file(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    _ensure_local(env)
    path   = resolve_path(env, string_arg(args, "path"))
    offset = args.get("offset", 0)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        offset = 0
    return ToolResult(
        await asyncio.to_thread(_read_text, path, offset, env.config.max_tool_output_chars)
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
    service = getattr(env.context.capabilities, "chat_history", None)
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
    result = await service.read(payload)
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
    principal       = getattr(context, "principal", None)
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


async def _xiaoqing_commands(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    query = string_arg(args, "query", required=False)
    page = args.get("page", 1)
    if type(page) is not int or page < 1:
        raise ToolError("page 必须是正整数")
    lines   = catalog_lines(env.context, query)
    heading = ""
    if not lines and query.strip() and catalog_lines(env.context, query, include_unavailable=True):
        return ToolResult("匹配的功能需要当前身份没有的权限。", state="blocked")
    if not lines and query.strip():
        terms = query.strip().lstrip("/").casefold().split()
        for root in env.context.get_command_catalog():
            if terms[0] in {
                root.plugin.casefold(),
                root.code.casefold(),
                *_names(root),
            } and not command_allowed(root, env.context.principal):
                return ToolResult("当前身份没有使用这个插件的权限。", state="blocked")
            if terms[0] in _names(root):
                branch     = resolve_catalog_invocation(root, " ".join(terms[1:])).node
                candidates = [node for node in branch.walk() if terms[-1] in _names(node)]
                for node in candidates or branch.children or (branch,):
                    lines.extend(catalog_lines(env.context, node.code))
                heading = "完整路径未匹配，以下为该入口的相关命令；按列出的用法选择：\n\n"
                break
    if not lines:
        return ToolResult(
            "当前可用目录没有匹配的命令。可查询顶层目录确认能力范围。",
            state="error",
        )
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


_MEDIA_LABELS = {
    "image" : "图片",
    "emoji" : "图片",
    "record": "语音",
    "video" : "视频",
    "file"  : "文件",
}
_BASE64_SUFFIX = {
    "image" : ".png",
    "emoji" : ".png",
    "record": ".mp3",
    "video" : ".mp4",
    "file"  : ".bin",
}


def _save_base64_media(path: Path, payload: str) -> str:
    data = base64.b64decode(payload, validate=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


async def _segments_to_text(
    env: ToolEnv,
    segments: list[dict[str, Any]],
    result_text: str,
) -> tuple[str, list[str]]:
    """把命令回复段转成模型可读文本；图片、语音、视频和文件给出本地路径，可以放进 final_answer.files。

    同时返回这些本地路径，命令的发送回执随它们实际发出时结算。
    """

    texts: list[str]            = []
    media: dict[str, list[str]] = {}
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        kind = str(segment.get("type") or "")
        raw  = segment.get("data")
        data = raw if isinstance(raw, dict) else {}
        if kind == "text":
            texts.append(str(data.get("text", "")))
            continue
        if kind not in _MEDIA_LABELS:
            if kind:
                texts.append(f"[{kind}]")
            continue
        label    = _MEDIA_LABELS[kind]
        source   = str(data.get("file") or data.get("url") or "")
        from_uri = file_uri_to_path(source)
        local    = str(from_uri) if from_uri else (source if Path(source).is_absolute() else None)
        if local:
            media.setdefault(label, []).append(local)
            env.command_files.add(Path(local).resolve())
        elif source.startswith("base64://"):
            # 同一任务里每次命令都从第一个消息段数起；用任务内递增序号命名，不会互相覆盖。
            env.media_counter += 1
            target = env.out_dir / (
                f"command-{kind}-{env.media_counter}{_BASE64_SUFFIX.get(kind, '.bin')}"
            )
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
    if (
        not isinstance(commands, list)
        or not 1 <= len(commands) <= _MAX_BATCH_COMMANDS
        or not all(isinstance(item, str) and item.strip() for item in commands)
    ):
        raise ToolError(f"commands 需要是 1–{_MAX_BATCH_COMMANDS} 条非空命令文本的数组。")
    if type(all_pages) is not bool:
        raise ToolError("all_pages 需要是 true 或 false。")
    results: list[tuple[str, ToolResult]] = []
    for index, command in enumerate(commands):
        if index and env.task.notes:
            results.append((command, ToolResult(_NOTES_STOP, state="error")))
            break
        result = await _run_one_command(env, command.strip(), all_pages)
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
    env: ToolEnv,
    name: str,
    args: dict[str, Any],
    *,
    code: str          = "",
    effect: str | None = None,
) -> ToolResult:
    """没有人在场时不执行这次调用，原样记成待批准项，随这次的结果发给发起人。"""

    unattended, store = env.task.unattended, env.approvals
    if unattended is None or store is None:
        raise RuntimeError("only unattended runs hold calls for approval")
    env.unresolved_commands[code or name] = "incomplete"
    known = next((item for item in env.held if (item.name, item.args) == (name, args)), None)
    if known is not None:
        return ToolResult(
            f"没有执行：这一步已经记成待批准项 [{known.approval_id}]。",
            state       = "blocked",
            halts_batch = True,
        )
    now      = time.time()
    approval = Approval(
        approval_id   = new_approval_id(),
        owner         = env.task.chat.user_id,
        chain         = unattended.chain,
        task_id       = env.task.task_id,
        name          = name,
        args          = args,
        code          = code,
        effect        = effect,
        expires_at    = now + env.config.approval_hours * 3600,
        request_texts = list(unattended.words),
        keep_seconds  = env.config.approval_hours * 3600,
    )
    if not fits_one_message(approval, env.config.approval_hours):
        return ToolResult(
            f"没有执行：这一步太长（{len(approval.what)} 字），没法原样交给发起人确认。"
            "把要做的事和方案告诉他，等他当面交代。",
            state       = "blocked",
            halts_batch = True,
        )
    if not await store.add(approval, now):
        return ToolResult(
            "没有执行：发起人等着点头的事已经太多，这一件没有记下。交代结果时如实告诉他。",
            state       = "blocked",
            halts_batch = True,
        )
    env.held.append(approval)
    return ToolResult(
        f"没有执行：现在没有人在场，这一步要发起人点头。已经记成待批准项 [{approval.approval_id}]，"
        "在这次的回复之后发给他。接着做不依赖它的事，交代时说这件在等他点头。",
        state       = "blocked",
        halts_batch = True,
    )


def fenced_call(env: ToolEnv, name: str, args: dict[str, Any]) -> ToolResult | None:
    """这一轮他回答的是一条已经过期或决定过的待批准项时，和它存下来的调用一模一样的不执行。"""

    note = env.fenced.get(call_key(name, args))
    if note is None:
        return None
    return ToolResult(
        f"没有执行：这和他刚回答的那条待批准项存下来的调用一模一样。{note}",
        state       = "blocked",
        halts_batch = True,
    )


async def _run_one_command(env: ToolEnv, command: str, all_pages: bool) -> ToolResult:
    """执行一条命令；查询带 all_pages 时沿插件给的下一页取齐。"""

    resolved = resolve_command(env.context, command)
    if resolved is not None and resolved[1].node.effect in WRITE_EFFECTS:
        return await _run_write(env, command)
    visited   : set[str]   = set()
    outputs   : list[str]  = []
    first_page: int | None = None
    truncated              = False
    while True:
        visited.add(command)
        result = await _run_safely(env, command)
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


async def _run_safely(env: ToolEnv, command: str) -> ToolResult:
    """执行一条命令；执行出错时变成错误回报，同一组里前面的结果不受影响。取消照常向上传播。"""

    try:
        return await _run_xiaoqing_command(env, command)
    except (ToolError, OSError, ValueError, TypeError, RuntimeError) as exc:
        return ToolResult(f"错误：{type(exc).__name__}: {str(exc)[:500]}", state="error")


async def _run_write(env: ToolEnv, command: str) -> ToolResult:
    """执行一条写入；没有完成时同一组、同一轮后面的命令不再执行，由模型看过这项回报后重新安排。"""

    result             = await _run_safely(env, command)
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


def _write_key(invocation: Any) -> str:
    """写入命令的规范形式（命令码加空白归一后的参数）：完全相同的两次写入在同一任务里只执行一次。"""

    return f"{invocation.node.code} " + " ".join(invocation.arguments.split())


def resolve_command(context: Any, command: str) -> tuple[CommandCatalogNode, Any] | None:
    """按命令目录解析一条命令：返回顶层入口与具体调用；不是已知入口时为 ``None``。"""

    tokens = command.strip().lstrip("/").split(maxsplit=1)
    if not tokens:
        return None
    scope = tokens[0].casefold()
    for root in context.get_command_catalog():
        if scope in _names(root):
            return root, resolve_catalog_invocation(root, tokens[1] if len(tokens) > 1 else "")
    return None


async def _run_xiaoqing_command(env: ToolEnv, command: str) -> ToolResult:
    """执行一条命令：所有命令（包括自动翻页的续页和同意后的待批准项）都经过这里。

    没有人在场时这里是唯一的闸门：认不出的命令不执行，只有查询和免问的写入执行，其余记成待批准项。
    当面的一轮里，和他刚回答的已经结束的待批准项一模一样的命令不执行（``fenced_call``）。
    """

    fenced = fenced_call(env, "xiaoqing_command", {"command": command})
    if fenced is not None:
        return fenced
    command_key = command.lstrip("/").split(maxsplit=1)[0].casefold()
    is_help    = False
    write_key  = ""
    resolved   = resolve_command(env.context, command)
    unattended = env.task.unattended
    if resolved is None and unattended is not None:
        env.unresolved_commands[command_key] = "blocked"
        return ToolResult(
            "没有执行：认不出这条命令，现在没有人在场，认不出的命令不执行。",
            state       = "blocked",
            halts_batch = True,
        )
    if resolved is not None:
        root, invocation = resolved
        scope       = root.plugin
        command_key = invocation.node.code
        is_help     = invocation.node.name == "help" or root.name == "help"
        if command_access(invocation.node, env.context.principal):
            env.unresolved_commands[command_key] = "blocked"
            return ToolResult("当前身份或会话场景不能使用这条命令。", state="blocked")
        node = invocation.node
        if unattended is not None and not runs_unattended(
            node.effect, node.code, command, unattended.exempt
        ):
            return await hold_for_approval(
                env, "xiaoqing_command", {"command": command}, code=node.code, effect=node.effect
            )
        if node.effect in WRITE_EFFECTS:
            if not is_help and scope not in env.selected_plugins:
                # 还没看过说明的服务：查询直接执行（写错了插件自己会报）；写入先把说明交给模型，
                # 省掉“被拒 → 再查用法”的那一轮。说明给过之后这个服务就可以直接用。
                env.selected_plugins.add(scope)
                env.catalog_plugins.add(scope)
                usage = "\n\n".join(catalog_lines(env.context, root.name))
                return ToolResult(
                    f"没有执行：上下文里还没有 {scope} 服务的命令说明。说明如下，按它核对参数后直接执行。\n\n"
                    + truncate(usage, env.config.max_tool_output_chars),
                    state="error",
                )
            write_key = _write_key(invocation)
    if write_key in env.writes:
        written = env.writes[write_key]
        return ToolResult(
            f"这次写入和本任务前面成功执行的一次完全相同（{('记录 ID：' + written) if written else '见前面的回报'}），"
            "没有再执行。",
            state="blocked",
        )
    runner = getattr(env.context.capabilities, "command_runner", None)
    if runner is None:
        raise ToolError("命令能力不可用")
    env.task.activity = f"执行 {command.split()[0][:30]}"
    # 每次调用一个独立的操作标识：插件按它防重复结算时，同一任务里两次独立调用不会被当成一次。
    env.command_counter += 1
    # 发起人本人在这个会话里的原话交给插件，由插件核对写入的字段和数量确实出自原话。
    result = await runner.run(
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
    failed = (outcome is not None and outcome.state in {"error", "incomplete"}) or body.startswith(
        "❌"
    )
    if (
        failed
        or (outcome is not None and outcome.state == "accepted")
        or _TRUNCATION_MARKER in body
    ):
        env.unresolved_commands[command_key] = (
            outcome.state
            if outcome is not None and outcome.state != "completed"
            else ("error" if failed else "truncated")
        )
    else:
        env.unresolved_commands.pop(command_key, None)
    if write_key and not failed:
        record_match          = _RECORD_ID_RE.search(body)
        env.writes[write_key] = record_match.group(0) if record_match else ""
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
    return ToolResult(
        body,
        state           = "error" if failed else "ok",
        command_outcome = outcome,
        truncated       = _TRUNCATION_MARKER in body,
    )


# ──────────────────── SSH 与 Codex ────────────────────


async def _ssh_servers(env: ToolEnv, _args: dict[str, Any]) -> ToolResult:
    service = getattr(env.context.capabilities, "ssh_agent", None)
    if service is None:
        raise ToolError("SSH 能力不可用")
    servers = await service.list_servers()
    if not servers:
        return ToolResult("还没有配置任何 SSH 服务器（管理员可用 /ssh add 添加）。")
    return ToolResult(json.dumps(servers, ensure_ascii=False))


async def _ssh_run(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    service = getattr(env.context.capabilities, "ssh_agent", None)
    if service is None:
        raise ToolError("SSH 能力不可用")
    server            = string_arg(args, "server").strip()
    command           = string_arg(args, "command")
    timeout           = _timeout(env, args.get("timeout_seconds"))
    env.task.activity = f"在 {server} 上执行命令"
    result = await service.run(server=server, command=command, timeout_seconds=timeout)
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
    return ToolResult(
        f"{status}\n{truncate(output, env.config.max_tool_output_chars)}",
        state="error" if failed else "ok",
    )


def codex_session_label(task: AgentTask) -> str:
    return f"{_CODEX_SESSION_PREFIX}{task.chat.key}"[:32]


async def _codex_run(env: ToolEnv, args: dict[str, Any]) -> ToolResult:
    service = getattr(env.context.capabilities, "codex_agent", None)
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
    result            = await service.run_task(
        session         = codex_session_label(env.task),
        prompt          = prompt,
        cwd             = cwd,
        timeout_seconds = seconds,
    )
    if result.get("status") == "error":
        raise ToolError(str(result.get("error") or "Codex 任务未能提交"))
    images = [str(item) for item in result.get("images") or [] if isinstance(item, str)]
    lines  = [
        f"status={result.get('status')} exit_code={result.get('exit_code')}"
        f" 工作目录={result.get('cwd')}",
        truncate(
            str(result.get("final_text") or "").strip() or "（Codex 没有输出文字）",
            env.config.max_tool_output_chars,
        ),
    ]
    if result.get("stderr_tail"):
        lines.append("stderr:\n" + truncate(str(result["stderr_tail"]), 2000))
    if images:
        lines.append("Codex 产出的图片（可放进 final_answer.files）: " + ", ".join(images))
    succeeded = (
        result.get("status") == "done"
        and result.get("exit_code") == 0
        and not result.get("timed_out")
    )
    if not succeeded:
        lines.insert(0, "Codex 任务没有成功完成（失败、超时、被取消或退出码非零）。")
    return ToolResult(
        "\n".join(lines),
        state="ok" if succeeded else "error",
    )


# ──────────────────── 待批准项 ────────────────────


async def decide_approval(
    env: ToolEnv, approval_id: str, approve: bool, *, always: bool = False
) -> ToolResult:
    """发起人当面回答了一条待批准项：同意就执行存下来的那一次调用本身，权限按他此刻的身份。

    取走即作数（至多执行一次），过期的取不到；无人值守的运行和群里都不能决定。私聊里按他的原话读出的
    决定（``runtime.AgentRuntime._answer_pending``）、``/agent approve|reject`` 和 Pendo Web 上的同意、
    拒绝都走这里。``always`` 把这一条的 ``exempt_key`` 记进这一串定时任务的免问清单：写入命令免掉这个
    命令码，``execute`` 命令和本机、服务器工具免掉完全相同的这次调用；删除、对外发送和没声明的命令
    不免问。没有这一条或已经过期时抛出 ``ToolError``。
    """

    if env.task.unattended is not None or not env.task.chat.is_private or env.approvals is None:
        raise ToolError("待批准项只能由发起人在私聊里当面决定。")
    owner = env.task.chat.user_id
    approval = await env.approvals.take(owner, approval_id, time.time(), approve=approve)
    if approval is None:
        raise ToolError(f"没有待批准项 {approval_id}，或者已经过期作废了。")
    env.pending = [item for item in env.pending if item.approval_id != approval_id]
    if not approve:
        return ToolResult(f"待批准项 [{approval_id}] 作罢了，没有执行。")
    note = ""
    if always:
        if approval.exempt_key:
            await env.approvals.exempt(owner, approval.chain, approval.exempt_key)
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


def build_tools(env: ToolEnv) -> dict[str, Tool]:
    """按发起人的权限和当前可用能力生成工具表；用不了的工具不出现在模型面前。

    执行代码、读写本机文件（``local_tools``）、SSH 与 Codex 都由 Core 只签发给 Bot 管理员，
    和 ``/shell``、``/ssh``、``/codex`` 同权限，每次调用复核；XiaoQing 命令照常按各自的权限执行。
    """

    local = [
        Tool(
            "run_python",
            "在工作目录运行一段 Python 脚本（独立进程，变量不跨调用保留，用文件传递中间结果）。"
            f"解释器: {env.python}。适合计算、数据处理、画图（matplotlib 已设为 Agg，"
            "用 savefig 保存 PNG）、生成文件、联网抓取等。返回 stdout/stderr 和新产生的文件。",
            object_schema(
                {
                    "code"           : {"type": "string", "description": "完整的 Python 源码"},
                    "timeout_seconds": _TIMEOUT_PROPERTY,
                },
                ["code"],
            ),
            _run_python,
        ),
        Tool(
            "run_shell",
            f"在工作目录执行一条 shell 命令。Shell: {env.shell.label}。命令必须能自行结束，"
            "不要启动需要交互输入的程序。",
            object_schema(
                {
                    "command"        : {"type": "string", "description": "要执行的命令文本"},
                    "timeout_seconds": _TIMEOUT_PROPERTY,
                },
                ["command"],
            ),
            _run_shell,
        ),
        Tool(
            "read_file",
            "读取文本文件内容（相对工作目录或绝对路径），长文件用 offset 分段读。",
            object_schema(
                {
                    "path"  : {"type": "string"},
                    "offset": {"type": "integer", "description": "从第几个字符开始，默认 0"},
                },
                ["path"],
            ),
            _read_file,
        ),
        Tool(
            "write_file",
            "写入（覆盖）一个 UTF-8 文本文件，自动创建目录。",
            object_schema(
                {"path": {"type": "string"}, "content": {"type": "string"}}, ["path", "content"]
            ),
            _write_file,
        ),
    ]
    tools_has_local = getattr(env.context.capabilities, "local_tools", None) is not None
    tools           = [
        *(local if tools_has_local else ()),
        Tool(
            "update_plan",
            "记录或更新任务计划（步骤较多时使用）。用 /agent status 能看到。",
            object_schema(
                {
                    "steps": {
                        "type" : "array",
                        "items": object_schema(
                            {
                                "step"  : {"type": "string"},
                                "status": {"type": "string", "enum": list(_PLAN_STATUSES)},
                            },
                            ["step", "status"],
                        ),
                    }
                },
                ["steps"],
            ),
            _update_plan,
        ),
        Tool(
            "send_message",
            "给发起人发一条进度消息（可附图片/文件）。只在耗时较长、确有必要时使用，不要刷屏。",
            object_schema({"text": {"type": "string"}, "files": _FILES_PROPERTY}, ["text"]),
            _send_message,
        ),
        Tool(
            "final_answer",
            "交付回复并结束这一轮。三种情况用它：要发起人回答或决定（state=needs_user）、做不到（state=blocked）、"
            "要附文件；其余办完了直接回复文字即可。text 是发给发起人的回复，按人设说，清单、代码和文稿按请求完整给出。"
            "省略 files 时附上本次命令返回的文件；指定 files 时用工具返回的原始路径，空数组表示不附文件。",
            object_schema(
                {
                    "text" : {"type": "string"},
                    "files": _FILES_PROPERTY,
                    "state": {
                        "type": "string",
                        "enum": ["done", "needs_user", "blocked", "unfinished"],
                        "description": "needs_user 要发起人回答或决定，blocked 权限或服务阻碍，unfinished 还有已授权的事没做完；省略时按命令结果判断。",
                    },
                },
                ["text"],
            ),
            _final_answer,
        ),
    ]
    capabilities = env.context.capabilities
    if getattr(capabilities, "chat_history", None) is not None:
        tools.append(
            Tool(
                "chat_history",
                "查看发起人所在会话的聊天记录（含图片的识图描述），旧→新列出。"
                "上下文里没有、但可能在之前聊天里出现过的内容，先用它自己找。"
                "不带条件看最近的记录；query 按空格分隔的关键词筛选，sender 按发言人昵称或 QQ 号筛选，"
                "images_only 只看发过图片的；before 填上一页末尾给出的位置或某条消息的 #ID，看那之前的。",
                object_schema(
                    {
                        "count"      : {"type": "integer", "minimum": 1, "maximum": 50},
                        "query"      : {"type": "string"},
                        "sender"     : {"type": "string"},
                        "images_only": {"type": "boolean"},
                        "before"     : {"type": "string"},
                    }
                ),
                _chat_history,
            )
        )
    # 图片可能在任务中途才出现（chat_history 翻到、补充要求附带），有识图能力就提供。
    if getattr(capabilities, "ai", None) is not None:
        tools.append(
            Tool(
                "read_image",
                "仔细查看一张图片并回答 question（默认描述画面并逐字转写文字）。"
                "image 填本轮附图或 chat_history 给出的图片编号（如 img-3fa9c1428ae0）"
                + ("，也可以填本机图片路径。" if tools_has_local else "。"),
                object_schema(
                    {"image": {"type": "string"}, "question": {"type": "string"}}, ["image"]
                ),
                _read_image,
            )
        )
    # 只有能再次查看外部状态（本机进程、远端服务器、Codex）时等待才有意义；插件命令的后台任务由插件通知。
    if any(
        getattr(capabilities, name, None) is not None
        for name in ("local_tools", "ssh_agent", "codex_agent")
    ):
        tools.append(
            Tool(
                "wait",
                "等待一段时间（最多 600 秒），只用于轮询之后还能再查看的外部状态，比如远端任务。",
                object_schema({"seconds": {"type": "number"}}, ["seconds"]),
                _wait,
            )
        )
    if getattr(capabilities, "command_runner", None) is not None:
        tools += [
            Tool(
                "xiaoqing_commands",
                "查询 XiaoQing 已有命令及用法。上下文里已经有某个服务的命令说明时直接用，不必再查；"
                "要用其他服务或用法不明时再查，查过的服务随后可以直接执行。"
                "不带 query 列顶层命令；query 可填完整路径、别名或空格分隔关键词："
                "完整路径（如“插件名 子命令”）给出该命令的参数、默认值和全部示例，关键词搜索相关命令。按 page 翻页。",
                object_schema(
                    {"query": {"type": "string"}, "page": {"type": "integer", "minimum": 1}}
                ),
                _xiaoqing_commands,
            ),
            Tool(
                "xiaoqing_command",
                "以发起人的身份按顺序执行一组 XiaoQing 命令，查询和写入都用它；权限和场景限制与发起人本人发送时相同，"
                "只支持单次调用的命令。\n"
                "- 参数按上下文里的命令说明填写。还没有说明的服务：查询可以直接执行，写入会先返回该服务的说明。\n"
                "- 参数、默认值和确认方式由命令说明定义。接受自然语言的参数保留用户的具体要求，指代补成明确对象；"
                "结构化参数按说明对应字段。\n"
                "- 参数已齐备的多条命令放进同一个 commands，按请求的顺序执行；依赖前一条结果的命令在拿到结果后组织。"
                "某条写入失败、待确认或重复时停在那一条，后面的不执行。\n"
                "- 修改作用于原记录；删除限定到指定对象和数量。\n"
                "- 需要完整分页清单时带 all_pages。\n"
                "- 需要 @ 某人时写 [CQ:at,qq=QQ号]。代码执行、远端命令和编程任务在本轮提供时改用 run_python、ssh_run、codex_run；"
                "插件的会话列表、配置、历史等管理功能通过对应命令查询。",
                object_schema(
                    {
                        "commands": {
                            "type"       : "array",
                            "items"      : {"type": "string"},
                            "minItems"   : 1,
                            "maxItems"   : _MAX_BATCH_COMMANDS,
                            "description": "要执行的命令，按顺序；只有一条时也写成数组。",
                        },
                        "all_pages": {
                            "type"       : "boolean",
                            "description": "查询需要完整分页清单时为 true：程序沿插件给的下一页自动取齐，并报告完整性。",
                        },
                    },
                    ["commands"],
                ),
                _xiaoqing_command,
            ),
        ]
    if getattr(capabilities, "ssh_agent", None) is not None:
        tools += [
            Tool(
                "ssh_servers",
                "列出已配置的 SSH 服务器。",
                object_schema({}),
                _ssh_servers,
            ),
            Tool(
                "ssh_run",
                "在一台已配置的 SSH 服务器上执行一条命令（每次独立连接，命令需能自行结束）。",
                object_schema(
                    {
                        "server"         : {"type": "string", "description": "服务器名称"},
                        "command"        : {"type": "string"},
                        "timeout_seconds": _TIMEOUT_PROPERTY,
                    },
                    ["server", "command"],
                ),
                _ssh_run,
            ),
        ]
    if getattr(capabilities, "codex_agent", None) is not None:
        tools.append(
            Tool(
                "codex_run",
                "把较大的编程或文件处理任务交给本机 Codex CLI 执行并等待结果（通常几分钟）。"
                "同一会话的 Codex 会记得之前的上下文。Codex 只能在它自己允许的目录里工作，"
                "通常不填 cwd，用它的默认工作目录；结果文件路径会在回复里给出。"
                "Codex 产出的图片会返回路径。",
                object_schema(
                    {
                        "prompt": {"type": "string", "description": "给 Codex 的完整任务说明"},
                        "cwd"   : {
                            "type"       : "string",
                            "description": "可选；必须在 Codex 允许的目录内，只在第一次创建会话时生效",
                        },
                        "timeout_minutes": {"type": "integer"},
                    },
                    ["prompt"],
                ),
                _codex_run,
            )
        )
    return {tool.name: tool for tool in tools}


def _note_repeat(env: ToolEnv, name: str, raw_arguments: Any, result: ToolResult) -> None:
    """同一调用得到相同结果（记录 ID 不算差异）：第二次在回报里提醒，第三次让执行循环收尾。"""

    try:
        arguments = json.dumps(parse_arguments(raw_arguments), ensure_ascii=False, sort_keys=True)
    except ToolError:
        arguments = str(raw_arguments)
    observation = f"{name}\n{' '.join(arguments.split())}\n{_RECORD_ID_RE.sub('#', result.content)}"
    fingerprint = hashlib.sha256(observation.encode("utf-8")).hexdigest()
    count = env.repeats.get(fingerprint, 0) + 1
    env.repeats[fingerprint] = count
    if count == 2:
        result.content += (
            "\n（这次调用和结果都和本任务前面一次相同，重复不会得到不同结果：换个做法，"
            "或者直接把已有结果和缺口告诉发起人。）"
        )
    elif count >= 3:
        result.stop = "同一调用三次得到相同结果"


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
    tools: dict[str, Tool],
    env: ToolEnv,
    name: str,
    raw_arguments: Any,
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
        # 没人在场时这几样只有完全相同的调用被他免问过才执行；参数差一点也要他点头。
        elif (
            unattended is not None
            and name in HELD_TOOLS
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
    if name in _REPEAT_CHECKED_TOOLS:
        _note_repeat(env, name, raw_arguments, result)
    return result
