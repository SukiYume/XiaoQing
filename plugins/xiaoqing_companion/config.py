"""读取 ``config.plugins.xiaoqing_companion``，以及账本范围的写法。

数值越界时钳制到边界，类型错误时回退到默认值。``default_on`` 里写错的范围对不上任何账本，
那个人或群会一直按默认关着，所以每次读到都记一条警告。写的是副账号的私聊时，算主账号那一本。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core.sdk.address import current_scope, is_group_scope, is_private_scope
from core.sdk.plugin_base import config_int
from core.shared.log import LogEvent

PLUGIN_NAME = "xiaoqing_companion"

log = logging.getLogger(__name__)

# 账本范围：私聊和群聊各自使用会话范围，和 xiaoqing_memory 的范围写法相同；账本没有 global。


def valid_scope(value: Any) -> bool:
    return is_private_scope(value) or is_group_scope(value)


@dataclass(frozen=True, slots=True)
class CompanionConfig:
    # 默认开着的账本；不在这里的默认关，账本里自己设过的开关优先于这里。
    default_on: frozenset[str] = frozenset()
    # 一本账还没说的素材最多几条；满了时排在最后的那条让位。
    max_inbox_offers: int = 30
    # 同一个来源插件最近 24 小时递进同一本账、还没说的素材最多几条。
    max_offers_per_source_per_day: int = 10


def parse_companion_config(raw: Any) -> CompanionConfig:
    options  = raw if isinstance(raw, Mapping) else {}
    defaults = CompanionConfig()
    listed   = options.get("default_on", ())
    entries  = listed if isinstance(listed, (list, tuple)) else (listed,)  # 配置快照里的列表是元组
    invalid  = sum(1 for entry in entries if not valid_scope(entry))
    if invalid:
        log.warning(LogEvent("config.default_on_invalid", invalid_count=invalid))
    return CompanionConfig(
        default_on=frozenset(current_scope(entry) for entry in entries if valid_scope(entry)),
        max_inbox_offers=config_int(
            options.get("max_inbox_offers"), defaults.max_inbox_offers, minimum=1, maximum=200
        ),
        max_offers_per_source_per_day=config_int(
            options.get("max_offers_per_source_per_day"),
            defaults.max_offers_per_source_per_day,
            minimum = 1,
            maximum = 100,
        ),
    )


def load_companion_config(context: Any) -> CompanionConfig:
    """每次调用都读当前配置快照，部署文件中的修改在重启后生效。"""

    return parse_companion_config(context.get_settings_snapshot().plugin_config(PLUGIN_NAME))
