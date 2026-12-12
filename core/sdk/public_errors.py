"""将异常映射为公开原因，回复和日志共享请求 ID。仅公开异常类型、位置和经过校验的状态。"""

from __future__ import annotations

import logging
import re

from core.sdk.delivery import DeliverySegments, command_result
from core.shared.log import (
    LogEvent,
    _attribute,
    current_request_id,
    exception_chain,
    exception_location,
    new_request_id,
)

# 每条公开错误回复的开头；回复只经文本传出时（如命令矩阵）靠它认出公开错误。
PUBLIC_ERROR_PREFIX = "操作失败："

_SAFE_PLUGIN_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
_SAFE_REQUEST_ID  = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")

_ERROR_CATEGORY = {
    "core.sdk.ai.AIError"                            : "model",
    "builtins.TimeoutError"                          : "timeout",
    "requests.exceptions.Timeout"                    : "timeout",
    "subprocess.TimeoutExpired"                      : "timeout",
    "core.shared.bounded_http.ResponseFormatError"   : "bad_response",
    "core.shared.bounded_http.ResponseLimitError"    : "bad_response",
    "core.shared.bounded_http.RedirectPolicyError"   : "bad_response",
    "core.shared.bounded_http.SafeHttpError"         : "bad_response",
    "aiohttp.client_exceptions.ContentTypeError"     : "bad_response",
    "requests.exceptions.InvalidJSONError"           : "bad_response",
    "requests.exceptions.ContentDecodingError"       : "bad_response",
    "requests.exceptions.TooManyRedirects"           : "bad_response",
    "json.decoder.JSONDecodeError"                   : "bad_response",
    "core.shared.bounded_http.HttpStatusError"       : "upstream_status",
    "aiohttp.client_exceptions.ClientResponseError"  : "upstream_status",
    "requests.exceptions.HTTPError"                  : "upstream_status",
    "urllib.error.HTTPError"                         : "upstream_status",
    "builtins.ConnectionError"                       : "network",
    "core.shared.bounded_http.ResponseTransportError": "network",
    "aiohttp.client_exceptions.ClientError"          : "network",
    "requests.exceptions.RequestException"           : "network",
    "urllib.error.URLError"                          : "network",
    "socket.gaierror"                                : "network",
    "ssl.SSLError"                                   : "network",
    "paramiko.ssh_exception.SSHException"            : "network",
    "paramiko.ssh_exception.NoValidConnectionsError" : "network",
    "builtins.ImportError"                           : "dependency",
    "sqlite3.Error"                                  : "database",
    "builtins.OSError"                               : "io",
    "subprocess.SubprocessError"                     : "io",
}


# 只转述下层错误的包装类型：链里更深处有能分类的异常时以那一环为准，没有时才用自己的分类。
_WRAPPER_TYPES = frozenset(
    {"core.shared.bounded_http.SafeHttpError", "core.shared.bounded_http.ResponseTransportError"}
)

_REASONS = {
    "timeout"     : "请求超时，请稍后重试",
    "network"     : "网络连接失败，请稍后重试",
    "bad_response": "上游返回的数据无法解析，可稍后重试",
    "io"          : "文件或系统操作失败，请联系管理员",
    "internal"    : "插件内部错误，重试无效，请联系管理员",
}

# ``core.sdk.ai.AIRequestError.category`` → 原因；表里没有的类别用 ``_MODEL_DEFAULT_REASON``。
_MODEL_REASONS = {
    "timeout"          : "模型服务超时，请稍后重试",
    "request_timeout"  : "模型服务超时，请稍后重试",
    "route_timeout"    : "模型服务超时，请稍后重试",
    "rate_limit"       : "模型服务限流，请稍后重试",
    "transport"        : "模型服务连接失败，请稍后重试",
    "server_error"     : "模型服务出错，请稍后重试",
    "conflict"         : "模型服务出错，请稍后重试",
    "invalid_response" : "模型返回的内容无法解析，请稍后重试",
    "empty_response"   : "模型没有返回内容，请稍后重试",
    "authentication"   : "模型服务鉴权失败，请联系管理员",
    "model_unavailable": "模型不可用，请联系管理员",
    "invalid_request"  : "模型服务拒绝了请求，请联系管理员",
    "request_too_large": "请求内容超出模型上限，重试无效",
}
_MODEL_DEFAULT_REASON  = "模型服务调用失败，请稍后重试"
_MODEL_CONFIG_REASON   = "模型配置无效，请联系管理员"
_RETRYABLE_HTTP_STATUS = frozenset({408, 425, 429})


def _classify(exc: BaseException) -> tuple[str, BaseException]:
    """先查具体异常类型，库的传输包装采用底层的可分类原因。"""
    priority = (
        "model",
        "timeout",
        "bad_response",
        "upstream_status",
        "network",
        "dependency",
        "database",
        "io",
    )
    fallback = ("internal", exc)
    for link in exception_chain(exc):
        names      = {f"{cls.__module__}.{cls.__qualname__}" for cls in type(link).__mro__}
        categories = {_ERROR_CATEGORY[name] for name in names if name in _ERROR_CATEGORY}
        if categories:
            category = min(categories, key=priority.index)
            if not names.intersection(_WRAPPER_TYPES):
                return category, link
            if fallback[0] == "internal":
                fallback = (category, link)
    return fallback


def _http_status_reason(status: object) -> str:
    if not isinstance(status, int):
        return "上游服务返回错误状态"
    if status in _RETRYABLE_HTTP_STATUS or status >= 500:
        return f"上游服务返回 HTTP {status}，请稍后重试"
    return f"上游服务返回 HTTP {status}，重试无效"


def _model_reason(link: BaseException) -> tuple[str, str | None]:
    if any(
        cls.__module__ == "core.sdk.ai" and cls.__name__ == "AIConfigError"
        for cls in type(link).__mro__
    ):
        return _MODEL_CONFIG_REASON, None
    model_category = _attribute(link, "category")
    if not isinstance(model_category, str):
        return _MODEL_DEFAULT_REASON, None
    return _MODEL_REASONS.get(model_category, _MODEL_DEFAULT_REASON), model_category


def _reason(category: str, link: BaseException) -> tuple[str, str | None]:
    """回复里的原因，和日志的 ``reason_code``（模型请求错误的类别，其余为 None）。"""

    if category == "model":
        return _model_reason(link)
    if category == "upstream_status":
        status = _attribute(link, "status")
        if type(status) is not int:
            response = _attribute(link, "response")
            status   = _attribute(response, "status_code") or _attribute(response, "status")
        return _http_status_reason(status if type(status) is int else None), None
    if category == "dependency":
        module = _attribute(link, "name")
        if type(module) is str and _SAFE_PLUGIN_NAME.fullmatch(module):
            return f"缺少依赖 {module}，请联系管理员", None
        return "缺少依赖模块，请联系管理员", None
    if category == "database":
        sqlite_name = _attribute(link, "sqlite_errorname")
        if type(sqlite_name) is str and sqlite_name.startswith(("SQLITE_BUSY", "SQLITE_LOCKED")):
            return "数据库正忙，请稍后重试", None
        return "数据库操作失败，请联系管理员", None
    return _REASONS[category], None


def _request_id(context: object) -> str:
    candidate = _attribute(context, "request_id")
    if isinstance(candidate, str) and _SAFE_REQUEST_ID.fullmatch(candidate):
        return candidate
    return current_request_id() or new_request_id()


def _logger(context: object) -> logging.Logger:
    plugin_name = _attribute(context, "plugin_name")
    if isinstance(plugin_name, str) and _SAFE_PLUGIN_NAME.fullmatch(plugin_name):
        return logging.getLogger(f"plugins.{plugin_name}")
    return logging.getLogger(__name__)


def public_error_message(context: object, exc: BaseException, *, component: str) -> str:
    """记一条 ``public_error`` 日志，返回给用户的一行说明（原因、异常类型、位置和 request id）。"""

    request_id = _request_id(context)
    category, link = _classify(exc)
    location = exception_location(link) or exception_location(exc)
    where    = type(link).__name__ + (f" @ {location}" if location else "")
    reason, reason_code = _reason(category, link)
    try:
        event = LogEvent(
            "public_error",
            error       = exc,
            component   = component,
            category    = category,
            reason_code = reason_code,
        )
        _logger(context).error(event, extra={"request_id": request_id})
    except Exception:
        # 日志出口故障时，用户仍可取得请求编号。
        pass
    return f"{PUBLIC_ERROR_PREFIX}{reason}（{where}；request_id：{request_id}）"


def public_error_response(
    context: object, exc: BaseException, *, component: str
) -> DeliverySegments:
    """:func:`public_error_message` 的文本做成一段标准回复，结果是 ``CommandOutcome("error")``。"""

    return command_error(public_error_message(context, exc, component=component))


def command_error(message: str) -> DeliverySegments:
    """用适合直接展示的提示返回明确的命令失败状态。"""

    return command_result(message, "error")


def log_public_error(context: object, exc: BaseException, *, component: str) -> None:
    """只记 ``public_error`` 日志、不回复：失败不该打扰用户的地方（后台任务、静默降级）用它。"""

    public_error_message(context, exc, component=component)


__all__ = [
    "PUBLIC_ERROR_PREFIX",
    "command_error",
    "log_public_error",
    "public_error_message",
    "public_error_response",
]
