"""内置表情：把收到的内置表情段写成可读的名字，给出通道目录里能发的常用几个。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from core.sdk.plugin_base import load_json

# 常用、含义明确的内置表情，通道目录里有的才摆给她。
COMMON_BUILTIN_STICKER_LABELS = (
    "微笑",
    "呲牙",
    "偷笑",
    "憨笑",
    "捂脸",
    "笑哭",
    "斜眼笑",
    "doge",
    "吃瓜",
    "流汗",
    "疑问",
    "裂开",
    "委屈",
    "大哭",
    "害羞",
    "抱拳",
    "赞",
    "鼓掌",
    "比心",
    "摸鱼",
)

_FACE_TEXT_KEYS = (
    "text",
    "name",
    "summary",
    "desc",
    "description",
    "wording",
    "displayText",
    "content",
    "faceText",
    "emojiText",
    "label",
    "title",
)

_GENERIC_FACE_LABELS = frozenset({"face", "emoji", "表情", "系统表情"})


def _strip_wrapping_brackets(text: str) -> str:
    pairs   = (("[", "]"), ("【", "】"), ("(", ")"), ("（", "）"))
    cleaned = text.strip()
    while cleaned:
        stripped = cleaned
        for left, right in pairs:
            if (
                cleaned.startswith(left)
                and cleaned.endswith(right)
                and len(cleaned) > len(left) + len(right)
            ):
                stripped = cleaned[len(left) : -len(right)].strip()
                break
        if stripped == cleaned:
            return cleaned
        cleaned = stripped
    return ""


def _clean_face_text(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    text = _strip_wrapping_brackets(text)
    if not text:
        return ""
    if text.lower() in _GENERIC_FACE_LABELS:
        return ""
    text = re.sub(r"\s+", " ", text)
    if text.startswith(("http://", "https://")):
        return ""
    return text[:32]


def _extract_label_from_raw(raw: Any) -> str:
    if isinstance(raw, str):
        return _clean_face_text(raw)
    if isinstance(raw, dict):
        for key in _FACE_TEXT_KEYS:
            label = _clean_face_text(raw.get(key))
            if label:
                return label
        for value in raw.values():
            label = _extract_label_from_raw(value)
            if label:
                return label
        return ""
    if isinstance(raw, list):
        for item in raw:
            label = _extract_label_from_raw(item)
            if label:
                return label
    return ""


def describe_face_segment(segment: dict[str, Any]) -> str:
    data = segment.get("data", {}) or {}

    for key in _FACE_TEXT_KEYS:
        label = _clean_face_text(data.get(key))
        if label:
            break
    else:
        label = _extract_label_from_raw(data.get("raw"))

    face_id = str(data.get("id", "") or "").strip()
    if not label and face_id:
        label = f"id={face_id}"
    if not label:
        label = "系统表情"

    chain_count = data.get("chainCount")
    try:
        chain_count_value = int(chain_count or 0)
    except (TypeError, ValueError):
        chain_count_value = 0
    if chain_count_value > 1:
        label = f"{label}，连发{chain_count_value}次"

    return label


@dataclass(frozen=True)
class BuiltinEntry:
    face_id: str
    label  : str


def load_common_stickers(context: Any) -> tuple[BuiltinEntry, ...]:
    """这个通道能发的常用内置表情；通道不支持内置表情时为空。"""

    media = context.capabilities.channel_media
    if media is None or not media.builtin_stickers:
        return ()
    catalog : dict[str, Any] = load_json(media.sticker_catalog, default={"entries": {}})
    face_ids: dict[str, str] = {}
    for face_id, names in catalog["entries"].items():
        # 目录里一个表情写一个名字，或几个名字的列表（第一个是正名）；同名时用排在前面的编号。
        face_ids.setdefault(names if isinstance(names, str) else names[0], face_id)
    return tuple(
        BuiltinEntry(face_ids[label], label)
        for label in COMMON_BUILTIN_STICKER_LABELS
        if label in face_ids
    )
