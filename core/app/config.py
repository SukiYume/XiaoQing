"""加载、校验配置与密钥，发布只读快照并保存密钥变更。"""

from __future__ import annotations

import copy
import hashlib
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
from typing import Annotated, Any, TypeVar, cast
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
)

from core.channels import BUILTINS, builtin_adapter
from core.runtime.config import (
    ConfigSnapshot,
    PluginExecutionSettings,
    checked_config_value,
    freeze_config_mapping,
)
from core.runtime.identity import admin_accounts
from core.sdk.address import channel_name, format_owner_id, parse_owner_id
from core.shared.atomic_store import (
    MISSING_ETAG,
    atomic_write_bytes,
    keyed_path_lock,
    protect_directory,
)
from core.shared.config import (
    ConfigSourceStatus,
    lookup_dotted,
    materialize_snapshot_value,
    secret_path_parts,
)
from core.shared.constants import VALID_PLUGIN_NAME_PATTERN
from core.shared.exceptions import ConfigLoadError
from core.shared.log import LogEvent, LoggingSettings, exception_chain

T = TypeVar("T")

_MAX_CONFIG_SOURCE_BYTES = 8 * 1024 * 1024
_MAX_LOGGED_FIELD_ERRORS = 20

logger = logging.getLogger(__name__)


class _PluginExecutionConfigSchema(PluginExecutionSettings):
    global_sync_queue_limit: int | None = Field(default=None, ge=1, le=100000)
    overrides              : dict[str, PluginExecutionSettings] | None = None

    @field_validator("overrides")
    @classmethod
    def _validate_override_names(
        cls, value: dict[str, PluginExecutionSettings] | None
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


class _RuntimeConfigSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    max_concurrency        : int | None = Field(default=None, ge=1, le=1024)
    session_timeout        : float | None = Field(default=None, gt=0, le=604800)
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


@dataclass(frozen=True, slots=True)
class _SourceRead:
    status: ConfigSourceStatus
    etag  : str
    value : dict[str, Any] | None  = None
    error : ConfigLoadError | None = None


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON number is not permitted: {value}")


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


def _payload_etag(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class ConfigManager:
    """配置管理器"""

    def __init__(
        self,
        config_path: Path,
        secrets_path: Path,
        *,
        channel_schemas: Mapping[str, type[BaseModel]] | None = None,
    ) -> None:
        self.channel_schemas = channel_schemas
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
    def channel_credentials(self) -> Mapping[str, Any]:
        with self._lock:
            if self._secrets_source.status is not ConfigSourceStatus.VALID:
                return {}
            secrets = self._secrets_view
            if "channels" in secrets:
                channels = secrets["channels"]
                if not isinstance(channels, Mapping) or any(
                    not isinstance(credentials, Mapping) for credentials in channels.values()
                ):
                    raise ConfigLoadError(
                        "secrets.channels must map channel IDs to credential objects"
                    )
                return channels
            return {}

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

    def _replace_snapshot(self, config: Mapping[str, Any], secrets: Mapping[str, Any]) -> None:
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
            if keys[0] in {"admin_user_ids", "channels"}:
                admin_accounts(candidate)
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
            return _SourceRead(ConfigSourceStatus.INVALID, token, error=error)

        etag = _payload_etag(raw)
        try:
            decoded = raw.decode("utf-8")
            value = json.loads(decoded, parse_constant=_reject_json_constant)
            if not isinstance(value, dict):
                raise ValueError("top-level JSON value must be an object")
            if path == self.config_path:
                value = normalize_config(value, self.channel_schemas)
                if persona_file := (value.get("persona_file") or "").strip():
                    value["persona_file"] = str(self.config_path.resolve().parent / persona_file)
                elif "persona_file" in value:
                    value["persona_file"] = ""
            # JSON 指数溢出会得到无穷大。对解析器交出的独占数据树检查一次。
            checked_config_value(value)
        except (
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
            TypeError,
            RecursionError,
            ConfigLoadError,
        ) as exc:
            error = exc if isinstance(exc, ConfigLoadError) else ConfigLoadError(path, exc)
            return _SourceRead(ConfigSourceStatus.INVALID, etag, error=error)
        return _SourceRead(ConfigSourceStatus.VALID, etag, value=value)

    def _write_secrets_unlocked(
        self, candidate: Mapping[str, Any], *, expected_etag: str
    ) -> _SourceRead:
        # 管理器持有密钥路径锁，先验证新内容和当前磁盘版本，再原子发布。
        checked_config_value(candidate)
        payload = _encode_secrets(candidate)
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
            ConfigSourceStatus.VALID, _payload_etag(payload), value=json.loads(payload)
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


__all__ = ["ConfigLoadError", "ConfigManager", "normalize_config"]
