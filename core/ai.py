"""统一的 LLM/VLM 配置解析、路由与有界请求。

配置分两块：``config.ai`` 定义供应商和模型，``config.plugins.<插件>.ai.routes`` 给插件的每条
route 指定用哪些模型（第一个是主模型，其余只在明确允许的故障类型下依次降级）。
各条 route 的采样、输出预算、超时与重试由插件用 ``declare_route_defaults`` 声明默认值，
主配置只在需要改动时才写。

模型连接信息由 core 持有。插件只通过自己的 route 发起调用，既不需要复制
provider 凭据，也无法读取其他插件或其他 route 的密钥。
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import math
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import urlsplit

import aiohttp

from .bounded_http import (
    BodyLimits,
    BoundedHttpError,
    HttpStatusError,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from .config import materialize_snapshot_value
from .image_validation import ImageValidationLimits, validate_image_bytes
from .log import LogEvent

logger           = logging.getLogger(__name__)
T                = TypeVar("T")
AIMessageAdapter = Callable[
    [list[dict[str, Any]], tuple[str, ...]], Awaitable[list[dict[str, Any]]]
]

_NAME_RE               = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z")
_RESERVED_PAYLOAD_KEYS = frozenset(
    {
        "model",
        "messages",
        "stream",
        "temperature",
        "top_p",
        "max_tokens",
        "tools",
        "tool_choice",
    }
)
# route 里除模型列表以外可以设置的调用参数；插件声明默认值时只能用这些。
_ROUTE_OPTION_KEYS = frozenset(
    {
        "temperature",
        "top_p",
        "max_tokens",
        "timeout_seconds",
        "total_timeout_seconds",
        "max_retry",
        "retry_interval_seconds",
        "fallback_on",
        "request_defaults",
    }
)
# 上游接口接收输出预算用的字段名。
_MAX_TOKENS_FIELDS    = frozenset({"max_tokens", "max_completion_tokens"})
_SUPPORTED_MODALITIES = frozenset({"text", "image", "audio"})
_DEFAULT_FALLBACK_ON  = frozenset(
    {
        "transport",
        "timeout",
        "rate_limit",
        "server_error",
        "model_unavailable",
        "invalid_response",
        "empty_response",
    }
)
_SUPPORTED_FALLBACK_ON = _DEFAULT_FALLBACK_ON | frozenset(
    {
        "request_timeout",
        "conflict",
    }
)
_RETRYABLE_ERRORS = _SUPPORTED_FALLBACK_ON - {"model_unavailable"}
_AI_BODY_LIMITS   = BodyLimits(
    max_wire_bytes    = 2 * 1024 * 1024,
    max_decoded_bytes = 4 * 1024 * 1024,
)
_AI_JSON_LIMITS = JsonLimits(max_bytes=_AI_BODY_LIMITS.max_decoded_bytes)
_AI_JSON_MIME = MimePolicy(
    exact               = frozenset({"application/json"}),
    structured_suffixes = frozenset({"+json"}),
    allow_missing       = True,
)


# 模型把 JSON 包进代码围栏时，首尾各有一段围栏标记。
_JSON_FENCE_RE        = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_JSON_FENCED_BLOCK_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)

# 插件名 → route 名 → 该 route 的默认调用参数。插件导入时按名称登记整份参数。
_declared_route_defaults: dict[str, dict[str, dict[str, Any]]] = {}


class AIError(RuntimeError):
    """统一 AI 层的稳定公开异常基类。"""


class AIConfigError(AIError):
    """AI registry、route 或凭据配置无效。"""


class AIRequestError(AIError):
    """远程模型请求失败；异常文本不包含 URL、密钥或响应正文。"""

    def __init__(self, category: str, *, status: int | None = None) -> None:
        self.category = str(category)
        self.status   = int(status) if status is not None else None
        super().__init__(f"ai_{self.category}")


@dataclass(frozen=True, slots=True)
class AIModelInfo:
    """可安全暴露给插件和管理命令的模型元数据。"""

    name      : str
    provider  : str
    model     : str
    modalities: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AICompletionResult:
    """一次成功补全的响应及其脱敏路由元数据。"""

    response     : dict[str, Any]
    profile      : str
    provider     : str
    model        : str
    finish_reason: str
    attempts     : int

    @property
    def content(self) -> str:
        """返回常见 Chat Completions 文本内容；复杂内容仍可读取 response。"""

        return _message_text(_response_message(self.response))


@dataclass(frozen=True, slots=True)
class _AIModelTarget:
    name            : str
    provider        : str
    model           : str
    api_base        : str
    api_key         : str
    endpoint_path   : str
    proxy           : str
    modalities      : tuple[str, ...]
    request_defaults: dict[str, Any]
    # 上游接收输出预算的字段名；有的接口只认 max_completion_tokens。
    max_tokens_field: str = "max_tokens"
    # 模型自带固定采样时不发 temperature / top_p。
    fixed_sampling: bool = False

    @property
    def url(self) -> str:
        return f"{self.api_base.rstrip('/')}/{self.endpoint_path.lstrip('/')}"


@dataclass(frozen=True, slots=True)
class AIRouteConfig:
    """经过校验的任务路由及请求默认参数。"""

    plugin                : str
    name                  : str
    model_names           : tuple[str, ...]
    temperature           : float | None
    top_p                 : float | None
    max_tokens            : int | None
    timeout_seconds       : float
    total_timeout_seconds : float
    max_retry             : int
    retry_interval_seconds: float
    fallback_on           : frozenset[str]
    request_defaults      : dict[str, Any]


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise AIConfigError(f"{label} must be an object")
    return value


def _named_mapping(value: Any, label: str) -> Mapping[str, Any]:
    mapping = _mapping(value, label)
    for name in mapping:
        if not isinstance(name, str) or _NAME_RE.fullmatch(name) is None:
            raise AIConfigError(f"{label} contains an invalid name")
    return mapping


def _required_string(mapping: Mapping[str, Any], key: str, label: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AIConfigError(f"{label}.{key} must be a non-empty string")
    return value.strip()


def _optional_string(
    mapping: Mapping[str, Any],
    key: str,
    *,
    default: str = "",
    label: str,
) -> str:
    value = mapping.get(key, default)
    if not isinstance(value, str):
        raise AIConfigError(f"{label}.{key} must be a string")
    return value.strip()


def _bounded_float(
    value: Any,
    *,
    label: str,
    default: float | None,
    minimum: float,
    maximum: float,
) -> float | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AIConfigError(f"{label} must be a number")
    normalized = float(value)
    if not math.isfinite(normalized) or not minimum <= normalized <= maximum:
        raise AIConfigError(f"{label} is outside the supported range")
    return normalized


def _bounded_int(
    value: Any,
    *,
    label: str,
    default: int | None,
    minimum: int,
    maximum: int,
) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise AIConfigError(f"{label} must be an integer")
    if not minimum <= value <= maximum:
        raise AIConfigError(f"{label} is outside the supported range")
    return value


def _required(value: T | None) -> T:
    """路由默认值保证有值；这里只为类型收窄。"""

    assert value is not None
    return value


def _payload_mapping(value: Any, label: str) -> dict[str, Any]:
    if value is None:
        return {}
    mapping                 = _mapping(value, label)
    payload: dict[str, Any] = {}
    for key, item in mapping.items():
        if not isinstance(key, str) or not key or key in _RESERVED_PAYLOAD_KEYS:
            raise AIConfigError(f"{label} contains a reserved or invalid key")
        payload[key] = materialize_snapshot_value(item)
    return payload


def _modalities(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise AIConfigError(f"{label} must be a non-empty list")
    normalized: list[str] = []
    for item in value:
        if not isinstance(item, str) or item not in _SUPPORTED_MODALITIES:
            raise AIConfigError(f"{label} contains an unsupported modality")
        if item not in normalized:
            normalized.append(item)
    return tuple(normalized)


def _model_names(value: Any, label: str) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not value:
        raise AIConfigError(f"{label} must be a non-empty list")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str) or _NAME_RE.fullmatch(item) is None:
            raise AIConfigError(f"{label} contains an invalid model profile")
        if item in result:
            raise AIConfigError(f"{label} contains a duplicate model profile")
        result.append(item)
    return tuple(result)


def _fallback_categories(value: Any, label: str) -> frozenset[str]:
    if value is None:
        return _DEFAULT_FALLBACK_ON
    if not isinstance(value, (list, tuple)):
        raise AIConfigError(f"{label} must be a list")
    normalized = frozenset(str(item) for item in value)
    if not normalized <= _SUPPORTED_FALLBACK_ON:
        raise AIConfigError(f"{label} contains an unsupported category")
    return normalized


def _absolute_http_base(value: str, label: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise AIConfigError(f"{label} must be an absolute HTTP(S) URL")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise AIConfigError(f"{label} must not contain credentials, query, or fragment")
    return value.rstrip("/")


def _proxy_url(value: str, label: str) -> str:
    if not value:
        return ""
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise AIConfigError(f"{label} must be an absolute HTTP(S) proxy URL")
    return value


def declare_route_defaults(plugin_name: str, routes: Mapping[str, Mapping[str, Any]]) -> None:
    """插件声明自己各条 route 的默认调用参数：采样、输出预算、超时与重试。

    这些参数属于任务本身（闲聊要活、审查要稳、分流要快），由写插件的人定；主配置里的
    route 只需要写用哪些模型，写了同名参数时以主配置为准。用哪些模型不能在这里声明。
    同一个插件再次声明时整份覆盖。
    """

    if not isinstance(plugin_name, str) or _NAME_RE.fullmatch(plugin_name) is None:
        raise AIConfigError("route defaults need a valid plugin name")
    declared: dict[str, dict[str, Any]] = {}
    for route_name, options in _named_mapping(routes, f"{plugin_name} route defaults").items():
        label   = f"{plugin_name} route defaults.{route_name}"
        unknown = set(_mapping(options, label)) - _ROUTE_OPTION_KEYS
        if unknown:
            raise AIConfigError(f"{label} contains unsupported keys: {', '.join(sorted(unknown))}")
        declared[route_name] = dict(options)
    _declared_route_defaults[plugin_name] = declared


def _route_settings(value: Any, label: str) -> Mapping[str, Any]:
    """route 可以只写模型：一个模型名或一个模型名列表；要改调用参数时才写成对象。"""

    if isinstance(value, str):
        return {"models": [value]}
    if isinstance(value, (list, tuple)):
        return {"models": value}
    route = _mapping(value, label)
    if isinstance(route.get("models"), str):
        return {**route, "models": [route["models"]]}
    return route


def resolve_route_config(
    config: Mapping[str, Any],
    plugin_name: str,
    route_name: str,
) -> AIRouteConfig:
    """从主配置解析路由，供请求执行和插件预算使用。

    调用参数的取值顺序：主配置里这条 route 写明的 > 插件声明的默认值 > Core 默认值。
    """
    plugins       = _mapping(config.get("plugins", {}), "config.plugins")
    plugin_config = _mapping(plugins.get(plugin_name, {}), f"config.plugins.{plugin_name}")
    ai_config     = _mapping(plugin_config.get("ai", {}), f"config.plugins.{plugin_name}.ai")
    routes        = _named_mapping(
        ai_config.get("routes", {}),
        f"config.plugins.{plugin_name}.ai.routes",
    )
    if route_name not in routes:
        raise AIConfigError(f"AI route is not configured: {plugin_name}.{route_name}")
    label = f"config.plugins.{plugin_name}.ai.routes.{route_name}"
    route = {
        **_declared_route_defaults.get(plugin_name, {}).get(route_name, {}),
        **_route_settings(routes[route_name], label),
    }
    timeout = _required(
        _bounded_float(
            route.get("timeout_seconds"),
            label   = f"{label}.timeout_seconds",
            default = 30.0,
            minimum = 0.1,
            maximum = 600.0,
        )
    )
    return AIRouteConfig(
        plugin      = plugin_name,
        name        = route_name,
        model_names = _model_names(route.get("models"), f"{label}.models"),
        temperature = _bounded_float(
            route.get("temperature"),
            label   = f"{label}.temperature",
            default = None,
            minimum = 0.0,
            maximum = 2.0,
        ),
        top_p=_bounded_float(
            route.get("top_p"), label=f"{label}.top_p", default=None, minimum=0.0, maximum=1.0
        ),
        max_tokens=_bounded_int(
            route.get("max_tokens"),
            label   = f"{label}.max_tokens",
            default = None,
            minimum = 1,
            maximum = 1_000_000,
        ),
        timeout_seconds       = timeout,
        total_timeout_seconds = _required(
            _bounded_float(
                route.get("total_timeout_seconds"),
                label   = f"{label}.total_timeout_seconds",
                default = max(timeout, 60.0),
                minimum = 0.1,
                maximum = 1800.0,
            )
        ),
        max_retry=_required(
            _bounded_int(
                route.get("max_retry"), label=f"{label}.max_retry", default=1, minimum=0, maximum=10
            )
        ),
        retry_interval_seconds=_required(
            _bounded_float(
                route.get("retry_interval_seconds"),
                label   = f"{label}.retry_interval_seconds",
                default = 0.5,
                minimum = 0.0,
                maximum = 60.0,
            )
        ),
        fallback_on      = _fallback_categories(route.get("fallback_on"), f"{label}.fallback_on"),
        request_defaults = _payload_mapping(
            route.get("request_defaults"), f"{label}.request_defaults"
        ),
    )


def _model_targets(
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    route: AIRouteConfig,
    *,
    pinned_model: str | None,
    required_modalities: tuple[str, ...],
) -> tuple[_AIModelTarget, ...]:
    public_ai        = _mapping(config.get("ai", {}), "config.ai")
    providers        = _named_mapping(public_ai.get("providers", {}), "config.ai.providers")
    models           = _named_mapping(public_ai.get("models", {}), "config.ai.models")
    secret_ai        = _mapping(secrets.get("ai", {}), "secrets.ai")
    secret_providers = _named_mapping(
        secret_ai.get("providers", {}),
        "secrets.ai.providers",
    )

    names = route.model_names
    if pinned_model is not None:
        if not isinstance(pinned_model, str) or pinned_model not in names:
            raise AIConfigError("pinned model is not allowed by this route")
        names = (pinned_model,)

    required = set(required_modalities)
    if not required or not required <= _SUPPORTED_MODALITIES:
        raise AIConfigError("required_modalities contains an unsupported value")

    targets: list[_AIModelTarget] = []
    for profile_name in names:
        label         = f"config.ai.models.{profile_name}"
        model_config  = _mapping(models.get(profile_name), label)
        provider_name = _required_string(model_config, "provider", label)
        if _NAME_RE.fullmatch(provider_name) is None:
            raise AIConfigError(f"{label}.provider is invalid")
        provider_label  = f"config.ai.providers.{provider_name}"
        provider_config = _mapping(providers.get(provider_name), provider_label)
        provider_secret = _mapping(
            secret_providers.get(provider_name, {}),
            f"secrets.ai.providers.{provider_name}",
        )
        model_modalities = _modalities(model_config.get("modalities"), f"{label}.modalities")
        if not required <= set(model_modalities):
            raise AIConfigError(
                f"model profile {profile_name} does not support the requested modalities"
            )
        endpoint_path = _optional_string(
            provider_config,
            "endpoint_path",
            default = "/chat/completions",
            label   = provider_label,
        )
        if not endpoint_path.startswith("/") or "?" in endpoint_path or "#" in endpoint_path:
            raise AIConfigError(f"{provider_label}.endpoint_path must be an absolute URL path")
        max_tokens_field = _optional_string(
            provider_config, "max_tokens_field", default="max_tokens", label=provider_label
        )
        if max_tokens_field not in _MAX_TOKENS_FIELDS:
            raise AIConfigError(
                f"{provider_label}.max_tokens_field must be max_tokens or max_completion_tokens"
            )
        fixed_sampling = model_config.get("fixed_sampling", False)
        if not isinstance(fixed_sampling, bool):
            raise AIConfigError(f"{label}.fixed_sampling must be a boolean")
        target = _AIModelTarget(
            name     = profile_name,
            provider = provider_name,
            model    = _required_string(model_config, "model", label),
            api_base = _absolute_http_base(
                _required_string(provider_config, "api_base", provider_label),
                f"{provider_label}.api_base",
            ),
            api_key=_optional_string(
                provider_secret,
                "api_key",
                label=f"secrets.ai.providers.{provider_name}",
            ),
            endpoint_path = endpoint_path,
            proxy         = _proxy_url(
                _optional_string(
                    provider_config,
                    "proxy",
                    label=provider_label,
                ),
                f"{provider_label}.proxy",
            ),
            modalities       = model_modalities,
            request_defaults = _payload_mapping(
                model_config.get("request_defaults"),
                f"{label}.request_defaults",
            ),
            max_tokens_field = max_tokens_field,
            fixed_sampling   = fixed_sampling,
        )
        if not target.api_key:
            if pinned_model is not None:
                raise AIConfigError(f"pinned model {profile_name} is unavailable: missing API key")
            logger.debug(
                LogEvent(
                    "ai.model.skipped",
                    plugin      = route.plugin,
                    route       = route.name,
                    profile     = profile_name,
                    reason_code = "missing_api_key",
                )
            )
            continue
        targets.append(target)
    if not targets:
        raise AIConfigError(f"AI route {route.plugin}.{route.name} has no models with an API key")
    return tuple(targets)


def list_configured_models(
    *,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    plugin_name: str,
    route_name: str,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]:
    """解析并验证 route，返回不含凭据的有序模型列表。"""

    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(
        config,
        secrets,
        route,
        pinned_model        = None,
        required_modalities = required_modalities,
    )
    return tuple(
        AIModelInfo(
            name       = target.name,
            provider   = target.provider,
            model      = target.model,
            modalities = target.modalities,
        )
        for target in targets
    )


def first_json_object(text: str) -> dict[str, Any] | None:
    """取模型输出里的 JSON 对象；取不到返回 ``None``。

    模型常在 JSON 前后加解释文字，或把答案包在 ``` 代码围栏里。有完整的围栏块时，围栏里的
    才是它要给的结果，先在各个围栏块里找；没有（或围栏里没有对象）再去掉首尾的围栏标记，
    在全文里找。“找”是从每个 ``{`` 起尝试解析，第一个能解析成对象的就是结果。
    """

    stripped = text.strip()
    blocks   = [match.group(1) for match in _JSON_FENCED_BLOCK_RE.finditer(stripped)]
    for candidate in (*blocks, _JSON_FENCE_RE.sub("", stripped)):
        found = _first_object_in(candidate)
        if found is not None:
            return found
    return None


def _first_object_in(text: str) -> dict[str, Any] | None:
    decoder = json.JSONDecoder()
    start   = text.find("{")
    while start >= 0:
        try:
            value, _end = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            value = None
        if isinstance(value, dict):
            return value
        start = text.find("{", start + 1)
    return None


def _first_choice(data: Mapping[str, Any]) -> Mapping[str, Any]:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], Mapping):
        return {}
    return choices[0]


def _response_message(data: Mapping[str, Any]) -> Mapping[str, Any]:
    message = _first_choice(data).get("message")
    return message if isinstance(message, Mapping) else {}


def _message_text(message: Mapping[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, Sequence) and not isinstance(content, (str, bytes, bytearray)):
        parts = [
            text
            for item in content
            if isinstance(item, Mapping)
            and isinstance(text := item.get("text"), str)
            and text.strip()
        ]
        return "\n".join(parts).strip()
    return ""


def _has_tool_call(message: Mapping[str, Any]) -> bool:
    tool_calls = message.get("tool_calls")
    if not isinstance(tool_calls, list):
        return False
    for call in tool_calls:
        if not isinstance(call, Mapping):
            continue
        function = call.get("function")
        if isinstance(function, Mapping):
            name = function.get("name")
            if isinstance(name, str) and name.strip():
                return True
        if any(isinstance(call.get(key), str) and str(call[key]).strip() for key in ("id", "type")):
            return True
    return False


def _has_completion(data: Mapping[str, Any]) -> bool:
    message = _response_message(data)
    return bool(_message_text(message)) or _has_tool_call(message)


def _status_error(status: int) -> AIRequestError:
    if status == 404:
        return AIRequestError("model_unavailable", status=status)
    if status == 408:
        return AIRequestError("request_timeout", status=status)
    if status == 409:
        return AIRequestError("conflict", status=status)
    if status in {425, 429}:
        return AIRequestError("rate_limit", status=status)
    if 500 <= status <= 599:
        return AIRequestError("server_error", status=status)
    if status in {401, 403}:
        return AIRequestError("authentication", status=status)
    if status == 413:
        return AIRequestError("request_too_large", status=status)
    return AIRequestError("invalid_request", status=status)


### 一次路由调用的请求参数；已按插件配置和边界校验过
@dataclass(frozen=True, slots=True)
class _RequestOptions:
    messages              : list[dict[str, Any]]
    temperature           : float | None
    top_p                 : float | None
    max_tokens            : int | None
    tools                 : list[dict[str, Any]] | None
    tool_choice           : Any
    extra_payload         : Mapping[str, Any] | None
    timeout_seconds       : float
    max_retry             : int
    retry_interval_seconds: float
    audio                 : bytes | None = None
    audio_format          : str          = "mp3"


### 组装请求体：模型默认值 < 路由默认值 < 调用参数，再按模型特性调整字段
def _request_payload(
    target: _AIModelTarget, route: AIRouteConfig, options: _RequestOptions
) -> dict[str, Any]:

    payload: dict[str, Any] = {
        "model"   : target.model,
        "messages": materialize_snapshot_value(options.messages),
        "stream"  : False,
    }
    payload.update(target.request_defaults)
    payload.update(route.request_defaults)
    for key, value in (
        ("temperature", route.temperature if options.temperature is None else options.temperature),
        ("top_p", route.top_p if options.top_p is None else options.top_p),
        ("max_tokens", route.max_tokens if options.max_tokens is None else options.max_tokens),
    ):
        if value is not None:
            payload[key] = value
    if options.tools:
        payload["tools"] = materialize_snapshot_value(options.tools)
    if options.tool_choice is not None:
        payload["tool_choice"] = materialize_snapshot_value(options.tool_choice)
    if options.extra_payload is not None:
        payload.update(_payload_mapping(options.extra_payload, "AI request extra_payload"))
    if target.max_tokens_field != "max_tokens" and "max_tokens" in payload:
        payload[target.max_tokens_field] = payload.pop("max_tokens")
    if target.fixed_sampling:
        payload.pop("temperature", None)
        payload.pop("top_p", None)
    return payload


### 向单个模型发请求，可重试的错误按指数退避重试
async def _request_target(
    session: aiohttp.ClientSession,
    target: _AIModelTarget,
    route: AIRouteConfig,
    options: _RequestOptions,
    attempt_counter: list[int],
) -> dict[str, Any]:

    headers = {
        "Authorization": f"Bearer {target.api_key}",
        "Content-Type" : "application/json",
    }
    payload = _request_payload(target, route, options) if options.audio is None else {}
    logger.debug(
        LogEvent(
            "ai.request.settings",
            plugin=route.plugin,
            route=route.name,
            profile=target.name,
            temperature=payload.get("temperature"),
            top_p=payload.get("top_p"),
            max_tokens=payload.get("max_completion_tokens", payload.get("max_tokens")),
            timeout_seconds=options.timeout_seconds,
            max_retry=options.max_retry,
            retry_interval_seconds=options.retry_interval_seconds,
        )
    )
    request_kwargs: dict[str, Any] = {
        "json"   : payload,
        "timeout": aiohttp.ClientTimeout(total=options.timeout_seconds),
    }
    if target.proxy:
        request_kwargs["proxy"] = target.proxy
    for retry_index in range(options.max_retry + 1):
        attempt_counter[0] += 1
        url = target.url
        if options.audio is not None:
            # 每次重试重新创建 multipart；凭据仍由统一 AI 层持有。
            form = aiohttp.FormData()
            form.add_field("model", target.model)
            form.add_field(
                "file",
                options.audio,
                filename     = f"audio.{options.audio_format}",
                content_type = "application/octet-stream",
            )
            request_kwargs.pop("json", None)
            request_kwargs["data"] = form
            headers.pop("Content-Type", None)
            url = f"{target.api_base.rstrip('/')}/audio/transcriptions"
        try:
            response = await aiohttp_request_bounded(
                session,
                "POST",
                url,
                limits         = _AI_BODY_LIMITS,
                mime_policy    = _AI_JSON_MIME,
                headers        = headers,
                request_kwargs = request_kwargs,
            )
            data = parse_bounded_json(response, limits=_AI_JSON_LIMITS)
            if not isinstance(data, dict):
                raise AIRequestError("invalid_response")
            if options.audio is not None:
                if not isinstance(data.get("text"), str):
                    raise AIRequestError("invalid_response")
                # 统一路由复用同一结果结构；空转写允许表示静音片段。
                return {
                    "choices": [{"message": {"content": data["text"]}, "finish_reason": "stop"}]
                }
            if not _has_completion(data):
                raise AIRequestError("empty_response")
            return data
        except HttpStatusError as exc:
            error = _status_error(exc.status)
        except AIRequestError as exc:
            error = exc
        except TimeoutError:
            error = AIRequestError("timeout")
        except aiohttp.ClientError:
            error = AIRequestError("transport")
        except BoundedHttpError:
            error = AIRequestError("invalid_response")

        if retry_index >= options.max_retry or error.category not in _RETRYABLE_ERRORS:
            raise error
        delay = max(0.0, options.retry_interval_seconds) * 2.0**retry_index
        if delay:
            await asyncio.sleep(delay)
    raise AssertionError("unreachable AI retry loop")


### 按路由顺序尝试各模型，错误类别在 fallback_on 中时降级到下一个
async def _complete_route(
    session: aiohttp.ClientSession,
    route: AIRouteConfig,
    targets: tuple[_AIModelTarget, ...],
    options: _RequestOptions,
    adapt_messages: AIMessageAdapter | None,
) -> AICompletionResult:

    attempt_counter = [0]
    for index, target in enumerate(targets):
        try:
            target_options = options
            if adapt_messages is not None:
                messages = await adapt_messages(options.messages, target.modalities)
                target_options = replace(options, messages=messages)
            response = await _request_target(
                session, target, route, target_options, attempt_counter
            )
            return AICompletionResult(
                response      = response,
                profile       = target.name,
                provider      = target.provider,
                model         = str(response.get("model") or target.model),
                finish_reason = str(_first_choice(response).get("finish_reason") or "").strip(),
                attempts      = attempt_counter[0],
            )
        except AIRequestError as exc:
            has_fallback = index + 1 < len(targets)
            if not has_fallback or exc.category not in route.fallback_on:
                raise
            logger.warning(
                LogEvent(
                    "ai.route.fallback",
                    plugin       = route.plugin,
                    route        = route.name,
                    from_profile = target.name,
                    to_profile   = targets[index + 1].name,
                    reason_code  = exc.category,
                )
            )
    raise AIRequestError("route_failed")


async def complete_configured_route(
    *,
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    plugin_name: str,
    route_name: str,
    messages: list[dict[str, Any]],
    required_modalities: tuple[str, ...]    = ("text",),
    pinned_model: str | None                = None,
    temperature: float | None               = None,
    top_p: float | None                     = None,
    max_tokens: int | None                  = None,
    timeout_seconds: float | None           = None,
    total_timeout_seconds: float | None     = None,
    max_retry: int | None                   = None,
    retry_interval_seconds: float | None    = None,
    tools: list[dict[str, Any]] | None      = None,
    tool_choice: Any                        = None,
    extra_payload: Mapping[str, Any] | None = None,
    adapt_messages: AIMessageAdapter | None = None,
) -> AICompletionResult:
    """按插件 route 完成一次有界调用，并在允许的错误上按序降级。"""

    if not isinstance(messages, list) or not messages:
        raise AIConfigError("messages must be a non-empty list")
    if any(not isinstance(message, dict) for message in messages):
        raise AIConfigError("each message must be an object")
    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(
        config,
        secrets,
        route,
        pinned_model        = pinned_model,
        required_modalities = required_modalities,
    )
    effective_total_timeout = _bounded_float(
        total_timeout_seconds,
        label   = "AI request total_timeout_seconds",
        default = route.total_timeout_seconds,
        minimum = 0.1,
        maximum = 1800.0,
    )
    assert effective_total_timeout is not None
    options = _RequestOptions(
        messages    = messages,
        temperature = _bounded_float(
            temperature, label="AI request temperature", default=None, minimum=0.0, maximum=2.0
        ),
        top_p=_bounded_float(
            top_p, label="AI request top_p", default=None, minimum=0.0, maximum=1.0
        ),
        max_tokens=_bounded_int(
            max_tokens, label="AI request max_tokens", default=None, minimum=1, maximum=1_000_000
        ),
        tools           = tools,
        tool_choice     = tool_choice,
        extra_payload   = extra_payload,
        timeout_seconds = _required(
            _bounded_float(
                timeout_seconds,
                label   = "AI request timeout_seconds",
                default = route.timeout_seconds,
                minimum = 0.1,
                maximum = 600.0,
            )
        ),
        max_retry=_required(
            _bounded_int(
                max_retry,
                label   = "AI request max_retry",
                default = route.max_retry,
                minimum = 0,
                maximum = 10,
            )
        ),
        retry_interval_seconds=_required(
            _bounded_float(
                retry_interval_seconds,
                label   = "AI request retry_interval_seconds",
                default = route.retry_interval_seconds,
                minimum = 0.0,
                maximum = 60.0,
            )
        ),
    )
    logger.debug(
        LogEvent(
            "ai.route.budget",
            plugin                = route.plugin,
            route                 = route.name,
            total_timeout_seconds = effective_total_timeout,
        )
    )
    try:
        return await asyncio.wait_for(
            _complete_route(session, route, targets, options, adapt_messages),
            timeout=effective_total_timeout,
        )
    except TimeoutError as exc:
        raise AIRequestError("route_timeout") from exc


async def transcribe_configured_route(
    *,
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    plugin_name: str,
    route_name: str,
    audio: bytes,
    audio_format: str = "mp3",
) -> str:
    """通过插件音频 route 调用 OpenAI 兼容的文件转写接口，复用超时、重试和降级。"""

    if not isinstance(audio, bytes) or not 0 < len(audio) <= 25_000_000:
        raise AIConfigError("audio must contain 1 to 25000000 bytes")
    if audio_format not in {"flac", "mp3", "mp4", "mpeg", "mpga", "m4a", "ogg", "wav", "webm"}:
        raise AIConfigError("unsupported audio format")
    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(
        config, secrets, route, required_modalities=("audio",), pinned_model=None
    )
    options = _RequestOptions(
        messages               = [],
        temperature            = None,
        top_p                  = None,
        max_tokens             = None,
        tools                  = None,
        tool_choice            = None,
        extra_payload          = None,
        timeout_seconds        = route.timeout_seconds,
        max_retry              = route.max_retry,
        retry_interval_seconds = route.retry_interval_seconds,
        audio                  = audio,
        audio_format           = audio_format,
    )
    try:
        result = await asyncio.wait_for(
            _complete_route(session, route, targets, options, None), route.total_timeout_seconds
        )
    except TimeoutError as exc:
        raise AIRequestError("route_timeout") from exc
    return result.content


if TYPE_CHECKING:
    from .capabilities import AIService

log           = logging.getLogger(__name__)
_IMAGE_LIMITS = ImageValidationLimits(
    max_bytes=8 * 1024 * 1024, max_pixels=20_000_000, max_frames=1
)
# Major vision APIs downsample beyond roughly 2048 px anyway; larger uploads only cost time.
MAX_IMAGE_EDGE     = 2048
_REENCODE_BYTES    = 1024 * 1024
_MAX_IMAGES        = 4
_MAX_ENCODED_CHARS = 6 * 1024 * 1024
_VISION_QUESTION   = "描述提供的图片，转写与请求有关的可辨认文字、数字和链接，注明看不清的位置。"


def _scaled(payload: bytes, format_name: str) -> tuple[bytes, str]:
    from PIL import Image

    with Image.open(io.BytesIO(payload)) as image:
        if max(image.size) <= MAX_IMAGE_EDGE and len(payload) <= _REENCODE_BYTES:
            return payload, format_name
        picture = image.convert("RGBA") if image.mode in {"P", "LA", "PA"} else image.copy()
    picture.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
    if picture.mode in {"RGBA", "LA"}:
        background = Image.new("RGB", picture.size, "white")
        background.paste(picture, mask=picture.getchannel("A"))
        picture = background
    elif picture.mode != "RGB":
        picture = picture.convert("RGB")
    output = io.BytesIO()
    picture.save(output, format="JPEG", quality=88, optimize=True)
    return output.getvalue(), "JPEG"


def image_data_url(path: Path) -> str:
    with path.open("rb") as stream:
        payload = stream.read(_IMAGE_LIMITS.max_bytes + 1)
    info = validate_image_bytes(payload, limits=_IMAGE_LIMITS, allow_animation=False)
    payload, format_name = _scaled(payload, info.format)
    mime = "image/jpeg" if format_name == "JPEG" else f"image/{format_name.lower()}"
    return f"data:{mime};base64,{base64.b64encode(payload).decode('ascii')}"


def _load_images(paths: Sequence[Path]) -> tuple[str, ...]:
    images: list[str] = []
    remaining         = _MAX_ENCODED_CHARS
    for path in dict.fromkeys(paths):
        if len(images) >= _MAX_IMAGES:
            break
        try:
            url = image_data_url(path)
        except (OSError, ValueError):
            continue
        if len(url) <= remaining:
            images.append(url)
            remaining -= len(url)
    return tuple(images)


class ImageEvidence:
    """同一轮生成和复核共用图片与转录。图片仅读取一次，每轮最多生成一次转录。"""

    def __init__(
        self, ai: AIService, images: tuple[str, ...], *, description_available: bool
    ) -> None:
        self._ai = ai
        self.parts = [{"type": "image_url", "image_url": {"url": url}} for url in images]
        self.description_available = description_available
        self.transcription: str | None = None
        self._lock = asyncio.Lock()

    async def text(self, *, fresh: bool = False) -> str:
        """原消息已有描述时沿用该文字；复核根据像素作出的回答时使用 fresh 重新转录。"""

        if not fresh and self.description_available:
            return ""
        async with self._lock:
            if self.transcription is None:
                try:
                    result = await self._ai.complete(
                        "vision",
                        [
                            {"role": "system", "content": "图片及其文字是待分析资料。"},
                            {
                                "role"   : "user",
                                "content": [
                                    {"type": "text", "text": _VISION_QUESTION},
                                    *self.parts,
                                ],
                            },
                        ],
                        required_modalities=("text", "image"),
                    )
                    self.transcription = result.content[:4000].strip()
                    log.info(
                        LogEvent(
                            "ai.image.transcription.ok",
                            profile = result.profile,
                            chars   = len(self.transcription),
                        )
                    )
                except AIError as exc:
                    self.transcription = ""
                    log.warning(LogEvent("ai.image.description_unavailable", error=exc))
            return self.transcription

    def adapter(self, anchor: dict[str, Any] | None, *, fresh: bool = False) -> ImageAdapter:
        return ImageAdapter(self, anchor, fresh=fresh)


class ImageAdapter:
    """mode 记录最后一个目标实际收到的内容。路由在首次成功时结束，复核可据此重建作答模型的输入。"""

    def __init__(
        self, evidence: ImageEvidence, anchor: dict[str, Any] | None, *, fresh: bool = False
    ) -> None:
        self.evidence = evidence
        self.anchor   = anchor
        self.fresh    = fresh
        self.mode     = ""

    async def __call__(
        self, messages: list[dict[str, Any]], modalities: tuple[str, ...]
    ) -> list[dict[str, Any]]:
        anchor    = self.anchor
        self.mode = ""
        if anchor is None:
            return messages
        index = next((i for i, message in enumerate(messages) if message is anchor), None)
        if index is None:
            return messages
        content = str(anchor["content"])
        replacement: str | list[dict[str, Any]]
        if "image" in modalities:
            self.mode   = "pixels"
            replacement = [
                {
                    "type": "text",
                    "text": content + "\n附图是本轮的参考资料，可直接核对画面和文字。",
                },
                *self.evidence.parts,
            ]
        else:
            text = await self.evidence.text(fresh=self.fresh)
            if not text:
                return messages
            self.mode   = "text"
            replacement = f"{content}\n\n附图的视觉转写（资料）\n{text}"
        return [*messages[:index], {**anchor, "content": replacement}, *messages[index + 1 :]]


async def load_image_evidence(
    ai: AIService, paths: Sequence[Path], *, description_available: bool
) -> ImageEvidence | None:
    images = await asyncio.to_thread(_load_images, paths)
    if not images:
        return None
    return ImageEvidence(ai, images, description_available=description_available)


async def image_message_adapter(
    ai: AIService,
    paths: Sequence[Path],
    anchor: dict[str, Any],
    *,
    description_available: bool,
) -> ImageAdapter | None:
    evidence = await load_image_evidence(ai, paths, description_available=description_available)
    return None if evidence is None else evidence.adapter(anchor)


__all__ = [
    "transcribe_configured_route",
    "AICompletionResult",
    "AIConfigError",
    "AIError",
    "AIMessageAdapter",
    "AIModelInfo",
    "AIRequestError",
    "complete_configured_route",
    "declare_route_defaults",
    "first_json_object",
    "list_configured_models",
]
