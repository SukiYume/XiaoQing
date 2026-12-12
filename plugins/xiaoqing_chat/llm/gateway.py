"""xiaoqing_chat 到 core AI capability 的薄适配层。

插件内部仍然可以针对主回复、规划、记忆和视觉任务设置不同的温度与 token 预算，
但 provider 凭据、模型链和跨模型 fallback 全部由 core route 统一处理。本模块同时
提供 OpenAI 兼容响应的文本与结束原因提取。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any, TypedDict, cast

from core.sdk.ai import AICompletionResult, AIConfigError, AIMessageAdapter
from core.sdk.ai import AIError as LLMError
from core.sdk.capabilities import AIService

# 明确要求长文时输出预算的上限（按每字 1.5 个 token 算约五千字）。
_LONG_OUTPUT_MAX_TOKENS = 8192


class LLMRequestControls(TypedDict):
    """超时与重试关键字参数。"""

    timeout_seconds       : float
    total_timeout_seconds : float
    max_retry             : int
    retry_interval_seconds: float


@dataclass(frozen=True)
class LLMCallConfig:
    """一次模型调用的采样、输出预算、超时与重试参数。"""

    timeout_seconds       : float = 30.0
    total_timeout_seconds : float = 60.0
    max_retry             : int   = 1
    retry_interval_seconds: float = 0.5
    temperature           : float = 0.7
    top_p                 : float = 1.0
    max_tokens            : int   = 256

    def request_controls(self) -> LLMRequestControls:
        """只含超时与重试的关键字参数。"""
        return {
            "timeout_seconds"       : self.timeout_seconds,
            "total_timeout_seconds" : self.total_timeout_seconds,
            "max_retry"             : self.max_retry,
            "retry_interval_seconds": self.retry_interval_seconds,
        }

    def as_kwargs(self) -> dict[str, float | int]:
        """调用模型所需的全部采样、预算与重试关键字参数。"""
        return asdict(self)

    def with_room_for(self, chars: int) -> LLMCallConfig:
        """对方明确要长文时放宽输出预算和超时，按每字约 1.5 个 token 留足余量。"""
        tokens  = min(_LONG_OUTPUT_MAX_TOKENS, int(chars * 1.5) + 200)
        timeout = min(90.0, 10.0 + chars / 60)
        return replace(
            self,
            max_tokens            = max(int(self.max_tokens), tokens),
            timeout_seconds       = max(self.timeout_seconds, timeout),
            total_timeout_seconds = max(self.total_timeout_seconds, timeout),
        )


def _service(secrets: Mapping[str, Any]) -> AIService:
    service = secrets.get("_ai")
    if service is None or not callable(getattr(service, "complete", None)):
        raise AIConfigError("xiaoqing_chat AI capability is unavailable")
    # ``secrets`` 是插件边界上的动态映射；运行时校验后再恢复 core 的结构化协议类型。
    return cast(AIService, service)


def ai_disabled(secrets: Mapping[str, Any]) -> bool:
    """调用方显式放了 ``_ai: None`` 表示 AI 能力不可用；没有 ``_ai`` 键时按默认能力处理。"""
    return "_ai" in secrets and secrets["_ai"] is None


def _route(secrets: Mapping[str, Any], default: str) -> str:
    value = str(secrets.get("_route") or default).strip()
    if not value:
        raise AIConfigError("xiaoqing_chat AI route is unavailable")
    return value


def _pinned_model(secrets: Mapping[str, Any]) -> str | None:
    value = secrets.get("_pinned_model")
    return str(value).strip() if isinstance(value, str) and value.strip() else None


async def complete_raw(
    *,
    secrets: Mapping[str, Any],
    messages: list[dict[str, Any]],
    route: str | None                       = None,
    required_modalities: tuple[str, ...]    = ("text",),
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
    """调用一个统一 route，并保留 raw response 供工具调用和复杂解析使用。"""

    service        = _service(secrets)
    context_route  = _route(secrets, "chat")
    resolved_route = context_route if route is None else route
    return await service.complete(
        resolved_route,
        messages,
        required_modalities=required_modalities,
        pinned_model=_pinned_model(secrets) if resolved_route == context_route else None,
        temperature=temperature,
        top_p=top_p,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
        total_timeout_seconds=total_timeout_seconds,
        max_retry=max_retry,
        retry_interval_seconds=retry_interval_seconds,
        tools=tools,
        tool_choice=tool_choice,
        extra_payload=extra_payload,
        adapt_messages=adapt_messages,
    )


async def chat_completions(**kwargs: Any) -> str:
    """返回文本内容。"""

    result: AICompletionResult = await complete_raw(**kwargs)
    return result.content


async def chat_completions_with_profile(**kwargs: Any) -> tuple[str, str]:
    """返回文本与实际命中的模型 profile。"""

    result: AICompletionResult = await complete_raw(**kwargs)
    return result.content, result.profile


async def chat_completions_raw_with_profile(**kwargs: Any) -> tuple[dict[str, Any], str]:
    """返回原始响应及实际命中的模型 profile。"""

    result = await complete_raw(**kwargs)
    return result.response, result.profile


def extract_response_content(data: dict[str, Any]) -> str:
    """从常见 Chat Completions 响应中提取第一段文本。"""

    choices = data.get("choices") or []
    if not isinstance(choices, list) or not choices:
        return ""
    choice0 = choices[0] if isinstance(choices[0], dict) else {}
    msg     = choice0.get("message")
    if not isinstance(msg, dict):
        delta = choice0.get("delta")
        msg   = delta if isinstance(delta, dict) else {}
    content = msg.get("content")
    return normalize_llm_text(content) if isinstance(content, str) else ""


def extract_response_finish_reason(data: dict[str, Any]) -> str:
    """提取第一项 choice 的结束原因，畸形响应或缺失时返回空串。"""

    choices = data.get("choices") or []
    choice  = choices[0] if isinstance(choices, list) and choices else None
    return str(choice.get("finish_reason") or "").strip() if isinstance(choice, dict) else ""


__all__ = [
    "LLMError",
    "ai_disabled",
    "chat_completions",
    "chat_completions_raw_with_profile",
    "chat_completions_with_profile",
    "complete_raw",
    "extract_response_content",
    "extract_response_finish_reason",
]


_JSON_BLOCK_RE = re.compile(r"^\s*```json[ \t]*\r?\n([\s\S]*?)\r?\n```\s*$", re.IGNORECASE)


def normalize_llm_text(text: str) -> str:
    """去除首尾空白；仅在整个响应都是 JSON 围栏时拆除围栏。"""

    if not text:
        return ""
    s     = str(text).strip()
    match = _JSON_BLOCK_RE.fullmatch(s)
    if match:
        return match.group(1).strip()
    return s


# 合法字符串作为整体匹配，防止修复结构时改写用户正文中的逗号或类似键名的文字。
_REPAIR_TOKEN = re.compile(
    r'"(?:\\.|[^"\\])*"|“(?P<quoted>(?:\\.|[^”\\])*)”'
    r"|(?P<prefix>[{\[,]\s*)(?P<key>[A-Za-z_][\w-]*)(?P<colon>\s*:)"
    r"|(?P<comma>,)(?=\s*[\]}])"
)


def _repair_token(match: re.Match[str]) -> str:
    if match["comma"]:
        return ""
    if match["key"]:
        return f'{match["prefix"]}"{match["key"]}"{match["colon"]}'
    if match["quoted"] is not None:
        return f'"{match["quoted"]}"'
    return match[0]


def parse_first_json_value(text: str) -> dict[str, Any] | list[dict[str, Any]] | None:
    """读取完整对象或对象数组；保留明确的空数组，拒绝附带说明的输出。"""

    source = normalize_llm_text(text)
    if not source.startswith(("{", "[")):
        return None
    try:
        value = json.loads(source)
    except json.JSONDecodeError:
        repaired = _REPAIR_TOKEN.sub(_repair_token, source)
        if repaired == source:
            return None
        try:
            value = json.loads(repaired)
        except json.JSONDecodeError:
            return None
        if value == []:
            return None
    if isinstance(value, dict):
        return value
    if not value:
        return []
    return [item for item in value if isinstance(item, dict)] or None


def parse_first_json_object(text: str) -> dict[str, Any] | None:
    value = parse_first_json_value(text)
    return value if isinstance(value, dict) else None


def parse_first_json_array(text: str) -> list[dict[str, Any]]:
    value = parse_first_json_value(text)
    return value if isinstance(value, list) else []


def strict_json_bool(value: Any) -> bool | None:
    """只接受 JSON 布尔值，不接受具有真值语义的字符串或数字。"""
    return value if type(value) is bool else None
