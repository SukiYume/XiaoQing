"""插件执行外部命令的统一方式：进程树归属、输出预算、超时与取消时整树回收。

``/shell`` 和小青 agent 的本机工具都用这一套。Windows 上命令先由 ``windows_job.py``
启动门控进程放进 Job 对象，关闭 Job 时整棵进程树一起结束；POSIX 上命令拥有独立的
进程组，结束时整组回收。
"""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import signal
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.shared.lifecycle import await_owned
from core.shared.windows_job import COMMAND_NOT_FOUND, WindowsJob

MAX_CAPTURE_BYTES     = 2 * 1024 * 1024
_PROCESS_STOP_TIMEOUT = 5.0
_EXIT_POLL_SECONDS    = 0.05
_WINDOWS_JOB_SCRIPT   = Path(__file__).with_name("windows_job.py")


@dataclass(frozen=True, slots=True)
class ProcessResult:
    """命令的结局；超时或输出超限被终止时 ``exit_code`` 为 ``None``，已读到的输出照样保留。"""

    exit_code     : int | None
    stdout        : str
    stderr        : str
    timed_out     : bool = False
    output_limited: bool = False


def smart_decode(data: bytes) -> str:
    """优先 UTF-8；Windows 本地程序的输出再回退到 GBK。"""

    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        # 输出预算可能截断在一个多字节字符中间，不能因此整段改用 GBK 解读。
        if exc.reason == "unexpected end of data" and exc.end == len(data):
            return data[: exc.start].decode("utf-8", errors="replace")
    if sys.platform == "win32":
        try:
            return data.decode("gbk")
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", errors="replace")


async def _wait_for_exit(proc: asyncio.subprocess.Process, timeout: float) -> bool:
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout)
    except TimeoutError:
        return False
    return True


async def _kill_directly(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(OSError):
            proc.kill()
    await _wait_for_exit(proc, _PROCESS_STOP_TIMEOUT)


class ProcessTree:
    """一条已经启动的命令和它的整棵进程树。

    命令自己退出后归属仍在，它留下的子孙进程照常运行；启动的一方看到命令退出或用完时，调用 ``kill``
    或 ``terminate`` 收回整棵树。

    POSIX 上按进程组回收：命令里自行 ``setsid``、以守护方式脱离会话的进程不在这棵树里，收不到。
    Windows 的 Job 没有这个边界。
    """

    def __init__(self, process: asyncio.subprocess.Process, job: WindowsJob | None) -> None:
        self.process = process
        self._job    = job
        self._killed = False

    async def wait_exit(self) -> None:
        """等命令自己退出：``Process.wait()`` 还要等输出管道关闭，留下后台子进程的命令会一直等下去，
        所以直接看退出码。"""

        while self.process.returncode is None:
            await asyncio.sleep(_EXIT_POLL_SECONDS)

    def kill(self) -> None:
        """杀掉整棵进程树，不等它退出。

        命令退出后也要调用：后台子进程可能早已关闭或重定向了输出管道，管道收尾看不出它还在运行。
        只有第一次调用动手：POSIX 上清空的进程组，组号之后可能分给别的进程。
        """

        if self._killed:
            return
        self._killed = True
        if self._job is not None:
            self._job.close()
        elif sys.platform != "win32":
            with contextlib.suppress(OSError):
                os.killpg(self.process.pid, signal.SIGKILL)

    async def terminate(self) -> None:
        """杀掉整棵进程树并等命令退出，可以重复调用；等的时候调用方要接着读输出管道，读到头才算退出。"""

        self.kill()
        if not await _wait_for_exit(self.process, _PROCESS_STOP_TIMEOUT):
            await _kill_directly(self.process)


async def start_process(
    argv: Sequence[str],
    *,
    cwd: Path | None              = None,
    env: Mapping[str, str] | None = None,
    merge_stderr: bool            = False,
    stdin: bytes | None           = None,
) -> ProcessTree:
    """启动命令并取得整棵进程树的归属；``merge_stderr`` 时 stderr 并进 stdout 管道。

    ``stdin`` 是交给命令的全部标准输入，写完就关闭；不给时命令读到空输入。

    Windows 先把启动门控进程放进 Job，再放行真正的命令树。
    """

    launch                = list(argv)
    group: dict[str, Any] = {"start_new_session": True}
    if sys.platform == "win32":
        launch = [sys.executable, str(_WINDOWS_JOB_SCRIPT), *argv]
        group  = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    proc = await asyncio.create_subprocess_exec(
        *launch,
        cwd   = str(cwd) if cwd is not None else None,
        env   = dict(env) if env is not None else None,
        stdin = (
            asyncio.subprocess.PIPE
            if sys.platform == "win32" or stdin is not None
            else asyncio.subprocess.DEVNULL
        ),
        stdout = asyncio.subprocess.PIPE,
        stderr = asyncio.subprocess.STDOUT if merge_stderr else asyncio.subprocess.PIPE,
        **group,
    )
    tree = ProcessTree(proc, None)
    try:
        payload = stdin or b""
        if sys.platform == "win32":
            tree    = ProcessTree(proc, WindowsJob(proc.pid))
            payload = (b"1" if stdin is None else b"2") + payload
        if proc.stdin is not None:
            # 命令可以不读输入就退出，这时管道已断，结果照常由退出码和输出说明。
            with contextlib.suppress(ConnectionError):
                proc.stdin.write(payload)
                await proc.stdin.drain()
            proc.stdin.close()
    except BaseException:
        tree.kill()
        await _kill_directly(proc)
        raise
    return tree


async def run_process(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None              = None,
    env: Mapping[str, str] | None = None,
    max_capture_bytes: int        = MAX_CAPTURE_BYTES,
    stdin: bytes | None           = None,
) -> ProcessResult:
    """执行命令直到退出、超时、输出超限或被取消；任何结局都回收整个进程树。

    stdout 与 stderr 共用 ``max_capture_bytes`` 的预算。命令自己退出后，留下的后台子进程
    若还占着输出管道，最多再等到截止时间（且不超过 5 秒）就整树回收，不会因此额外得到
    执行时间。找不到命令时抛 ``FileNotFoundError``。
    """

    if not argv:
        raise ValueError("command arguments must not be empty")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("command timeout must be finite and positive")
    loop     = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    tree = await start_process(argv, cwd=cwd, env=env, stdin=stdin)
    proc                            = tree.process
    overflow                        = asyncio.Event()
    captured                        = 0
    buffers: dict[str, list[bytes]] = {"stdout": [], "stderr": []}

    async def read_limited(stream: asyncio.StreamReader, name: str) -> None:
        # 超出预算后继续读到 EOF 并丢弃：停止读取会让管道传输暂停，进程树被杀后也无法关闭。
        nonlocal captured
        while True:
            chunk = await stream.read(65536)
            if not chunk:
                return
            remaining = max_capture_bytes - captured
            if remaining > 0:
                buffers[name].append(chunk[:remaining])
                captured += min(len(chunk), remaining)
            # 只有真的读到超出预算的字节才算超限；恰好等于预算的输出正常结束。
            if len(chunk) > remaining:
                overflow.set()

    assert proc.stdout is not None and proc.stderr is not None
    stdout_task   = asyncio.create_task(read_limited(proc.stdout, "stdout"))
    stderr_task   = asyncio.create_task(read_limited(proc.stderr, "stderr"))
    wait_task     = asyncio.create_task(tree.wait_exit())
    overflow_task = asyncio.create_task(overflow.wait())
    timed_out     = False
    try:
        done, _pending = await asyncio.wait(
            {wait_task, overflow_task}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        terminated = overflow_task in done or wait_task not in done
        if terminated:
            timed_out = overflow_task not in done
            await tree.terminate()
        # 已经终止的进程树给独立的收尾时间；正常退出的命令不能借收尾多跑。
        drain = (
            _PROCESS_STOP_TIMEOUT
            if terminated
            else min(_PROCESS_STOP_TIMEOUT, max(0.0, deadline - loop.time()))
        )
        _drained, lingering = await asyncio.wait({stdout_task, stderr_task}, timeout=drain)
        if lingering:
            # 命令已结束但后台子进程仍占着输出管道：回收整个树，保留已读到的输出。
            timed_out = timed_out or loop.time() >= deadline
            await tree.terminate()
        limited = overflow.is_set()
        if sys.platform == "win32" and proc.returncode == COMMAND_NOT_FOUND:
            raise FileNotFoundError(argv[0])
        return ProcessResult(
            exit_code      = None if timed_out or limited else proc.returncode,
            stdout         = smart_decode(b"".join(buffers["stdout"])),
            stderr         = smart_decode(b"".join(buffers["stderr"])),
            timed_out      = timed_out,
            output_limited = limited,
        )
    except asyncio.CancelledError:
        await await_owned(tree.terminate())
        raise
    finally:
        await tree.terminate()
        # 进程树已经结束，读取方很快会读到 EOF；让它们读完，管道传输才能正常关闭。
        await asyncio.wait({stdout_task, stderr_task}, timeout=_PROCESS_STOP_TIMEOUT)
        for task in (stdout_task, stderr_task, wait_task, overflow_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(
            stdout_task, stderr_task, wait_task, overflow_task, return_exceptions=True
        )
