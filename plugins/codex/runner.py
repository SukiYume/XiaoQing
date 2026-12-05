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
from collections.abc import Coroutine
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar, cast

from core.lifecycle import DeferredCancellation, await_owned_task, to_thread_owned
from core.log import LogEvent
from core.plugin_base import has_control_characters, head_tail_preview

from .artifacts import IMAGE_EXTENSIONS, MAX_REFERENCED_PATH_CHARS
from .config import MAX_INT64, CodexPluginConfig

log                 = logging.getLogger(__name__)
_T                  = TypeVar("_T")
_USAGE_KEYS         = ("input_tokens", "cached_input_tokens", "output_tokens")
MAX_THREAD_ID_CHARS = 512


@dataclass
class CodexRunResult:
    exit_code     : int | None
    thread_id     : str | None
    final_text    : str
    stdout_tail   : str
    stderr_tail   : str
    timed_out     : bool       = False
    cancelled     : bool       = False
    output_limited: bool       = False
    output_path   : str | None = None
    image_paths   : list[str] = field(default_factory=list)
    usage         : dict[str, int] = field(default_factory=dict)


def synthetic_result(
    thread_id: str | None,
    message: str,
    *,
    exit_code: int | None,
    cancelled: bool = False,
) -> CodexRunResult:
    """没有真正跑出结果时（取消、启动失败）合成的结果：只有说明文字，没有输出尾部。"""

    return CodexRunResult(
        exit_code   = exit_code,
        thread_id   = thread_id,
        final_text  = message,
        stdout_tail = "",
        stderr_tail = "",
        cancelled   = cancelled,
    )


@dataclass(frozen=True)
class ProcessTreeTerminationResult:
    tree_confirmed: bool
    parent_reaped : bool
    forced        : bool       = False
    helper_error  : str | None = None


class OutputBudgetExceeded(RuntimeError):
    """子进程输出流或结果文件超过预算时使用的内部异常。"""


def _extract_image_paths(
    value: Any,
    *,
    max_items: int = 100,
    _depth: int    = 0,
) -> list[str]:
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
    if max_bytes <= 0:
        return ""
    encoded = value.encode("utf-8", errors="replace")
    if len(encoded) <= max_bytes:
        return value
    marker = b"\n...[output truncated]"
    if max_bytes <= len(marker):
        return marker[:max_bytes].decode("utf-8", errors="ignore")
    clipped = encoded[: max_bytes - len(marker)].decode("utf-8", errors="ignore")
    return f"{clipped}{marker.decode()}"


class _ByteTail:
    def __init__(self, limit: int = 8 * 1024) -> None:
        self.limit = max(256, int(limit))
        self.data  = bytearray()

    def feed(self, chunk: bytes) -> None:
        if len(chunk) >= self.limit:
            self.data[:] = chunk[-self.limit :]
            return
        self.data.extend(chunk)
        overflow = len(self.data) - self.limit
        if overflow > 0:
            del self.data[:overflow]

    def text(self) -> str:
        return self.data.decode("utf-8", errors="replace").strip()[-1600:]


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


async def _run_cleanup_cancellation_resistant(
    awaitable: Coroutine[Any, Any, _T],
) -> _T:
    """先完整执行清理，再恢复取消语义或抛出清理失败。"""

    task = asyncio.create_task(awaitable, name="codex-resource-cleanup")
    cancellation = DeferredCancellation()
    try:
        result = await await_owned_task(task, cancellation)
    except BaseException as exc:
        cancellation.raise_if_requested(cause=exc)
        raise
    cancellation.raise_if_requested()
    return cast(_T, result)


async def _remove_output_path_with_retry(
    path: Path,
    *,
    attempts: int        = 5,
    delay_seconds: float = 0.05,
) -> bool:
    """等待 Windows 句柄关闭后，删除临时或已放弃的输出文件。"""

    attempts                   = max(1, int(attempts))
    last_error: OSError | None = None
    for attempt in range(attempts):
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError as exc:
            last_error = exc
            if attempt + 1 < attempts:
                await asyncio.sleep(delay_seconds * (attempt + 1))
    log.error(LogEvent("output_remove.failed", file=path.name, error=last_error))
    return False


def _remove_partial_archive(path: Path) -> None:
    """尽力回滚从未发布到结果中的半成品归档。"""

    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.error(LogEvent("archive_rollback.failed", file=path.name, error=exc))


async def _read_stream(
    stream: asyncio.StreamReader, accumulator: _StdoutEventAccumulator | _StderrAccumulator
) -> None:
    while chunk := await stream.read(64 * 1024):
        accumulator.feed(chunk)
    if isinstance(accumulator, _StdoutEventAccumulator):
        accumulator.finish()


async def _write_process_stdin(
    writer: asyncio.StreamWriter,
    payload: bytes,
    cancel_event: asyncio.Event | None,
) -> None:
    try:
        if cancel_event is not None and cancel_event.is_set():
            return
        writer.write(payload)
        await writer.drain()
    finally:
        writer.close()
        wait_closed = getattr(writer, "wait_closed", None)
        if callable(wait_closed):
            try:
                await wait_closed()
            except (BrokenPipeError, ConnectionError, RuntimeError):
                pass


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


def _qq_preview(text: str, max_chars: int) -> str:
    text   = text.strip()
    marker = "\n\n...[QQ preview truncated]...\n\n"
    return head_tail_preview(text, max_chars, marker=marker)


def _archived_output_text(preview_source: str, destination: Path, config: CodexPluginConfig) -> str:
    """超长输出发到 QQ 的文本：保头尾的预览加归档文件名提示，总长不超过 ``max_qq_text_chars``。"""

    notice         = f"\n\n[完整/受控输出已保存到文件: {destination.name}]"
    preview_budget = max(1, config.max_qq_text_chars - len(notice))
    return f"{_qq_preview(preview_source, preview_budget)}{notice}"


def _archive_destination(output_dir: Path, job: Any) -> Path:
    label = (
        "".join(
            character
            for character in str(getattr(job, "label", "job"))
            if character.isascii() and (character.isalnum() or character in "_-")
        )[:32]
        or "job"
    )
    raw_job_id = getattr(job, "job_id", 0)
    job_id     = raw_job_id if type(raw_job_id) is int and raw_job_id >= 0 else 0
    descriptor, name = tempfile.mkstemp(
        prefix = f"codex-{label}-job-{job_id:04d}-",
        suffix = ".txt",
        dir    = output_dir,
    )
    destination = Path(name)
    try:
        os.close(descriptor)
    except BaseException:
        try:
            os.close(descriptor)
        except OSError:
            pass
        _remove_partial_archive(destination)
        raise
    return destination


def _bounded_file_bytes(path: Path, max_bytes: int) -> tuple[bytes, int]:
    """最多读取 ``max_bytes``，同时保留文件开头和结尾。"""

    size = path.stat().st_size
    if size <= max_bytes:
        with path.open("rb") as handle:
            return handle.read(max_bytes + 1)[:max_bytes], size

    marker = (
        f"\n\n...[file size {size} bytes; bytes omitted to enforce "
        f"the {max_bytes}-byte limit]...\n\n"
    ).encode()
    payload_budget = max(0, max_bytes - len(marker))
    head_size      = payload_budget * 2 // 3
    tail_size      = payload_budget - head_size
    with path.open("rb") as handle:
        head = handle.read(head_size)
        if tail_size:
            handle.seek(max(0, size - tail_size))
            tail = handle.read(tail_size)
        else:
            tail = b""
    return head + marker + tail, size


def _capture_final_output(
    path: Path,
    *,
    output_dir: Path,
    job: Any,
    config: CodexPluginConfig,
) -> _FinalOutputCapture:
    try:
        size = path.stat().st_size
    except OSError:
        return _FinalOutputCapture(text="")
    if size <= 0:
        return _FinalOutputCapture(text="")

    payload, observed_size = _bounded_file_bytes(path, config.max_final_output_bytes)
    decoded = (
        payload.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n").strip()
    )
    exceeds_disk_budget = observed_size > config.max_final_output_bytes
    exceeds_qq_budget   = len(decoded) > config.max_qq_text_chars
    if not exceeds_disk_budget and not exceeds_qq_budget:
        return _FinalOutputCapture(text=decoded)

    destination = _archive_destination(output_dir, job)
    try:
        if exceeds_disk_budget:
            archive_payload = decoded.encode("utf-8", errors="replace")
            if len(archive_payload) > config.max_final_output_bytes:
                archive_payload = (
                    archive_payload[: config.max_final_output_bytes]
                    .decode(
                        "utf-8",
                        errors="ignore",
                    )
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
                "final output exceeded the QQ preview limit of "
                f"{config.max_qq_text_chars} characters"
            )
        return _FinalOutputCapture(
            text         = _archived_output_text(decoded, destination, config),
            archive_path = str(destination.resolve()),
            limited      = True,
            reason       = reason,
        )
    except BaseException:
        _remove_partial_archive(destination)
        raise


def _archive_large_message(
    text: str,
    *,
    output_dir: Path,
    job: Any,
    config: CodexPluginConfig,
) -> _FinalOutputCapture:
    text = text.strip()
    encoded = text.encode("utf-8", errors="replace")
    limited_bytes = encoded[: config.max_final_output_bytes]
    bounded_text = limited_bytes.decode("utf-8", errors="ignore")
    if len(text) <= config.max_qq_text_chars and len(encoded) <= config.max_final_output_bytes:
        return _FinalOutputCapture(text=text)

    destination = _archive_destination(output_dir, job)
    try:
        destination.write_bytes(limited_bytes)
        return _FinalOutputCapture(
            text         = _archived_output_text(bounded_text, destination, config),
            archive_path = str(destination.resolve()),
            limited      = True,
            reason       = "agent message exceeded a configured output budget",
        )
    except BaseException:
        _remove_partial_archive(destination)
        raise


def _signal_process_group(process_group_id: int, group_signal: int) -> None:
    kill_group = getattr(os, "killpg", None)
    if not callable(kill_group):
        raise OSError("process-group signals are unavailable on this platform")
    kill_group(process_group_id, group_signal)


def _process_group_exists(process_group_id: int) -> bool:
    try:
        _signal_process_group(process_group_id, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


async def _wait_for_parent(
    process: asyncio.subprocess.Process,
    timeout_seconds: float,
) -> bool:
    if process.returncode is not None:
        return True
    try:
        await asyncio.wait_for(process.wait(), timeout=max(0.01, timeout_seconds))
    except (TimeoutError, OSError, RuntimeError):
        return process.returncode is not None
    return True


async def terminate_process_tree(
    process: asyncio.subprocess.Process,
    *,
    term_grace_seconds: float     = 5,
    kill_timeout_seconds: float   = 5,
    helper_timeout_seconds: float = 10,
) -> ProcessTreeTerminationResult:
    """按平台终止整棵进程树，分别记录树退出确认与父进程回收。"""
    if sys.platform != "win32":
        error  = None
        forced = False
        loop   = asyncio.get_running_loop()
        for sig, delay in (
            (signal.SIGTERM, term_grace_seconds),
            (getattr(signal, "SIGKILL", 9), kill_timeout_seconds),
        ):
            if sig != signal.SIGTERM:
                if not _process_group_exists(process.pid):
                    break
                forced = True
            try:
                _signal_process_group(process.pid, sig)
            except ProcessLookupError:
                break
            except PermissionError as exc:
                error = str(exc)
                break
            deadline = loop.time() + max(0, delay)
            while _process_group_exists(process.pid) and loop.time() < deadline:
                await asyncio.sleep(0.05)
        parent = await _wait_for_parent(process, kill_timeout_seconds)
        return ProcessTreeTerminationResult(
            not error and not _process_group_exists(process.pid), parent, forced, error
        )

    helper = None
    code   = None
    error  = None
    try:
        async with asyncio.timeout(max(0.01, helper_timeout_seconds)):
            helper = await asyncio.create_subprocess_exec(
                "taskkill",
                "/PID",
                str(process.pid),
                "/T",
                "/F",
                stdout = asyncio.subprocess.DEVNULL,
                stderr = asyncio.subprocess.DEVNULL,
            )
            code = await helper.wait()
    except (TimeoutError, OSError, RuntimeError) as exc:
        error = f"taskkill failed: {type(exc).__name__}"
    finally:
        if helper is not None and code is None and helper.returncode is None:
            with suppress(OSError, RuntimeError):
                helper.kill()
            await _wait_for_parent(helper, kill_timeout_seconds)
    parent = await _wait_for_parent(process, kill_timeout_seconds)
    forced = not parent
    if forced:
        with suppress(OSError, RuntimeError):
            process.kill()
        parent = await _wait_for_parent(process, kill_timeout_seconds)
    # taskkill 返回 128 时，只有父进程已自行退出才可确认清理。
    confirmed = code == 0 or (code == 128 and parent and not forced)
    if not confirmed and not error:
        error = f"taskkill exited with code {code}"
    return ProcessTreeTerminationResult(confirmed, parent, forced, error)


async def _drain_process_after_termination(
    process: asyncio.subprocess.Process, *, timeout_seconds: float = 5
) -> None:
    """关闭管道并有界等待；停止后的剩余字节直接丢弃，收尾也受内存上限约束。"""
    writer = getattr(process, "stdin", None)
    if writer is not None:
        with suppress(OSError, RuntimeError):
            writer.close()
    transport = getattr(process, "_transport", None)
    if transport is not None:
        for descriptor in (0, 1, 2):
            with suppress(AttributeError, OSError, RuntimeError):
                pipe = transport.get_pipe_transport(descriptor)
                if pipe is not None:
                    pipe.close()
    await _wait_for_parent(process, timeout_seconds)


async def _terminate_and_drain_process(
    process: asyncio.subprocess.Process,
) -> ProcessTreeTerminationResult:
    try:
        result = await terminate_process_tree(process)
    except Exception as exc:
        with suppress(OSError, RuntimeError):
            process.kill()
        result = ProcessTreeTerminationResult(
            False, await _wait_for_parent(process, 5), True, type(exc).__name__
        )
    finally:
        await _drain_process_after_termination(process)
    if not result.tree_confirmed or not result.parent_reaped:
        log.error(
            LogEvent(
                "process_tree.unconfirmed",
                pid            = process.pid,
                tree_confirmed = result.tree_confirmed,
                parent_reaped  = result.parent_reaped,
            )
        )
    return result


async def _run_streaming_io(
    process: asyncio.subprocess.Process,
    prompt_payload: bytes,
    output_path: Path,
    cancel_event: asyncio.Event | None,
    config: CodexPluginConfig,
) -> tuple[_StdoutEventAccumulator, _StderrAccumulator, _StreamIoOutcome]:
    """同时读取两条管道，直到进程退出、工作取消或任一输出达到上限。"""
    if process.stdin is None or process.stdout is None or process.stderr is None:
        raise RuntimeError("streaming Codex process is missing a configured pipe")
    stdout  = _StdoutEventAccumulator(config)
    stderr  = _StderrAccumulator(config.max_stderr_bytes)
    writer  = asyncio.create_task(_write_process_stdin(process.stdin, prompt_payload, cancel_event))
    parent  = asyncio.create_task(process.wait())
    monitor = asyncio.create_task(_monitor_output_file(output_path, config.max_final_output_bytes))
    readers = [
        asyncio.create_task(_read_stream(process.stdout, stdout)),
        asyncio.create_task(_read_stream(process.stderr, stderr)),
    ]
    cancel = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    tasks: set[asyncio.Task[Any]] = {writer, parent, monitor, *readers}
    if cancel is not None:
        tasks.add(cancel)
    pending  = tasks.copy()
    deadline = asyncio.get_running_loop().time() + config.job_timeout_seconds
    outcome  = _StreamIoOutcome()
    try:
        while pending:
            done, pending = await asyncio.wait(
                pending,
                timeout     = max(0, deadline - asyncio.get_running_loop().time()),
                return_when = asyncio.FIRST_COMPLETED,
            )
            if not done:
                outcome = _StreamIoOutcome(timed_out=True)
                break
            for task in done:
                if task is writer:
                    with suppress(BrokenPipeError, ConnectionError):
                        task.result()
                else:
                    task.result()
            if cancel in done:
                outcome = _StreamIoOutcome(cancelled=True)
                break
            if parent in done:
                # 父进程退出后仍读完管道尾部；继承管道的子进程最多占用五秒。
                deadline = min(deadline, asyncio.get_running_loop().time() + 5)
            if parent.done() and all(reader.done() for reader in readers):
                # 同一轮就绪的读取可能晚于父进程报告，逐条检查最后的限额。
                for reader in readers:
                    reader.result()
                break
    except OutputBudgetExceeded as exc:
        outcome = _StreamIoOutcome(output_limited=True, limit_reason=str(exc))
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return stdout, stderr, outcome


class CodexRunner:
    def __init__(self, config: CodexPluginConfig, output_dir: Path):
        self.config     = config
        self.output_dir = output_dir

    def _base_args(self, cwd: Path) -> list[str]:
        codex_bin = shutil.which(self.config.codex_bin) or self.config.codex_bin
        args      = [
            codex_bin,
            "-C",
            str(cwd),
            "--sandbox",
            self.config.sandbox,
        ]
        args.extend(["-c", f"approval_policy='{self.config.approval_policy}'"])
        return args

    def _prompt_with_artifact_instruction(self, prompt: str, artifact_dir: Path | None) -> str:
        if artifact_dir is None:
            return prompt
        artifact_dir.mkdir(parents=True, exist_ok=True)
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
        input_images: tuple[str, ...] = (),
        artifact_dir: Path | None     = None,
        model: str                    = "",
    ) -> list[str]:
        args = self._base_args(cwd)
        args.append("exec")
        if input_images and artifact_dir is not None and self.config.sandbox == "workspace-write":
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

    async def _spawn_process(
        self,
        *,
        cwd: Path,
        prompt_payload: str,
        thread_id: str | None,
        output_path: Path,
        job: Any,
        artifact_dir: Path | None = None,
    ) -> asyncio.subprocess.Process:
        platform_kwargs: dict[str, Any]
        if sys.platform == "win32":
            platform_kwargs = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            platform_kwargs = {"start_new_session": True}
        metadata = getattr(job, "metadata", {})
        args     = self._build_args(
            cwd,
            thread_id,
            output_path,
            metadata.get("input_images", ()),
            artifact_dir,
            metadata.get("model", ""),
        )
        log.info(
            LogEvent(
                "cli.start",
                label        = getattr(job, "label", "?"),
                thread       = thread_id or "new",
                cwd          = cwd,
                prompt_chars = len(prompt_payload),
                prompt_lines = len(prompt_payload.splitlines()),
            )
        )
        spawning = asyncio.create_task(
            asyncio.create_subprocess_exec(
                *args,
                stdin  = asyncio.subprocess.PIPE,
                stdout = asyncio.subprocess.PIPE,
                stderr = asyncio.subprocess.PIPE,
                **platform_kwargs,
            )
        )

        async def abandon_spawn() -> None:
            # 取消与进程创建同一时刻完成时，接收迟到的句柄并回收它。
            spawning.cancel()
            with suppress(asyncio.CancelledError, OSError, RuntimeError):
                late = await spawning
                await _terminate_and_drain_process(late)

        try:
            async with asyncio.timeout(self.config.spawn_timeout_seconds):
                return await asyncio.shield(spawning)
        except (asyncio.CancelledError, TimeoutError) as exc:
            await _run_cleanup_cancellation_resistant(abandon_spawn())
            if isinstance(exc, TimeoutError):
                raise RuntimeError(
                    f"Codex process spawn timed out after {self.config.spawn_timeout_seconds}s"
                ) from exc
            raise

    async def run(
        self,
        *,
        cwd: Path,
        prompt: str,
        thread_id: str | None,
        job: Any,
        artifact_dir: Path | None = None,
    ) -> CodexRunResult:
        path                                             = self._create_output_path()
        process      : asyncio.subprocess.Process | None = None
        owned_archive: Path | None                       = None
        completed                                        = False
        reap                                             = True

        async def cleanup() -> None:
            try:
                if process is not None and reap:
                    await _terminate_and_drain_process(process)
            finally:
                await _remove_output_path_with_retry(path)

        def capture(message: str) -> _FinalOutputCapture:
            nonlocal owned_archive
            result = _capture_final_output(
                path, output_dir=self.output_dir, job=job, config=self.config
            )
            if not result.text and message:
                result = _archive_large_message(
                    message, output_dir=self.output_dir, job=job, config=self.config
                )
            if result.archive_path:
                owned_archive = Path(result.archive_path)
            return result

        try:
            payload = self._prompt_with_artifact_instruction(prompt, artifact_dir)
            process = await self._spawn_process(
                cwd            = cwd,
                prompt_payload = payload,
                thread_id      = thread_id,
                output_path    = path,
                job            = job,
                artifact_dir   = artifact_dir,
            )
            cancel = getattr(job, "cancel_event", None)
            if not isinstance(cancel, asyncio.Event):
                cancel = None
            if getattr(job, "cancel_requested", False) or (cancel is not None and cancel.is_set()):
                termination = await _terminate_and_drain_process(process)
                reap        = not (termination.tree_confirmed and termination.parent_reaped)
                return synthetic_result(
                    thread_id,
                    "任务在 prompt 发送前已取消。",
                    exit_code = process.returncode,
                    cancelled = True,
                )
            stdout, stderr, outcome = await _run_streaming_io(
                process, payload.encode("utf-8"), path, cancel, self.config
            )
            if outcome.timed_out or outcome.cancelled or outcome.output_limited:
                termination = await _terminate_and_drain_process(process)
                reap        = not (termination.tree_confirmed and termination.parent_reaped)
            result = await to_thread_owned(capture, stdout.summary.last_message)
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
            response = CodexRunResult(
                exit_code      = process.returncode,
                thread_id      = stdout.summary.thread_id or thread_id,
                final_text     = _qq_preview(text, self.config.max_qq_text_chars),
                stdout_tail    = stdout.tail.text(),
                stderr_tail    = stderr.tail.text(),
                timed_out      = outcome.timed_out,
                cancelled      = outcome.cancelled or bool(getattr(job, "cancel_requested", False)),
                output_limited = outcome.output_limited or result.limited,
                output_path    = result.archive_path,
                image_paths    = stdout.summary.image_paths,
                usage          = stdout.summary.usage,
            )
            if not (outcome.timed_out or outcome.cancelled or outcome.output_limited):
                reap = response.cancelled
            completed = True
            return response
        finally:
            try:
                await _run_cleanup_cancellation_resistant(cleanup())
            except BaseException:
                completed = False
                raise
            finally:
                if not completed and owned_archive is not None:
                    await _run_cleanup_cancellation_resistant(
                        _remove_output_path_with_retry(owned_archive)
                    )
