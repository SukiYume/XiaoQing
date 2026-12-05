"""Codex 插件测试共享 fixture、导入和私有 helper。"""

from __future__ import annotations

import asyncio
import base64
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from core.constants import MAX_MESSAGE_TEXT_LENGTH
from core.interfaces import (
    DeliveryTarget,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from core.lifecycle import LazyAsyncLock
from plugins.codex import arxiv_summary as codex_arxiv_summary
from plugins.codex import main as codex_main
from plugins.codex import manager as codex_manager_module
from plugins.codex.artifacts import CodexImageArtifact
from plugins.codex.config import load_plugin_config
from plugins.codex.manager import CodexQueueManager
from plugins.codex.paths import CwdError, normalize_cwd
from plugins.codex.runner import CodexRunner, CodexRunResult, ProcessTreeTerminationResult
from tests.helpers.paths import REPOSITORY_ROOT

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def valid_arxiv_summary(date: str, link: str, text: str = "summary") -> str:
    return (
        f"## {date}\n\n"
        f"1. [Example Paper Title]({link})\n\n"
        "   > Radio, Survey\n\n"
        f"   {text} 第一段。\n\n"
        f"   {text} 第二段。"
    )


class FakeContext:
    def __init__(self, tmp_path: Path, *, max_parallel_jobs: int = 2) -> None:
        self.data_dir                      = tmp_path / "plugin-data"
        self.plugin_dir                    = REPOSITORY_ROOT / "plugins" / "codex"
        self.current_user_id               = None
        self.current_group_id              = None
        self.plugin_name                   = "codex"
        self.request_id: str | None        = None
        self.actions: list[dict[str, Any]] = []
        self.default_cwd                   = tmp_path / "default-cwd"
        self.config                        = {
            "plugins": {
                "codex": {
                    "default_cwd"        : str(self.default_cwd),
                    "allowed_cwd_roots"  : [str(tmp_path)],
                    "max_parallel_jobs"  : max_parallel_jobs,
                    "job_timeout_seconds": 30,
                }
            }
        }
        self.secrets: dict[str, Any] = {}
        self.settings_revision       = 0
        self.principal = PluginPrincipal(kind="lifecycle")
        self.capabilities = PluginCapabilities()

    def get_settings_snapshot(self) -> PluginSettingsSnapshot:
        return PluginSettingsSnapshot(
            config   = self.config,
            secrets  = self.secrets,
            revision = self.settings_revision,
        )

    async def send_action(self, action: dict[str, Any]) -> bool:
        # 与真实发送器一致：确认送达返回 True。
        self.actions.append(action)
        return True


class FakeRunner:
    def __init__(
        self,
        *,
        result_text: str | None          = None,
        exit_code: int                   = 0,
        artifact_name: str | None        = None,
        generated_image_name: str | None = None,
        block_summary: bool              = False,
    ) -> None:
        self.calls: list[tuple[str, str, str | None]] = []
        self.started: list[str]                       = []
        self.release                                  = asyncio.Event()
        self.result_text                              = result_text
        self.exit_code                                = exit_code
        self.artifact_name                            = artifact_name
        self.generated_image_name                     = generated_image_name
        self.block_summary                            = block_summary

    async def run(
        self,
        *,
        cwd: Path,
        prompt: str,
        thread_id: str | None,
        job: Any,
        artifact_dir: Path | None = None,
        process_handoff           = None,
        prompt_handoff            = None,
    ) -> CodexRunResult:
        self.calls.append((job.label, prompt, thread_id))
        self.started.append(job.label)
        if process_handoff is not None and not await process_handoff(None):
            return CodexRunResult(
                exit_code   = None,
                thread_id   = thread_id,
                final_text  = "cancelled before fake runner start",
                stdout_tail = "",
                stderr_tail = "",
                cancelled   = True,
            )
        if prompt_handoff is not None and not await prompt_handoff():
            return CodexRunResult(
                exit_code   = None,
                thread_id   = thread_id,
                final_text  = "cancelled before fake prompt",
                stdout_tail = "",
                stderr_tail = "",
                cancelled   = True,
            )
        if "block" in prompt or (self.block_summary and "本次要总结的 arXiv 链接" in prompt):
            release_task = asyncio.create_task(self.release.wait())
            cancel_task  = asyncio.create_task(job.cancel_event.wait())
            await asyncio.wait(
                {release_task, cancel_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in (release_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(release_task, cancel_task, return_exceptions=True)
            if job.cancel_requested:
                return CodexRunResult(
                    exit_code   = None,
                    thread_id   = thread_id,
                    final_text  = "cancelled fake runner",
                    stdout_tail = "",
                    stderr_tail = "",
                    cancelled   = True,
                )
        await asyncio.sleep(0)
        if self.artifact_name and artifact_dir is not None:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / self.artifact_name).write_bytes(PNG_BYTES)
        if self.generated_image_name:
            generated_dir = Path(os.environ["CODEX_HOME"]) / "generated_images"
            generated_dir.mkdir(parents=True, exist_ok=True)
            (generated_dir / self.generated_image_name).write_bytes(PNG_BYTES)
        return CodexRunResult(
            exit_code   = self.exit_code,
            thread_id   = thread_id or f"thread-{job.label}",
            final_text  = self.result_text if self.result_text is not None else f"done: {prompt}",
            stdout_tail = "",
            stderr_tail = "",
        )


class _MemoryStdin:
    def __init__(self, process: CallbackStreamingProcess) -> None:
        self._process = process
        self._closed  = False

    def write(self, payload: bytes) -> None:
        if self._closed:
            raise RuntimeError("stdin is closed")
        self._process.stdin_payload.extend(payload)

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self._closed = True
        self._process._stdin_closed.set()

    async def wait_closed(self) -> None:
        return None


class _MemoryReader:
    def __init__(self, process: CallbackStreamingProcess, index: int) -> None:
        self._process = process
        self._index   = index
        self._offset  = 0

    async def read(self, size: int) -> bytes:
        output = (await self._process._exchange_result())[self._index]
        if self._offset >= len(output):
            return b""
        end          = min(len(output), self._offset + max(1, size))
        chunk        = output[self._offset : end]
        self._offset = end
        return chunk


class CallbackStreamingProcess:
    """按真实 asyncio 子进程管道契约执行一次内存交换。"""

    def __init__(
        self,
        exchange: StreamExchange,
        *,
        pid: int               = 43_210,
        returncode: int | None = None,
    ) -> None:
        self.pid                                                      = pid
        self.returncode                                               = returncode
        self.stdin_payload                                            = bytearray()
        self._exchange                                                = exchange
        self._stdin_closed                                            = asyncio.Event()
        self._exchange_task: asyncio.Task[tuple[bytes, bytes]] | None = None
        self.stdin                                                    = _MemoryStdin(self)
        self.stdout                                                   = _MemoryReader(self, 0)
        self.stderr                                                   = _MemoryReader(self, 1)

    async def _exchange_result(self) -> tuple[bytes, bytes]:
        await self._stdin_closed.wait()
        if self._exchange_task is None:
            self._exchange_task = asyncio.create_task(self._exchange(bytes(self.stdin_payload)))
        return await asyncio.shield(self._exchange_task)

    async def wait(self) -> int:
        await self._exchange_result()
        if self.returncode is None:
            self.returncode = 0
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9
        self._stdin_closed.set()


class RaceProcess(CallbackStreamingProcess):
    def __init__(self, pid: int = 43210) -> None:
        self.stdin_inputs: list[bytes] = []
        self.prompt_sent               = asyncio.Event()
        self.terminated                = asyncio.Event()

        async def exchange(payload: bytes) -> tuple[bytes, bytes]:
            self.stdin_inputs.append(payload)
            if payload:
                self.prompt_sent.set()
            await self.terminated.wait()
            return b"", b""

        super().__init__(exchange, pid=pid)

    def kill(self) -> None:
        self.returncode = -9
        if self.stdin_payload:
            self.prompt_sent.set()
        self.terminated.set()


async def wait_until(predicate, timeout: float = 1.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("condition not reached before timeout")
        await asyncio.sleep(0.01)


async def wait_manager_idle(manager: CodexQueueManager) -> None:
    """等待测试 manager 的当前 worker 收敛，不扩张生产 Manager 接口。"""

    while True:
        async with manager.lock:
            tasks = [task for task in manager.workers.values() if not task.done()]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


def _reset_manager_state() -> None:
    """隔离测试之间的模块级单例和事件循环锁。"""

    codex_manager_module._MANAGER      = None
    codex_manager_module._MANAGER_LOCK = LazyAsyncLock()


def install_fake_manager(context: FakeContext, runner: FakeRunner) -> CodexQueueManager:
    manager = CodexQueueManager(
        context,
        config = load_plugin_config(context),
        runner = runner,  # type: ignore[arg-type]
    )
    codex_manager_module._MANAGER = manager
    return manager


def install_actual_runner_manager(context: FakeContext) -> CodexQueueManager:
    config  = load_plugin_config(context)
    manager = CodexQueueManager(
        context,
        config = config,
        runner = CodexRunner(config, context.data_dir / "outputs"),
    )
    codex_manager_module._MANAGER = manager
    return manager


def confirmed_termination(*, forced: bool) -> ProcessTreeTerminationResult:
    """进程树回收的成功结果：整棵树已确认退出、父进程已回收；``forced`` 表示动用了强制终止。"""

    return ProcessTreeTerminationResult(tree_confirmed=True, parent_reaped=True, forced=forced)


def install_termination_probe(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_first: bool = False,
) -> SimpleNamespace:
    """进程边界：不真的去杀进程树，只记录被要求回收的子进程，并把它们标记为已终止。

    ``attempts`` 记录每一次回收请求，``terminated`` 只记录成功的；``fail_first`` 让第一次
    请求抛错，用来模拟进程树回收辅助程序失败。
    """

    import plugins.codex.runner as runner_module

    probe = SimpleNamespace(attempts=[], terminated=[])

    async def terminate(process: Any, **_kwargs: Any) -> ProcessTreeTerminationResult:
        probe.attempts.append(process)
        if fail_first and len(probe.attempts) == 1:
            raise OSError("tree helper failed")
        probe.terminated.append(process)
        process.returncode = -9
        return confirmed_termination(forced=True)

    monkeypatch.setattr(runner_module, "terminate_process_tree", terminate)
    return probe


def patch_race_termination(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    import plugins.codex.runner as runner_module

    async def terminate(process: RaceProcess) -> ProcessTreeTerminationResult:
        process.returncode = -15
        process.terminated.set()
        return confirmed_termination(forced=False)

    mocked = AsyncMock(side_effect=terminate)
    monkeypatch.setattr(codex_manager_module, "terminate_process_tree", mocked)
    monkeypatch.setattr(runner_module, "terminate_process_tree", mocked)
    return mocked


def arxiv_addon(manager: CodexQueueManager) -> codex_arxiv_summary.ArxivSummaryAddon:
    return codex_arxiv_summary.ArxivSummaryAddon(manager)


@pytest.fixture(autouse=True)
def reset_codex_manager():
    _reset_manager_state()
    yield
    _reset_manager_state()


def persisted_session(label: str, cwd: Path, **updates: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "label"              : label,
        "cwd"                : str(cwd),
        "owner_user_id"      : 101,
        "target_group_id"    : 202,
        "thread_id"          : None,
        "created_at"         : time.time(),
        "updated_at"         : time.time(),
        "total_jobs"         : 0,
        "input_tokens"       : 0,
        "cached_input_tokens": 0,
        "output_tokens"      : 0,
    }
    payload.update(updates)
    return payload


__all__ = (
    "CallbackStreamingProcess",
    "CodexImageArtifact",
    "CodexRunner",
    "CwdError",
    "DeliveryTarget",
    "FakeContext",
    "FakeRunner",
    "MAX_MESSAGE_TEXT_LENGTH",
    "PNG_BYTES",
    "PluginCapabilities",
    "PluginPrincipal",
    "PluginSettingsSnapshot",
    "RaceProcess",
    "arxiv_addon",
    "install_actual_runner_manager",
    "install_fake_manager",
    "patch_race_termination",
    "persisted_session",
    "valid_arxiv_summary",
    "wait_manager_idle",
    "wait_until",
    "codex_arxiv_summary",
    "codex_main",
    "confirmed_termination",
    "install_termination_probe",
    "load_plugin_config",
    "normalize_cwd",
    "reset_codex_manager",
)


StreamExchange = Callable[[bytes], Awaitable[tuple[bytes, bytes]]]
