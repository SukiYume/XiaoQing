"""挑出每轮摆给她的可发素材，解析模型的单个出站媒体意图，并将其绑定到已授权的真实媒体。

解析只选择第一条有效意图，其余标记必须从可见文本中清除；候选匹配只能依据稳定 ID
或描述，不能把无依据数字解释为列表下标。图片路径在收集和生成消息 part 两个边界都要
重新证明位于插件 data 目录内，媒体注册表只补充元数据，不授予路径权限。
"""

from __future__ import annotations

import logging
import random
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from core.shared.log import LogEvent

from ..context_builder import lexical_overlap, lexical_tokens
from ..llm.media_evidence import media_summary_label
from ..media_registry import MediaRegistryStore, resolve_registered_media_items
from .emoji_library import EmojiLibraryEntry, load_emoji_library, resolve_emoji_file_path
from .markers import build_marker, split_visible_text
from .models import SUPPORTED_IMAGE_SUFFIXES
from .sticker_catalog import BuiltinEntry, load_builtin_catalog
from .stickers import supports_builtin

log = logging.getLogger(__name__)

MediaMarkerKind = Literal["emoji", "builtin_sticker", "image"]
T               = TypeVar("T")

# 提示词要求描述不超过 OUTBOUND_HINT_MAX_CHARS 字，候选名也按这个长度生成；解析端放宽到
# _OUTBOUND_HINT_PARSE_CHARS，模型照抄候选说明时仍能按描述匹配，不至于整条标记被丢弃。
# “想发”后面多打的一个“表”字（“想发表表情”）照样认。
OUTBOUND_HINT_MAX_CHARS    = 12
_OUTBOUND_HINT_PARSE_CHARS = 40
_OUTBOUND_MARKER_RE        = re.compile(
    rf"\[想发表?(表情|内置表情|图片)[:：]([^\]\n]{{1,{_OUTBOUND_HINT_PARSE_CHARS}}})\]"
)
_OUTBOUND_MARKER_RESIDUE_RE = re.compile(r"\[想发[^\]\n]*(?:\]|$)")
_RENDERED_OUTBOUND_MARKER_RE = re.compile(r"\[(表情包|内置表情|图片)[:：]([^\]\n]{1,80})\]")
_TOKEN_PATTERN = r"[\u4e00-\u9fff]{1,4}|[a-z0-9_]+"
_MARKER_KIND_BY_LABEL: dict[str, MediaMarkerKind] = {
    "表情"  : "emoji",
    "表情包" : "emoji",
    "内置表情": "builtin_sticker",
    "图片"  : "image",
}


@dataclass(frozen=True)
class ParsedMarker:
    kind    : MediaMarkerKind
    hint    : str
    raw_span: tuple[int, int]


@dataclass(frozen=True)
class ImageLibraryEntry:
    media_key  : str
    media_hash : str
    file_path  : Path
    description: str
    marker     : str


@dataclass(frozen=True)
class ResolvedMarker:
    kind  : MediaMarkerKind
    entry : EmojiLibraryEntry | BuiltinEntry | ImageLibraryEntry
    marker: str


def parse_marker(text: str) -> ParsedMarker | None:
    """解析第一条当前 marker；渲染格式只作为模型偏差的安全归一化入口。"""

    match           = _OUTBOUND_MARKER_RE.search(text)
    rendered_format = match is None
    if match is None:
        # 模型偶尔会直接输出渲染格式；识别后仍走同一候选授权流程，不能把内部标记
        # 当普通文字泄露，也不能仅凭这段文本直接发送媒体。
        match = _RENDERED_OUTBOUND_MARKER_RE.search(text)
        if match is None:
            return None
    hint = match.group(2).strip()
    if rendered_format:
        hint = media_summary_label(hint)
    if not hint:
        return None
    return ParsedMarker(
        kind=_MARKER_KIND_BY_LABEL[match.group(1)], hint=hint, raw_span=match.span()
    )


def _clean_stripped_text(text: str) -> str:
    cleaned = re.sub(r"[ \t]{2,}", " ", text)
    cleaned = re.sub(r" *\n *", "\n", cleaned)
    return cleaned.strip()


def strip_marker(text: str, span: tuple[int, int]) -> str:
    start, end = span
    return _clean_stripped_text(text[:start] + text[end:])


def strip_outbound_marker_residue(text: str) -> str:
    cleaned = _OUTBOUND_MARKER_RESIDUE_RE.sub("", text)
    cleaned = _RENDERED_OUTBOUND_MARKER_RE.sub("", cleaned)
    return _clean_stripped_text(cleaned)


def tokenize_media_text(value: str) -> list[str]:
    tokens             = re.findall(_TOKEN_PATTERN, value.lower())
    ordered: list[str] = []
    for token in tokens:
        if len(token) <= 1 and not re.search(r"[\u4e00-\u9fff]", token):
            continue
        if token not in ordered:
            ordered.append(token)
    return ordered


def find_candidate_by_hint(
    candidates: Sequence[T],
    hint: str,
    *,
    key_fn: Callable[[T], Sequence[Any]],
    strict: bool = False,
) -> T | None:
    lowered_hint = hint.lower()
    # 候选写成“名字（说明）”：连括号一起抄进来时，括号前的名字对上的那一张优先。
    named = re.split("[（(]", lowered_hint, maxsplit=1)[0].strip()
    for entry in candidates:
        keys = [str(value or "").strip() for value in key_fn(entry)]
        if any(key.lower() in (lowered_hint, named) for key in keys if key):
            return entry

    compact_hint                 = re.sub(r"\s+", "", lowered_hint)
    hint_tokens                  = tokenize_media_text(hint)
    best: tuple[float, T] | None = None
    for entry in candidates:
        for key in key_fn(entry):
            candidate_text = re.sub(r"\s+", "", str(key or "").strip().lower())
            if not candidate_text:
                continue
            if compact_hint == candidate_text or compact_hint in candidate_text:
                return entry
            score = 0.0
            for token in hint_tokens:
                if token in candidate_text:
                    score += 1.0
            if score > 0 and (best is None or score > best[0]):
                best = (score, entry)
    if best is not None:
        return best[1]
    if strict:
        return None
    return _best_character_overlap(candidates, compact_hint, key_fn=key_fn)


# 描述里不承载画面含义的字，不参与逐字匹配。
_HINT_FILLER_CHARS = frozenset("的了着一个张只是在把那这些们和很有点就也都发来去给")


def _best_character_overlap(
    candidates: Sequence[T], compact_hint: str, *, key_fn: Callable[[T], Sequence[Any]]
) -> T | None:
    """词块对不上时按实义字重合挑选，“瘫着的猫”能找到画着猫的素材，“笑脸”能找到微笑。

    至少一半实义字出现在同一素材的描述里才算命中，避免靠一个常见字乱发。
    """
    hint_chars = {
        char for char in compact_hint if "一" <= char <= "鿿" and char not in _HINT_FILLER_CHARS
    }
    if not hint_chars:
        return None
    needed                     = max(1, (len(hint_chars) + 1) // 2)
    best: tuple[int, T] | None = None
    for entry in candidates:
        text = "".join(str(key or "") for key in key_fn(entry))
        hits = sum(1 for char in hint_chars if char in text)
        if hits >= needed and (best is None or hits > best[0]):
            best = (hits, entry)
    return best[1] if best is not None else None


def _resolve_authorized_image_path(data_root: Path, raw_path: str | Path) -> Path | None:
    """解析真实图片文件，并拒绝 data 根外路径、目录和非图片后缀。"""

    try:
        root      = data_root.resolve()
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(root)
        if not resolved.is_file() or resolved.suffix.lower() not in SUPPORTED_IMAGE_SUFFIXES:
            return None
        return resolved
    except (OSError, RuntimeError, ValueError):
        return None


def _iter_image_library_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    files = {
        resolved
        for path in root.rglob("*")
        if (resolved := _resolve_authorized_image_path(root, path)) is not None
    }
    return sorted(files)


def _entry_from_media_ref(media_ref: Mapping[str, Any], *, file_path: Path) -> ImageLibraryEntry:
    description = media_ref.get("description") or file_path.stem.replace("_", " ")
    return ImageLibraryEntry(
        media_key   = media_ref.get("media_key", ""),
        media_hash  = media_ref.get("media_hash", ""),
        file_path   = file_path,
        description = description,
        marker      = media_ref.get("marker") or build_marker("image", description, ()),
    )


def _collect_library_image_entries(
    context, *, media_store: MediaRegistryStore | None
) -> list[ImageLibraryEntry]:
    library_dir                      = (Path(context.data_dir) / "media" / "reply_images").resolve()
    entries: list[ImageLibraryEntry] = []
    for file_path in _iter_image_library_files(library_dir):
        media_ref = {
            "kind"       : "image",
            "file_path"  : str(file_path),
            "description": file_path.stem.replace("_", " "),
        }
        resolved = resolve_registered_media_items([media_ref], store=media_store)[0]
        entries.append(_entry_from_media_ref(resolved, file_path=file_path))
    return entries


def _collect_history_image_entries(
    history: Sequence[Any], *, data_root: Path, media_store: MediaRegistryStore | None
) -> list[ImageLibraryEntry]:
    """最近发过的图，新的在前。"""

    entries: list[ImageLibraryEntry] = []
    for message in reversed(history):
        if message.role != "assistant":
            continue
        for part in message.parts:
            if part["kind"] != "image":
                continue
            resolved = resolve_registered_media_items([part], store=media_store)[0]
            file_path = resolved.get("file_path")
            path      = _resolve_authorized_image_path(data_root, file_path) if file_path else None
            if path is not None:
                entries.append(_entry_from_media_ref(resolved, file_path=path))
    return entries


def _emoji_name(entry: EmojiLibraryEntry) -> str:
    """这张表情在候选里的名字，可以照抄进出站标记：起过名的用名字，否则用图上的字，再否则用画面描述的第一小句。"""

    clean_desc, visible_text = split_visible_text(entry.description)
    name = entry.label or visible_text or re.split(r"[，,。；;：:]", clean_desc)[0]
    return name[:OUTBOUND_HINT_MAX_CHARS].strip()


async def _find_entry(
    kind: MediaMarkerKind,
    hint: str,
    *,
    strict: bool,
    context,
    runtime,
    chat_id: str,
    history: Sequence[Any],
    media_store: MediaRegistryStore | None,
) -> EmojiLibraryEntry | BuiltinEntry | ImageLibraryEntry | None:
    """在指定类别的素材库里按描述找一条素材。"""

    if kind == "emoji":
        # 名字一字不差的排最前，其余最久没发过的在前：同样对得上的几张轮着发。
        emoji_entries = sorted(
            await load_emoji_library(context, runtime, chat_id=chat_id),
            key=lambda item: (_emoji_name(item) != hint, item.last_used_ts),
        )
        return find_candidate_by_hint(
            emoji_entries,
            hint,
            key_fn=lambda item: (
                _emoji_name(item),
                item.marker,
                item.description,
                item.media_hash,
                *item.emotion_tags,
            ),
            strict=strict,
        )
    if kind == "builtin_sticker":
        if not supports_builtin(context):
            return None
        builtin_entries = await load_builtin_catalog(context)
        return find_candidate_by_hint(
            builtin_entries,
            hint,
            key_fn = lambda item: (item.marker, item.label, item.face_id, *item.aliases),
            strict = strict,
        )
    # 素材库里的图在前，聊天里发过的图在后；同一张图只留先出现的。
    candidates = [
        *_collect_library_image_entries(context, media_store=media_store),
        *_collect_history_image_entries(
            history, data_root=Path(context.data_dir), media_store=media_store
        ),
    ]
    unique: dict[str, ImageLibraryEntry] = {}
    for entry in candidates:
        unique.setdefault(
            entry.media_key or entry.media_hash or str(entry.file_path).casefold(), entry
        )
    return find_candidate_by_hint(
        list(unique.values()),
        hint,
        key_fn=lambda item: (item.marker, item.description, item.media_key, item.media_hash),
    )


async def resolve_marker(
    parsed: ParsedMarker,
    *,
    context,
    runtime,
    chat_id: str,
    history: Sequence[Any]                 = (),
    media_store: MediaRegistryStore | None = None,
) -> ResolvedMarker | None:
    # 模型常把“捂脸”“吃瓜”写成表情包、把群里的表情包写成内置表情：先按名字或词块在本类
    # 和另一类素材库里各找一遍，都没有才回本类按逐字重合找。跨类不用逐字重合，避免“不存在”
    # 靠一个“不”字配上“不开心”。
    if parsed.kind == "emoji":
        attempts: list[tuple[MediaMarkerKind, bool]] = [
            ("emoji", True),
            ("builtin_sticker", True),
            ("emoji", False),
        ]
    elif parsed.kind == "builtin_sticker":
        attempts = [("builtin_sticker", True), ("emoji", True), ("builtin_sticker", False)]
    else:
        attempts = [("image", False)]
    for kind, strict in attempts:
        entry = await _find_entry(
            kind,
            parsed.hint,
            strict      = strict,
            context     = context,
            runtime     = runtime,
            chat_id     = chat_id,
            history     = history,
            media_store = media_store,
        )
        if entry is not None:
            return ResolvedMarker(kind=kind, entry=entry, marker=entry.marker)
    return None


async def resolve_outbound_marker(
    text: str,
    *,
    offered: bool,
    context,
    runtime,
    chat_id: str,
    history: Sequence[Any],
    media_store: MediaRegistryStore | None,
) -> tuple[str, ResolvedMarker | None]:
    """她写在一段话里的出站标记：这一轮给了可发素材（``offered``）就对上真实素材，没给就只去掉。

    返回去掉了标记的文字和对上的素材（没写、没给或对不上时为 None）。聊天回复和办事回复共用。
    """

    parsed                          = parse_marker(text) if offered else None
    resolved: ResolvedMarker | None = None
    if parsed is not None:
        try:
            resolved = await resolve_marker(
                parsed,
                context     = context,
                runtime     = runtime,
                history     = history,
                chat_id     = chat_id,
                media_store = media_store,
            )
        except Exception as exc:
            log.warning(LogEvent("reply.marker.miss", chat_id=chat_id, error=exc))
    log.info(
        LogEvent(
            "reply.media",
            chat_id  = chat_id,
            offered  = offered,
            kind     = parsed.kind if parsed else "none",
            resolved = resolved is not None,
        )
    )
    cleaned = strip_outbound_marker_residue(strip_marker(text, parsed.raw_span) if parsed else text)
    return cleaned, resolved


def marker_media_part(context, resolved: ResolvedMarker) -> dict[str, Any] | None:
    entry = resolved.entry
    if isinstance(entry, EmojiLibraryEntry):
        return {
            "kind"        : "emoji",
            "media_hash"  : entry.media_hash,
            "marker"      : resolved.marker,
            "description" : entry.description,
            "emotion_tags": list(entry.emotion_tags),
            "file_path"   : str(resolve_emoji_file_path(context, entry.file_path)),
        }
    if isinstance(entry, BuiltinEntry):
        return {
            "kind"   : "builtin_sticker",
            "face_id": entry.face_id,
            "marker" : resolved.marker,
            "label"  : entry.label,
            "aliases": list(entry.aliases),
        }
    file_path = _resolve_authorized_image_path(Path(context.data_dir), entry.file_path)
    if file_path is None:
        return None
    return {
        "kind"       : "image",
        "media_key"  : entry.media_key,
        "media_hash" : entry.media_hash,
        "marker"     : resolved.marker,
        "description": entry.description,
        "file_path"  : str(file_path),
    }


# 每轮摆给她的表情包候选条数。
_MAX_CANDIDATES = 8
# 内置目录里常用、含义明确的内置表情；模型照这些名字写描述才能稳定命中。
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


def _emoji_cues(entry: EmojiLibraryEntry) -> str:
    """看得出这张表情什么时候发的字：名字、图上的字、情绪和用法。

    画面描述不算：里面多是颜色、构图这类字，和对话重合说明不了贴不贴合。
    """

    visible_text = split_visible_text(entry.description)[1]
    return " ".join((entry.label, visible_text, *entry.emotion_tags, entry.usage))


async def build_media_candidates_block(context, runtime, *, chat_id: str, nearby: str) -> str:
    """列出这一轮可发的表情包和常用内置表情，让出站描述能对上真实素材。

    表情包按和眼前这几句话（``nearby``）字面上的贴近程度挑：名字、图上的字、情绪和用法与对话重合多的
    在前，同样贴近时最久没发过的在前，再随机轮换；每种情绪只留排最前的一张，最多 ``_MAX_CANDIDATES`` 张。
    每张写成“名字（情绪；什么时候发）”。
    """

    try:
        entries = await load_emoji_library(context, runtime, chat_id=chat_id)
    except Exception as exc:
        log.warning(LogEvent("media.library.load_failed", chat_id=chat_id, error=exc))
        entries = []
    query  = lexical_tokens(nearby)
    ranked = sorted(
        entries,
        key=lambda entry: (
            -lexical_overlap(query, _emoji_cues(entry)),
            entry.last_used_ts,
            random.random(),
        ),
    )
    by_emotion: dict[str, EmojiLibraryEntry] = {}
    for entry in ranked:
        by_emotion.setdefault(entry.emotion_tags[0] if entry.emotion_tags else "", entry)
    labels = []
    for entry in list(by_emotion.values())[:_MAX_CANDIDATES]:
        note = "；".join(part for part in ("，".join(entry.emotion_tags[:2]), entry.usage) if part)
        labels.append(f"{_emoji_name(entry)}（{note}）" if note else _emoji_name(entry))
    lines = ["可发素材（想发时把括号前的名字照抄进描述，括号里是说明；没有合适的就不发）："]
    if labels:
        lines.append("- 表情包：" + " | ".join(labels))
    if supports_builtin(context):
        lines.append("- 内置表情：" + "、".join(COMMON_BUILTIN_STICKER_LABELS))
    return "\n".join(lines) if len(lines) > 1 else ""
