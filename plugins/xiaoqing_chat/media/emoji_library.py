"""持久化按隐私范围隔离的表情库，并修复其派生元数据。

收到的表情只复制到插件数据目录，自动收集项只对来源会话可见；从 xiaoqing_life 导入的
梗图（``life:<sha256>``）已过安全判定，全局可见。索引路径均视为
不可信，任何文件系统变更前都要验证其位于表情库目录内。
"""

from __future__ import annotations

import hashlib
import shutil
import threading
import time
from collections import OrderedDict
from contextlib import suppress
from copy import deepcopy
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from core.sdk.plugin_base import load_json, write_json
from core.shared.atomic_store import atomic_write_bytes, keyed_path_lock
from core.shared.image_validation import ImageValidationError, validate_image_path

from .loading import image_validation_limits, run_media_blocking
from .markers import is_generic_media_label, looks_like_structured_media_text
from .models import SUPPORTED_IMAGE_SUFFIXES
from .rendering import render_local_media_file

if TYPE_CHECKING:
    from ..config.config import MediaConfig
    from ..runtime_state import ChatRuntime
    from .models import RenderedMedia

_EXTERNAL_SOURCE_PREFIX = "life:"
_LIBRARY_CACHE_MAX_ENTRIES = 32
_LIBRARY_CACHE: OrderedDict[str, tuple[tuple[int, int], list[EmojiLibraryEntry]]] = OrderedDict()
_LIBRARY_CACHE_LOCK = threading.RLock()


@dataclass(frozen=True)
class EmojiLibraryEntry:
    """单个有效表情库条目的不可变、提示词安全视图。"""

    media_hash     : str
    file_path      : str
    description    : str
    emotion_tags   : tuple[str, ...]
    marker         : str
    source_chat_ids: tuple[str, ...]
    visible_to_all : bool


@dataclass(frozen=True)
class _ScannedEmojiFile:
    file_path      : Path
    media_hash     : str
    existing_record: dict[str, Any] | None
    perceptual_hash: str
    file_identity  : tuple[int, int]


def _to_data_relative_path(context, path: Path) -> str:
    root   = Path(context.data_dir).resolve()
    target = path.resolve()
    try:
        return target.relative_to(root).as_posix()
    except ValueError:
        return target.as_posix()


def resolve_emoji_file_path(context, file_path: str) -> Path:
    """解析索引路径，但不因此授予访问权限。

    调用方在读取、移动或删除结果前，仍须用 :func:`_is_in_library` 确认它在表情库目录内。
    """

    path = Path(file_path)
    if path.is_absolute():
        return path
    return (Path(context.data_dir) / path).resolve()


def resolve_emoji_library_dir(context) -> Path:
    """返回表情库唯一使用且限定在数据根目录内的目录。"""

    return (Path(context.data_dir) / "media" / "library").resolve()


def _emoji_index_path(context) -> Path:
    return resolve_emoji_library_dir(context) / "index.json"


def _is_in_library(context, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(resolve_emoji_library_dir(context))
    except OSError:
        return False


def _library_signature(context) -> tuple[int, int] | None:
    library_dir = resolve_emoji_library_dir(context)
    index_path  = library_dir / "index.json"
    try:
        dir_mtime   = library_dir.stat().st_mtime_ns if library_dir.exists() else -1
        index_mtime = index_path.stat().st_mtime_ns if index_path.exists() else -1
    except OSError:
        return None
    return dir_mtime, index_mtime


def _get_library_cache(key: str, signature: tuple[int, int]) -> list[EmojiLibraryEntry] | None:
    with _LIBRARY_CACHE_LOCK:
        cached = _LIBRARY_CACHE.get(key)
        if cached is None:
            return None
        if cached[0] != signature:
            _LIBRARY_CACHE.pop(key, None)
            return None
        _LIBRARY_CACHE.move_to_end(key)
        return list(cached[1])


def _store_library_cache(
    key: str, signature: tuple[int, int], entries: list[EmojiLibraryEntry]
) -> None:
    with _LIBRARY_CACHE_LOCK:
        _LIBRARY_CACHE[key] = (signature, list(entries))
        _LIBRARY_CACHE.move_to_end(key)
        while len(_LIBRARY_CACHE) > _LIBRARY_CACHE_MAX_ENTRIES:
            _LIBRARY_CACHE.popitem(last=False)


def _load_index(context) -> dict[str, Any]:
    loaded: object = load_json(_emoji_index_path(context), default={"entries": {}})
    payload = loaded if isinstance(loaded, dict) else {"entries": {}}
    entries = payload.get("entries")
    if not isinstance(entries, dict):
        payload["entries"] = {}
    return payload


def _save_index(context, payload: dict[str, Any]) -> None:
    index_path = _emoji_index_path(context)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(index_path, payload)
    with _LIBRARY_CACHE_LOCK:
        _LIBRARY_CACHE.pop(str(index_path.parent), None)


def _save_index_if_changed(
    context, *, original_payload: dict[str, Any], payload: dict[str, Any]
) -> tuple[int, int] | None:
    # 分析可在锁外等待模型；提交只应用本次改动，保留同期收集和使用计数。
    with keyed_path_lock(_emoji_index_path(context)):
        latest  = _load_index(context)
        before  = original_payload["entries"]
        desired = payload["entries"]
        merged  = deepcopy(latest)
        entries = merged["entries"]
        for key in set(before) | set(desired):
            if before.get(key) == desired.get(key):
                continue
            if entries.get(key) != before.get(key):
                continue
            if key in desired:
                entries[key] = desired[key]
            else:
                entries.pop(key, None)
        if merged != latest:
            _save_index(context, merged)
        return _library_signature(context) if merged == payload else None


def _iter_library_files(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES
    )


def _hash_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _record_chat_ids(record: dict[str, Any]) -> list[str]:
    """索引行里这条表情对哪些会话可见（``source_chat_ids``）。"""
    return [str(item).strip() for item in record.get("source_chat_ids", []) if str(item).strip()]


def _record_tags(record: dict[str, Any]) -> tuple[str, ...]:
    return tuple(str(item) for item in record.get("emotion_tags", []) if str(item).strip())


def _source_from_record(record: dict[str, Any] | None) -> str:
    source = str((record or {}).get("source", "") or "auto").strip().lower()
    if source.startswith(_EXTERNAL_SOURCE_PREFIX) and _is_sha256(
        source[len(_EXTERNAL_SOURCE_PREFIX) :]
    ):
        return source
    return source if source in {"manual", "auto"} else "auto"


def _average_hash(path: Path) -> str:
    """从已经通过媒体边界的文件中提取感知特征。"""

    try:
        from PIL import Image, ImageOps
    except ImportError:
        return ""

    try:
        with Image.open(path) as image:
            pixels = ImageOps.exif_transpose(image).convert("L").resize((8, 8)).tobytes()
    except Exception:
        return ""

    average = sum(pixels) / len(pixels)
    bits    = "".join("1" if value >= average else "0" for value in pixels)
    return f"{int(bits, 2):016x}"


def _is_valid_library_image(path: Path, media: MediaConfig) -> bool:
    try:
        validate_image_path(path, limits=image_validation_limits(media))
    except (ImageValidationError, OSError):
        return False
    return True


def _file_identity(path: Path) -> tuple[int, int]:
    file_stat = path.stat()
    return file_stat.st_size, file_stat.st_mtime_ns


def _is_sha256(value: str) -> bool:
    return len(value) == 64 and all(char in "0123456789abcdef" for char in value.lower())


def _read_library_snapshot(
    context, media: MediaConfig
) -> tuple[dict[str, Any], dict[str, Any], list[_ScannedEmojiFile]]:
    """在有界工作线程中读取表情库快照并计算文件指纹。"""

    payload                                                = _load_index(context)
    original_payload                                       = deepcopy(payload)
    existing_entries                                       = payload["entries"]
    records_by_path: dict[str, tuple[str, dict[str, Any]]] = {}
    for record_key, raw_record in existing_entries.items():
        if not isinstance(raw_record, dict):
            continue
        raw_path = str(raw_record.get("file_path", "") or "").strip()
        if not raw_path:
            continue
        try:
            resolved = str(resolve_emoji_file_path(context, raw_path).resolve())
        except OSError:
            continue
        records_by_path[resolved] = record_key, raw_record

    scanned: list[_ScannedEmojiFile] = []
    for file_path in _iter_library_files(resolve_emoji_library_dir(context)):
        try:
            identity = _file_identity(file_path)
        except OSError:
            continue
        matched_key, matched_record = records_by_path.get(str(file_path.resolve()), ("", {}))
        unchanged = (
            _is_sha256(matched_key)
            and matched_record.get("media_hash") == matched_key
            and (matched_record.get("file_size"), matched_record.get("file_mtime_ns")) == identity
        )
        # 大小和修改时间都没变的文件上次已经完整校验过：使用计数更新引起的重扫不再逐张解码。
        if not unchanged and not _is_valid_library_image(file_path, media):
            continue
        media_hash      = matched_key if unchanged else _hash_file(file_path)
        existing        = existing_entries.get(media_hash)
        existing_record = existing if isinstance(existing, dict) else None
        perceptual_hash = str((existing_record or {}).get("perceptual_hash", "") or "").strip()
        scanned.append(
            _ScannedEmojiFile(
                file_path       = file_path,
                media_hash      = media_hash,
                existing_record = existing_record,
                perceptual_hash = perceptual_hash or _average_hash(file_path),
                file_identity   = identity,
            )
        )
    return payload, original_payload, scanned


def _hamming_distance(left: str, right: str) -> int:
    if not left or not right:
        return 65
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except ValueError:
        return 65


def _library_record(
    context,
    *,
    file_path: Path,
    media_hash: str,
    description: str,
    emotion_tags: tuple[str, ...],
    marker: str,
    existing: dict[str, Any] | None,
    source: str,
    perceptual_hash: str,
    file_identity: tuple[int, int] | None = None,
) -> dict[str, Any]:
    """整理成一行索引：换上新的描述和文件信息，可见范围、归属、使用和收集历史沿用 ``existing``。"""

    existing   = existing or {}
    visibility = str(existing.get("visibility", "") or "").strip().lower()
    if file_identity is None:
        try:
            file_identity = _file_identity(file_path)
        except OSError:
            file_identity = (-1, -1)
    return {
        "media_hash"        : media_hash,
        "file_path"         : _to_data_relative_path(context, file_path),
        "description"       : description,
        "emotion_tags"      : list(emotion_tags),
        "usage_count"       : int(existing.get("usage_count", 0) or 0),
        "last_used_ts"      : float(existing.get("last_used_ts", 0.0) or 0.0),
        "marker"            : marker,
        "source"            : source,
        "perceptual_hash"   : perceptual_hash or str(existing.get("perceptual_hash", "") or ""),
        "file_size"         : file_identity[0],
        "file_mtime_ns"     : file_identity[1],
        "first_collected_ts": float(existing.get("first_collected_ts", 0.0) or 0.0) or time.time(),
        "last_collected_ts" : float(existing.get("last_collected_ts", 0.0) or 0.0),
        "seen_count"        : int(existing.get("seen_count", 0) or 0),
        "source_chat_ids"   : _record_chat_ids(existing),
        "owner_id"          : str(existing.get("owner_id", "") or "").strip(),
        "visibility"        : visibility if visibility in {"chat", "global"} else "chat",
        "global_approved"   : existing.get("global_approved") is True,
    }


def _entry_from_record(record: dict[str, Any]) -> EmojiLibraryEntry:
    return EmojiLibraryEntry(
        media_hash      = record["media_hash"],
        file_path       = record["file_path"],
        description     = record["description"],
        emotion_tags    = tuple(record["emotion_tags"]),
        marker          = record["marker"],
        source_chat_ids = tuple(record["source_chat_ids"]),
        visible_to_all  = record["visibility"] == "global" and record["global_approved"],
    )


def _score_record(record: dict[str, Any]) -> tuple[float, float, float]:
    usage_count       = float(record.get("usage_count", 0) or 0.0)
    last_used_ts      = float(record.get("last_used_ts", 0.0) or 0.0)
    last_collected_ts = float(record.get("last_collected_ts", 0.0) or 0.0)
    seen_count        = float(record.get("seen_count", 0) or 0.0)
    return (usage_count * 3.0 + seen_count, last_used_ts, last_collected_ts)


def _remove_library_file(context, record: dict[str, Any]) -> bool:
    """删除库内文件；返回 False 表示文件仍在（被占用或路径不在库内），调用方应保留索引。"""

    file_path = resolve_emoji_file_path(context, str(record.get("file_path", "") or ""))
    if not _is_in_library(context, file_path):
        return False
    try:
        file_path.unlink(missing_ok=True)
    except OSError:
        # 自动清理是配额维护，单个文件正被占用时保留索引并在下轮重试。
        return False
    return True


def _library_file_for(
    context, *, existing: dict[str, Any] | None, record_key: str, suffix: str
) -> Path:
    """这条表情在库里的文件：已有条目的索引路径仍在库内时沿用，否则按内容哈希命名。"""

    raw_existing_path = str((existing or {}).get("file_path", "") or "").strip()
    if raw_existing_path:
        existing_path = resolve_emoji_file_path(context, raw_existing_path)
        if _is_in_library(context, existing_path):
            return existing_path
    suffix = suffix.lower()
    if suffix not in SUPPORTED_IMAGE_SUFFIXES:
        suffix = ".png"
    return resolve_emoji_library_dir(context) / f"{record_key}{suffix}"


def _copy_into_library(source_path: Path, target_path: Path) -> None:
    # ``samefile`` 在任一路径刚被删除时可能失败，此时按普通复制路径继续。
    with suppress(OSError):
        if target_path.exists() and source_path.samefile(target_path):
            return
    target_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source_path, target_path)


def _find_similar_entry(
    context,
    media: MediaConfig,
    entries: dict[str, Any],
    *,
    perceptual_hash: str,
    source_chat_id: str,
) -> tuple[str, dict[str, Any]] | None:
    """查找同一来源会话可见且感知相似的自动收集条目。

    相似度去重刻意不跨会话，防止一个会话获知另一会话提交了相同媒体。
    """

    if not perceptual_hash:
        return None

    for media_hash, raw_record in entries.items():
        if not isinstance(raw_record, dict):
            continue
        if _source_from_record(raw_record) != "auto":
            continue
        if source_chat_id and source_chat_id not in _record_chat_ids(raw_record):
            continue
        candidate_path = resolve_emoji_file_path(
            context, str(raw_record.get("file_path", "") or "")
        )
        if not _is_in_library(context, candidate_path):
            continue
        if not _is_valid_library_image(candidate_path, media):
            continue
        candidate_hash = str(raw_record.get("perceptual_hash", "") or "").strip()
        if not candidate_hash:
            candidate_hash                = _average_hash(candidate_path)
            raw_record["perceptual_hash"] = candidate_hash
        distance = _hamming_distance(perceptual_hash, candidate_hash)
        if distance <= media.emoji_auto_collect_similarity_threshold:
            return media_hash, raw_record
    return None


def _prune_auto_entries(
    context, media: MediaConfig, entries: dict[str, Any], *, keep_hash: str
) -> None:
    """执行自动条目容量限制，刚收的 ``keep_hash`` 留着。

    只有索引路径通过与显式删除相同的目录包含检查后，才会同时删除索引行和文件。
    """

    auto_entries = [
        (media_hash, record)
        for media_hash, record in entries.items()
        if isinstance(record, dict) and _source_from_record(record) == "auto"
    ]
    ranked = sorted(auto_entries, key=lambda item: (_score_record(item[1]), item[0]), reverse=True)
    for media_hash, record in ranked[media.emoji_auto_collect_max_entries :]:
        if media_hash != keep_hash and _remove_library_file(context, record):
            entries.pop(media_hash, None)


def _is_usable_library_metadata(
    description: str, marker: str, emotion_tags: tuple[str, ...]
) -> bool:
    """拒绝不适合复用的泛化标签或机器结构化标签。"""

    if not description or not marker:
        return False
    if is_generic_media_label(description) or is_generic_media_label(marker):
        return False
    return not any(
        looks_like_structured_media_text(text) for text in (description, marker, *emotion_tags)
    )


def collect_emoji_candidate(
    context,
    runtime: ChatRuntime,
    rendered: RenderedMedia,
    *,
    source_path: Path,
    source_chat_id: str,
    source_user_id: str,
) -> bool | None:
    """把一个符合条件的入站表情收进库里，只对来源会话可见；返回是否新收录，不收时为 ``None``。

    来源必须是真实文件，分析结果也必须包含可复用的人类语义标签。完全相同或感知
    相似的条目只在同一会话范围内合并，自动收集不会提升条目的可见范围。文件复制、索引合并
    和清理在同一把锁里做完，并发收集也完整提交。
    """

    media = runtime.cfg.media
    if not (
        rendered.kind == "emoji"
        and media.enable_auto_collect_inbound_emoji
        and source_path.is_file()
        and _is_valid_library_image(source_path, media)
        and _is_usable_library_metadata(
            rendered.description, rendered.marker, rendered.emotion_tags
        )
    ):
        return None
    with keyed_path_lock(_emoji_index_path(context)):
        payload          = _load_index(context)
        original_payload = deepcopy(payload)
        entries          = payload["entries"]
        perceptual_hash  = _average_hash(source_path)
        record_key       = rendered.media_hash
        existing         = entries.get(record_key)
        if not isinstance(existing, dict):
            record_key, existing = _find_similar_entry(
                context,
                media,
                entries,
                perceptual_hash = perceptual_hash,
                source_chat_id  = source_chat_id,
            ) or (record_key, None)
        target_path = _library_file_for(
            context, existing=existing, record_key=record_key, suffix=source_path.suffix
        )
        if not target_path.exists():
            _copy_into_library(source_path, target_path)

        if existing is not None:
            # 感知指纹必须与保留的代表图同源：沿用代表图时用它的指纹，否则相似链会逐次漂移。
            kept_hash       = existing.get("perceptual_hash")
            perceptual_hash = (
                kept_hash
                if isinstance(kept_hash, str) and kept_hash
                else _average_hash(target_path)
            )
            if record_key != rendered.media_hash:
                # 相似条目沿用代表图的字节，其语义必须同时沿用。
                rendered = replace(
                    rendered,
                    description  = str(existing.get("description", "") or ""),
                    marker       = str(existing.get("marker", "") or ""),
                    emotion_tags = tuple(existing.get("emotion_tags", [])),
                )

        record = _library_record(
            context,
            file_path       = target_path,
            media_hash      = record_key,
            description     = rendered.description,
            emotion_tags    = rendered.emotion_tags,
            marker          = rendered.marker,
            existing        = existing,
            source          = "auto",
            perceptual_hash = perceptual_hash,
        )
        record["seen_count"] += 1
        record["last_collected_ts"] = time.time()
        if source_chat_id and source_chat_id not in record["source_chat_ids"]:
            record["source_chat_ids"].append(source_chat_id)
        record["owner_id"]  = record["owner_id"] or source_user_id
        entries[record_key] = record
        _prune_auto_entries(context, media, entries, keep_hash=record_key)
        _save_index_if_changed(context, original_payload=original_payload, payload=payload)
        return existing is None


def import_external_emoji(
    context,
    *,
    image_bytes: bytes,
    suffix: str,
    description: str,
    emotion_tags: tuple[str, ...],
    marker: str,
) -> bool:
    """把外部插件（xiaoqing_life）已校验的梗图放进表情库，全局可见；返回是否新增或更新。

    按内容 sha256 幂等：同一张图重复导入什么都不改；已有的手动 / 自动收集条目不被覆盖。来源记成
    ``life:<sha256>``，之后只能按这个来源删除。
    """

    sha    = hashlib.sha256(image_bytes).hexdigest()
    source = f"{_EXTERNAL_SOURCE_PREFIX}{sha}"
    with keyed_path_lock(_emoji_index_path(context)):
        payload          = _load_index(context)
        original_payload = deepcopy(payload)
        entries          = payload["entries"]
        existing         = entries.get(sha)
        existing         = existing if isinstance(existing, dict) else None
        if existing is not None and _source_from_record(existing) != source:
            return False
        target = _library_file_for(context, existing=existing, record_key=sha, suffix=suffix)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(target, image_bytes)
        if (
            existing is not None
            and existing.get("visibility") == "global"
            and existing.get("global_approved") is True
        ):
            return False
        entries[sha] = _library_record(
            context,
            file_path       = target,
            media_hash      = sha,
            description     = description,
            emotion_tags    = emotion_tags,
            marker          = marker,
            existing        = existing,
            source          = source,
            perceptual_hash = _average_hash(target),
        ) | {"visibility": "global", "global_approved": True}
        _save_index_if_changed(context, original_payload=original_payload, payload=payload)
        return True


def remove_external_emoji(context, media_hash: str) -> bool:
    """只删从 xiaoqing_life 导入的条目（文件与索引行）；其它来源一律不动。"""

    with keyed_path_lock(_emoji_index_path(context)):
        payload          = _load_index(context)
        original_payload = deepcopy(payload)
        record           = payload["entries"].get(media_hash)
        if not isinstance(record, dict):
            return False
        if not _source_from_record(record).startswith(_EXTERNAL_SOURCE_PREFIX):
            return False
        if not _remove_library_file(context, record):
            raise OSError("无法移除已撤销的表情文件")
        payload["entries"].pop(media_hash)
        _save_index_if_changed(context, original_payload=original_payload, payload=payload)
        return True


async def load_emoji_library(
    context, runtime: ChatRuntime, *, chat_id: str
) -> list[EmojiLibraryEntry]:
    """加载对 ``chat_id`` 可见的条目：显式全局的，和来源属于这个会话的。

    索引里缺可用描述的图片重新分析，分析不出来就不进索引。只有表情库目录和索引的修改时间都未变化时
    缓存才有效；可见性在取缓存之后过滤，缓存不会绕过它。
    """

    cache_key = str(resolve_emoji_library_dir(context))
    signature = await run_media_blocking(_library_signature, context)
    entries   = None if signature is None else _get_library_cache(cache_key, signature)
    if entries is None:
        entries = await _reload_library(context, runtime, cache_key)
    return [entry for entry in entries if entry.visible_to_all or chat_id in entry.source_chat_ids]


async def _reload_library(context, runtime: ChatRuntime, cache_key: str) -> list[EmojiLibraryEntry]:
    """重扫表情库目录，把索引整理成和文件一致，返回全部条目并记进缓存。"""

    payload, original_payload, scanned_files = await run_media_blocking(
        _read_library_snapshot, context, runtime.cfg.media
    )
    records: dict[str, dict[str, Any]] = {}
    for scanned in scanned_files:
        existing    = scanned.existing_record or {}
        description = str(existing.get("description", "") or "").strip()
        marker      = str(existing.get("marker", "") or "").strip()
        tags        = _record_tags(existing)
        if not _is_usable_library_metadata(description, marker, tags):
            rendered = await render_local_media_file(
                scanned.file_path, context=context, runtime=runtime, prefer_emoji=True
            )
            if rendered is None or not _is_usable_library_metadata(
                rendered.description, rendered.marker, rendered.emotion_tags
            ):
                continue
            description, marker, tags = rendered.description, rendered.marker, rendered.emotion_tags
        records[scanned.media_hash] = _library_record(
            context,
            file_path       = scanned.file_path,
            media_hash      = scanned.media_hash,
            description     = description,
            emotion_tags    = tags,
            marker          = marker,
            existing        = scanned.existing_record,
            source          = _source_from_record(scanned.existing_record),
            perceptual_hash = scanned.perceptual_hash,
            file_identity   = scanned.file_identity,
        )
    payload["entries"] = records
    signature          = await run_media_blocking(
        _save_index_if_changed, context, original_payload=original_payload, payload=payload
    )
    entries = [_entry_from_record(record) for record in records.values()]
    if signature is not None:
        _store_library_cache(cache_key, signature, entries)
    return entries


def mark_emoji_used_by_hash(context, media_hash: str) -> None:
    """记录已有条目的成功复用（供排序和清理），不创建新记录。"""

    with keyed_path_lock(_emoji_index_path(context)):
        payload = _load_index(context)
        current = payload["entries"].get(media_hash)
        if not isinstance(current, dict):
            return
        current["usage_count"]  = int(current.get("usage_count", 0) or 0) + 1
        current["last_used_ts"] = time.time()
        _save_index(context, payload)
