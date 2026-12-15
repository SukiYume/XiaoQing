"""Codex 测试的合成上下文、受控任务与管理器。"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest

from core.runtime.context import PluginContext
from plugins.codex import main as codex_main
from plugins.codex import manager as codex_manager_module
from plugins.codex.config import load_plugin_config
from plugins.codex.manager import CodexQueueManager
from plugins.codex.runner import CodexRunResult
from tests.helpers.http import PNG_BYTES
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context


def valid_arxiv_summary(date: str, link: str, text: str = "summary") -> str:
    return (
        f"## {date}\n\n"
        f"1. [Example Paper Title]({link})\n\n"
        "   > Radio, Survey\n\n"
        f"   {text} 第一段。\n\n"
        f"   {text} 第二段。"
    )


def codex_context(tmp_path, **options):
    config = {
        "default_cwd"        : str(tmp_path / "default-cwd"),
        "allowed_cwd_roots"  : [str(tmp_path)],
        "max_parallel_jobs"  : 2,
        "job_timeout_seconds": 30,
        **options,
    }
    catalog = tuple(spec.catalog for spec in shipped_commands("codex", codex_main.handle))
    return plugin_test_context(
        tmp_path,
        "codex",
        config              = {"plugins": {"codex": config}},
        data_dir            = tmp_path / "plugin-data",
        get_command_catalog = lambda: catalog,
    )


def spawn_script_as_codex(monkeypatch: pytest.MonkeyPatch, script: str) -> list[Any]:
    """用一段 Python 脚本代替 Codex 程序，其余参数（``-o <文件>`` 等）照原样放进 ``sys.argv``。"""

    real_spawn          = asyncio.create_subprocess_exec
    launched: list[Any] = []

    async def spawn(*args: Any, **kwargs: Any) -> Any:
        process = await real_spawn(sys.executable, "-u", "-c", script, *args[1:], **kwargs)
        launched.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return launched


class FakeRunner:
    """代替 Codex 程序：提示里有 ``block`` 时等到 ``release`` 或取消；``exit_code`` 可随时改，模拟运行失败。"""

    def __init__(self, *, result_text: str | None = None, artifact_name: str | None = None) -> None:
        self.calls: list[tuple[str, str, str | None]] = []
        self.release                                  = asyncio.Event()
        self.result_text                              = result_text
        self.exit_code                                = 0
        self.artifact_name                            = artifact_name

    async def run(
        self,
        *,
        cwd: Path,
        prompt: str,
        thread_id: str | None,
        job: Any,
        artifact_dir: Path | None = None,
    ) -> CodexRunResult:
        self.calls.append((job.label, prompt, thread_id))
        if "block" in prompt:
            release_task = asyncio.create_task(self.release.wait())
            cancel_task  = asyncio.create_task(job.cancel_event.wait())
            await asyncio.wait({release_task, cancel_task}, return_when=asyncio.FIRST_COMPLETED)
            for task in (release_task, cancel_task):
                if not task.done():
                    task.cancel()
            await asyncio.gather(release_task, cancel_task, return_exceptions=True)
        if job.cancel_event.is_set():
            return CodexRunResult(None, thread_id, "cancelled", cancelled=True)
        await asyncio.sleep(0)
        if self.artifact_name and artifact_dir is not None:
            artifact_dir.mkdir(parents=True, exist_ok=True)
            (artifact_dir / self.artifact_name).write_bytes(PNG_BYTES)
        return CodexRunResult(
            self.exit_code,
            thread_id or f"thread-{job.label}",
            self.result_text if self.result_text is not None else f"done: {prompt}",
        )


async def wait_manager_idle(manager: CodexQueueManager) -> None:
    """等待测试 manager 的当前 worker 收敛，不扩张生产 Manager 接口。"""

    while True:
        async with manager.lock:
            tasks = [task for task in manager.workers.values() if not task.done()]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


def set_manager_singleton(manager: CodexQueueManager | None) -> None:
    """换掉 manager 的进程级单例并重建事件循环锁；公开入口只会创建带真实 runner 的 manager。"""

    codex_manager_module._MANAGER      = manager
    codex_manager_module._MANAGER_LOCK = asyncio.Lock()


def install_fake_manager(
    context: PluginContext, runner: FakeRunner | None = None
) -> CodexQueueManager:
    """建 manager 并设为单例；给了 ``runner`` 时用它代替真实的 Codex 执行器。"""

    config = load_plugin_config(context.get_settings_snapshot(), data_dir=context.data_dir)
    manager = CodexQueueManager(context, config=config)
    if runner is not None:
        manager.runner = runner
    set_manager_singleton(manager)
    return manager
