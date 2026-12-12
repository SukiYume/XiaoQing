"""Codex 插件的设置。"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.sdk.interfaces import PluginSettingsSnapshot
from core.shared.text import has_control_characters

DEFAULT_ARXIV_SUMMARY_LABEL = "astro-ph"
DEFAULT_ARXIV_SUMMARY_METHODOLOGY = "arxiv-summary-methodology.md"
LABEL_PATTERN = r"^[A-Za-z0-9_-]{1,32}$"
MAX_INT64 = 2**63 - 1
SANDBOX_VALUES = frozenset({"read-only", "workspace-write", "danger-full-access"})
APPROVAL_POLICY_VALUES = frozenset({"untrusted", "on-failure", "on-request", "never"})


@dataclass(frozen=True)
class CodexPluginConfig:
    codex_bin                : str
    travel_model             : str
    default_cwd              : str
    allowed_cwd_roots        : tuple[str, ...]
    max_parallel_jobs        : int
    per_session_queue_limit  : int
    max_prompt_chars         : int
    spawn_timeout_seconds    : int
    job_timeout_seconds      : int
    max_stdout_bytes         : int
    max_stderr_bytes         : int
    max_json_line_bytes      : int
    max_final_output_bytes   : int
    max_delivery_text_chars  : int
    artifact_scan_max_entries: int
    artifact_scan_max_depth  : int
    max_image_artifacts      : int
    max_image_bytes          : int
    max_image_total_bytes    : int
    max_image_pixels         : int
    max_image_frames         : int
    max_delivery_images      : int
    sandbox                  : str
    approval_policy          : str
    skip_git_repo_check      : bool
    protected_sessions       : tuple[str, ...]
    arxiv_summary_label      : str
    arxiv_summary_cwd        : str
    arxiv_summary_methodology: str
    session_ttl_days         : int
    artifact_retention_days  : int
    emergency_disk_bytes     : int
    emergency_queue_limit    : int


def _text(raw: Mapping[str, Any], key: str, default: str, maximum: int = 32_768) -> str:
    """字符串设置，没写或留空时用默认值。"""

    value = raw.get(key, default)
    if not isinstance(value, str) or len(value) > maximum or has_control_characters(value):
        raise ValueError(f"plugins.codex.{key} 应是不超过 {maximum} 字符的普通文本")
    return value.strip() or default


def _texts(raw: Mapping[str, Any], key: str) -> tuple[str, ...]:
    values = raw.get(key, ())
    if isinstance(values, str) or not isinstance(values, Sequence):
        raise ValueError(f"plugins.codex.{key} 应是文本列表")
    return tuple(dict.fromkeys(_text({key: value}, key, "") for value in values))


def _integer(raw: Mapping[str, Any], key: str, default: int, minimum: int, maximum: int) -> int:
    value = raw.get(key, default)
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"plugins.codex.{key} 应是 {minimum}～{maximum} 的整数")
    return value


def _choice(raw: Mapping[str, Any], key: str, default: str, choices: frozenset[str]) -> str:
    value = raw.get(key, default)
    if value not in choices:
        raise ValueError(f"plugins.codex.{key} 应是 {'、'.join(sorted(choices))} 之一")
    return str(value)


def load_plugin_config(settings: PluginSettingsSnapshot, *, data_dir: Path) -> CodexPluginConfig:
    """读取设置。写错的字段抛出 ``ValueError`` 并写明字段名，插件不会带着默认的权限设置运行。"""

    raw           = {**settings.plugin_config("codex"), **settings.plugin_secrets("codex")}
    default_cwd   = _text(raw, "default_cwd", str((data_dir / "workspaces").resolve()))
    skip_git      = raw.get("skip_git_repo_check", True)
    arxiv_summary = raw.get("arxiv_summary", {})
    if type(skip_git) is not bool:
        raise ValueError("plugins.codex.skip_git_repo_check 应是 true 或 false")
    if not isinstance(arxiv_summary, Mapping):
        raise ValueError("plugins.codex.arxiv_summary 应是对象")
    arxiv_label = _text(arxiv_summary, "label", DEFAULT_ARXIV_SUMMARY_LABEL)
    protected   = {arxiv_label, *_texts(raw, "protected_sessions")}
    if invalid := [label for label in protected if not re.fullmatch(LABEL_PATTERN, label)]:
        raise ValueError(f"plugins.codex 的会话名不合法：{'、'.join(invalid)}")
    per_session_queue_limit = _integer(raw, "per_session_queue_limit", 10, 1, 1_000)
    emergency_queue_limit   = max(
        per_session_queue_limit, _integer(raw, "emergency_queue_limit", 1_000, 10, 10_000)
    )
    max_image_bytes       = _integer(raw, "max_image_bytes", 20 * 1024**2, 64 * 1024, 100 * 1024**2)
    max_image_total_bytes = max(
        max_image_bytes,
        _integer(raw, "max_image_total_bytes", 100 * 1024**2, 64 * 1024, 512 * 1024**2),
    )

    return CodexPluginConfig(
        codex_bin=_text(raw, "codex_bin", "codex"),
        travel_model=_text(raw, "travel_model", "", 128),
        default_cwd=default_cwd,
        allowed_cwd_roots=_texts(raw, "allowed_cwd_roots") or (default_cwd,),
        max_parallel_jobs=_integer(raw, "max_parallel_jobs", 2, 1, 64),
        per_session_queue_limit=per_session_queue_limit,
        max_prompt_chars=_integer(raw, "max_prompt_chars", 200_000, 1_000, 1_000_000),
        spawn_timeout_seconds=_integer(raw, "spawn_timeout_seconds", 30, 1, 120),
        job_timeout_seconds=_integer(raw, "job_timeout_seconds", 3_600, 30, 604_800),
        max_stdout_bytes=_integer(raw, "max_stdout_bytes", 16 * 1024**2, 64 * 1024, 128 * 1024**2),
        max_stderr_bytes=_integer(raw, "max_stderr_bytes", 4 * 1024**2, 64 * 1024, 64 * 1024**2),
        max_json_line_bytes=_integer(raw, "max_json_line_bytes", 1024**2, 16 * 1024, 8 * 1024**2),
        max_final_output_bytes=_integer(
            raw, "max_final_output_bytes", 8 * 1024**2, 64 * 1024, 64 * 1024**2
        ),
        max_delivery_text_chars=_integer(raw, "max_delivery_text_chars", 60_000, 2_000, 200_000),
        artifact_scan_max_entries=_integer(raw, "artifact_scan_max_entries", 5_000, 10, 20_000),
        artifact_scan_max_depth=_integer(raw, "artifact_scan_max_depth", 8, 1, 16),
        max_image_artifacts=_integer(raw, "max_image_artifacts", 20, 1, 100),
        max_image_bytes=max_image_bytes,
        max_image_total_bytes=max_image_total_bytes,
        max_image_pixels=_integer(raw, "max_image_pixels", 40_000_000, 1_024, 100_000_000),
        max_image_frames=_integer(raw, "max_image_frames", 120, 1, 500),
        max_delivery_images=_integer(raw, "max_delivery_images", 10, 1, 20),
        sandbox=_choice(raw, "sandbox", "workspace-write", SANDBOX_VALUES),
        approval_policy=_choice(raw, "approval_policy", "never", APPROVAL_POLICY_VALUES),
        skip_git_repo_check=skip_git,
        protected_sessions=tuple(sorted(protected)),
        arxiv_summary_label=arxiv_label,
        arxiv_summary_cwd=_text(arxiv_summary, "cwd", default_cwd),
        arxiv_summary_methodology=_text(
            arxiv_summary, "methodology", DEFAULT_ARXIV_SUMMARY_METHODOLOGY, 1_024
        ),
        session_ttl_days        = _integer(raw, "session_ttl_days", 90, 0, 3_650),
        artifact_retention_days = _integer(raw, "artifact_retention_days", 30, 0, 3_650),
        emergency_disk_bytes    = _integer(
            raw, "emergency_disk_bytes", 10 * 1024**3, 64 * 1024**2, 1024**4
        ),
        emergency_queue_limit=emergency_queue_limit,
    )
