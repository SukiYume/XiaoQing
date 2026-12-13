"""有界执行 Codex CLI，并管理流式输出、进程树和临时文件。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.shared.lifecycle import await_owned, to_thread_owned
from core.shared.log import LogEvent
from core.shared.text import has_control_characters, head_tail_preview
from core.shared.windows_job import WindowsJob

from .artifacts import IMAGE_EXTENSIONS, MAX_REFERENCED_PATH_CHARS
from .config import MAX_INT64, CodexPluginConfig

if TYPE_CHECKING:
    from .manager import RuntimeJob

log                 = logging.getLogger(__name__)
_USAGE_KEYS         = ("input_tokens", "cached_input_tokens", "output_tokens")
MAX_THREAD_ID_CHARS = 512
# 排错用的输出尾部：内存里留多少字节，交出去多少字符
_TAIL_BYTES = 8 * 1024
_TAIL_CHARS = 1600
# 杀掉进程树后等待父进程退出的上限，父进程退出后继续读管道尾部的上限（秒）
_STOP_TIMEOUT_SECONDS = 5
_PIPE_DRAIN_SECONDS   = 5


@dataclass
class CodexRunResult:
    exit_code     : int | None
    thread_id     : str | None
    final_text    : str
    stderr_tail   : str        = ""
    timed_out     : bool       = False
    cancelled     : bool       = False
    output_limited: bool       = False
    output_path   : str | None = None
    image_paths   : list[str] = field(default_factory=list)
    usage         : dict[str, int] = field(default_factory=dict)


class OutputBudgetExceeded(RuntimeError):
    """子进程输出流或结果文件超过预算时使用的内部异常。"""


class _JobCancelled(Exception):
    """任务被取消，用来结束读写协程组。"""


def _extract_image_paths(value: Any, *, max_items: int = 100, _depth: int = 0) -> list[str]:
    if max_items <= 0 or _depth > 16:
        return []
    paths: list[str] = []
    if isinstance(value, str):
        cleaned = value.strip().strip("\"'`").strip()
        lowered = cleaned.lower()
        if (
            cleaned
            and len(cleaned) <= MAX_REFERENCED_PATH_CHARS
            and not has_control_characters(cleaned)
            and any(lowered.endswith(ext) for ext in IMAGE_EXTENSIONS)
        ):
            paths.append(cleaned)
    elif isinstance(value, (dict, list)):
        children = value.values() if isinstance(value, dict) else value
        for child in children:
            paths.extend(
                _extract_image_paths(child, max_items=max_items - len(paths), _depth=_depth + 1)
            )
            if len(paths) >= max_items:
                break
    return paths


def _valid_thread_id(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > MAX_THREAD_ID_CHARS or has_control_characters(cleaned):
        return None
    return cleaned


def _valid_usage(value: Any) -> dict[str, int] | None:
    if not isinstance(value, dict):
        return None
    usage = {
        key: item
        for key in _USAGE_KEYS
        if type(item := value.get(key)) is int and 0 <= item <= MAX_INT64
    }
    return usage or None


@dataclass
class _EventSummary:
    thread_id       : str | None = None
    last_message    : str        = ""
    usage           : dict[str, int] = field(default_factory=dict)
    image_paths     : list[str] = field(default_factory=list)
    seen_image_paths: set[str] = field(default_factory=set, repr=False)


def _truncate_utf8(value: str, max_bytes: int) -> str:
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return value
    marker = b"\n...[output truncated]"
    clipped = encoded[: max_bytes - len(marker)].decode("utf-8", errors="ignore")
    return f"{clipped}{marker.decode()}"


class _ByteTail:
    def __init__(self) -> None:
        self.data = bytearray()

    def feed(self, chunk: bytes) -> None:
        self.data.extend(chunk)
        del self.data[:-_TAIL_BYTES]

    def text(self) -> str:
        return self.data.decode("utf-8", errors="replace").strip()[-_TAIL_CHARS:]


class _StdoutEventAccumulator:
    def __init__(self, config: CodexPluginConfig) -> None:
        self.config      = config
        self.total_bytes = 0
        self.pending     = bytearray()
        self.tail        = _ByteTail()
        self.summary     = _EventSummary()

    def feed(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)
        if self.total_bytes > self.config.max_stdout_bytes:
            raise OutputBudgetExceeded(f"stdout exceeded {self.config.max_stdout_bytes} bytes")
        self.tail.feed(chunk)
        self.pending.extend(chunk)
        while True:
            newline = self.pending.find(b"\n")
            if newline < 0:
                if len(self.pending) > self.config.max_json_line_bytes:
                    raise OutputBudgetExceeded(
                        f"stdout JSON line exceeded {self.config.max_json_line_bytes} bytes"
                    )
                break
            raw_line = bytes(self.pending[:newline])
            del self.pending[: newline + 1]
            self._consume_line(raw_line)

    def finish(self) -> None:
        if self.pending:
            self._consume_line(bytes(self.pending))
            self.pending.clear()

    def _consume_line(self, raw_line: bytes) -> None:
        if len(raw_line) > self.config.max_json_line_bytes:
            raise OutputBudgetExceeded(
                f"stdout JSON line exceeded {self.config.max_json_line_bytes} bytes"
            )
        line = raw_line.strip()
        if not line.startswith(b"{"):
            return
        try:
            event = json.loads(line.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeError):
            return
        if not isinstance(event, dict):
            return
        summary = self.summary
        kind    = event.get("type")
        if kind == "thread.started":
            summary.thread_id = _valid_thread_id(event.get("thread_id")) or summary.thread_id
        elif kind == "turn.completed":
            summary.usage = _valid_usage(event.get("usage")) or summary.usage
        elif kind == "item.completed":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") == "agent_message":
                text = item.get("text")
                if isinstance(text, str) and text:
                    summary.last_message = _truncate_utf8(text, self.config.max_final_output_bytes)
        remaining = self.config.max_image_artifacts * 4 - len(summary.image_paths)
        for path in _extract_image_paths(event, max_items=remaining):
            key = os.path.normcase(path)
            if key not in summary.seen_image_paths:
                summary.seen_image_paths.add(key)
                summary.image_paths.append(path)


class _StderrAccumulator:
    def __init__(self, max_bytes: int) -> None:
        self.max_bytes   = max_bytes
        self.total_bytes = 0
        self.tail        = _ByteTail()

    def feed(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)
        if self.total_bytes > self.max_bytes:
            raise OutputBudgetExceeded(f"stderr exceeded {self.max_bytes} bytes")
        self.tail.feed(chunk)


@dataclass(frozen=True)
class _StreamIoOutcome:
    timed_out     : bool = False
    cancelled     : bool = False
    output_limited: bool = False
    limit_reason  : str  = ""


@dataclass(frozen=True)
class _FinalOutputCapture:
    text        : str
    archive_path: str | None = None
    limited     : bool       = False
    reason      : str        = ""


async def _remove_output_path_with_retry(path: Path) -> None:
    """等待 Windows 句柄关闭后，删除临时或已放弃的输出文件。"""

    for delay in (0, 0.05, 0.1, 0.15, 0.2):
        await asyncio.sleep(delay)
        try:
            path.unlink(missing_ok=True)
            return
        except OSError as exc:
            error = exc
    log.error(LogEvent("output_remove.failed", file=path.name, error=error))


async def _read_stream(
    stream: asyncio.StreamReader,
    feed: Callable[[bytes], None],
    finish: Callable[[], None] = lambda: None,
) -> None:
    while chunk := await stream.read(64 * 1024):
        feed(chunk)
    finish()


async def _write_process_stdin(
    writer: asyncio.StreamWriter, payload: bytes, cancel_event: asyncio.Event
) -> None:
    try:
        if not cancel_event.is_set():
            writer.write(payload)
            await writer.drain()
    except ConnectionError:
        pass
    finally:
        writer.close()
        with suppress(ConnectionError, RuntimeError):
            await writer.wait_closed()


async def _raise_when_cancelled(cancel_event: asyncio.Event) -> None:
    await cancel_event.wait()
    raise _JobCancelled


async def _monitor_output_file(path: Path, max_bytes: int) -> None:
    delay = 0.1
    while True:
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        if size > max_bytes:
            raise OutputBudgetExceeded(f"final output exceeded {max_bytes} bytes")
        await asyncio.sleep(delay)
        delay = min(2.0, delay * 2)


def _delivery_preview(text: str, max_chars: int) -> str:
    text   = text.strip()
    marker = "\n\n...[delivery preview truncated]...\n\n"
    return head_tail_preview(text, max_chars, marker=marker)


def _archived_output_text(preview_source: str, destination: Path, config: CodexPluginConfig) -> str:
    """超长输出发送给用户的文本：保头尾的预览加归档文件名提示，总长不超过 ``max_delivery_text_chars``。"""

    notice         = f"\n\n[完整/受控输出已保存到文件: {destination.name}]"
    preview_budget = max(1, config.max_delivery_text_chars - len(notice))
    return f"{_delivery_preview(preview_source, preview_budget)}{notice}"


def _archive_destination(output_dir: Path, job: RuntimeJob) -> Path:
    descriptor, name = tempfile.mkstemp(
        prefix=f"codex-{job.label}-job-{job.job_id:04d}-", suffix=".txt", dir=output_dir
    )
    os.close(descriptor)
    return Path(name)


def _bounded_file_bytes(path: Path, max_bytes: int) -> tuple[bytes, int]:
    """最多读取 ``max_bytes``，同时保留文件开头和结尾。"""

    size = path.stat().st_size
    if size <= max_bytes:
        with path.open("rb") as handle:
            return handle.read(max_bytes), size

    marker = (
        f"\n\n...[file size {size} bytes; bytes omitted to enforce "
        f"the {max_bytes}-byte limit]...\n\n"
    ).encode()
    payload_budget = max_bytes - len(marker)
    head_size      = payload_budget * 2 // 3
    tail_size      = payload_budget - head_size
    with path.open("rb") as handle:
        head = handle.read(head_size)
        handle.seek(size - tail_size)
        tail = handle.read(tail_size)
    return head + marker + tail, size


def _capture_final_output(
    path: Path, *, output_dir: Path, job: RuntimeJob, config: CodexPluginConfig
) -> _FinalOutputCapture:
    try:
        payload, observed_size = _bounded_file_bytes(path, config.max_final_output_bytes)
    except FileNotFoundError:
        return _FinalOutputCapture(text="")
    decoded = (
        payload.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n").strip()
    )
    exceeds_disk_budget     = observed_size > config.max_final_output_bytes
    exceeds_delivery_budget = len(decoded) > config.max_delivery_text_chars
    if not exceeds_disk_budget and not exceeds_delivery_budget:
        return _FinalOutputCapture(text=decoded)

    destination = _archive_destination(output_dir, job)
    if exceeds_disk_budget:
        archive_payload = decoded.encode("utf-8", errors="replace")
        if len(archive_payload) > config.max_final_output_bytes:
            archive_payload = (
                archive_payload[: config.max_final_output_bytes]
                .decode("utf-8", errors="ignore")
                .encode("utf-8")
            )
        destination.write_bytes(archive_payload)
        path.unlink(missing_ok=True)
        reason = (
            f"final output was {observed_size} bytes; archived a bounded "
            f"{len(archive_payload)}-byte head/tail capture"
        )
    else:
        os.replace(path, destination)
        reason = (
            "final output exceeded the delivery preview limit of "
            f"{config.max_delivery_text_chars} characters"
        )
    return _FinalOutputCapture(
        text         = _archived_output_text(decoded, destination, config),
        archive_path = str(destination.resolve()),
        limited      = True,
        reason       = reason,
    )


def _archive_large_message(
    text: str, *, output_dir: Path, job: RuntimeJob, config: CodexPluginConfig
) -> _FinalOutputCapture:
    text = text.strip()
    encoded = text.encode("utf-8", errors="replace")
    limited_bytes = encoded[: config.max_final_output_bytes]
    bounded_text = limited_bytes.decode("utf-8", errors="ignore")
    if (
        len(text) <= config.max_delivery_text_chars
        and len(encoded) <= config.max_final_output_bytes
    ):
        return _FinalOutputCapture(text=text)

    destination = _archive_destination(output_dir, job)
    destination.write_bytes(limited_bytes)
    return _FinalOutputCapture(
        text         = _archived_output_text(bounded_text, destination, config),
        archive_path = str(destination.resolve()),
        limited      = True,
        reason       = "agent message exceeded a configured output budget",
    )


def _final_output(
    path: Path, message: str, *, output_dir: Path, job: RuntimeJob, config: CodexPluginConfig
) -> _FinalOutputCapture:
    """最终文字取自 ``-o`` 文件；没有时用事件流里最后一条 agent 消息。"""

    result = _capture_final_output(path, output_dir=output_dir, job=job, config=config)
    if not result.text and message:
        result = _archive_large_message(message, output_dir=output_dir, job=job, config=config)
    return result


async def _stop_process_tree(process: asyncio.subprocess.Process, job: WindowsJob | None) -> None:
    """杀掉整棵进程树，读完管道里剩下的内容，再等父进程退出。已经退出的树重复调用也无妨。"""

    if job is not None:
        job.close()
    elif sys.platform == "win32":
        with suppress(OSError):
            process.kill()
    else:
        with suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)
    with suppress(TimeoutError):
        await asyncio.wait_for(process.communicate(), _STOP_TIMEOUT_SECONDS)


async def _run_streaming_io(
    process: asyncio.subprocess.Process,
    prompt_payload: bytes,
    output_path: Path,
    cancel_event: asyncio.Event,
    config: CodexPluginConfig,
) -> tuple[_StdoutEventAccumulator, _StderrAccumulator, _StreamIoOutcome]:
    """写入提示词并读两条管道，直到进程退出、取消、超时或任一输出达到上限。"""

    assert process.stdin is not None and process.stdout is not None and process.stderr is not None
    stdout  = _StdoutEventAccumulator(config)
    stderr  = _StderrAccumulator(config.max_stderr_bytes)
    outcome = _StreamIoOutcome()
    try:
        async with asyncio.timeout(config.job_timeout_seconds):
            try:
                async with asyncio.TaskGroup() as group:
                    group.create_task(
                        _write_process_stdin(process.stdin, prompt_payload, cancel_event)
                    )
                    watchers = [
                        group.create_task(
                            _monitor_output_file(output_path, config.max_final_output_bytes)
                        ),
                        group.create_task(_raise_when_cancelled(cancel_event)),
                    ]
                    readers = [
                        group.create_task(_read_stream(process.stdout, stdout.feed, stdout.finish)),
                        group.create_task(_read_stream(process.stderr, stderr.feed)),
                    ]
                    await process.wait()
                    # 父进程退出后仍读完管道尾部；继承管道的子进程最多再占用五秒。
                    _, lingering = await asyncio.wait(readers, timeout=_PIPE_DRAIN_SECONDS)
                    for task in (*watchers, *lingering):
                        task.cancel()
                    outcome = _StreamIoOutcome(timed_out=bool(lingering))
            except* OutputBudgetExceeded as errors:
                outcome = _StreamIoOutcome(
                    output_limited=True, limit_reason=str(errors.exceptions[0])
                )
            except* _JobCancelled:
                outcome = _StreamIoOutcome(cancelled=True)
    except TimeoutError:
        outcome = _StreamIoOutcome(timed_out=True)
    return stdout, stderr, outcome


class CodexRunner:
    def __init__(self, config: CodexPluginConfig, output_dir: Path):
        self.config     = config
        self.output_dir = output_dir

    def _prompt_with_artifact_instruction(self, prompt: str, artifact_dir: Path) -> str:
        artifact_path = artifact_dir.resolve().as_posix()
        return (
            f"{prompt.rstrip()}\n\n"
            "[Codex 插件默认图片输出约定]\n"
            f"如果本次任务生成、导出、截图或保存图片，请把图片文件保存到这个目录: {artifact_path}\n"
            "如果图片工具先保存到其他位置，请在最终回复中引用它，或在最终回复前复制到上述目录。\n"
            "最终回复里请用 Markdown 图片语法 `![说明](图片路径)`，或单独一行 `图片: 图片路径` 标出每张图片。\n"
            "如果本次任务没有生成图片，忽略这段约定。"
        )

    def _build_args(
        self,
        cwd: Path,
        thread_id: str | None,
        output_path: Path,
        input_images: tuple[str, ...],
        artifact_dir: Path,
        model: str,
    ) -> list[str]:
        codex_bin = shutil.which(self.config.codex_bin) or self.config.codex_bin
        args      = [codex_bin, "-C", str(cwd), "--sandbox", self.config.sandbox]
        args.extend(["-c", f"approval_policy='{self.config.approval_policy}'", "exec"])
        if input_images and self.config.sandbox == "workspace-write":
            args.extend(["--add-dir", str(artifact_dir.resolve())])
        if thread_id:
            args.extend(["resume", thread_id])
        args.append("--json")
        if model:
            args.extend(["--model", model])
        if self.config.skip_git_repo_check:
            args.append("--skip-git-repo-check")
        for reference in input_images:
            args.extend(["--image", reference])
        args.extend(["-o", str(output_path), "-"])
        return args

    def _create_output_path(self) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        # 必须使用 delete=False：Codex 需要在 Windows 上重新打开该路径。创建进程前先关闭
        # 句柄，但生成的文件名始终由本次执行独占。
        with tempfile.NamedTemporaryFile(
            mode     = "w",
            encoding = "utf-8",
            suffix   = ".txt",
            prefix   = "codex-last-",
            dir      = self.output_dir,
            delete   = False,
        ) as temporary:
            return Path(temporary.name)

    async def run(
        self, *, cwd: Path, prompt: str, thread_id: str | None, job: RuntimeJob, artifact_dir: Path
    ) -> CodexRunResult:
        path = self._create_output_path()
        try:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            payload = self._prompt_with_artifact_instruction(prompt, artifact_dir)
            args    = self._build_args(
                cwd,
                thread_id,
                path,
                job.metadata.get("input_images", ()),
                artifact_dir,
                job.metadata.get("model", ""),
            )
            log.info(
                LogEvent(
                    "cli.start",
                    label        = job.label,
                    thread       = thread_id or "new",
                    cwd          = cwd,
                    prompt_chars = len(payload),
                    prompt_lines = len(payload.splitlines()),
                )
            )
            # 独立的进程组（POSIX）或 Job 对象（Windows）让终止时整棵进程树一起结束
            if sys.platform == "win32":
                group_options: dict[str, Any] = {
                    "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP
                }
            else:
                group_options = {"start_new_session": True}
            try:
                async with asyncio.timeout(self.config.spawn_timeout_seconds):
                    process = await asyncio.create_subprocess_exec(
                        *args,
                        stdin  = asyncio.subprocess.PIPE,
                        stdout = asyncio.subprocess.PIPE,
                        stderr = asyncio.subprocess.PIPE,
                        **group_options,
                    )
            except TimeoutError as exc:
                raise RuntimeError(
                    f"Codex process spawn timed out after {self.config.spawn_timeout_seconds}s"
                ) from exc
            tree = WindowsJob.try_attach(process.pid)

            try:
                if job.cancel_requested:
                    return CodexRunResult(
                        None, thread_id, "任务在 prompt 发送前已取消。", cancelled=True
                    )
                stdout, stderr, outcome = await _run_streaming_io(
                    process, payload.encode("utf-8"), path, job.cancel_event, self.config
                )
            finally:
                await await_owned(_stop_process_tree(process, tree))

            result = await to_thread_owned(
                _final_output,
                path,
                stdout.summary.last_message,
                output_dir = self.output_dir,
                job        = job,
                config     = self.config,
            )
            text   = result.text
            reason = outcome.limit_reason or result.reason
            if reason:
                text = f"Codex output budget exceeded: {reason}." + ("\n\n" + text if text else "")
            if not text:
                if outcome.cancelled:
                    text = "Codex 任务已取消。"
                elif outcome.timed_out:
                    text = "Codex 执行超时。"
                else:
                    text = stderr.tail.text() or stdout.tail.text() or "Codex 没有返回文本结果。"
            return CodexRunResult(
                exit_code      = process.returncode,
                thread_id      = stdout.summary.thread_id or thread_id,
                final_text     = _delivery_preview(text, self.config.max_delivery_text_chars),
                stderr_tail    = stderr.tail.text(),
                timed_out      = outcome.timed_out,
                cancelled      = outcome.cancelled or job.cancel_requested,
                output_limited = outcome.output_limited or result.limited,
                output_path    = result.archive_path,
                image_paths    = stdout.summary.image_paths,
                usage          = stdout.summary.usage,
            )
        finally:
            await await_owned(_remove_output_path_with_retry(path))
