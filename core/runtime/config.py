"""运行时配置快照和执行策略。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Self, cast

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.shared.config import ConfigSourceStatus


class PluginExecutionOverride(BaseModel):
    """``plugin_execution.overrides.<插件>`` 里能单独改的几项；没写的沿用顶层。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    timeout_seconds      : float | None = Field(default=None, ge=0, le=86400)
    parallel_limit       : int | None = Field(default=None, ge=1, le=1024)
    admission_queue_limit: int | None = Field(default=None, ge=0, le=10000)

    @field_validator("timeout_seconds")
    @classmethod
    def _validate_timeout_seconds(cls, value: float | None) -> float:
        if value is None:
            raise ValueError("must not be null; omit the field to inherit its value")
        if value == 0 or value >= 0.1:
            return value
        raise ValueError("must be 0 (disabled) or between 0.1 and 86400 seconds")

    @model_validator(mode="after")
    def _reject_explicit_nulls(self) -> Self:
        for field_name in self.model_fields_set:
            if getattr(self, field_name) is None:
                raise ValueError(
                    f"{field_name} must not be null; omit the field to inherit its value"
                )
        return self


class PluginExecutionSettings(PluginExecutionOverride):
    """``plugin_execution`` 顶层的执行策略。停机时所有插件共用一个排空期限，所以它只能写在顶层。"""

    drain_timeout_seconds: float | None = Field(default=None, ge=0.1, le=3600)


def freeze_config_mapping(value: Mapping[str, Any]) -> Mapping[str, Any]:
    """映射换成只读映射、列表换成元组；已经冻结的子树原样引用。"""

    def freeze(item: Any) -> Any:
        if isinstance(item, MappingProxyType):
            return item
        if isinstance(item, Mapping):
            return MappingProxyType({key: freeze(child) for key, child in item.items()})
        if isinstance(item, (list, tuple)):
            return tuple(freeze(child) for child in item)
        return item

    return cast(Mapping[str, Any], freeze(value))


@dataclass(frozen=True, slots=True)
class ConfigSnapshot:
    """同一代配置和密钥，两棵树都已由 ``freeze_config_mapping`` 冻结。"""

    config        : Mapping[str, Any]
    secrets       : Mapping[str, Any]
    revision      : int
    config_status : ConfigSourceStatus
    secrets_status: ConfigSourceStatus
