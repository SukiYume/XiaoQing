"""加载并原子维护内置与会话作用域颜色数据。"""

from __future__ import annotations

import copy
import json
import logging
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import TypedDict, TypeVar

from core.sdk.interfaces import OwnerMigration, PluginContextProtocol
from core.sdk.plugin_base import load_json, run_sync, write_json
from core.sdk.public_errors import log_public_error
from core.shared.atomic_store import keyed_path_lock
from core.shared.log import LogEvent

log = logging.getLogger(__name__)

MAX_CUSTOM_COLORS_PER_SCOPE = 200
MAX_COLOR_NAME_CHARS        = 64
_MutationResult             = TypeVar("_MutationResult")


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


@lru_cache(maxsize=4)
def _load_builtin_colors(path: Path) -> tuple[ColorRecord, ...]:
    """随插件发布的色库，内容由测试核对。"""

    return tuple(json.loads(path.read_text(encoding="utf-8")))


def migrate_owner(migration: OwnerMigration, *, context: PluginContextProtocol) -> int:
    source, target = (
        context.data_dir / f"custom_colors_{scope}.json"
        for scope in (migration.source_scope, migration.target_scope)
    )
    for path in (source, target):
        migration.locks.enter_context(keyed_path_lock(path))
    old: list[ColorRecord] = load_json(source, [], raise_on_error=True)
    if old and migration.merge:
        existing: list[ColorRecord] = load_json(target, [], raise_on_error=True)
        merged = {item["name"]: item for item in existing}
        for item in old:
            if merged.setdefault(item["name"], item) != item:
                raise ValueError("两端有同名不同值的颜色，请先修改颜色名称。")
        if len(merged) > MAX_CUSTOM_COLORS_PER_SCOPE:
            raise ValueError("合并后的色库超出上限。")
        migration.json(target, list(merged.values()))
        migration.stage(source, None)
    return len(old)


def load_colors(context: PluginContextProtocol) -> list[ColorRecord]:
    """加载内置库，并在当前身份作用域可用时追加自定义颜色。"""

    colors: list[ColorRecord] = []
    try:
        builtin = _load_builtin_colors(context.plugin_dir / "color.json")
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
    """加载当前会话或私聊作用域的自定义颜色。"""

    return load_json(_custom_file(context), [], raise_on_error=True)


def mutate_custom_colors(
    context: PluginContextProtocol, callback: Callable[[list[ColorRecord]], _MutationResult]
) -> _MutationResult:
    """原子读取、修改并仅在内容变化时写回当前作用域颜色库。"""

    custom_file = _custom_file(context)
    with keyed_path_lock(custom_file):
        colors: list[ColorRecord] = load_json(custom_file, [], raise_on_error=True)
        original = copy.deepcopy(colors)
        result   = callback(colors)
        if colors != original:
            write_json(custom_file, colors)
        return result


async def mutate_custom_colors_async(
    context: PluginContextProtocol, callback: Callable[[list[ColorRecord]], _MutationResult]
) -> _MutationResult:
    """在工作线程中完成读取、修改和写回。"""

    return await run_sync(mutate_custom_colors, context, callback)


def format_color_info(color: ColorRecord) -> str:
    """按稳定字段顺序生成用户可读的颜色信息。"""

    lines = [f"名称：{color['name']}"]
    if pinyin := color["pinyin"]:
        lines.append(f"拼音：{pinyin}")
    lines.extend(
        (
            f"RGB：{', '.join(str(channel) for channel in color['RGB'])}",
            f"HEX：{color['hex']}",
            f"CMYK：{', '.join(str(channel) for channel in color['CMYK'])}",
        )
    )
    return "\n".join(lines)
