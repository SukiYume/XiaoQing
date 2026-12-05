from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from plugins.codex.config import CodexPluginConfig, load_plugin_config
from plugins.codex.runner import (
    CodexRunner,
    OutputBudgetExceeded,
    _capture_final_output,
    _StderrAccumulator,
)
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.codex_test_support import codex_context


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
    return load_plugin_config(context)


def _job() -> SimpleNamespace:
    return SimpleNamespace(
        label            = "budget-test",
        cancel_requested = False,
        cancel_event     = asyncio.Event(),
    )


def _launch_script_instead_of_codex(monkeypatch: pytest.MonkeyPatch, script: str):
    """只替换 Codex 程序；系统回收工具按真实路径运行。"""
    real_spawn = asyncio.create_subprocess_exec
    launched   = []

    async def spawn(*args, **kwargs):
        if args and args[0] == "taskkill":
            return await real_spawn(*args, **kwargs)
        process = await real_spawn(sys.executable, "-u", "-c", script, **kwargs)
        launched.append(process)
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    return launched


def test_stderr_budget_is_a_hard_limit(codex_config: CodexPluginConfig) -> None:
    accumulator = _StderrAccumulator(codex_config.max_stderr_bytes)
    accumulator.feed(b"e" * codex_config.max_stderr_bytes)

    with pytest.raises(OutputBudgetExceeded, match="stderr exceeded"):
        accumulator.feed(b"!")


def test_oversized_final_file_is_read_and_archived_with_a_hard_bound(
    tmp_path: Path,
    codex_config: CodexPluginConfig,
) -> None:
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    raw_output = output_dir / "raw.txt"
    raw_output.write_bytes(b"a" * (codex_config.max_final_output_bytes + 4096))

    capture = _capture_final_output(
        raw_output,
        output_dir=output_dir,
        job=SimpleNamespace(label="bounded", job_id=7),
        config=codex_config,
    )

    assert capture.limited is True
    assert capture.archive_path is not None
    archive = Path(capture.archive_path)
    assert archive.parent == output_dir.resolve()
    assert archive.stat().st_size <= codex_config.max_final_output_bytes
    assert not raw_output.exists()
    assert "bytes omitted" in archive.read_text(encoding="utf-8")


def test_qq_preview_limit_preserves_the_complete_bounded_file(
    tmp_path: Path,
    codex_config: CodexPluginConfig,
) -> None:
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    raw_output = output_dir / "raw.txt"
    original   = "q" * (codex_config.max_qq_text_chars + 100)
    raw_output.write_text(original, encoding="utf-8")

    capture = _capture_final_output(
        raw_output,
        output_dir=output_dir,
        job=SimpleNamespace(label="qq", job_id=8),
        config=codex_config,
    )

    assert capture.limited is True
    assert capture.archive_path is not None
    assert Path(capture.archive_path).read_text(encoding="utf-8") == original
    assert len(capture.text) <= codex_config.max_qq_text_chars
    assert str(output_dir.resolve()) not in capture.text
    assert Path(capture.archive_path).name in capture.text
    assert not raw_output.exists()


def test_runner_streams_real_subprocess_events(
    tmp_path: Path,
    codex_config: CodexPluginConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = [
        {"type": "thread.started", "thread_id": "thread-real"},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "not final"},
        },
        {
            "type": "item.completed",
            "item": {
                "type" : "agent_message",
                "text" : "real final",
                "image": "C:/tmp/real.png",
            },
        },
        {
            "type" : "turn.completed",
            "usage": {"input_tokens": 21, "output_tokens": 34},
        },
    ]
    encoded_events = json.dumps(events, separators=(",", ":"))
    script = (
        "import json,sys\n"
        "sys.stdin.buffer.read()\n"
        f"events=json.loads({encoded_events!r})\n"
        "for event in events:\n"
        " print(json.dumps(event,separators=(',',':')),flush=True)\n"
    )
    runner = CodexRunner(codex_config, tmp_path / "outputs")
    _launch_script_instead_of_codex(monkeypatch, script)

    async def exercise_runner():
        result = await asyncio.wait_for(
            runner.run(cwd=tmp_path, prompt="stream events", thread_id=None, job=_job()), 10
        )
        assert result.exit_code == 0 and not result.output_limited
        assert result.thread_id == "thread-real" and result.final_text == "real final"
        assert result.usage == {"input_tokens": 21, "output_tokens": 34}
        assert result.image_paths == ["C:/tmp/real.png"]

    run_with_subprocess_loop(exercise_runner)


@pytest.mark.parametrize("reason", ["stdout", "timeout", "cancel"])
def test_runner_reaps_real_subprocess_when_stopped(tmp_path, codex_config, monkeypatch, reason):
    script = "import sys,time\nsys.stdin.buffer.read()\n"
    if reason == "stdout":
        script += "sys.stdout.buffer.write((b'x'*1023+b'\\n')*80)\nsys.stdout.flush()\n"
    script += "time.sleep(30)\n"
    launched = _launch_script_instead_of_codex(monkeypatch, script)
    config = replace(codex_config, job_timeout_seconds=0.2) if reason == "timeout" else codex_config
    output_dir = tmp_path / "outputs"
    runner     = CodexRunner(config, output_dir)

    async def exercise():
        job = _job()
        task = asyncio.create_task(runner.run(cwd=tmp_path, prompt="test", thread_id=None, job=job))
        async with asyncio.timeout(10):
            if reason == "cancel":
                while not launched and not task.done():
                    await asyncio.sleep(0.01)
                job.cancel_requested = True
                job.cancel_event.set()
            result = await task
        assert len(launched) == 1 and launched[0].returncode is not None
        assert not list(output_dir.glob("codex-last-*.txt"))
        if reason == "stdout":
            assert result.output_limited and "stdout exceeded" in result.final_text
        elif reason == "timeout":
            assert result.timed_out
        else:
            assert result.cancelled

    run_with_subprocess_loop(exercise)
