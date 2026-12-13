"""xiaoqing_chat 到 core AI capability 的薄适配层。

插件内部可以针对主回复、记忆和视觉任务设置不同的温度与 token 预算，
但 provider 凭据、模型链和跨模型 fallback 全部由 core route 统一处理。本模块同时
解析模型输出里的 JSON。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from typing import Any, cast

from core.sdk.ai import AICompletionResult, AIConfigError
from core.sdk.capabilities import AIService

# 明确要求长文时输出预算的上限（按每字 1.5 个 token 算约五千字）。
_LONG_OUTPUT_MAX_TOKENS = 8192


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

    def as_kwargs(self) -> dict[str, Any]:
        """调用模型所需的全部采样、预算与重试关键字参数。"""
        return asdict(self)

    def with_room_for(self, chars: int) -> LLMCallConfig:
        """对方明确要长文时放宽输出预算和超时，按每字约 1.5 个 token 留足余量。"""
        tokens  = min(_LONG_OUTPUT_MAX_TOKENS, int(chars * 1.5) + 200)
        timeout = min(90.0, 10.0 + chars / 60)
        return replace(
            self,
            max_tokens            = max(self.max_tokens, tokens),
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


async def complete_raw(
    *,
    secrets: Mapping[str, Any],
    messages: list[dict[str, Any]],
    route: str | None = None,
    **options: Any,
) -> AICompletionResult:
    """调用一个统一 route，返回文本、命中的模型名和结束原因。

    ``options`` 是采样、预算、超时和重试等请求选项；固定模型只由 ``secrets`` 给出。
    """

    service        = _service(secrets)
    context_route  = secrets.get("_route") or "chat"
    resolved_route = route or context_route
    if resolved_route == context_route:
        options["pinned_model"] = secrets.get("_pinned_model")
    return await service.complete(resolved_route, messages, **options)


async def chat_completions(**kwargs: Any) -> str:
    """返回文本内容。"""

    result: AICompletionResult = await complete_raw(**kwargs)
    return result.content


_JSON_BLOCK_RE = re.compile(r"^\s*```json[ \t]*\r?\n([\s\S]*?)\r?\n```\s*$", re.IGNORECASE)


def normalize_llm_text(text: str) -> str:
    """去除首尾空白；仅在整个响应都是 JSON 围栏时拆除围栏。"""

    stripped = text.strip()
    match    = _JSON_BLOCK_RE.fullmatch(stripped)
    return match.group(1).strip() if match else stripped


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
