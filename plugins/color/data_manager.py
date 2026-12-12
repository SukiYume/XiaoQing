"""加载、验证并原子维护内置与会话作用域颜色数据。"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, TypedDict, TypeVar

from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.plugin_base import load_json, run_sync, write_json
from core.sdk.public_errors import log_public_error
from core.shared.atomic_store import keyed_path_lock
from core.shared.log import LogEvent
from core.shared.text import has_control_characters

from .convert import STORED_HEX_PATTERN, hex_to_rgb, validate_cmyk, validate_rgb

log = logging.getLogger(__name__)

MAX_CUSTOM_COLORS_PER_SCOPE  = 200
MAX_CUSTOM_COLOR_FILE_BYTES  = 256 * 1024
MAX_BUILTIN_COLORS           = 1_000
MAX_BUILTIN_COLOR_FILE_BYTES = 2 * 1024 * 1024
MAX_COLOR_NAME_CHARS         = 64
MAX_PINYIN_CHARS             = 128
_MutationResult              = TypeVar("_MutationResult")


class ColorRecord(TypedDict):
    name  : str
    pinyin: str
    RGB   : list[int]
    hex   : str
    CMYK  : list[int]


def _custom_file(context: PluginContextProtocol) -> Path:
    """从核心已认证的当前身份派生独立的会话作用域文件名。"""

    scope = context.principal.scope
    if not scope:
        raise ValueError("color custom storage requires a group or user scope")
    return context.data_dir / f"custom_colors_{scope}.json"


def _clean_text(value: Any, *, label: str, max_chars: int, allow_empty: bool) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    cleaned = value.strip()
    if (not cleaned and not allow_empty) or len(cleaned) > max_chars:
        raise ValueError(f"{label} is empty or exceeds its length budget")
    if has_control_characters(cleaned):
        raise ValueError(f"{label} contains control characters")
    return cleaned


def _normalize_color_record(value: Any) -> ColorRecord:
    if not isinstance(value, Mapping):
        raise ValueError("color record must be an object")
    name = _clean_text(
        value.get("name"), label="color name", max_chars=MAX_COLOR_NAME_CHARS, allow_empty=False
    )
    pinyin = _clean_text(
        value.get("pinyin", ""), label="color pinyin", max_chars=MAX_PINYIN_CHARS, allow_empty=True
    )
    rgb_value  = value.get("RGB")
    cmyk_value = value.get("CMYK")
    if not isinstance(rgb_value, list) or not validate_rgb(rgb_value)[0]:
        raise ValueError("color record has invalid RGB channels")
    if not isinstance(cmyk_value, list) or not validate_cmyk(cmyk_value)[0]:
        raise ValueError("color record has invalid CMYK channels")
    hex_value = value.get("hex")
    if not isinstance(hex_value, str) or STORED_HEX_PATTERN.fullmatch(hex_value) is None:
        raise ValueError("color record has invalid HEX value")
    normalized_hex = hex_value.casefold()
    if hex_to_rgb(normalized_hex) != rgb_value:
        raise ValueError("color record RGB and HEX disagree")
    return {
        "name"  : name,
        "pinyin": pinyin,
        "RGB"   : list(rgb_value),
        "hex"   : normalized_hex,
        "CMYK"  : list(cmyk_value),
    }


def _bounded_json_file(path: Path, *, max_bytes: int) -> Any:
    if not path.exists():
        return []
    if path.is_symlink() or not path.is_file():
        raise ValueError("color data path must be a regular non-link file")
    if path.stat().st_size > max_bytes:
        raise ValueError("color data file exceeds byte budget")
    return load_json(path, [], raise_on_error=True)


def _normalize_color_list(value: Any, *, max_items: int) -> list[ColorRecord]:
    if not isinstance(value, list):
        raise ValueError("color data must contain an array")
    if len(value) > max_items:
        raise ValueError("color count exceeds item budget")
    colors = [_normalize_color_record(item) for item in value]
    names  = [color["name"] for color in colors]
    if len(names) != len(set(names)):
        raise ValueError("color names must be unique within one library")
    return colors


@lru_cache(maxsize=4)
def _load_builtin_colors_cached(
    color_file: str, mtime_ns: int, size: int
) -> tuple[ColorRecord, ...]:
    del mtime_ns, size  # 两项只参与缓存身份，读取逻辑使用已经授权的固定路径。
    data = _bounded_json_file(Path(color_file), max_bytes=MAX_BUILTIN_COLOR_FILE_BYTES)
    return tuple(_normalize_color_list(data, max_items=MAX_BUILTIN_COLORS))


def _load_builtin_colors(context: PluginContextProtocol) -> tuple[ColorRecord, ...]:
    builtin_file = context.plugin_dir / "color.json"
    info         = builtin_file.stat()
    return _load_builtin_colors_cached(str(builtin_file), info.st_mtime_ns, info.st_size)


def _read_custom_colors(custom_file: Path) -> list[ColorRecord]:
    data = _bounded_json_file(custom_file, max_bytes=MAX_CUSTOM_COLOR_FILE_BYTES)
    return _normalize_color_list(data, max_items=MAX_CUSTOM_COLORS_PER_SCOPE)


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    source, target = (
        context.data_dir / f"custom_colors_{scope}.json"
        for scope in (migration.source_scope, migration.target_scope)
    )
    for path in (source, target):
        migration.locks.enter_context(keyed_path_lock(path))
    old = _read_custom_colors(source)
    if old and migration.merge:
        merged = {item["name"]: item for item in _read_custom_colors(target)}
        for item in old:
            if merged.setdefault(item["name"], item) != item:
                raise ValueError("两端有同名不同值的颜色，请先修改颜色名称。")
        colors = _normalize_color_list(list(merged.values()), max_items=MAX_CUSTOM_COLORS_PER_SCOPE)
        if (
            len(json.dumps(colors, ensure_ascii=False, indent=2).encode())
            > MAX_CUSTOM_COLOR_FILE_BYTES
        ):
            raise ValueError("合并后的色库超出上限。")
        migration.json(target, colors)
        migration.stage(source, None)
    return len(old)


def load_colors(context: PluginContextProtocol) -> list[ColorRecord]:
    """加载内置库，并在当前身份作用域可用时追加自定义颜色。"""

    colors: list[ColorRecord] = []
    try:
        builtin = _load_builtin_colors(context)
        colors.extend(builtin)
        log.debug(LogEvent("builtin.loaded", count=len(builtin)))
    except Exception as exc:
        log_public_error(context, exc, component="color.load_builtin")
        return []

    try:
        custom = load_custom_colors(context)
        colors.extend(custom)
        log.debug(LogEvent("custom.loaded", count=len(custom)))
    except Exception as exc:
        log_public_error(context, exc, component="color.load_custom")
    return colors


def load_custom_colors(context: PluginContextProtocol) -> list[ColorRecord]:
    """在进程内锁保护下加载当前会话或私聊作用域的自定义颜色。"""

    custom_file = _custom_file(context)
    with keyed_path_lock(custom_file):
        return _read_custom_colors(custom_file)


def mutate_custom_colors(
    context: PluginContextProtocol, callback: Callable[[list[ColorRecord]], _MutationResult]
) -> _MutationResult:
    """原子读取、修改并仅在内容变化时写回当前作用域颜色库。"""

    custom_file = _custom_file(context)
    with keyed_path_lock(custom_file):
        colors   = _read_custom_colors(custom_file)
        original = copy.deepcopy(colors)
        result   = callback(colors)
        normalized = _normalize_color_list(colors, max_items=MAX_CUSTOM_COLORS_PER_SCOPE)
        if normalized != original:
            payload = json.dumps(normalized, ensure_ascii=False, indent=2, allow_nan=False).encode(
                "utf-8"
            )
            if len(payload) > MAX_CUSTOM_COLOR_FILE_BYTES:
                raise ValueError("custom color file exceeds byte budget")
            write_json(custom_file, normalized)
        return result


async def mutate_custom_colors_async(
    context: PluginContextProtocol, callback: Callable[[list[ColorRecord]], _MutationResult]
) -> _MutationResult:
    """在有界工作线程中保持完整的读取、修改、验证和写回事务。"""

    return await run_sync(mutate_custom_colors, context, callback)


def format_color_info(color: ColorRecord) -> str:
    """按稳定字段顺序生成用户可读的颜色信息。"""

    lines = [f"名称：{color['name']}"]
    if pinyin := color.get("pinyin", ""):
        lines.append(f"拼音：{pinyin}")
    lines.extend(
        (
            f"RGB：{', '.join(str(channel) for channel in color['RGB'])}",
            f"HEX：{color['hex']}",
            f"CMYK：{', '.join(str(channel) for channel in color['CMYK'])}",
        )
    )
    return "\n".join(lines)
