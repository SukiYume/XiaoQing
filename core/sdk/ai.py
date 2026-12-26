"""统一的 LLM/VLM 配置解析、路由与有界请求。

``config.ai`` 分三节：``providers`` 写各家接口的地址，``models`` 给常用模型起简称，``routes`` 写每项
任务按什么顺序尝试哪些模型。模型标识是简称或 ``<供应商>/<上游模型名>``，末尾可带 ``@<思考档位>``。
插件按任务声明采样、预算、超时和重试参数，route 里写了同名参数时以 route 为准。
各家接口表达思考档位的字段、输出预算的字段名和请求路径由 Core 按供应商的协议家族决定；
OpenAI 家族走 Responses 接口，请求和响应在这里与 Chat Completions 的形状互换。
Core 在实际请求时读取供应商凭据。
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
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import SplitResult, urlsplit

import aiohttp

from core.shared.bounded_http import (
    BodyLimits,
    BoundedHttpError,
    HttpStatusError,
    JsonLimits,
    MimePolicy,
    aiohttp_request_bounded,
    parse_bounded_json,
)
from core.shared.config import materialize_snapshot_value
from core.shared.image_validation import ImageValidationLimits, validate_image_bytes
from core.shared.log import LogEvent

if TYPE_CHECKING:
    from core.sdk.capabilities import AIService
    from core.sdk.interfaces import PluginContextProtocol

logger           = logging.getLogger(__name__)
AIMessageAdapter = Callable[
    [list[dict[str, Any]], tuple[str, ...]], Awaitable[list[dict[str, Any]]]
]

_NAME    = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}"
_NAME_RE = re.compile(_NAME + r"\Z")
# 思考档位的各种写法 → 规范写法：none 是写明关闭，on 是开启但不指定强度。
# 一处都没写时档位是空串，怎么请求由协议家族决定。
_THINKING_LEVELS = {
    "none"  : "none",
    "off"   : "none",
    "on"    : "on",
    "low"   : "low",
    "medium": "medium",
    "high"  : "high",
    "xhigh" : "xhigh",
}
# 模型标识：简称，或 <供应商>/<上游模型名>；末尾可带 @<思考档位>。
_MODEL_REF_RE = re.compile(
    rf"(?:(?P<provider>{_NAME})/(?P<model>[A-Za-z0-9][A-Za-z0-9_.:/-]{{0,127}})|(?P<alias>{_NAME}))"
    rf"(?:@(?P<thinking>{'|'.join(_THINKING_LEVELS)}))?\Z"
)
# 协议家族 → 认得出这一家的接口域名；其余的兼容接口都算 openai_chat。
_FAMILY_DOMAINS = {"openai": "openai.com", "deepseek": "deepseek.com", "zhipu": "bigmodel.cn"}
_API_FAMILIES   = (*_FAMILY_DOMAINS, "openai_chat")
_PROVIDER_KEYS  = frozenset({"api_base", "proxy", "api"})
_MODEL_KEYS     = frozenset({"model", "vision", "thinking", "request_defaults"})
# 模型消息里存放 Responses 推理项的键：{"model": 产生它的上游模型名, "items": [推理项, …]}。
# 同一个模型的下一次请求把推理项原样带回；别的接口收不到这个键。
REASONING_ITEMS        = "reasoning_items"
_RESERVED_PAYLOAD_KEYS = frozenset(
    {"model", "messages", "stream", "temperature", "top_p", "max_tokens", "tools", "tool_choice"}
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
_DEFAULT_FALLBACK_ON = frozenset(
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
_SUPPORTED_FALLBACK_ON = _DEFAULT_FALLBACK_ON | frozenset({"request_timeout", "conflict"})
_RETRYABLE_ERRORS      = _SUPPORTED_FALLBACK_ON - {"model_unavailable"}
# 路由和单次请求共用的数值参数：(类型, 下限, 上限)。
_NUMBER_LIMITS = {
    "temperature"           : (float, 0.0, 2.0),
    "top_p"                 : (float, 0.0, 1.0),
    "max_tokens"            : (int, 1, 1_000_000),
    "timeout_seconds"       : (float, 0.1, 600.0),
    "total_timeout_seconds" : (float, 0.1, 1800.0),
    "max_retry"             : (int, 0, 10),
    "retry_interval_seconds": (float, 0.0, 60.0),
}
_STATUS_CATEGORIES = {
    401: "authentication",
    # 账户欠费：这个模型眼下用不了，不重试，换下一个。
    402: "model_unavailable",
    403: "authentication",
    404: "model_unavailable",
    408: "request_timeout",
    409: "conflict",
    413: "request_too_large",
    425: "rate_limit",
    429: "rate_limit",
}
# 上下文超长时各家接口回 400，正文里带下面的标记之一（比较时不分大小写）；只看正文开头这么多字节。
_CONTEXT_OVERFLOW_MARKS = (
    "context_length_exceeded",  # OpenAI 的错误码
    "maximum context length",  # OpenAI、DeepSeek：This model's maximum context length is …
    "context window",  # OpenAI：Your input exceeds the context window of this model
    "prompt is too long",  # Anthropic
    "prompt 超长",  # 智谱的说明
    '"1261"',  # 智谱的业务码：正文把中文写成转义时靠它认
)
_ERROR_BODY_BYTES = 8192
# 400 也要读正文：读了才分得出是不是上下文超长。
_BODY_STATUSES = frozenset({200, 400})
_AI_BODY_LIMITS = BodyLimits(max_wire_bytes=2 * 1024 * 1024, max_decoded_bytes=4 * 1024 * 1024)
# 字符串总长放到和正文一样大：Responses 推理项的密文每个推理 token 约占 110 个字符，
# 想几千个 token 就有几十万字。
_AI_JSON_LIMITS = JsonLimits(
    max_bytes        = _AI_BODY_LIMITS.max_decoded_bytes,
    max_string_chars = _AI_BODY_LIMITS.max_decoded_bytes,
)
_AI_JSON_MIME = MimePolicy(
    exact               = frozenset({"application/json"}),
    structured_suffixes = frozenset({"+json"}),
    allow_missing       = True,
)
# 一次向量请求最多带这么多段文字。向量的每个分量是响应 JSON 里的一个数：3072 维（现有模型里最长的）
# 时一次响应约二十万个数、3.8 MB。
MAX_EMBED_TEXTS = 64
_EMBED_JSON_LIMITS = JsonLimits(max_bytes=_AI_BODY_LIMITS.max_decoded_bytes, max_nodes=200_000)
# 给模型的输出预算在各接口里的字段名，只用来在日志里找到它。
_OUTPUT_BUDGET_KEYS = ("max_tokens", "max_output_tokens")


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
        self.category = category
        self.status   = status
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
    finish_reason: str

    @property
    def content(self) -> str:
        """返回常见 Chat Completions 文本内容；复杂内容仍可读取 response。"""

        return _message_text(_first_choice(self.response).get("message"))


@dataclass(frozen=True, slots=True)
class _ModelDefinition:
    """一个模型标识解析出的定义；``thinking`` 是规范写法（见 ``_THINKING_LEVELS``），没写时是空串。"""

    provider        : str
    model           : str
    thinking        : str
    vision          : bool
    request_defaults: dict[str, Any]


@dataclass(frozen=True, slots=True)
class _AIModelTarget:
    # route 里写的模型标识。
    name    : str
    provider: str
    model   : str
    # 协议家族，``_API_FAMILIES`` 之一。
    api             : str
    api_base        : str
    api_key         : str
    proxy           : str
    modalities      : tuple[str, ...]
    thinking        : str
    request_defaults: dict[str, Any]


@dataclass(frozen=True, slots=True)
class AIRouteConfig:
    """经过校验的任务路由及请求默认参数。"""

    plugin                : str
    name                  : str
    model_names           : tuple[str, ...]
    fallback_on           : frozenset[str]
    request_defaults      : dict[str, Any]
    temperature           : float | None = None
    top_p                 : float | None = None
    max_tokens            : int | None   = None
    timeout_seconds       : float        = 30.0
    total_timeout_seconds : float        = 60.0
    max_retry             : int          = 1
    retry_interval_seconds: float        = 0.5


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


def _optional_string(mapping: Mapping[str, Any], key: str, *, label: str) -> str:
    value = mapping.get(key, "")
    if not isinstance(value, str):
        raise AIConfigError(f"{label}.{key} must be a string")
    return value.strip()


def _numbers(source: Mapping[str, Any], label: str) -> dict[str, Any]:
    """取出 ``source`` 里写明的数值参数，逐项检查类型和范围。"""

    numbers: dict[str, Any] = {}
    for key, (kind, minimum, maximum) in _NUMBER_LIMITS.items():
        value = source.get(key)
        if value is None:
            continue
        accepted = (int, float) if kind is float else (int,)
        if isinstance(value, bool) or not isinstance(value, accepted):
            raise AIConfigError(
                f"{label}.{key} must be a {'number' if kind is float else 'integer'}"
            )
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise AIConfigError(f"{label}.{key} is outside the supported range")
        numbers[key] = kind(value)
    return numbers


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


def _known_keys(mapping: Mapping[str, Any], known: frozenset[str], label: str) -> None:
    unknown = set(mapping) - known
    if unknown:
        raise AIConfigError(f"{label} contains unsupported keys: {', '.join(sorted(unknown))}")


def _thinking(value: Any, label: str) -> str:
    """配置里写的思考档位（布尔值或 ``_THINKING_LEVELS`` 里的写法）的规范写法。"""

    if isinstance(value, bool):
        return "on" if value else "none"
    if isinstance(value, str) and value in _THINKING_LEVELS:
        return _THINKING_LEVELS[value]
    raise AIConfigError(f"{label} must be a boolean or one of {', '.join(_THINKING_LEVELS)}")


def _model_ref(value: Any, label: str) -> re.Match[str]:
    match = _MODEL_REF_RE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise AIConfigError(
            f"{label} must be a model alias or <provider>/<model>, optionally ending in @<thinking>"
        )
    return match


def _model_refs(value: Any, label: str) -> tuple[str, ...]:
    """route 的模型：一个模型标识，或按尝试顺序排的非空列表。"""

    if isinstance(value, str):
        value = (value,)
    if not isinstance(value, (list, tuple)) or not value:
        raise AIConfigError(f"{label} must be a non-empty model list")
    for item in value:
        _model_ref(item, label)
    if len(set(value)) != len(value):
        raise AIConfigError(f"{label} contains a duplicate model")
    return tuple(value)


def _model_definition(models: Mapping[str, Any], ref: str) -> _ModelDefinition:
    """route 里的一个模型标识对应的定义。

    直写的 ``<供应商>/<模型>`` 只看文字、不能看图；简称取 ``config.ai.models`` 里的同名条目，
    条目写成字符串时等同只写了 ``model`` 的对象。思考档位取最先写明的一处：标识末尾的
    ``@<档位>``、条目的 ``thinking``、条目 ``model`` 末尾的 ``@<档位>``；都没写就是空串。
    """

    label                    = f"AI model {ref}"
    written                  = _model_ref(ref, label)
    entry: Mapping[str, Any] = {}
    target                   = written
    if alias := written["alias"]:
        label = f"config.ai.models.{alias}"
        if alias not in models:
            raise AIConfigError(f"{label} is not defined")
        raw   = models[alias]
        entry = {"model": raw} if isinstance(raw, str) else _mapping(raw, label)
        _known_keys(entry, _MODEL_KEYS, label)
        target = _model_ref(entry.get("model"), f"{label}.model")
        if target["alias"]:
            raise AIConfigError(f"{label}.model must be <provider>/<model>")
    vision = entry.get("vision", False)
    if not isinstance(vision, bool):
        raise AIConfigError(f"{label}.vision must be a boolean")
    levels = [
        _thinking(level, f"{label}.thinking")
        for level in (written["thinking"], entry.get("thinking"), target["thinking"])
        if level is not None
    ]
    return _ModelDefinition(
        provider         = target["provider"],
        model            = target["model"],
        thinking         = levels[0] if levels else "",
        vision           = vision,
        request_defaults = _payload_mapping(
            entry.get("request_defaults"), f"{label}.request_defaults"
        ),
    )


def _fallback_categories(value: Any, label: str) -> frozenset[str]:
    if value is None:
        return _DEFAULT_FALLBACK_ON
    if not isinstance(value, (list, tuple)):
        raise AIConfigError(f"{label} must be a list")
    normalized = frozenset(str(item) for item in value)
    if not normalized <= _SUPPORTED_FALLBACK_ON:
        raise AIConfigError(f"{label} contains an unsupported category")
    return normalized


def _http_url(value: str, label: str) -> SplitResult:
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise AIConfigError(f"{label} must be an absolute HTTP(S) URL")
    return parts


def declare_route_defaults(plugin_name: str, routes: Mapping[str, Mapping[str, Any]]) -> None:
    """插件声明自己各条 route 的默认调用参数：采样、输出预算、超时与重试。

    这些参数属于任务本身（闲聊要活、审查要稳、分流要快），由写插件的人定；主配置里的
    route 只需要写用哪些模型，写了同名参数时以主配置为准。用哪些模型不能在这里声明。
    同一个插件再次声明时整份覆盖。
    """

    declared: dict[str, dict[str, Any]] = {}
    for route_name, options in _named_mapping(routes, f"{plugin_name} route defaults").items():
        label = f"{plugin_name} route defaults.{route_name}"
        _known_keys(_mapping(options, label), _ROUTE_OPTION_KEYS, label)
        declared[route_name] = dict(options)
    _declared_route_defaults[plugin_name] = declared


def _route_entry(config: Mapping[str, Any], plugin_name: str, route_name: str) -> tuple[str, Any]:
    """插件的一条 route 在 ``config.ai.routes`` 里的键和值，没配时值为 None。

    先找这个插件专属的 ``<插件>.<route>``，没有再找全局的同名 route。带点的键都是某个插件专属的，
    插件要的 route 名里不能有点，免得把别的插件专属的那条当成全局的拿到。
    """

    if "." in route_name:
        raise AIConfigError(f"AI route name must not contain a dot: {route_name}")
    ai     = _mapping(config.get("ai", {}), "config.ai")
    routes = _named_mapping(ai.get("routes", {}), "config.ai.routes")
    own    = f"{plugin_name}.{route_name}"
    key    = own if own in routes else route_name
    return key, routes.get(key)


def plugin_ai_view(config: Mapping[str, Any], plugin_name: str) -> dict[str, Any]:
    """``config.ai`` 里插件解析自己的 route 用得到的部分：模型简称表、全局 route 和它专属的 route。

    供应商的地址和代理、别的插件专属的 route 不在其中。
    """

    ai = config.get("ai")
    if not isinstance(ai, Mapping):
        return {}
    routes = ai.get("routes", {})
    if isinstance(routes, Mapping):
        own    = plugin_name + "."
        routes = {
            name: value for name, value in routes.items() if "." not in name or name.startswith(own)
        }
    return {"models": ai.get("models", {}), "routes": routes}


def route_in_config(config: Mapping[str, Any], plugin_name: str, route_name: str) -> bool:
    """``config.ai.routes`` 里有没有给这个插件的这条 route 写模型（专属的或全局同名的）。"""

    return bool(_route_entry(config, plugin_name, route_name)[1])


def route_configured(context: PluginContextProtocol, route_name: str) -> bool:
    """主配置里有没有给当前插件的这条 route 写模型。"""

    return route_in_config(context.get_settings_snapshot().config, context.plugin_name, route_name)


def resolve_route_config(
    config: Mapping[str, Any], plugin_name: str, route_name: str
) -> AIRouteConfig:
    """从主配置解析路由，供请求执行和插件预算使用。

    调用参数的取值顺序：主配置里这条 route 写明的 > 插件声明的默认值 > Core 默认值。
    """

    key, raw = _route_entry(config, plugin_name, route_name)
    if raw is None:
        raise AIConfigError(f"AI route is not configured: {plugin_name}.{route_name}")
    label    = f"config.ai.routes.{key}"
    settings = {"models": raw} if isinstance(raw, (str, list, tuple)) else _mapping(raw, label)
    route    = {**_declared_route_defaults.get(plugin_name, {}).get(route_name, {}), **settings}
    numbers  = _numbers(route, label)
    # 总时限没写时取 60 秒和单次超时中较大的一个。
    numbers.setdefault("total_timeout_seconds", max(numbers.get("timeout_seconds", 0.0), 60.0))
    return AIRouteConfig(
        plugin           = plugin_name,
        name             = route_name,
        model_names      = _model_refs(route.get("models"), f"{label}.models"),
        fallback_on      = _fallback_categories(route.get("fallback_on"), f"{label}.fallback_on"),
        request_defaults = _payload_mapping(
            route.get("request_defaults"), f"{label}.request_defaults"
        ),
        **numbers,
    )


def _api_base(provider_config: Mapping[str, Any], label: str) -> str:
    base  = _required_string(provider_config, "api_base", label)
    parts = _http_url(base, f"{label}.api_base")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise AIConfigError(f"{label}.api_base must not contain credentials, query, or fragment")
    return base.rstrip("/")


def _proxy(provider_config: Mapping[str, Any], label: str) -> str:
    proxy = _optional_string(provider_config, "proxy", label=label)
    if proxy:
        _http_url(proxy, f"{label}.proxy")
    return proxy


def _api_family(name: str, provider_config: Mapping[str, Any], api_base: str, label: str) -> str:
    """供应商的协议家族：写了 ``api`` 用写的；没写时先按供应商名、再按接口域名认，认不出的算通用兼容接口。"""

    api = provider_config.get("api")
    if api is not None:
        if api not in _API_FAMILIES:
            raise AIConfigError(f"{label}.api must be one of {', '.join(_API_FAMILIES)}")
        return str(api)
    if name in _FAMILY_DOMAINS:
        return name
    host = urlsplit(api_base).hostname or ""
    for family, domain in _FAMILY_DOMAINS.items():
        if host == domain or host.endswith("." + domain):
            return family
    return "openai_chat"


def _model_targets(
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    route: AIRouteConfig,
    *,
    pinned_model: str | None             = None,
    required_modalities: tuple[str, ...] = (),
) -> tuple[_AIModelTarget, ...]:
    """route 里有密钥的模型，按尝试顺序；转写和向量走各自的接口，不看模态。

    ``pinned_model`` 只取这一个模型：route 里写着的，或者 ``config.ai.models`` 里登记的简称
    （可带 ``@<档位>``）。没登记的模型不能固定。
    """

    public_ai        = _mapping(config.get("ai", {}), "config.ai")
    providers        = _named_mapping(public_ai.get("providers", {}), "config.ai.providers")
    models           = _named_mapping(public_ai.get("models", {}), "config.ai.models")
    secret_ai        = _mapping(secrets.get("ai", {}), "secrets.ai")
    secret_providers = _named_mapping(secret_ai.get("providers", {}), "secrets.ai.providers")

    names = route.model_names
    if pinned_model is not None:
        written = _MODEL_REF_RE.fullmatch(pinned_model)
        if pinned_model not in names and not (written and written["alias"] in models):
            raise AIConfigError("pinned model is not allowed by this route")
        names = (pinned_model,)

    targets: list[_AIModelTarget] = []
    for name in names:
        definition = _model_definition(models, name)
        modalities = ("text", "image") if definition.vision else ("text",)
        if not set(required_modalities) <= set(modalities):
            raise AIConfigError(f"model {name} does not support the requested modalities")
        provider = definition.provider
        label    = f"config.ai.providers.{provider}"
        if provider not in providers:
            raise AIConfigError(f"{label} is not defined")
        provider_config = _mapping(providers[provider], label)
        _known_keys(provider_config, _PROVIDER_KEYS, label)
        secret_label    = f"secrets.ai.providers.{provider}"
        provider_secret = _mapping(secret_providers.get(provider, {}), secret_label)
        api_base        = _api_base(provider_config, label)
        api             = _api_family(provider, provider_config, api_base, label)
        if definition.thinking == "xhigh" and api in ("deepseek", "zhipu"):
            raise AIConfigError(f"model {name}: the {api} API has no xhigh thinking level")
        target = _AIModelTarget(
            name     = name,
            provider = provider,
            model    = definition.model,
            api      = api,
            api_base = api_base,
            api_key=_optional_string(provider_secret, "api_key", label=secret_label),
            proxy            = _proxy(provider_config, label),
            modalities       = modalities,
            thinking         = definition.thinking,
            request_defaults = definition.request_defaults,
        )
        if not target.api_key:
            if pinned_model is not None:
                raise AIConfigError(f"pinned model {name} is unavailable: missing API key")
            logger.debug(
                LogEvent(
                    "ai.model.skipped",
                    plugin      = route.plugin,
                    route       = route.name,
                    profile     = name,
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
    pinned_model: str | None             = None,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]:
    """解析并验证 route，返回不含凭据的有序模型列表；给了 ``pinned_model`` 时只验证并返回它。"""

    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(
        config, secrets, route, pinned_model=pinned_model, required_modalities=required_modalities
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


def _message_text(message: Any) -> str:
    if not isinstance(message, Mapping):
        return ""
    content = message.get("content")
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            text
            for item in content
            if isinstance(item, Mapping)
            and isinstance(text := item.get("text"), str)
            and text.strip()
        ]
        return "\n".join(parts).strip()
    return ""


def _has_tool_call(message: Any) -> bool:
    tool_calls = message.get("tool_calls") if isinstance(message, Mapping) else None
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


@dataclass(frozen=True, slots=True)
class _RequestOptions:
    """一次路由调用里各个模型共用的请求内容；转写只有 audio，向量只有 texts 和 extra_payload。"""

    messages     : list[dict[str, Any]] = field(default_factory=list)
    tools        : list[dict[str, Any]] | None = None
    tool_choice  : Any                         = None
    extra_payload: dict[str, Any] = field(default_factory=dict)
    audio        : bytes | None     = None
    texts        : list[str] | None = None


def _thinks(target: _AIModelTarget) -> bool:
    """这个模型开着思考：档位是 ``on`` 或具体强度。"""

    return target.thinking not in ("", "none")


def _effort(thinking: str) -> str:
    """开了思考却没给强度（``on``）时，OpenAI 系的接口按 ``medium`` 请求。"""

    return "medium" if thinking == "on" else thinking


def _thinking_fields(target: _AIModelTarget) -> dict[str, Any]:
    """Chat Completions 请求里表达思考档位的字段，各协议家族写法不同；没写档位和写了 ``none`` 同样处理。"""

    thinking = target.thinking
    if target.api == "openai_chat":
        return {"reasoning_effort": _effort(thinking)} if _thinks(target) else {}
    if not _thinks(target):
        return {"thinking": {"type": "disabled"}}
    if target.api == "zhipu" or thinking == "on":
        return {"thinking": {"type": "enabled"}}
    return {"thinking": {"type": "enabled"}, "reasoning_effort": thinking}


def _chat_messages(target: _AIModelTarget, options: _RequestOptions) -> list[dict[str, Any]]:
    """发往 Chat Completions 的消息：去掉 Responses 的推理项，按需补上空的 ``reasoning_content``。

    思考模式的接口（DeepSeek）在请求带工具时，要求历史里每条带工具调用的模型消息都有
    ``reasoning_content``。别的模型做的步骤、没产生推理内容的步骤没有这个键，给它们补一个空的。
    """

    messages: list[dict[str, Any]] = materialize_snapshot_value(options.messages)
    padded                         = bool(options.tools) and (
        _thinks(target) or any("reasoning_content" in message for message in messages)
    )
    for message in messages:
        message.pop(REASONING_ITEMS, None)
        if padded and message.get("tool_calls"):
            message.setdefault("reasoning_content", "")
    return messages


def _chat_payload(
    target: _AIModelTarget, route: AIRouteConfig, options: _RequestOptions
) -> dict[str, Any]:
    """Chat Completions 请求体：思考档位 < 模型默认值 < 路由默认值 < 调用参数。"""

    payload: dict[str, Any] = {
        "model"   : target.model,
        "messages": _chat_messages(target, options),
        "stream"  : False,
    }
    payload.update(_thinking_fields(target))
    payload.update(target.request_defaults)
    payload.update(route.request_defaults)
    sampling = {
        "temperature": route.temperature,
        "top_p"      : route.top_p,
        "max_tokens" : route.max_tokens,
    }
    payload.update({key: value for key, value in sampling.items() if value is not None})
    if options.tools:
        payload["tools"] = materialize_snapshot_value(options.tools)
    if options.tool_choice is not None:
        payload["tool_choice"] = materialize_snapshot_value(options.tool_choice)
    payload.update(options.extra_payload)
    return payload


def _flattened(item: Any, key: str) -> Any:
    """Chat Completions 把函数定义、JSON 结构定义包在 ``key`` 这一层里，Responses 把它摊平在外层。"""

    if isinstance(item, Mapping) and isinstance(item.get(key), Mapping):
        return {**{name: value for name, value in item.items() if name != key}, **item[key]}
    return item


def _responses_tool(tool: Any) -> Any:
    """Responses 的工具定义，沿用 Chat Completions 默认的不严格模式。

    Responses 对没写 ``strict`` 的函数按严格模式处理，会把可选参数都改成必填。
    """

    flat = _flattened(tool, "function")
    return {"strict": False, **flat} if isinstance(flat, Mapping) else flat


def _responses_input(messages: list[dict[str, Any]], model: str) -> list[dict[str, Any]]:
    """Chat Completions 形状的消息换成 Responses 的 ``input`` 条目。

    模型消息拆成推理项、正文和逐条工具调用。推理项只在产生它的模型就是 ``model`` 时带上：
    换了模型，密文上游不认。
    """

    items: list[dict[str, Any]] = []
    for message in messages:
        role    = message.get("role")
        content = message.get("content")
        if role == "tool":
            items.append(
                {
                    "type"   : "function_call_output",
                    "call_id": message["tool_call_id"],
                    "output" : str(content or ""),
                }
            )
        elif role == "assistant":
            saved = message.get(REASONING_ITEMS) or {}
            if saved.get("model") == model:
                items.extend(saved["items"])
            if text := _message_text(message):
                items.append({"role": "assistant", "content": text})
            for call in message.get("tool_calls") or ():
                items.append(
                    {
                        "type"     : "function_call",
                        "call_id"  : call["id"],
                        "name"     : call["function"]["name"],
                        "arguments": call["function"]["arguments"],
                    }
                )
        elif isinstance(content, list):
            parts: list[dict[str, Any]] = []
            for part in content:
                if part.get("type") == "image_url":
                    url = part["image_url"]
                    url = url["url"] if isinstance(url, Mapping) else url
                    parts.append({"type": "input_image", "image_url": url})
                else:
                    parts.append({"type": "input_text", "text": part.get("text", "")})
            items.append({"role": role, "content": parts})
        else:
            items.append({"role": role, "content": content})
    return items


def _responses_payload(
    target: _AIModelTarget, route: AIRouteConfig, options: _RequestOptions
) -> dict[str, Any]:
    """Responses 请求体：思考档位 < 模型默认值 < 路由默认值 < 调用参数。

    档位写了 ``none`` 就关闭思考，只有这时带 ``temperature`` 和 ``top_p``：思考开着的模型不接受这两项。
    写了 ``on`` 或具体强度就按它请求。没写档位时不带 ``reasoning``，由上游按模型的默认处理，
    关不掉思考的模型也能这样请求。
    推理项不存在上游（``store`` 关闭），所以让响应带回密文，下一次请求再原样送回去。
    """

    payload: dict[str, Any] = {
        "model"  : target.model,
        "input"  : _responses_input(materialize_snapshot_value(options.messages), target.model),
        "store"  : False,
        "include": ["reasoning.encrypted_content"],
    }
    if target.thinking:
        payload["reasoning"] = {"effort": _effort(target.thinking)}
    payload.update(target.request_defaults)
    payload.update(route.request_defaults)
    sampling: dict[str, Any] = {"max_output_tokens": route.max_tokens}
    if target.thinking == "none":
        sampling.update(temperature=route.temperature, top_p=route.top_p)
    payload.update({key: value for key, value in sampling.items() if value is not None})
    if options.tools:
        payload["tools"] = [
            _responses_tool(tool) for tool in materialize_snapshot_value(options.tools)
        ]
    if options.tool_choice is not None:
        payload["tool_choice"] = _flattened(
            materialize_snapshot_value(options.tool_choice), "function"
        )
    payload.update(options.extra_payload)
    # Chat Completions 的 response_format 在 Responses 里是 text.format。
    if "response_format" in payload:
        payload["text"] = {"format": _flattened(payload.pop("response_format"), "json_schema")}
    return payload


def _chat_response(data: Mapping[str, Any], model: str) -> dict[str, Any]:
    """Responses 的响应换成 Chat Completions 的形状，调用方按同一种结构读正文、工具调用和用量。

    推理项连同产生它的模型名存在消息的 ``REASONING_ITEMS`` 键里。输出撞到长度上限时结束原因是
    ``length``，和 Chat Completions 一致。
    """

    texts    : list[str]            = []
    calls    : list[dict[str, Any]] = []
    reasoning: list[dict[str, Any]] = []
    try:
        for item in data["output"]:
            kind = item["type"]
            if kind == "reasoning":
                reasoning.append(dict(item))
            elif kind == "function_call":
                function = {"name": item["name"], "arguments": item["arguments"]}
                calls.append({"id": item["call_id"], "type": "function", "function": function})
            elif kind == "message":
                texts.extend(
                    part["text"] for part in item["content"] if part["type"] == "output_text"
                )
        message: dict[str, Any] = {"role": "assistant", "content": "\n".join(texts)}
        if calls:
            message["tool_calls"] = calls
        if reasoning:
            message[REASONING_ITEMS] = {"model": model, "items": reasoning}
        finish = "tool_calls" if calls else "stop"
        if data.get("status") == "incomplete":
            reason = (data.get("incomplete_details") or {}).get("reason")
            finish = "length" if reason == "max_output_tokens" else str(reason or "incomplete")
        usage = data.get("usage") or {}
        return {
            "choices": [{"message": message, "finish_reason": finish}],
            "usage"  : {
                "prompt_tokens"        : usage.get("input_tokens"),
                "prompt_tokens_details": {
                    "cached_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens")
                },
                "completion_tokens"        : usage.get("output_tokens"),
                "completion_tokens_details": {
                    "reasoning_tokens": (usage.get("output_tokens_details") or {}).get(
                        "reasoning_tokens"
                    )
                },
                "total_tokens": usage.get("total_tokens"),
            },
        }
    except (AttributeError, KeyError, TypeError):
        raise AIRequestError("invalid_response") from None


def without_reasoning_ciphertext(messages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """消息的副本，其中 Responses 推理项去掉了密文：密文只有上游读得懂，存下来的记录用不到它。"""

    result: list[dict[str, Any]] = []
    for message in messages:
        entry = dict(message)
        if saved := entry.get(REASONING_ITEMS):
            entry[REASONING_ITEMS] = {
                **saved,
                "items": [
                    {key: value for key, value in item.items() if key != "encrypted_content"}
                    for item in saved["items"]
                ],
            }
        result.append(entry)
    return result


def _embedding_vectors(data: Mapping[str, Any], count: int) -> list[list[float]]:
    """向量接口响应里的 ``count`` 条向量，按 ``index`` 排回请求的顺序；条数或内容不对时算无效响应。"""

    rows = data.get("data")
    if not isinstance(rows, list) or len(rows) != count:
        raise AIRequestError("invalid_response")
    try:
        ordered = sorted(rows, key=lambda row: row["index"])
        vectors = [[float(value) for value in row["embedding"]] for row in ordered]
    except (KeyError, TypeError, ValueError):
        raise AIRequestError("invalid_response") from None
    if not all(vectors):
        raise AIRequestError("invalid_response")
    return vectors


def _bad_request_category(body: bytes) -> str:
    """收到 400 时的错误类别：正文说上下文超长的是 ``request_too_large``，其余是 ``invalid_request``。"""

    text = body[:_ERROR_BODY_BYTES].decode("utf-8", errors="replace").lower()
    if any(mark in text for mark in _CONTEXT_OVERFLOW_MARKS):
        return "request_too_large"
    return "invalid_request"


async def _request_target(
    session: aiohttp.ClientSession,
    target: _AIModelTarget,
    route: AIRouteConfig,
    options: _RequestOptions,
) -> dict[str, Any]:
    """向单个模型发请求，可重试的错误按指数退避重试。"""

    headers                 = {"Authorization": f"Bearer {target.api_key}"}
    payload: dict[str, Any] = {}
    responses               = False
    if options.audio is not None:
        url = target.api_base + "/audio/transcriptions"
    elif options.texts is not None:
        url     = target.api_base + "/embeddings"
        payload = {"model": target.model, "input": options.texts, **options.extra_payload}
    elif target.api == "openai":
        responses = True
        url       = target.api_base + "/responses"
        payload   = _responses_payload(target, route, options)
    else:
        url     = target.api_base + "/chat/completions"
        payload = _chat_payload(target, route, options)
    if options.audio is None:
        headers["Content-Type"] = "application/json"
    logger.debug(
        LogEvent(
            "ai.request.settings",
            plugin=route.plugin,
            route=route.name,
            profile=target.name,
            temperature=payload.get("temperature"),
            top_p=payload.get("top_p"),
            max_tokens=next((payload[key] for key in _OUTPUT_BUDGET_KEYS if key in payload), None),
            timeout_seconds=route.timeout_seconds,
            max_retry=route.max_retry,
            retry_interval_seconds=route.retry_interval_seconds,
        )
    )
    request_kwargs: dict[str, Any] = {"timeout": aiohttp.ClientTimeout(total=route.timeout_seconds)}
    if target.proxy:
        request_kwargs["proxy"] = target.proxy
    for retry_index in range(route.max_retry + 1):
        if options.audio is None:
            request_kwargs["json"] = payload
        else:
            # multipart 只能发送一次，每次重试重新创建。
            form = aiohttp.FormData()
            form.add_field("model", target.model)
            form.add_field(
                "file", options.audio, filename="audio.mp3", content_type="application/octet-stream"
            )
            request_kwargs["data"] = form
        try:
            response = await aiohttp_request_bounded(
                session,
                "POST",
                url,
                limits           = _AI_BODY_LIMITS,
                success_statuses = _BODY_STATUSES,
                headers          = headers,
                request_kwargs   = request_kwargs,
            )
            if response.status == 400:
                raise AIRequestError(_bad_request_category(response.body), status=400)
            if not _AI_JSON_MIME.accepts(response.media_type):
                raise AIRequestError("invalid_response")
            limits = _AI_JSON_LIMITS if options.texts is None else _EMBED_JSON_LIMITS
            data = parse_bounded_json(response, limits=limits)
            if not isinstance(data, dict):
                raise AIRequestError("invalid_response")
            if options.audio is not None:
                if not isinstance(data.get("text"), str):
                    raise AIRequestError("invalid_response")
                # 统一路由复用同一结果结构；空转写允许表示静音片段。
                return {
                    "choices": [{"message": {"content": data["text"]}, "finish_reason": "stop"}]
                }
            if options.texts is not None:
                return {"vectors": _embedding_vectors(data, len(options.texts))}
            reply: dict[str, Any] = _chat_response(data, target.model) if responses else data
            message               = _first_choice(reply).get("message")
            if not _message_text(message) and not _has_tool_call(message):
                raise AIRequestError("empty_response")
            return reply
        except HttpStatusError as exc:
            category = _STATUS_CATEGORIES.get(exc.status)
            if category is None:
                category = "server_error" if 500 <= exc.status <= 599 else "invalid_request"
            error = AIRequestError(category, status=exc.status)
        except AIRequestError as exc:
            error = exc
        except TimeoutError:
            error = AIRequestError("timeout")
        except aiohttp.ClientError:
            error = AIRequestError("transport")
        except BoundedHttpError:
            error = AIRequestError("invalid_response")

        if retry_index >= route.max_retry or error.category not in _RETRYABLE_ERRORS:
            raise error
        delay = route.retry_interval_seconds * 2.0**retry_index
        if delay:
            await asyncio.sleep(delay)
    raise AssertionError("unreachable AI retry loop")


async def _complete_route(
    session: aiohttp.ClientSession,
    route: AIRouteConfig,
    targets: tuple[_AIModelTarget, ...],
    options: _RequestOptions,
    adapt_messages: AIMessageAdapter | None = None,
) -> AICompletionResult:
    """按路由顺序尝试各模型，错误类别在 fallback_on 中时降级到下一个；整条路由受总时限约束。"""

    logger.debug(
        LogEvent(
            "ai.route.budget",
            plugin                = route.plugin,
            route                 = route.name,
            total_timeout_seconds = route.total_timeout_seconds,
        )
    )
    try:
        async with asyncio.timeout(route.total_timeout_seconds):
            for index, target in enumerate(targets):
                try:
                    target_options = options
                    if adapt_messages is not None:
                        messages = await adapt_messages(options.messages, target.modalities)
                        target_options = replace(options, messages=messages)
                    response = await _request_target(session, target, route, target_options)
                    finish   = _first_choice(response).get("finish_reason")
                    return AICompletionResult(response, target.name, str(finish or "").strip())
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
    except TimeoutError as exc:
        raise AIRequestError("route_timeout") from exc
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
    tools: list[dict[str, Any]] | None      = None,
    tool_choice: Any                        = None,
    extra_payload: Mapping[str, Any] | None = None,
    adapt_messages: AIMessageAdapter | None = None,
    **overrides: float | None,
) -> AICompletionResult:
    """按插件 route 完成一次有界调用，并在允许的错误上按序降级。

    ``overrides`` 是本次调用覆盖路由的数值参数（``_NUMBER_LIMITS`` 里的名字）。
    """

    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(
        config, secrets, route, pinned_model=pinned_model, required_modalities=required_modalities
    )
    options = _RequestOptions(
        messages      = messages,
        tools         = tools,
        tool_choice   = tool_choice,
        extra_payload = _payload_mapping(extra_payload, "AI request extra_payload"),
    )
    route = replace(route, **_numbers(overrides, "AI request"))
    return await _complete_route(session, route, targets, options, adapt_messages)


async def transcribe_configured_route(
    *,
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    plugin_name: str,
    route_name: str,
    audio: bytes,
) -> str:
    """通过插件音频 route 调用 OpenAI 兼容的文件转写接口，复用超时、重试和降级。"""

    if not 0 < len(audio) <= 25_000_000:
        raise AIConfigError("audio must contain 1 to 25000000 bytes")
    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(config, secrets, route)
    result = await _complete_route(session, route, targets, _RequestOptions(audio=audio))
    return result.content


async def embed_configured_route(
    *,
    session: aiohttp.ClientSession,
    config: Mapping[str, Any],
    secrets: Mapping[str, Any],
    plugin_name: str,
    route_name: str,
    texts: Sequence[str],
    dimensions: int | None = None,
) -> list[list[float]]:
    """通过插件向量 route 调用 OpenAI 兼容的向量接口，复用超时、重试和降级。

    返回的向量与 ``texts`` 条数相同、顺序相同。``dimensions`` 让接口把向量降到这个维数，
    模型不支持降维时不要给。
    """

    if not 0 < len(texts) <= MAX_EMBED_TEXTS:
        raise AIConfigError(f"texts must contain 1 to {MAX_EMBED_TEXTS} items")
    route   = resolve_route_config(config, plugin_name, route_name)
    targets = _model_targets(config, secrets, route)
    options = _RequestOptions(
        texts         = list(texts),
        extra_payload = {} if dimensions is None else {"dimensions": dimensions},
    )
    result                     = await _complete_route(session, route, targets, options)
    vectors: list[list[float]] = result.response["vectors"]
    return vectors


_IMAGE_LIMITS = ImageValidationLimits(
    max_bytes=8 * 1024 * 1024, max_pixels=20_000_000, max_frames=1
)
# 主流视觉接口本来就会把图缩到约 2048 像素，传更大的图只多花时间。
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
    return f"data:image/{format_name.lower()};base64,{base64.b64encode(payload).decode('ascii')}"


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
                    logger.info(
                        LogEvent(
                            "ai.image.transcription.ok",
                            profile = result.profile,
                            chars   = len(self.transcription),
                        )
                    )
                except AIError as exc:
                    self.transcription = ""
                    logger.warning(LogEvent("ai.image.description_unavailable", error=exc))
            return self.transcription

    def adapter(self, anchor: dict[str, Any]) -> ImageAdapter:
        return ImageAdapter(self, anchor)


class ImageAdapter:
    """mode 记录最后一个目标实际收到的内容。路由在首次成功时结束，复核可据此重建作答模型的输入。"""

    def __init__(self, evidence: ImageEvidence, anchor: dict[str, Any]) -> None:
        self.evidence = evidence
        self.anchor   = anchor
        self.mode     = ""

    async def __call__(
        self, messages: list[dict[str, Any]], modalities: tuple[str, ...]
    ) -> list[dict[str, Any]]:
        anchor    = self.anchor
        self.mode = ""
        index     = next((i for i, message in enumerate(messages) if message is anchor), None)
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
            text = await self.evidence.text()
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
    ai: AIService, paths: Sequence[Path], anchor: dict[str, Any], *, description_available: bool
) -> ImageAdapter | None:
    evidence = await load_image_evidence(ai, paths, description_available=description_available)
    return None if evidence is None else evidence.adapter(anchor)
