"""Qingpet 数据库仓储共享的每日金币上限、背包字典读写、评分 SQL 与安全错误日志。"""

import functools
import json
import logging
from collections.abc import Callable
from typing import Any, ParamSpec, TypeVar, cast

from core.shared.log import LogEvent

from ..utils.constants import DAILY_LIMITS

log = logging.getLogger(__name__)

_P = ParamSpec("_P")
_R = TypeVar("_R")

_DAILY_COIN_LIMIT = DAILY_LIMITS["coins"]

# 照顾评分的 SQL 表达式：五项状态的平均值，范围 0~100（``Pet.care_score`` 是同一公式的 0~1 比例）。
_CARE_SCORE_SQL = "(hunger + mood + clean + energy + health) / 5.0"


def _parse_inventory_items(raw: str | None) -> dict[str, int]:
    """把 ``inventories.items`` 列解析成背包字典；空值是空背包。"""
    items: dict[str, int] = json.loads(raw or "{}")
    return items


def _adjust_item_count(items: dict[str, int], item_id: str, delta: int) -> None:
    """按增量改背包字典；数量降到 0 或以下时删掉这一项。"""
    remaining = items.get(item_id, 0) + delta
    if remaining > 0:
        items[item_id] = remaining
    else:
        items.pop(item_id, None)


def _log_database_failure(operation: str, exc: BaseException) -> None:
    """仅记录操作名和异常类型，避免数据库内容进入日志。"""

    log.error(LogEvent("database.failed", operation=operation, error=exc))


def _failsafe(fallback: Any) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """数据库操作抛出异常时记录并返回 ``fallback``（可调用对象则返回它的调用结果）。"""

    def decorate(method: Callable[_P, _R]) -> Callable[_P, _R]:
        @functools.wraps(method)
        def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            try:
                return method(*args, **kwargs)
            except Exception as exc:
                _log_database_failure(method.__name__, exc)
                return cast(_R, fallback() if callable(fallback) else fallback)

        return wrapper

    return decorate
