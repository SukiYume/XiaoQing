"""校验控制字符、清洗并截断外部文本，核对原文摘录，隐去记录里的凭据。"""

import math
import re
from collections.abc import Collection
from typing import Any

_EXTERNAL_ANSI_PATTERN = re.compile(r"(?:\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b\[[0-?]*[ -/]*[@-~])")
# 与 ``has_control_characters(allow_formatting_whitespace=True, include_c1=True)`` 判定的是
# 同一组字符：这里用来替换，那边用来拒绝。
_EXTERNAL_CONTROL_PATTERN = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_WHITESPACE_PATTERN       = re.compile(r"\s+")


def has_control_characters(
    value: str, *, allow_formatting_whitespace: bool = False, include_c1: bool = False
) -> bool:
    """判断文本是否含有调用方策略禁止的 C0、DEL 或 C1 控制字符。

    普通命令和 HTTP 字段默认拒绝 C0 与 DEL；允许正文排版时可放行制表、换行和回车，
    需要覆盖完整不可见控制区时再显式启用 C1，避免各插件复制略有差异的 ``ord`` 判定。
    """

    allowed = "\t\n\r" if allow_formatting_whitespace else ""
    for character in value:
        codepoint = ord(character)
        if codepoint < 32 and character not in allowed:
            return True
        if codepoint == 127 or include_c1 and 128 <= codepoint <= 159:
            return True
    return False


def _utf8_prefix(value: str, max_bytes: int) -> str:
    # 截断处可能落在多字节字符中，解码时丢弃末尾的半个字符。
    return value.encode("utf-8")[:max_bytes].decode("utf-8", errors="ignore")


def _normalize_external_text(value: str, *, strip: bool) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    normalized = _EXTERNAL_ANSI_PATTERN.sub("", normalized)
    normalized = _EXTERNAL_CONTROL_PATTERN.sub(" ", normalized)
    normalized = normalized.encode("utf-8", errors="replace").decode("utf-8")
    return normalized.strip() if strip else normalized


def bounded_external_text(
    value: object,
    *,
    max_chars: int,
    max_bytes: int | None = None,
    default: str          = "",
    suffix: str           = "…",
    strip: bool           = True,
    truncate: bool        = True,
) -> str:
    """删除 ANSI 与控制字符后按字符和 UTF-8 字节双重限长。默认字节预算为字符数的四倍；禁止截断的协议字段超限时返回默认值。"""

    byte_limit = max_chars * 4 if max_bytes is None else max_bytes

    def fits(text: str) -> bool:
        return len(text) <= max_chars and len(text.encode("utf-8")) <= byte_limit

    usable    = isinstance(value, (str, int, float)) and not isinstance(value, bool)
    candidate = ""
    if usable and not (isinstance(value, float) and not math.isfinite(value)):
        candidate = _normalize_external_text(str(value), strip=strip)
    fallback = _normalize_external_text(default, strip=strip)
    if not candidate or not truncate and not fits(candidate):
        candidate = fallback
    if fits(candidate):
        return candidate

    bounded_suffix = _normalize_external_text(suffix, strip=False)
    bounded_suffix = _utf8_prefix(bounded_suffix[:max_chars], byte_limit)
    char_budget    = max_chars - len(bounded_suffix)
    byte_budget    = byte_limit - len(bounded_suffix.encode("utf-8"))
    prefix         = _utf8_prefix(candidate[:char_budget], byte_budget)
    return prefix + bounded_suffix


def head_tail_preview(text: str, max_chars: int, *, marker: str) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    remaining = max_chars - len(marker)
    if remaining <= 0:
        return text[:max_chars]
    head = (remaining + 1) // 2
    tail = remaining - head
    return text[:head] + marker + (text[-tail:] if tail else "")


def quote_in(quote: object, source: object) -> bool:
    """模型给的摘录是不是原文里一字不改的连续片段：去掉全部空白后比较，空摘录不算。

    记忆整理核对笔记的出处、agent 核对发起人对待批准项的回答，都用这一处。
    """

    needle = _WHITESPACE_PATTERN.sub("", str(quote or ""))
    return bool(needle) and needle in _WHITESPACE_PATTERN.sub("", str(source or ""))


# 记录里被隐去的凭据留下的标记；短于 MIN_REDACT_CHARS 的值不隐去，换掉会把记录里的普通文字一起换掉。
REDACTED         = "〔已隐去〕"
MIN_REDACT_CHARS = 6


def redact(value: Any, secrets: Collection[str]) -> Any:
    """把 ``value``（字符串，或嵌套着字符串的列表、元组、字典）里出现的每个 ``secrets`` 换成 ``REDACTED``。

    先换长的：一个值包含另一个时不会只换掉里面那一段。字典的键不动；其他类型原样返回。
    """

    if isinstance(value, str):
        for secret in sorted(secrets, key=len, reverse=True):
            value = value.replace(secret, REDACTED)
        return value
    if isinstance(value, (list, tuple)):
        return type(value)(redact(item, secrets) for item in value)
    if isinstance(value, dict):
        return {key: redact(item, secrets) for key, item in value.items()}
    return value
