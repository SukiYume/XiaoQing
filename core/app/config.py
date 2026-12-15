"""加载、校验配置与密钥，发布只读快照并保存密钥变更。"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import stat
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Self, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from core.channels import BUILTINS, builtin_adapter
from core.runtime.config import (
    ConfigSnapshot,
    PluginExecutionOverride,
    PluginExecutionSettings,
    freeze_config_mapping,
)
from core.runtime.identity import admin_accounts
from core.sdk.address import channel_name, format_owner_id, parse_owner_id
from core.sdk.interfaces import plugin_namespace
from core.shared.atomic_store import atomic_write_bytes, keyed_path_lock, protect_directory
from core.shared.config import (
    ConfigSourceStatus,
    is_loopback_host,
    lookup_dotted,
    secret_path_parts,
)
from core.shared.constants import VALID_PLUGIN_NAME_PATTERN
from core.shared.exceptions import ConfigLoadError
from core.shared.log import LogEvent, LoggingSettings, exception_chain

T = TypeVar("T")

_MAX_LOGGED_FIELD_ERRORS = 20

logger = logging.getLogger(__name__)


class _PluginExecutionConfigSchema(PluginExecutionSettings):
    global_sync_queue_limit: int | None = Field(default=None, ge=1, le=100000)
    overrides              : dict[str, PluginExecutionOverride] | None = None

    @field_validator("overrides")
    @classmethod
    def _validate_override_names(
        cls, value: dict[str, PluginExecutionOverride] | None
    ) -> dict[str, PluginExecutionOverride]:
        if value is None:
            raise ValueError("must not be null; omit the field when no overrides are needed")
        invalid_names = [
            name for name in value if re.fullmatch(VALID_PLUGIN_NAME_PATTERN, name) is None
        ]
        if invalid_names:
            raise ValueError(
                "override keys must be non-empty plugin names containing only "
                "ASCII letters, digits, and underscores"
            )
        return value


class _UserSchedulesSchema(BaseModel):
    """用户定时任务的上限（``core.runtime.user_schedules.UserScheduleLimits``）；没写的项用默认值。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    max_per_user        : int | None = Field(default=None, ge=1, le=100)
    min_interval_minutes: float | None = Field(default=None, ge=1, le=10080)
    max_runs_per_day    : int | None = Field(default=None, ge=1, le=10000)
    catch_up_hours      : float | None = Field(default=None, ge=0, le=168)


def _channel_settings(value: dict[str, Any], info: ValidationInfo) -> dict[str, Any]:
    kind = value.get("type")
    if not isinstance(kind, str):
        raise ValueError("channel type is required")
    schema = (info.context or {}).get(kind)
    if schema is None:
        schema = builtin_adapter(kind).config_model
    return dict(schema.model_validate(value).model_dump(exclude_none=True))


_ChannelSettings = Annotated[dict[str, Any], AfterValidator(_channel_settings)]


class _WebSchema(BaseModel):
    """网页服务。``host`` 同时用于登录站点和公开站点，``port`` 是登录站点的端口。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    enabled      : bool = True
    host         : str = Field(default="127.0.0.1", min_length=1)
    port         : int = Field(default=12001, ge=1, le=65535)
    secure_cookie: bool = False

    @model_validator(mode="after")
    def check_exposure(self) -> Self:
        if not is_loopback_host(self.host) and not self.secure_cookie:
            raise ValueError("a non-loopback host needs a TLS proxy and secure_cookie=true")
        return self


class _RuntimeConfigSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_concurrency        : int | None = Field(default=None, ge=1, le=1024)
    session_timeout        : float | None = Field(default=None, ge=0.001, le=604800)
    data_root              : StrictStr | None = None
    bot_name               : StrictStr | None = None
    persona_file           : StrictStr | None = None
    inbound_queue_size     : int | None = Field(default=None, ge=1, le=10000)
    inbound_workers        : int | None = Field(default=None, ge=1, le=128)
    timezone               : str | None                          = None
    enable_plugin_schedules: StrictBool | None                   = None
    plugin_execution       : _PluginExecutionConfigSchema | None = None
    command_prefixes       : list[StrictStr] | None              = None
    logging                : LoggingSettings | None              = None
    user_schedules         : _UserSchedulesSchema | None         = None
    web                    : _WebSchema = Field(default_factory=_WebSchema)

    channels      : dict[str, _ChannelSettings] | None = Field(default=None, min_length=1)
    identity_links: dict[StrictStr, StrictStr] | None = None

    @field_validator("channels")
    @classmethod
    def check_channels(cls, value: dict[str, _ChannelSettings]) -> dict[str, _ChannelSettings]:
        if value is None:
            raise ValueError("channels must be an object")
        for name in value:
            channel_name(name)
        return value

    @field_validator("identity_links")
    @classmethod
    def check_identity_links(cls, value: dict[str, str]) -> dict[str, str]:
        if value is None:
            raise ValueError("identity_links must be an object")
        links = {
            format_owner_id(*parse_owner_id(k)): format_owner_id(*parse_owner_id(v))
            for k, v in value.items()
        }
        if len(links) != len(value) or links.keys() & set(links.values()):
            raise ValueError("duplicate, self or chained identity link")
        return links

    @field_validator("command_prefixes")
    @classmethod
    def _validate_command_prefixes(cls, value: list[str] | None) -> list[str]:
        # 空列表会让所有带前缀的命令失效，空串会让每条消息都算命令：两种都不是能用的配置。
        if not value or any(not prefix.strip() for prefix in value):
            raise ValueError("must be a non-empty list of non-empty strings")
        return value

    @field_validator("data_root")
    @classmethod
    def _validate_data_root(cls, value: str | None) -> str:
        if value is None or not value.strip() or "\x00" in value:
            raise ValueError("must be a non-empty filesystem path")
        return value.strip()

    @field_validator("plugin_execution")
    @classmethod
    def _validate_plugin_execution(
        cls, value: _PluginExecutionConfigSchema | None
    ) -> _PluginExecutionConfigSchema:
        if value is None:
            raise ValueError("must be an object, not null")
        return value

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("must be a valid IANA timezone") from exc
        return value


def normalize_config(
    config: dict[str, Any], channel_schemas: Mapping[str, type[BaseModel]] | None = None
) -> dict[str, Any]:
    try:
        # Pydantic 的插件当前把 model_dump 标成 Any；运行时模型已保证键为字符串。
        if channel_schemas and channel_schemas.keys() & BUILTINS:
            raise ValueError("custom channel type conflicts with a built-in adapter")
        result: dict[str, Any] = _RuntimeConfigSchema.model_validate(
            config, context=channel_schemas
        ).model_dump(exclude_none=True)
        return result
    except ValidationError as exc:
        raise ConfigLoadError(f"Invalid runtime configuration: {exc}") from exc


def _field_errors(error: BaseException | None) -> list[tuple[str, str]]:
    """校验失败的 ``(字段路径, pydantic 错误类型码)``；输入值和错误消息不取。"""

    if error is None:
        return []
    for item in exception_chain(error):
        if isinstance(item, ValidationError):
            return [
                (".".join(str(part) for part in detail["loc"]) or "-", detail["type"])
                for detail in item.errors(
                    include_url=False, include_context=False, include_input=False
                )
            ]
    return []


def _check_secrets_file_permissions(path: Path) -> None:
    """Unix 上密钥文件对组或其他用户可读时记一条警告；Windows 用 ACL 保护，不检查。"""

    if platform.system() != "Windows" and path.exists():
        if path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH):
            logger.warning(LogEvent("config.secrets_permissions.too_open"))


@dataclass(frozen=True, slots=True)
class _SourceRead:
    status: ConfigSourceStatus
    raw   : bytes | None           = None
    value : dict[str, Any] | None  = None
    error : ConfigLoadError | None = None


def _encode_secrets(candidate: Mapping[str, Any]) -> bytes:
    """按通道、供应商和插件分行。短凭据对象与 ID 列表各占一行。"""

    def render(value: Any, depth: int) -> str:
        if not isinstance(value, Mapping) or not value or depth >= 3:
            return json.dumps(value, ensure_ascii=False, allow_nan=False)
        if depth == 2:
            flat = json.dumps(value, ensure_ascii=False, allow_nan=False)
            if len(flat) <= 110:
                return flat
        pad   = "  " * depth
        lines = [
            f"{pad}  {json.dumps(key, ensure_ascii=False)}: {render(item, depth + 1)}"
            for key, item in value.items()
        ]
        return "{\n" + ",\n".join(lines) + "\n" + pad + "}"

    return (render(candidate, 0) + "\n").encode("utf-8")


class ConfigManager:
    """启动时读一次配置和密钥，发布只读快照；管理命令和插件通过它改写密钥文件。"""

    def __init__(
        self,
        config_path: Path,
        secrets_path: Path,
        *,
        channel_schemas: Mapping[str, type[BaseModel]] | None = None,
    ) -> None:
        self.channel_schemas = channel_schemas
        self.config_path     = Path(config_path)
        self.secrets_path    = Path(secrets_path)
        self._revision       = 0
        self._lock           = threading.RLock()

        # 密钥写盘并发布后调用，参数是新一代只读密钥。
        self.on_secrets_committed: Callable[[Mapping[str, Any]], None] | None = None
        self._config_source = self._read_source(self.config_path)
        self._secrets_source = self._read_source(self.secrets_path)
        self._replace_snapshot(self._config_source.value or {}, self._secrets_source.value or {})
        self._log_source_problem("config", self._config_source)
        self._log_source_problem("secrets", self._secrets_source)
        logger.info(
            LogEvent(
                "config.loaded",
                config_status  = self._config_source.status.value,
                secrets_status = self._secrets_source.status.value,
            )
        )
        _check_secrets_file_permissions(self.secrets_path)

    @property
    def channel_credentials(self) -> Mapping[str, Any]:
        channels = self.secrets.get("channels", {})
        if not isinstance(channels, Mapping) or any(
            not isinstance(credentials, Mapping) for credentials in channels.values()
        ):
            raise ConfigLoadError("secrets.channels must map channel IDs to credential objects")
        return channels

    @property
    def config(self) -> Mapping[str, Any]:
        return self._config

    @property
    def secrets(self) -> Mapping[str, Any]:
        return self._secrets

    def _replace_snapshot(self, config: Mapping[str, Any], secrets: Mapping[str, Any]) -> None:
        self._config, self._secrets = freeze_config_mapping(config), freeze_config_mapping(secrets)

    def snapshot(self) -> ConfigSnapshot:
        with self._lock:
            return ConfigSnapshot(
                self._config,
                self._secrets,
                self._revision,
                self._config_source.status,
                self._secrets_source.status,
            )

    def _commit_secrets_mutation(self, mutate: Callable[[dict[str, Any]], tuple[bool, T]]) -> T:
        """读出磁盘上的密钥，交给 ``mutate`` 修改，原子写回后发布新一代快照。

        磁盘内容和启动时读到的不同（被外部编辑过）时拒绝写入，须重启加载；写盘失败时
        内存和磁盘都保持上一次成功的内容。
        """

        with keyed_path_lock(self.secrets_path):
            current = self._read_source(self.secrets_path)
            if current.status is not ConfigSourceStatus.VALID or current.value is None:
                raise current.error or ConfigLoadError(
                    f"Refusing to mutate secrets while primary source is {current.status.value}"
                )
            if (
                self._config_source.status is not ConfigSourceStatus.VALID
                or current.raw != self._secrets_source.raw
            ):
                raise ConfigLoadError("secrets changed on disk; restart before editing")
            changed, result = mutate(current.value)
            if changed:
                payload = _encode_secrets(current.value)
                self._write_secrets(payload)
                with self._lock:
                    self._secrets_source = _SourceRead(ConfigSourceStatus.VALID, raw=payload)
                    self._secrets = freeze_config_mapping(json.loads(payload))
                    self._revision += 1
                if self.on_secrets_committed is not None:
                    self.on_secrets_committed(self._secrets)
                logger.info(LogEvent("config.secrets.committed", revision=self._revision))
            return result

    def update_secret(self, path: str, value: Any) -> None:
        """更新 secrets 里已存在的键；``path`` 是点分隔路径，路径不存在抛 ``KeyError``。"""

        keys = secret_path_parts(path)

        def mutate(candidate: dict[str, Any]) -> tuple[bool, None]:
            current = candidate
            for i, key in enumerate(keys[:-1]):
                if key not in current:
                    raise KeyError(f"路径不存在: {'.'.join(keys[: i + 1])}")
                if not isinstance(current[key], dict):
                    raise ValueError(f"路径 {'.'.join(keys[: i + 1])} 不是字典类型")
                current = current[key]

            final_key = keys[-1]
            if final_key not in current:
                raise KeyError(f"键不存在: {path}")

            current[final_key] = value
            if keys[0] in {"admin_user_ids", "channels"}:
                admins = admin_accounts(candidate)
                # 通道名写错会让全部管理员立刻失权，也就没人能再用命令改回来。
                unknown = {parse_owner_id(account)[0] for account in admins} - set(
                    self.config["channels"]
                )
                if unknown:
                    raise ValueError("administrator account uses an unconfigured channel")
            return True, None

        self._commit_secrets_mutation(mutate)

    def get_plugin_secret(self, plugin_name: str, path: str) -> Any:
        secret_path_parts(path)
        secret_path_parts(plugin_name)
        return lookup_dotted(plugin_namespace(self.secrets, plugin_name), path)

    def set_plugin_secret(self, plugin_name: str, path: str, value: Any) -> None:
        parts = secret_path_parts(path)
        secret_path_parts(plugin_name)

        def mutate(candidate: dict[str, Any]) -> tuple[bool, None]:
            plugins = candidate.setdefault("plugins", {})
            if not isinstance(plugins, dict):
                raise ValueError("secrets.plugins must be a mapping")
            current = plugins.setdefault(plugin_name, {})
            if not isinstance(current, dict):
                raise ValueError(f"plugin secret namespace is not a mapping: {plugin_name}")
            for part in parts[:-1]:
                child = current.get(part)
                if not isinstance(child, dict):
                    child         = {}
                    current[part] = child
                current = child
            current[parts[-1]] = value
            return True, None

        self._commit_secrets_mutation(mutate)

    def delete_plugin_secret(self, plugin_name: str, path: str) -> bool:
        parts = secret_path_parts(path)
        secret_path_parts(plugin_name)

        def mutate(candidate: dict[str, Any]) -> tuple[bool, bool]:
            plugins = candidate.get("plugins", {})
            if not isinstance(plugins, dict):
                return False, False
            current_candidate: Any = plugins.get(plugin_name, {})
            for part in parts[:-1]:
                if not isinstance(current_candidate, dict) or part not in current_candidate:
                    return False, False
                current_candidate = current_candidate[part]
            if not isinstance(current_candidate, dict) or parts[-1] not in current_candidate:
                return False, False
            del current_candidate[parts[-1]]
            return True, True

        return self._commit_secrets_mutation(mutate)

    def _read_source(self, path: Path) -> _SourceRead:
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            return _SourceRead(ConfigSourceStatus.MISSING)
        except OSError as exc:
            return _SourceRead(ConfigSourceStatus.UNAVAILABLE, error=ConfigLoadError(path, exc))
        try:
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("top-level JSON value must be an object")
            if path == self.config_path:
                value = normalize_config(value, self.channel_schemas)
                if persona_file := (value.get("persona_file") or "").strip():
                    value["persona_file"] = str(self.config_path.resolve().parent / persona_file)
                elif "persona_file" in value:
                    value["persona_file"] = ""
        except (UnicodeDecodeError, ValueError, TypeError, RecursionError, ConfigLoadError) as exc:
            error = exc if isinstance(exc, ConfigLoadError) else ConfigLoadError(path, exc)
            return _SourceRead(ConfigSourceStatus.INVALID, raw=raw, error=error)
        return _SourceRead(ConfigSourceStatus.VALID, raw=raw, value=value)

    def _write_secrets(self, payload: bytes) -> None:
        if os.name == "nt":
            # Windows 临时文件继承目录 ACL。写入前先将暂存目录限制为当前用户。
            with tempfile.TemporaryDirectory(dir=self.secrets_path.parent) as directory:
                staging = Path(directory)
                protect_directory(staging)
                replacement = staging / self.secrets_path.name
                atomic_write_bytes(replacement, payload)
                os.replace(replacement, self.secrets_path)
        else:
            atomic_write_bytes(self.secrets_path, payload)

    @staticmethod
    def _log_source_problem(name: str, source: _SourceRead) -> None:
        if source.status is ConfigSourceStatus.VALID:
            return
        if source.status is ConfigSourceStatus.MISSING:
            logger.warning(LogEvent("config.source.missing", source=name))
            return
        error = source.error
        # ``ConfigLoadError(路径, 原异常)`` 的原异常更说明问题：JSON 语法错误带行列号，读文件失败带 errno。
        reported     = error.original if error is not None and error.original is not None else error
        field_errors = _field_errors(error)
        logger.error(
            LogEvent(
                "config.source.invalid",
                source       = name,
                status       = source.status.value,
                error        = reported,
                line         = getattr(reported, "lineno", None),
                column       = getattr(reported, "colno", None),
                errno        = getattr(reported, "errno", None),
                field_errors = len(field_errors) or None,
            )
        )
        for field, error_type in field_errors[:_MAX_LOGGED_FIELD_ERRORS]:
            logger.error(
                LogEvent("config.field.invalid", source=name, field=field, error_type=error_type)
            )


__all__ = ["ConfigLoadError", "ConfigManager", "normalize_config"]
