from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from plugins.codex import artifacts as artifact_module
from plugins.codex.artifacts import (
    ArtifactCollectionResult,
    ArtifactLimits,
    collect_image_artifacts,
)
from plugins.codex.config import CodexPluginConfig, load_plugin_config
from plugins.codex.manager import RuntimeJob
from plugins.codex.runner import (
    CodexRunner,
    OutputBudgetExceeded,
    _capture_final_output,
    _StderrAccumulator,
)
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.codex_test_support import codex_context


def _save_png(path: Path, *, size: tuple[int, int] = (8, 8), color: str = "red") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG", compress_level=0)


def _save_gif(path: Path, *, frames: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    images = [Image.new("RGB", (8, 8), (index * 50, 0, 0)) for index in range(frames)]
    images[0].save(path, format="GIF", save_all=True, append_images=images[1:], duration=10, loop=0)


def _paths(base: Path) -> tuple[Path, Path, Path, Path]:
    cwd          = base / "cwd"
    session_dir  = base / "session"
    artifact_dir = session_dir / "jobs" / "job-0001" / "artifacts"
    images_dir   = session_dir / "images"
    cwd.mkdir(parents=True, exist_ok=True)
    artifact_dir.mkdir(parents=True, exist_ok=True)
    return cwd, session_dir, artifact_dir, images_dir


def _collect(
    base: Path,
    *,
    limits: ArtifactLimits            = ArtifactLimits(),
    final_text: str                   = "",
    referenced_paths: tuple[str, ...] = (),
) -> ArtifactCollectionResult:
    cwd, session_dir, artifact_dir, images_dir = _paths(base)
    return collect_image_artifacts(
        final_text,
        referenced_paths = referenced_paths,
        cwd              = cwd,
        artifact_dir     = artifact_dir,
        session_dir      = session_dir,
        images_dir       = images_dir,
        job_id           = 1,
        limits           = limits,
    )


def test_collects_real_image_with_explicit_result_contract(tmp_path):
    _, session_dir, artifact_dir, _ = _paths(tmp_path)
    source = artifact_dir / "chart.png"
    _save_png(source)

    result = _collect(tmp_path)

    assert isinstance(result, ArtifactCollectionResult)
    assert len(result.artifacts) == 1
    assert result.dropped_count == 0
    assert result.reasons == {}
    assert result.scan_truncated is False
    assert result.artifacts[0].path == "images/job-0001-01.png"
    destination = Path(result.artifacts[0].absolute_path)
    assert destination.is_relative_to(session_dir)
    with Image.open(destination) as copied:
        assert copied.format == "PNG"
        copied.verify()


@pytest.mark.parametrize("kind", ["fake", "truncated", "wrong_suffix"])
def test_rejects_fake_truncated_and_suffix_mismatched_images(tmp_path, kind: str):
    _, _, artifact_dir, images_dir = _paths(tmp_path)
    source = artifact_dir / "bad.png"
    if kind == "fake":
        source.write_bytes(b"not an image")
    elif kind == "truncated":
        _save_png(source)
        source.write_bytes(source.read_bytes()[:-12])
    else:
        Image.new("RGB", (8, 8), "blue").save(source, format="JPEG")

    result = _collect(tmp_path)

    assert len(result.artifacts) == 0
    assert result.dropped_count == 1
    expected_reason = "format_mismatch" if kind == "wrong_suffix" else "invalid_image"
    assert result.reasons[expected_reason] == 1
    assert not list(images_dir.glob("job-*"))
    assert not list(images_dir.glob(".*.tmp"))


def test_enforces_pixel_and_frame_limits(tmp_path):
    pixel_base = tmp_path / "pixels"
    _, _, pixel_artifacts, _ = _paths(pixel_base)
    _save_png(pixel_artifacts / "large.png", size=(20, 20))

    pixel_result = _collect(pixel_base, limits=ArtifactLimits(max_pixels=399))

    assert len(pixel_result.artifacts) == 0
    assert pixel_result.reasons["pixel_limit"] == 1

    frame_base = tmp_path / "frames"
    _, _, frame_artifacts, _ = _paths(frame_base)
    _save_gif(frame_artifacts / "animated.gif", frames=3)

    frame_result = _collect(frame_base, limits=ArtifactLimits(max_frames=2))

    assert len(frame_result.artifacts) == 0
    assert frame_result.reasons["frame_limit"] == 1


def test_enforces_single_and_total_byte_limits(tmp_path):
    single_base = tmp_path / "single"
    _, _, single_artifacts, _ = _paths(single_base)
    single_source = single_artifacts / "one.png"
    _save_png(single_source, size=(16, 16))

    single_result = _collect(
        single_base, limits=ArtifactLimits(max_single_bytes=single_source.stat().st_size - 1)
    )

    assert len(single_result.artifacts) == 0
    assert single_result.reasons["single_bytes_limit"] == 1

    total_base = tmp_path / "total"
    _, _, total_artifacts, _ = _paths(total_base)
    first  = total_artifacts / "a.png"
    second = total_artifacts / "b.png"
    _save_png(first, size=(16, 16), color="red")
    _save_png(second, size=(16, 16), color="blue")

    total_result = _collect(total_base, limits=ArtifactLimits(max_total_bytes=first.stat().st_size))

    assert len(total_result.artifacts) == 1
    assert total_result.dropped_count == 1
    assert total_result.reasons["total_bytes_limit"] == 1


def test_scan_entry_and_depth_limits_are_bounded_and_reported(tmp_path):
    entry_base = tmp_path / "entries"
    _, _, entry_artifacts, _ = _paths(entry_base)
    _save_png(entry_artifacts / "a.png")
    _save_png(entry_artifacts / "b.png")

    entry_result = _collect(entry_base, limits=ArtifactLimits(scan_max_entries=1))

    assert len(entry_result.artifacts) <= 1
    assert entry_result.scan_truncated is True
    assert entry_result.reasons["scan_max_entries"] == 1

    depth_base = tmp_path / "depth"
    _, _, depth_artifacts, _ = _paths(depth_base)
    _save_png(depth_artifacts / "nested" / "inside.png")

    depth_result = _collect(depth_base, limits=ArtifactLimits(scan_max_depth=0))

    assert len(depth_result.artifacts) == 0
    assert depth_result.scan_truncated is True
    assert depth_result.reasons["scan_max_depth"] == 1


def test_rejects_symlinks(tmp_path):
    symlink_base = tmp_path / "symlink"
    symlink_cwd, _, symlink_artifacts, _ = _paths(symlink_base)
    symlink_target = symlink_cwd / "target.png"
    _save_png(symlink_target)
    try:
        (symlink_artifacts / "linked.png").symlink_to(symlink_target)
    except OSError as exc:
        pytest.skip(f"symlinks are unavailable: {exc}")

    symlink_result = _collect(symlink_base)

    assert len(symlink_result.artifacts) == 0
    assert symlink_result.dropped_count == 1
    assert symlink_result.reasons["symlink"] == 1


def test_rejects_hardlinks(tmp_path):
    hardlink_base = tmp_path / "hardlink"
    hardlink_cwd, _, hardlink_artifacts, _ = _paths(hardlink_base)
    hardlink_target = hardlink_cwd / "target.png"
    _save_png(hardlink_target)
    try:
        os.link(hardlink_target, hardlink_artifacts / "linked.png")
    except OSError as exc:
        pytest.skip(f"hardlinks are unavailable: {exc}")

    hardlink_result = _collect(hardlink_base)

    assert len(hardlink_result.artifacts) == 0
    assert hardlink_result.dropped_count == 1
    assert hardlink_result.reasons["hardlink"] == 1


def test_copy_failure_and_source_identity_failure_clean_random_temp_files(tmp_path, monkeypatch):
    replace_base = tmp_path / "replace"
    _, _, replace_artifacts, replace_images = _paths(replace_base)
    _save_png(replace_artifacts / "image.png")

    def fail_replace(_source: Path, _destination: Path) -> None:
        raise OSError("injected replace failure")

    monkeypatch.setattr(artifact_module.os, "replace", fail_replace)
    replace_result = _collect(replace_base)

    assert len(replace_result.artifacts) == 0
    assert replace_result.reasons["copy_error"] == 1
    assert not list(replace_images.glob(".*.tmp"))

    monkeypatch.undo()
    identity_base = tmp_path / "identity"
    _, _, identity_artifacts, identity_images = _paths(identity_base)
    _save_png(identity_artifacts / "image.png")

    # 复制过程中源文件从路径上消失（在 OS 层让复制开始后对它的 lstat 失败）。
    real_lstat   = os.lstat
    real_mkstemp = tempfile.mkstemp
    copying      = False

    def start_copy(*args, **kwargs):
        nonlocal copying
        copying = True
        return real_mkstemp(*args, **kwargs)

    def vanished_source(path, *args, **kwargs):
        if copying and Path(path).name == "image.png":
            raise FileNotFoundError(path)
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(tempfile, "mkstemp", start_copy)
    monkeypatch.setattr(os, "lstat", vanished_source)
    identity_result = _collect(identity_base)

    assert len(identity_result.artifacts) == 0
    assert identity_result.reasons["source_changed"] == 1
    assert not list(identity_images.glob(".*.tmp"))


def test_archive_directory_must_stay_inside_session(tmp_path):
    cwd, session_dir, artifact_dir, _ = _paths(tmp_path)
    _save_png(artifact_dir / "image.png")

    with pytest.raises(ValueError, match="inside the session"):
        collect_image_artifacts(
            "",
            cwd          = cwd,
            artifact_dir = artifact_dir,
            session_dir  = session_dir,
            images_dir   = tmp_path / "outside-images",
            job_id       = 1,
            limits       = ArtifactLimits(),
        )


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


def _job(label: str = "budget-test", job_id: int = 1) -> RuntimeJob:
    return RuntimeJob(job_id, label, "", user_id=None, group_id=None, context=None)  # type: ignore[arg-type]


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


def test_stderr_budget_is_a_hard_limit(codex_config: CodexPluginConfig):
    accumulator = _StderrAccumulator(codex_config.max_stderr_bytes)
    accumulator.feed(b"e" * codex_config.max_stderr_bytes)

    with pytest.raises(OutputBudgetExceeded, match="stderr exceeded"):
        accumulator.feed(b"!")


def test_oversized_final_file_is_read_and_archived_with_a_hard_bound(
    tmp_path, codex_config: CodexPluginConfig
):
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    raw_output = output_dir / "raw.txt"
    raw_output.write_bytes(b"a" * (codex_config.max_final_output_bytes + 4096))

    capture = _capture_final_output(
        raw_output,
        output_dir = output_dir,
        job        = _job("bounded", 7),
        config     = codex_config,
    )

    assert capture.limited is True
    assert capture.archive_path is not None
    archive = Path(capture.archive_path)
    assert archive.parent == output_dir.resolve()
    assert archive.stat().st_size <= codex_config.max_final_output_bytes
    assert not raw_output.exists()
    assert "bytes omitted" in archive.read_text(encoding="utf-8")


def test_delivery_preview_limit_preserves_the_complete_bounded_file(
    tmp_path, codex_config: CodexPluginConfig
):
    output_dir = tmp_path / "outputs"
    output_dir.mkdir()
    raw_output = output_dir / "raw.txt"
    original   = "q" * (codex_config.max_delivery_text_chars + 100)
    raw_output.write_text(original, encoding="utf-8")

    capture = _capture_final_output(
        raw_output,
        output_dir = output_dir,
        job        = _job("qq", 8),
        config     = codex_config,
    )

    assert capture.limited is True
    assert capture.archive_path is not None
    assert Path(capture.archive_path).read_text(encoding="utf-8") == original
    assert len(capture.text) <= codex_config.max_delivery_text_chars
    assert str(output_dir.resolve()) not in capture.text
    assert Path(capture.archive_path).name in capture.text
    assert not raw_output.exists()


def test_runner_streams_real_subprocess_events(
    tmp_path, codex_config: CodexPluginConfig, monkeypatch
):
    events = [
        {"type": "thread.started", "thread_id": "thread-real"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "not final"}},
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "real final", "image": "C:/tmp/real.png"},
        },
        {"type": "turn.completed", "usage": {"input_tokens": 21, "output_tokens": 34}},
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
