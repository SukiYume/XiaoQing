"""加载、校验配置与密钥，发布只读快照并保存密钥变更。"""

from __future__ import annotations

import copy
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import platform
import re
import stat
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, TypeVar, cast
from urllib.parse import SplitResult, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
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

from .atomic_store import MISSING_ETAG, atomic_write_bytes, keyed_path_lock, protect_directory
from .constants import VALID_PLUGIN_NAME_PATTERN
from .exceptions import ConfigLoadError
from .log import LogEvent, LoggingSettings, exception_chain

InboundTransport = Literal["http", "ws"]


def verify_bearer_token(auth_header: str, expected_token: str | None) -> bool:
    if not expected_token:
        return False
    return hmac.compare_digest(auth_header.encode(), f"Bearer {expected_token}".encode())


def is_loopback_host(host: str) -> bool:
    normalized = host.rstrip(".").lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def parse_inbound_listener(value: object, transport: InboundTransport) -> SplitResult | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        parts = urlsplit(raw)
        port  = parts.port
    except ValueError as exc:
        raise ValueError(f"invalid inbound {transport.upper()} listener URL") from exc

    secure_scheme = "https" if transport == "http" else "wss"
    if parts.scheme.lower() == secure_scheme:
        raise ValueError(
            f"{secure_scheme}:// inbound listeners are not supported because XiaoQing "
            "does not terminate TLS; use a trusted TLS reverse proxy"
        )
    if parts.scheme.lower() != transport or not parts.hostname or port is None:
        raise ValueError(
            f"inbound {transport.upper()} listener must be an absolute "
            f"{transport}:// URL with an explicit port"
        )
    if parts.username is not None or parts.password is not None:
        raise ValueError("inbound listener URLs must not contain user information")
    if parts.query or parts.fragment:
        raise ValueError("inbound listener URLs must not contain a query or fragment")
    if transport == "http" and parts.path not in {"", "/"}:
        raise ValueError("inbound HTTP listener must not contain a path")
    return parts


def validate_inbound_listener(
    value: object,
    transport: InboundTransport,
    *,
    trusted_tls_proxy: bool,
) -> SplitResult | None:
    """绑定非环回接口前须显式确认前置代理提供 TLS。"""

    parts = parse_inbound_listener(value, transport)
    if parts is None:
        return None
    host = parts.hostname or ""
    if not is_loopback_host(host) and trusted_tls_proxy is not True:
        raise ValueError(
            f"non-loopback inbound {transport.upper()} listener {host!r} is plaintext; "
            "bind to loopback or set inbound_trusted_tls_proxy=true only when a "
            "trusted TLS proxy protects the listener"
        )
    return parts


BUNDLED_PERSONA_FILE = Path(__file__).with_name("persona.md")

T = TypeVar("T")

_MAX_CONFIG_SOURCE_BYTES = 8 * 1024 * 1024
_MAX_CONFIG_TREE_DEPTH   = 64
_MAX_CONFIG_TREE_NODES   = 100_000
_MAX_LOGGED_FIELD_ERRORS = 20

logger = logging.getLogger(__name__)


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


class _PluginExecutionConfigSchema(PluginExecutionSettings):
    global_sync_queue_limit: int | None = Field(default=None, ge=1, le=100000)
    overrides              : dict[str, PluginExecutionSettings] | None = None

    @field_validator("overrides")
    @classmethod
    def _validate_override_names(
        cls,
        value: dict[str, PluginExecutionSettings] | None,
    ) -> dict[str, PluginExecutionSettings]:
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
    """用户定时任务的上限（``core.user_schedules.UserScheduleLimits``）；没写的项用默认值。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    max_per_user        : int | None = Field(default=None, ge=1, le=100)
    min_interval_minutes: float | None = Field(default=None, ge=1, le=10080)
    max_runs_per_day    : int | None = Field(default=None, ge=1, le=10000)
    catch_up_hours      : float | None = Field(default=None, ge=0, le=168)


def _validate_absolute_url(value: str | None, schemes: tuple[str, str]) -> str | None:
    """空值放行；非空时必须是带主机名、scheme 在 ``schemes`` 内的绝对 URL。"""

    if value is None or value == "":
        return value
    parts = urlsplit(value)
    if parts.scheme not in schemes or not parts.hostname:
        raise ValueError(f"must be an absolute {schemes[0]}:// or {schemes[1]}:// URL")
    return value


class _RuntimeConfigSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_concurrency                     : int | None = Field(default=None, ge=1, le=1024)
    session_timeout                     : float | None = Field(default=None, gt=0, le=604800)
    data_root                           : StrictStr | None = None
    bot_name                            : StrictStr | None = None
    persona_file                        : StrictStr | None = None
    ws_queue_size                       : int | None = Field(default=None, ge=1, le=10000)
    inbound_ws_max_workers              : int | None = Field(default=None, ge=1, le=128)
    inbound_ws_broadcast_timeout_seconds: float | None = Field(default=None, gt=0, le=300)
    timezone                            : str | None        = None
    enable_ws_client                    : bool | None       = None
    enable_inbound_server               : bool | None       = None
    enable_plugin_schedules             : StrictBool | None = None
    inbound_trusted_tls_proxy           : StrictBool | None = None
    onebot_ws_uri                       : str | None = Field(default=None, validate_default=True)
    onebot_http_base                    : str | None                          = None
    inbound_ws_uri                      : str | None                          = None
    inbound_http_base                   : str | None                          = None
    plugin_execution                    : _PluginExecutionConfigSchema | None = None
    command_prefixes                    : list[StrictStr] | None              = None
    logging                             : LoggingSettings | None              = None
    user_schedules                      : _UserSchedulesSchema | None         = None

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
        cls,
        value: _PluginExecutionConfigSchema | None,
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

    # 涉及两个字段的检查也写成字段校验，错误才带着字段路径（模型级错误没有路径）。
    # 字段按声明顺序校验，``info.data`` 里已经有前面声明、校验通过的字段。

    @field_validator("onebot_ws_uri")
    @classmethod
    def _validate_ws_uri(cls, value: str | None, info: ValidationInfo) -> str | None:
        if info.data.get("enable_ws_client") is True and not value:
            raise ValueError("required when enable_ws_client is true")
        return _validate_absolute_url(value, ("ws", "wss"))

    @field_validator("onebot_http_base")
    @classmethod
    def _validate_http_uri(cls, value: str | None) -> str | None:
        return _validate_absolute_url(value, ("http", "https"))

    @field_validator("inbound_http_base", "inbound_ws_uri")
    @classmethod
    def _validate_inbound_listener(cls, value: str | None, info: ValidationInfo) -> str | None:
        transport: InboundTransport = "http" if info.field_name == "inbound_http_base" else "ws"
        validate_inbound_listener(
            value,
            transport,
            trusted_tls_proxy=info.data.get("inbound_trusted_tls_proxy") is True,
        )
        return value


def _validate_runtime_config(config: dict[str, Any]) -> dict[str, Any]:
    try:
        # Pydantic 的插件当前把 model_dump 标成 Any；运行时模型已保证键为字符串。
        return cast(
            dict[str, Any],
            _RuntimeConfigSchema.model_validate(config).model_dump(exclude_none=True),
        )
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


def _checked_config_value(value: Any, *, freeze: bool = False) -> Any:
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
    return cast(Mapping[str, Any], _checked_config_value(value, freeze=True))


def materialize_snapshot_value(value: Any) -> Any:
    """返回与不可变快照分离的可变 JSON 数据副本。"""

    if isinstance(value, Mapping):
        return {key: materialize_snapshot_value(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [materialize_snapshot_value(child) for child in value]
    return copy.deepcopy(value)


def lookup_dotted(namespace: Any, path: str) -> Any:
    """按 ``a.b.c`` 逐级读取并返回脱离原结构的副本；路径不存在时返回 None。"""

    current = namespace
    for part in path.split("."):
        if not isinstance(current, Mapping) or part not in current:
            return None
        current = current[part]
    return materialize_snapshot_value(current)


def secret_path_parts(path: str) -> list[str]:
    """把点分隔的密钥路径拆成各段；每段只允许字母、数字、下划线和连字符，否则抛 ValueError。"""

    parts = str(path or "").split(".")
    if not parts or any(not re.fullmatch(r"[A-Za-z0-9_-]+", part) for part in parts):
        raise ValueError("invalid secret path")
    return parts


def _check_secrets_file_permissions(path: Path) -> None:
    """
    检查 secrets 文件权限（Unix-like 系统）

    Args:
        path: secrets.json 文件路径

    Note:
        - Unix: 检查文件是否对所有者可读，但不应对组/其他人可读
        - Windows: 记录警告（Windows 文件权限模型不同）
        - 如果文件不存在则跳过检查
    """
    if not path.exists():
        return

    if platform.system() == "Windows":
        # Windows 使用 ACL，标准 Unix 权限检查不适用
        # 记录提醒，建议用户手动检查
        logger.info(LogEvent("config.secrets_permissions.skipped", platform="windows"))
        return

    try:
        st   = os.stat(path)
        mode = st.st_mode

        # 检查是否对组或其他用户可读
        group_readable  = bool(mode & stat.S_IRGRP)
        others_readable = bool(mode & stat.S_IROTH)

        if group_readable or others_readable:
            logger.warning(LogEvent("config.secrets_permissions.too_open"))
        else:
            logger.debug(LogEvent("config.secrets_permissions.ok"))
    except OSError as exc:
        logger.warning(LogEvent("config.secrets_permissions.check_failed", error=exc))


class ConfigSourceStatus(str, Enum):
    VALID        = "valid"
    MISSING      = "missing"
    INVALID      = "invalid"
    UNAVAILABLE  = "unavailable"
    INCONSISTENT = "inconsistent"


class ConfigSnapshot(tuple[Any, ...]):
    __slots__ = ()

    def __new__(
        cls,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
        revision: int                      = 0,
        config_status: ConfigSourceStatus  = ConfigSourceStatus.VALID,
        secrets_status: ConfigSourceStatus = ConfigSourceStatus.VALID,
    ) -> ConfigSnapshot:
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise TypeError("Config snapshot revision must be an integer")
        if revision < 0:
            raise ValueError("Config snapshot revision cannot be negative")
        return tuple.__new__(
            cls,
            (
                freeze_config_mapping(config),
                freeze_config_mapping(secrets),
                revision,
                ConfigSourceStatus(config_status),
                ConfigSourceStatus(secrets_status),
            ),
        )

    @property
    def config(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self[0])

    @property
    def secrets(self) -> Mapping[str, Any]:
        return cast(Mapping[str, Any], self[1])

    @property
    def revision(self) -> int:
        return cast(int, self[2])

    @property
    def config_status(self) -> ConfigSourceStatus:
        return cast(ConfigSourceStatus, self[3])

    @property
    def secrets_status(self) -> ConfigSourceStatus:
        return cast(ConfigSourceStatus, self[4])

    def mutable_config(self) -> dict[str, Any]:
        return cast(dict[str, Any], materialize_snapshot_value(self.config))

    def mutable_secrets(self) -> dict[str, Any]:
        return cast(dict[str, Any], materialize_snapshot_value(self.secrets))


@dataclass(frozen=True, slots=True)
class _SourceRead:
    status: ConfigSourceStatus
    etag  : str
    value : dict[str, Any] | None  = None
    error : ConfigLoadError | None = None


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number is not permitted: {value}")


def _payload_etag(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class ConfigManager:
    """配置管理器"""

    def __init__(self, config_path: Path, secrets_path: Path) -> None:
        self.config_path = Path(config_path)
        self.secrets_path = Path(secrets_path)
        self._config: dict[str, Any] = {}
        self._secrets: dict[str, Any] = {}
        self._config_view: Mapping[str, Any] = freeze_config_mapping({})
        self._secrets_view: Mapping[str, Any] = freeze_config_mapping({})
        self._config_source = _SourceRead(ConfigSourceStatus.MISSING, MISSING_ETAG)
        self._secrets_source = _SourceRead(ConfigSourceStatus.MISSING, MISSING_ETAG)
        self._revision = 0
        self._lock = threading.RLock()
        self.on_secrets_committed: Callable[[Mapping[str, Any]], None] | None = None
        with keyed_path_lock(self.secrets_path):
            self._config_source  = self._read_source_unlocked(self.config_path)
            self._secrets_source = self._read_source_unlocked(self.secrets_path)
        if (
            self._config_source.status is not ConfigSourceStatus.VALID
            and self._secrets_source.status is ConfigSourceStatus.VALID
        ):
            self._secrets_source = _SourceRead(ConfigSourceStatus.INCONSISTENT, MISSING_ETAG)
        self._replace_snapshot(self._config_source.value or {}, self._secrets_source.value or {})
        self._log_loaded_sources(self._config_source, self._secrets_source, "config.loaded")

    def _log_loaded_sources(
        self, config_read: _SourceRead, secrets_read: _SourceRead, event_name: str
    ) -> None:
        self._log_source_problem("config", config_read)
        self._log_source_problem("secrets", secrets_read)
        logger.info(
            LogEvent(
                event_name,
                config_status  = config_read.status.value,
                secrets_status = secrets_read.status.value,
            )
        )
        _check_secrets_file_permissions(self.secrets_path)

    @property
    def config(self) -> Mapping[str, Any]:
        with self._lock:
            return self._config_view

    @property
    def secrets(self) -> Mapping[str, Any]:
        with self._lock:
            return self._secrets_view

    def _snapshot_locked(self) -> ConfigSnapshot:
        # 发布时两棵树已冻结。读取只组装快照，复用这一代不可变的数据。
        return tuple.__new__(
            ConfigSnapshot,
            (
                self._config_view,
                self._secrets_view,
                self._revision,
                self._config_source.status,
                self._secrets_source.status,
            ),
        )

    def _replace_snapshot(
        self,
        config: Mapping[str, Any],
        secrets: Mapping[str, Any],
    ) -> None:
        config_view  = freeze_config_mapping(config)
        secrets_view = freeze_config_mapping(secrets)
        config_copy  = cast(dict[str, Any], materialize_snapshot_value(config_view))
        secrets_copy = cast(dict[str, Any], materialize_snapshot_value(secrets_view))
        # Commit only after every copy and validation step succeeds.
        self._config       = config_copy
        self._secrets      = secrets_copy
        self._config_view  = config_view
        self._secrets_view = secrets_view

    def _commit_secrets_mutation(self, mutate: Callable[[dict[str, Any]], tuple[bool, T]]) -> T:
        """按路径串行提交；外部编辑须重启加载，失败时保留上次成功的内容。"""

        with self._lock, keyed_path_lock(self.secrets_path):
            current = self._read_source_unlocked(self.secrets_path)
            if current.status is not ConfigSourceStatus.VALID or current.value is None:
                raise self._secret_source_error(current)
            if (
                self._config_source.status is not ConfigSourceStatus.VALID
                or current.etag != self._secrets_source.etag
            ):
                raise ConfigLoadError("secrets changed on disk; restart before editing")
            candidate = current.value
            changed, result = mutate(candidate)
            if changed:
                view                 = freeze_config_mapping(candidate)
                self._secrets_source = self._write_secrets_unlocked(
                    candidate, expected_etag=current.etag
                )
                self._secrets      = cast(dict[str, Any], materialize_snapshot_value(view))
                self._secrets_view = view
                self._revision += 1
                if self.on_secrets_committed is not None:
                    self.on_secrets_committed(view)
                logger.info(LogEvent("config.secrets.committed", revision=self._revision))
            return result

    def update_secret(self, path: str, value: Any) -> None:
        """
        更新 secrets 中的某个值（仅更新已存在的键）

        Args:
            path: 点分隔的路径，如 "plugins.signin.yingshijufeng.sid"
            value: 新值

        Raises:
            KeyError: 如果路径不存在
            ValueError: 如果路径中的某个键不是字典类型
        """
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

            current[final_key] = copy.deepcopy(value)
            return True, None

        self._commit_secrets_mutation(mutate)

    def get_plugin_secret(self, plugin_name: str, path: str) -> Any:
        secret_path_parts(path)
        secret_path_parts(plugin_name)
        with self._lock:
            plugins = self._secrets.get("plugins", {})
            if not isinstance(plugins, dict):
                return None
            return lookup_dotted(plugins.get(plugin_name, {}), path)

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
            current[parts[-1]] = copy.deepcopy(value)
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

    def snapshot(self) -> ConfigSnapshot:
        with self._lock:
            return self._snapshot_locked()

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _read_source_unlocked(self, path: Path) -> _SourceRead:
        try:
            with path.open("rb") as handle:
                initial_stat  = os.fstat(handle.fileno())
                observed_size = initial_stat.st_size
                raw           = handle.read(_MAX_CONFIG_SOURCE_BYTES + 1)
                final_stat    = os.fstat(handle.fileno())
                path_stat     = path.stat()
        except FileNotFoundError:
            return _SourceRead(ConfigSourceStatus.MISSING, MISSING_ETAG)
        except OSError as exc:
            error = ConfigLoadError(path, exc)
            token = f"unavailable:{type(exc).__name__}:{getattr(exc, 'errno', None)}"
            return _SourceRead(ConfigSourceStatus.UNAVAILABLE, token, error=error)

        changed_during_read = (
            not os.path.samestat(final_stat, path_stat)
            or initial_stat.st_size != final_stat.st_size
            or initial_stat.st_mtime_ns != final_stat.st_mtime_ns
            or (final_stat.st_size <= _MAX_CONFIG_SOURCE_BYTES and len(raw) != final_stat.st_size)
        )
        if changed_during_read:
            token = f"volatile:{final_stat.st_size}:{final_stat.st_mtime_ns}:{_payload_etag(raw)}"
            error = ConfigLoadError(f"Configuration at {path} changed while it was being read")
            return _SourceRead(ConfigSourceStatus.UNAVAILABLE, token, error=error)

        if len(raw) > _MAX_CONFIG_SOURCE_BYTES:
            token = f"oversize:{observed_size}:{_payload_etag(raw)}"
            error = ConfigLoadError(
                f"Configuration at {path} exceeds {_MAX_CONFIG_SOURCE_BYTES} bytes"
            )
            return _SourceRead(
                ConfigSourceStatus.INVALID,
                token,
                error=error,
            )

        etag = _payload_etag(raw)
        try:
            decoded = raw.decode("utf-8")
            value = json.loads(decoded, parse_constant=_reject_json_constant)
            if not isinstance(value, dict):
                raise ValueError("top-level JSON value must be an object")
            if path == self.config_path:
                value = _validate_runtime_config(value)
                if persona_file := (value.get("persona_file") or "").strip():
                    value["persona_file"] = str(self.config_path.resolve().parent / persona_file)
                elif "persona_file" in value:
                    value["persona_file"] = ""
            # JSON 指数溢出会得到无穷大。对解析器交出的独占数据树检查一次。
            _checked_config_value(value)
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
            TypeError,
            RecursionError,
            ConfigLoadError,
        ) as exc:
            error = exc if isinstance(exc, ConfigLoadError) else ConfigLoadError(path, exc)
            return _SourceRead(
                ConfigSourceStatus.INVALID,
                etag,
                error=error,
            )
        return _SourceRead(
            ConfigSourceStatus.VALID,
            etag,
            value=value,
        )

    def _write_secrets_unlocked(
        self,
        candidate: Mapping[str, Any],
        *,
        expected_etag: str,
    ) -> _SourceRead:
        # 管理器持有密钥路径锁，先验证新内容和当前磁盘版本，再原子发布。
        _checked_config_value(candidate)
        payload = json.dumps(candidate, ensure_ascii=False, indent="\t", allow_nan=False).encode(
            "utf-8"
        )
        if len(payload) > _MAX_CONFIG_SOURCE_BYTES:
            raise ValueError(f"secrets exceed {_MAX_CONFIG_SOURCE_BYTES} bytes")
        if self._read_source_unlocked(self.secrets_path).etag != expected_etag:
            raise ConfigLoadError("secrets changed on disk before commit")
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
        return _SourceRead(
            ConfigSourceStatus.VALID,
            _payload_etag(payload),
            value=json.loads(payload),
        )

    @staticmethod
    def _secret_source_error(source: _SourceRead) -> ConfigLoadError:
        if source.error is not None:
            return source.error
        return ConfigLoadError(
            f"Refusing to mutate secrets while primary source is {source.status.value}"
        )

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
                field_errors = len(field_errors) or None,
            )
        )
        for field, error_type in field_errors[:_MAX_LOGGED_FIELD_ERRORS]:
            logger.error(
                LogEvent("config.field.invalid", source=name, field=field, error_type=error_type)
            )


__all__ = [
    "ConfigLoadError",
    "ConfigManager",
    "ConfigSnapshot",
    "ConfigSourceStatus",
    "freeze_config_mapping",
    "lookup_dotted",
    "materialize_snapshot_value",
    "secret_path_parts",
]
