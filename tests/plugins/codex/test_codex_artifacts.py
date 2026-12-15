from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest
from PIL import Image

from plugins.codex import artifacts as artifact_module
from plugins.codex.artifacts import ArtifactCollectionResult, collect_image_artifacts
from plugins.codex.config import CodexPluginConfig, load_plugin_config
from tests.helpers.settings_snapshot import settings_snapshot

# 默认设置下的扫描和图片预算；个别测试用 replace() 收紧其中一项
CONFIG = load_plugin_config(settings_snapshot(), data_dir=Path("plugin-data"))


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
    config: CodexPluginConfig         = CONFIG,
    final_text: str                   = "",
    referenced_paths: tuple[str, ...] = (),
) -> ArtifactCollectionResult:
    cwd, session_dir, artifact_dir, _ = _paths(base)
    return collect_image_artifacts(
        final_text,
        referenced_paths = referenced_paths,
        cwd              = cwd,
        artifact_dir     = artifact_dir,
        session_dir      = session_dir,
        job_id           = 1,
        config           = config,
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

    pixel_result = _collect(pixel_base, config=replace(CONFIG, max_image_pixels=399))

    assert len(pixel_result.artifacts) == 0
    assert pixel_result.reasons["pixel_limit"] == 1

    frame_base = tmp_path / "frames"
    _, _, frame_artifacts, _ = _paths(frame_base)
    _save_gif(frame_artifacts / "animated.gif", frames=3)

    frame_result = _collect(frame_base, config=replace(CONFIG, max_image_frames=2))

    assert len(frame_result.artifacts) == 0
    assert frame_result.reasons["frame_limit"] == 1


def test_enforces_single_and_total_byte_limits(tmp_path):
    single_base = tmp_path / "single"
    _, _, single_artifacts, _ = _paths(single_base)
    single_source = single_artifacts / "one.png"
    _save_png(single_source, size=(16, 16))

    single_result = _collect(
        single_base, config=replace(CONFIG, max_image_bytes=single_source.stat().st_size - 1)
    )

    assert len(single_result.artifacts) == 0
    assert single_result.reasons["single_bytes_limit"] == 1

    total_base = tmp_path / "total"
    _, _, total_artifacts, _ = _paths(total_base)
    first  = total_artifacts / "a.png"
    second = total_artifacts / "b.png"
    _save_png(first, size=(16, 16), color="red")
    _save_png(second, size=(16, 16), color="blue")

    total_result = _collect(
        total_base, config=replace(CONFIG, max_image_total_bytes=first.stat().st_size)
    )

    assert len(total_result.artifacts) == 1
    assert total_result.dropped_count == 1
    assert total_result.reasons["total_bytes_limit"] == 1


def test_scan_entry_and_depth_limits_are_bounded_and_reported(tmp_path):
    entry_base = tmp_path / "entries"
    _, _, entry_artifacts, _ = _paths(entry_base)
    _save_png(entry_artifacts / "a.png")
    _save_png(entry_artifacts / "b.png")

    entry_result = _collect(entry_base, config=replace(CONFIG, artifact_scan_max_entries=1))

    assert len(entry_result.artifacts) <= 1
    assert entry_result.scan_truncated is True
    assert entry_result.reasons["scan_max_entries"] == 1

    depth_base = tmp_path / "depth"
    _, _, depth_artifacts, _ = _paths(depth_base)
    _save_png(depth_artifacts / "nested" / "inside.png")

    depth_result = _collect(depth_base, config=replace(CONFIG, artifact_scan_max_depth=0))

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


def test_copy_failure_cleans_temp_files(tmp_path, monkeypatch):
    _, _, artifacts, images = _paths(tmp_path)
    _save_png(artifacts / "image.png")

    def fail_replace(_source: Path, _destination: Path) -> None:
        raise OSError("injected replace failure")

    monkeypatch.setattr(artifact_module.os, "replace", fail_replace)
    result = _collect(tmp_path)

    assert len(result.artifacts) == 0
    assert result.reasons["copy_error"] == 1
    assert not list(images.glob(".*.tmp"))
