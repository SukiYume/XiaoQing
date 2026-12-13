"""用真实子进程代替 Codex CLI，核对输出、预算和停止后没有残留进程。"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest

from plugins.codex.config import CodexPluginConfig, load_plugin_config
from plugins.codex.manager import RuntimeJob
from plugins.codex.runner import CodexRunner, CodexRunResult
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.codex_test_support import codex_context, spawn_script_as_codex

# 假 Codex：先起一个会睡 60 秒的孙进程并记下它的 pid，再读提示词，然后按 ``BEHAVIOUR`` 行事。
_PROLOGUE = """
import json, subprocess, sys, time
out = sys.argv[sys.argv.index('-o') + 1]
grandchild = subprocess.Popen(
    [sys.executable, '-c', 'import time; time.sleep(60)'],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
)
open(PIDFILE, 'w').write(str(grandchild.pid))
sys.stdin.buffer.read()
"""
_BEHAVIOUR = {
    "exit": "pass",
    "timeout": "time.sleep(60)",
    "cancel": "time.sleep(60)",
    "stdout": "sys.stdout.buffer.write((b'x' * 1023 + b'\\n') * 80); sys.stdout.flush(); time.sleep(60)",
    "stderr": "sys.stderr.buffer.write(b'e' * 70000); sys.stderr.flush(); time.sleep(60)",
}


@pytest.fixture
def codex_config(tmp_path: Path) -> CodexPluginConfig:
    context = codex_context(
        tmp_path,
        max_stdout_bytes       = 65_536,
        max_stderr_bytes       = 65_536,
        max_json_line_bytes    = 16_384,
        max_final_output_bytes = 65_536,
        max_image_artifacts    = 2,
    )
    return load_plugin_config(context.get_settings_snapshot(), data_dir=context.data_dir)


def _job() -> RuntimeJob:
    return RuntimeJob(1, "test", "", user_id=None, group_id=None, context=None)  # type: ignore[arg-type]


async def _run(
    runner: CodexRunner, tmp_path: Path, job: RuntimeJob | None = None
) -> CodexRunResult:
    job = job or _job()
    return await asyncio.wait_for(
        runner.run(
            cwd=tmp_path, prompt="go", thread_id=None, job=job, artifact_dir=tmp_path / "artifacts"
        ),
        30,
    )


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_runner_streams_real_subprocess_events(tmp_path, codex_config, monkeypatch):
    events = [
        {"type": "thread.started", "thread_id": "thread-real"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "not final"}},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "real final", "image": "C:/tmp/real.png"},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 21, "output_tokens": 34}},
    ]
    script = (
        "import json,sys\n"
        "sys.stdin.buffer.read()\n"
        f"for event in json.loads({json.dumps(events)!r}):\n"
        " print(json.dumps(event,separators=(',',':')),flush=True)\n"
    )
    spawn_script_as_codex(monkeypatch, script)

    async def exercise():
        result = await _run(CodexRunner(codex_config, tmp_path / "outputs"), tmp_path)
        assert result.exit_code == 0 and not result.output_limited
        assert result.thread_id == "thread-real" and result.final_text == "real final"
        assert result.usage == {"input_tokens": 21, "output_tokens": 34}
        assert result.image_paths == ["C:/tmp/real.png"]

    run_with_subprocess_loop(exercise)


@pytest.mark.parametrize("size", ["bytes", "chars"])
def test_oversized_final_output_is_archived_and_previewed(
    tmp_path, codex_config, monkeypatch, size
):
    count = codex_config.max_final_output_bytes + 4096
    if size == "chars":
        count = codex_config.max_delivery_text_chars + 100
    script = f"import sys\nsys.stdin.buffer.read()\nopen(sys.argv[sys.argv.index('-o') + 1], 'w').write('q' * {count})\n"
    spawn_script_as_codex(monkeypatch, script)
    outputs = tmp_path / "outputs"

    async def exercise():
        result = await _run(CodexRunner(codex_config, outputs), tmp_path)
        assert result.output_limited and result.output_path is not None
        archive = Path(result.output_path)
        assert archive.parent == outputs.resolve() and archive.name in result.final_text
        assert len(result.final_text) <= codex_config.max_delivery_text_chars
        assert str(outputs.resolve()) not in result.final_text
        assert archive.stat().st_size <= codex_config.max_final_output_bytes
        if size == "chars":
            assert archive.read_text(encoding="utf-8") == "q" * count
        assert not list(outputs.glob("codex-last-*.txt"))

    run_with_subprocess_loop(exercise)


@pytest.mark.parametrize("reason", list(_BEHAVIOUR))
def test_runner_leaves_no_process_behind(tmp_path, codex_config, monkeypatch, reason):
    pid_file = tmp_path / "grandchild.pid"
    script   = _PROLOGUE.replace("PIDFILE", repr(str(pid_file))) + _BEHAVIOUR[reason]
    launched = spawn_script_as_codex(monkeypatch, script)
    config = replace(codex_config, job_timeout_seconds=3) if reason == "timeout" else codex_config
    outputs = tmp_path / "outputs"

    async def exercise():
        job  = _job()
        task = asyncio.create_task(_run(CodexRunner(config, outputs), tmp_path, job))
        if reason == "cancel":
            async with asyncio.timeout(10):
                while not pid_file.exists():
                    await asyncio.sleep(0.05)
            job.cancel_event.set()
        result = await task

        assert len(launched) == 1 and launched[0].returncode is not None
        assert not list(outputs.glob("codex-last-*.txt"))
        assert result.timed_out == (reason == "timeout")
        assert result.cancelled == (reason == "cancel")
        assert result.output_limited == (reason in {"stdout", "stderr"})
        if reason in {"stdout", "stderr"}:
            assert f"{reason} exceeded" in result.final_text
        grandchild = int(pid_file.read_text())
        deadline   = time.monotonic() + 5
        while _alive(grandchild) and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert not _alive(grandchild)

    run_with_subprocess_loop(exercise)
