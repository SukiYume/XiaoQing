"""收窄并修复模型返回的单一 JSON 根值。"""

from __future__ import annotations

import json
import re
from typing import Any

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
