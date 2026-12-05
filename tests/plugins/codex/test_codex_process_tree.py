from __future__ import annotations

import asyncio
import os
import signal
import sys
from unittest.mock import AsyncMock

import pytest

from plugins.codex import runner
from tests.helpers.asyncio_tools import run_with_subprocess_loop


class _FakeProcess:
    def __init__(self, *, pid: int = 43210, returncode: int | None = None) -> None:
        self.pid        = pid
        self.returncode = returncode
        self.exited     = asyncio.Event()
        self.kill_calls = 0
        if returncode is not None:
            self.exited.set()

    async def wait(self) -> int | None:
        await self.exited.wait()
        return self.returncode

    def kill(self) -> None:
        self.kill_calls += 1
        self.returncode = -9
        self.exited.set()


class _FakeTaskkill(_FakeProcess):
    def __init__(self, target: _FakeProcess, *, code: int = 0, hang: bool = False) -> None:
        super().__init__(pid=9876)
        self.target = target
        self.code   = code
        self.hang   = hang

    async def wait(self) -> int:
        if self.hang:
            await self.exited.wait()
            return int(self.returncode or 0)
        self.returncode = self.code
        self.exited.set()
        if self.code == 0:
            self.target.returncode = -15
            self.target.exited.set()
        return self.code


@pytest.mark.asyncio
@pytest.mark.parametrize(("helper_code", "hang"), [(1, False), (0, True)])
async def test_windows_taskkill_failure_or_timeout_falls_back_to_parent_kill(
    monkeypatch,
    helper_code,
    hang,
):
    monkeypatch.setattr(runner.sys, "platform", "win32")
    target = _FakeProcess()
    helper = _FakeTaskkill(target, code=helper_code, hang=hang)
    monkeypatch.setattr(
        runner.asyncio,
        "create_subprocess_exec",
        AsyncMock(return_value=helper),
    )

    result = await runner.terminate_process_tree(
        target,  # type: ignore[arg-type]
        helper_timeout_seconds = 0.01,
        kill_timeout_seconds   = 0.01,
    )

    assert result.tree_confirmed is False
    assert result.parent_reaped is True
    assert result.forced is True
    assert result.helper_error
    assert target.kill_calls == 1
    if hang:
        assert helper.kill_calls == 1


@pytest.mark.skipif(os.name != "nt", reason="Windows process-tree integration test")
@pytest.mark.parametrize("pause_stderr", [False, True])
def test_real_windows_parent_child_and_grandchild_are_reaped(pause_stderr):
    run_with_subprocess_loop(lambda: _exercise_real_windows_process_tree(pause_stderr))


async def _exercise_real_windows_process_tree(pause_stderr: bool) -> None:
    import ctypes
    import subprocess

    def process_alive(pid: int) -> bool:
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)

    grandchild_code = "import time; time.sleep(60)"
    child_code      = (
        "import subprocess,sys,time; "
        f"grandchild=subprocess.Popen([sys.executable, '-c', {grandchild_code!r}]); "
        "print(grandchild.pid, flush=True); time.sleep(60)"
    )
    parent_code = (
        "import subprocess,sys,time; "
        f"child=subprocess.Popen([sys.executable, '-c', {child_code!r}], stdout=subprocess.PIPE, text=True); "
        "grandchild_pid=child.stdout.readline().strip(); "
        "print(f'{child.pid} {grandchild_pid}', flush=True); time.sleep(60)"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        parent_code,
        stdout        = asyncio.subprocess.PIPE,
        stderr        = asyncio.subprocess.PIPE,
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW,
    )
    descendants = []
    try:
        assert process.stdout is not None
        descendants = list(
            map(int, (await asyncio.wait_for(process.stdout.readline(), timeout=5)).split())
        )
        assert len(descendants) == 2
        assert all(process_alive(pid) for pid in descendants)
        pipes = [process._transport.get_pipe_transport(fd) for fd in (1, 2)]
        if pause_stderr:
            assert process.stderr is not None
            process.stderr.feed_data(b"x" * (256 * 1024))
            assert not pipes[1].is_reading()
        result = await runner.terminate_process_tree(
            process, helper_timeout_seconds=5, kill_timeout_seconds=5
        )
        assert result.parent_reaped is True
        assert result.tree_confirmed is True
        async with asyncio.timeout(5):
            while any(process_alive(pid) for pid in descendants):
                await asyncio.sleep(0.05)
    finally:
        if process.returncode is None:
            await runner.terminate_process_tree(
                process, helper_timeout_seconds=5, kill_timeout_seconds=5
            )
        for pid in descendants:
            if process_alive(pid):
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    check          = False,
                    capture_output = True,
                    timeout        = 10,
                )
        await runner._drain_process_after_termination(process)
    assert all(pipe.is_closing() for pipe in pipes)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group integration test")
@pytest.mark.asyncio
async def test_real_posix_parent_and_term_ignoring_child_are_reaped():
    child_code = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    parent_code = (
        "import subprocess,sys,time; "
        f"child=subprocess.Popen([sys.executable, '-c', {child_code!r}]); "
        "print(child.pid, flush=True); "
        "time.sleep(60)"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        parent_code,
        stdout            = asyncio.subprocess.PIPE,
        stderr            = asyncio.subprocess.PIPE,
        start_new_session = True,
    )
    child_pid = None
    try:
        assert process.stdout is not None
        child_pid = int((await asyncio.wait_for(process.stdout.readline(), timeout=2)).strip())
        result = await runner.terminate_process_tree(
            process,
            term_grace_seconds   = 0.2,
            kill_timeout_seconds = 2,
        )
        assert result.parent_reaped is True
        assert result.tree_confirmed is True
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
    finally:
        if process.returncode is None:
            await runner.terminate_process_tree(
                process, term_grace_seconds=0.2, kill_timeout_seconds=2
            )
        if child_pid is not None:
            try:
                os.kill(child_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
