"""合并通道内置表情名称与运行时观察记录。

内置 JSON 是只读基线，用户目录只持久化使用次数、时间或新增别名，不能把整份内置
清单复制到 data 目录。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.sdk.address import channel_name
from core.sdk.plugin_base import load_json, write_json
from core.shared.atomic_store import keyed_path_lock
from core.shared.lifecycle import to_thread_owned

from .stickers import clean_face_text


@dataclass(frozen=True)
class BuiltinEntry:
    face_id     : str
    label       : str
    aliases     : tuple[str, ...]
    usage_count : int
    last_used_ts: float
    marker      : str


def _catalog_path(context) -> Path:
    return (Path(context.data_dir) / "media" / f"stickers.{channel_name()}.json").resolve()


def _load_payload(context) -> dict[str, Any]:
    return load_json(_catalog_path(context), default={"entries": {}})


def _save_payload(context, payload: dict[str, Any]) -> None:
    path = _catalog_path(context)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, payload)


def _placeholder_label(face_id: str) -> str:
    return f"系统表情#{face_id}"


def _normalize_labels(
    values: str | list[str], *, face_id: str = "", allow_placeholder: bool = False
) -> tuple[str, ...]:
    labels: list[str] = []
    for item in [values] if isinstance(values, str) else values:
        label = clean_face_text(item)
        if not label:
            continue
        if label.startswith("id=") or label == "系统表情":
            if not allow_placeholder:
                continue
            label = _placeholder_label(label[3:] if label.startswith("id=") else face_id)
        if label not in labels:
            labels.append(label)
    return tuple(labels)


def _load_bundled_labels(context) -> dict[str, tuple[str, ...]]:
    media = context.capabilities.channel_media
    path  = getattr(media, "sticker_catalog", None)
    if path is None:
        return {}
    raw_entries: dict[str, Any] = load_json(path, default={"entries": {}})["entries"]
    labels = {face_id: _normalize_labels(raw) for face_id, raw in raw_entries.items()}
    return {face_id: names for face_id, names in labels.items() if names}


def _merged_face_record(
    current: dict[str, Any] | None, labels: tuple[str, ...], *, used: bool
) -> dict[str, Any]:
    """把名字并进 face_id 的记录；used 为真时使用次数加一、使用时间设为现在。"""

    current = current or {"labels": [], "usage_count": 0, "last_used_ts": 0.0}
    merged  = list(current["labels"])
    merged += [label for label in labels if label not in merged]
    return {
        "labels"      : merged,
        "usage_count" : current["usage_count"] + used,
        "last_used_ts": time.time() if used else current["last_used_ts"],
    }


def record_face_observation(context, *, face_id: Any, label: str) -> None:
    face_id = str(face_id or "").strip()
    labels = _normalize_labels(label, face_id=face_id, allow_placeholder=True)
    if not face_id or not labels:
        return
    with keyed_path_lock(_catalog_path(context)):
        payload = _load_payload(context)
        entries = payload["entries"]
        record = _merged_face_record(entries.get(face_id), labels, used=False)
        if record != entries.get(face_id):
            entries[face_id] = record
            _save_payload(context, payload)


def mark_sticker_used_by_id(context, face_id: Any, *, label: str = "") -> None:
    face_id = str(face_id or "").strip()
    if not face_id:
        return
    labels = _normalize_labels(label, face_id=face_id, allow_placeholder=True)
    with keyed_path_lock(_catalog_path(context)):
        payload = _load_payload(context)
        entries = payload["entries"]
        entries[face_id] = _merged_face_record(entries.get(face_id), labels, used=True)
        _save_payload(context, payload)


async def load_builtin_catalog(context) -> list[BuiltinEntry]:
    return await to_thread_owned(_load_builtin_catalog, context)


def _load_builtin_catalog(context) -> list[BuiltinEntry]:
    """内置名称在前、观察到的别名在后；同时清掉用户目录里和内置基线没有区别的记录。"""

    with keyed_path_lock(_catalog_path(context)):
        payload  = _load_payload(context)
        observed = payload["entries"]
        bundled  = _load_bundled_labels(context)

        results  : list[BuiltinEntry]        = []
        persisted: dict[str, dict[str, Any]] = {}
        for face_id in dict.fromkeys([*bundled, *observed]):
            record = observed.get(face_id)
            labels = list(bundled.get(face_id, ()))
            if record is not None:
                names = _normalize_labels(record["labels"], face_id=face_id, allow_placeholder=True)
                labels += [name for name in names if name not in labels]
            labels = labels or [_placeholder_label(face_id)]
            entry  = BuiltinEntry(
                face_id      = face_id,
                label        = labels[0],
                aliases      = tuple(labels),
                usage_count  = record["usage_count"] if record is not None else 0,
                last_used_ts = record["last_used_ts"] if record is not None else 0.0,
                marker       = f"[内置表情：{labels[0]}]",
            )
            results.append(entry)
            if record is not None and (
                face_id not in bundled
                or entry.usage_count > 0
                or entry.last_used_ts > 0
                or any(label not in bundled[face_id] for label in labels)
            ):
                persisted[face_id] = {
                    "labels"      : labels,
                    "usage_count" : entry.usage_count,
                    "last_used_ts": entry.last_used_ts,
                }

        if persisted != observed:
            payload["entries"] = persisted
            _save_payload(context, payload)
        results.sort(key=lambda item: (item.usage_count, item.last_used_ts, item.face_id))
        return results
