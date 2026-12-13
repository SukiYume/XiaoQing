"""发现、验证并归档 Codex 任务生成的图片制品。"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections import Counter, deque
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import chain
from pathlib import Path

from core.sdk.plugin_base import file_uri_to_path
from core.shared.image_validation import (
    ImageValidationError,
    ImageValidationLimits,
    stat_identity,
    validate_image_fd,
)
from core.shared.text import has_control_characters

IMAGE_EXTENSIONS          = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
MARKDOWN_IMAGE_RE         = re.compile(r"!\[[^\]]*\]\(([^)\n]+)\)")
IMAGE_LINE_RE             = re.compile(r"(?im)^\s*(?:图片|image|img|artifact)\s*[:：]\s*(.+?)\s*$")
COPY_CHUNK_BYTES          = 1024 * 1024
MAX_REFERENCED_PATH_CHARS = 32_768
# 扫描目录本身受限或出错的原因，不计入被丢弃的图片数
_SCAN_REASONS = frozenset({"scan_error", "unsafe_scan_root", "scan_max_entries", "scan_max_depth"})


@dataclass(frozen=True)
class CodexImageArtifact:
    path         : str
    absolute_path: str
    source       : str
    original_path: str


@dataclass(frozen=True)
class ArtifactLimits:
    """单次制品收集的硬预算。``scan_max_depth=0`` 只扫描制品根目录中的文件，不向下递归。"""

    scan_max_entries: int = 512
    scan_max_depth  : int = 8
    max_artifacts   : int = 16
    max_single_bytes: int = 16 * 1024 * 1024
    max_total_bytes : int = 64 * 1024 * 1024
    max_pixels      : int = 40_000_000
    max_frames      : int = 120


@dataclass
class ArtifactCollectionResult:
    """已归档图片和有界丢弃诊断。"""

    artifacts     : list[CodexImageArtifact] = field(default_factory=list)
    dropped_count : int = 0
    reasons       : dict[str, int] = field(default_factory=dict)
    scan_truncated: bool = False


class _ArtifactRejected(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _clean_path_text(value: str) -> str:
    if len(value) > MAX_REFERENCED_PATH_CHARS or has_control_characters(value):
        return ""
    text = value.strip().strip("`").strip()
    if text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    text = text.strip("\"'").strip()
    return text.rstrip(".,;，；。")


def _is_within(path: Path, root: Path) -> bool:
    return path.resolve().is_relative_to(root.resolve())


def _path_key(path: Path) -> str:
    """仅在宿主文件系统本身大小写不敏感时折叠路径。"""

    return os.path.normcase(str(path.resolve(strict=False)))


def _same_identity(left: os.stat_result, right: os.stat_result) -> bool:
    return stat_identity(left) == stat_identity(right)


def _candidate_paths(raw_value: str, *, cwd: Path, artifact_dir: Path) -> list[Path]:
    value = _clean_path_text(raw_value)
    if not value or value.lower().startswith(("http://", "https://")):
        return []
    file_uri_path = file_uri_to_path(value)
    if file_uri_path is not None:
        return [file_uri_path]

    path = Path(value)
    if path.is_absolute():
        return [path]
    return [cwd / path, artifact_dir / path]


def _resolve_image_path(raw_value: str, *, cwd: Path, artifact_dir: Path) -> Path | None:
    for candidate in _candidate_paths(raw_value, cwd=cwd, artifact_dir=artifact_dir):
        if candidate.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        try:
            info = os.lstat(candidate)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                continue
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if _is_within(resolved, cwd) or _is_within(resolved, artifact_dir):
            return resolved
    return None


def _artifact_images(
    artifact_dir: Path, limits: ArtifactLimits, reasons: Counter[str]
) -> list[Path]:
    """按条目数和深度预算扫描本任务目录，不跟随任何链接。"""

    if not artifact_dir.is_symlink() and not artifact_dir.exists():
        return []
    if artifact_dir.is_symlink() or not artifact_dir.is_dir():
        reasons["unsafe_scan_root"] += 1
        return []

    paths      : list[Path]              = []
    directories: deque[tuple[Path, int]] = deque([(artifact_dir, 0)])
    scanned                              = 0
    while directories:
        directory, depth = directories.popleft()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if scanned >= limits.scan_max_entries:
                        reasons["scan_max_entries"] += 1
                        return sorted(paths, key=lambda item: str(item).casefold())
                    scanned += 1
                    is_image = Path(entry.name).suffix.lower() in IMAGE_EXTENSIONS
                    if entry.is_symlink():
                        if is_image:
                            reasons["symlink"] += 1
                    elif entry.is_dir(follow_symlinks=False):
                        if depth >= limits.scan_max_depth:
                            reasons["scan_max_depth"] += 1
                        else:
                            directories.append((Path(entry.path), depth + 1))
                    elif is_image:
                        if entry.is_file(follow_symlinks=False):
                            paths.append(Path(entry.path))
                        else:
                            reasons["not_regular_file"] += 1
        except OSError:
            reasons["scan_error"] += 1
    return sorted(paths, key=lambda item: str(item).casefold())


def _safe_open_source(source_path: Path) -> tuple[int, os.stat_result]:
    try:
        before = os.lstat(source_path)
    except OSError as exc:
        raise _ArtifactRejected("source_unavailable") from exc
    if stat.S_ISLNK(before.st_mode):
        raise _ArtifactRejected("symlink")
    if not stat.S_ISREG(before.st_mode):
        raise _ArtifactRejected("not_regular_file")
    if before.st_nlink != 1:
        raise _ArtifactRejected("hardlink")

    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        source_fd = os.open(source_path, flags)
    except OSError as exc:
        raise _ArtifactRejected("source_open_error") from exc
    try:
        opened  = os.fstat(source_fd)
        current = os.lstat(source_path)
        if (
            not stat.S_ISREG(opened.st_mode)
            or opened.st_nlink != 1
            or stat.S_ISLNK(current.st_mode)
            or not _same_identity(before, opened)
            or not _same_identity(opened, current)
        ):
            raise _ArtifactRejected("source_changed")
    except Exception:
        os.close(source_fd)
        raise
    return source_fd, opened


def _check_copy_budget(size: int, *, committed_bytes: int, limits: ArtifactLimits) -> None:
    if size > limits.max_single_bytes:
        raise _ArtifactRejected("single_bytes_limit")
    if committed_bytes + size > limits.max_total_bytes:
        raise _ArtifactRejected("total_bytes_limit")


def _copy_validated_image(
    source_path: Path, destination: Path, *, limits: ArtifactLimits, committed_bytes: int
) -> int:
    """复制并校验一张图片，返回字节数；不合格时抛出 ``_ArtifactRejected``。"""

    source_fd, initial = _safe_open_source(source_path)
    temp_fd  : int | None  = None
    temp_path: Path | None = None
    try:
        _check_copy_budget(initial.st_size, committed_bytes=committed_bytes, limits=limits)
        temp_fd, raw_temp_path = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        temp_path    = Path(raw_temp_path)
        copied_bytes = 0
        while chunk := os.read(source_fd, COPY_CHUNK_BYTES):
            copied_bytes += len(chunk)
            _check_copy_budget(copied_bytes, committed_bytes=committed_bytes, limits=limits)
            os.write(temp_fd, chunk)
        try:
            validate_image_fd(
                temp_fd,
                expected_suffix = source_path.suffix.lower(),
                limits          = ImageValidationLimits(
                    max_bytes  = limits.max_single_bytes,
                    max_pixels = limits.max_pixels,
                    max_frames = limits.max_frames,
                ),
            )
        except ImageValidationError as exc:
            reason = (
                "invalid_image"
                if exc.reason in {"empty_image", "invalid_container", "invalid_type"}
                else exc.reason
            )
            raise _ArtifactRejected(reason) from exc
        os.close(temp_fd)
        temp_fd = None
        os.replace(temp_path, destination)
        temp_path = None
        return copied_bytes
    except OSError as exc:
        raise _ArtifactRejected("copy_error") from exc
    finally:
        os.close(source_fd)
        if temp_fd is not None:
            os.close(temp_fd)
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)


def collect_image_artifacts(
    final_text: str,
    *,
    referenced_paths: Sequence[str] = (),
    cwd: Path,
    artifact_dir: Path,
    session_dir: Path,
    job_id: int,
    limits: ArtifactLimits,
) -> ArtifactCollectionResult:
    """收集显式引用或本任务目录中的图片，复制到会话的 ``images`` 归档目录。"""

    archive_dir = session_dir / "images"
    archive_dir.mkdir(parents=True, exist_ok=True)
    reasons: Counter[str] = Counter()

    # 候选：(路径, 来源, 原始写法)；文字里的引用在前，目录里扫到的在后，同一文件只取一次
    candidates: list[tuple[Path, str, str]] = []
    seen      : set[str]                    = set()
    text_values                             = (
        match.group(1)
        for pattern in (MARKDOWN_IMAGE_RE, IMAGE_LINE_RE)
        for match in pattern.finditer(final_text)
    )
    for raw_value in chain(referenced_paths, text_values):
        resolved = _resolve_image_path(raw_value, cwd=cwd, artifact_dir=artifact_dir)
        if resolved is not None and _path_key(resolved) not in seen:
            seen.add(_path_key(resolved))
            candidates.append((resolved, "reference", _clean_path_text(raw_value)))
    for path in _artifact_images(artifact_dir, limits, reasons):
        if _path_key(path) not in seen:
            seen.add(_path_key(path))
            candidates.append((path, "artifact", str(path)))

    artifacts: list[CodexImageArtifact] = []
    committed_bytes                     = 0
    for source_path, source, original_path in candidates:
        if len(artifacts) >= limits.max_artifacts:
            reasons["artifact_count_limit"] += 1
            continue

        allowed_roots = [artifact_dir] if source == "artifact" else [cwd, artifact_dir]
        if not any(_is_within(source_path, root) for root in allowed_roots):
            reasons["unsafe_source_path"] += 1
            continue

        name        = f"job-{job_id:04d}-{len(artifacts) + 1:02d}{source_path.suffix.lower()}"
        destination = archive_dir / name
        try:
            committed_bytes += _copy_validated_image(
                source_path, destination, limits=limits, committed_bytes=committed_bytes
            )
        except _ArtifactRejected as exc:
            reasons[exc.reason] += 1
            continue
        artifacts.append(
            CodexImageArtifact(
                path          = f"images/{name}",
                absolute_path = str(destination.resolve()),
                source        = source,
                original_path = original_path,
            )
        )

    return ArtifactCollectionResult(
        artifacts     = artifacts,
        dropped_count = sum(
            count for reason, count in reasons.items() if reason not in _SCAN_REASONS
        ),
        reasons        = dict(sorted(reasons.items())),
        scan_truncated = any(reason in _SCAN_REASONS for reason in reasons),
    )
