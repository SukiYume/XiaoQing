"""通道契约、平台适配器及入站调度。"""

from importlib import import_module
from typing import Any

BUILTINS = frozenset({"onebot", "telegram", "generic"})


def builtin_adapter(kind: str) -> Any:
    if kind not in BUILTINS:
        raise ValueError(f"unknown channel type {kind}")
    return import_module(f"{__name__}.{kind}.adapter").Adapter
