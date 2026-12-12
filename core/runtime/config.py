"""运行时配置快照和执行策略。"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.shared.config import ConfigSourceStatus

_MAX_CONFIG_TREE_DEPTH = 64
_MAX_CONFIG_TREE_NODES = 100_000


class PluginExecutionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    timeout_seconds      : float | None = Field(default=None, ge=0, le=86400)
    parallel_limit       : int | None = Field(default=None, ge=1, le=1024)
    admission_queue_limit: int | None = Field(default=None, ge=0, le=10000)
    drain_timeout_seconds: float | None = Field(default=None, ge=0.1, le=3600)

    @field_validator("timeout_seconds")
    @classmethod
    def _validate_timeout_seconds(cls, value: float | None) -> float:
        if value is None:
            raise ValueError("must not be null; omit the field to inherit its value")
        if value == 0 or value >= 0.1:
            return value
        raise ValueError("must be 0 (disabled) or between 0.1 and 86400 seconds")

    @model_validator(mode="after")
    def _reject_explicit_nulls(self) -> PluginExecutionSettings:
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(
                    f"{field_name} must not be null; omit the field to inherit its value"
                )
        return self


def checked_config_value(value: Any, *, freeze: bool = False) -> Any:
    """在一次有界遍历内检查配置；发布快照时同时复制为只读容器。"""
    nodes = 0

    def visit(current: Any, depth: int) -> Any:
        nonlocal nodes
        nodes += 1
        if nodes > _MAX_CONFIG_TREE_NODES:
            raise ValueError(f"Config snapshot exceeds {_MAX_CONFIG_TREE_NODES} values")
        if depth > _MAX_CONFIG_TREE_DEPTH:
            raise ValueError(f"Config snapshot exceeds maximum depth {_MAX_CONFIG_TREE_DEPTH}")
        if isinstance(current, Mapping):
            copied: dict[str, Any] | None = {} if freeze else None
            for key, child in current.items():
                if not isinstance(key, str):
                    raise TypeError("Config snapshot mapping keys must be strings")
                checked = visit(child, depth + 1)
                if copied is not None:
                    copied[key] = checked
            return MappingProxyType(copied) if copied is not None else None
        if isinstance(current, (list, tuple)):
            if freeze:
                return tuple(visit(child, depth + 1) for child in current)
            for child in current:
                visit(child, depth + 1)
            return None
        if current is None or isinstance(current, (str, bool, int)):
            return current
        if isinstance(current, float):
            if not math.isfinite(current):
                raise ValueError("Config snapshot numbers must be finite")
            return current
        raise TypeError(f"Unsupported mutable config snapshot value: {type(current).__name__}")

    return visit(value, 0)


def freeze_config_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    return cast(Mapping[str, Any], checked_config_value(value, freeze=True))


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    """同一代配置和密钥，两棵树都已由 ``freeze_config_mapping`` 冻结。"""

    config        : Mapping[str, Any]
    secrets       : Mapping[str, Any]
    revision      : int
    config_status : ConfigSourceStatus
    secrets_status: ConfigSourceStatus
