"""校验控制字符、清洗并截断外部文本，核对原文摘录。"""

import math
import re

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


def _normalize_external_text(value: str, *, strip_ansi: bool, strip: bool) -> str:
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    if strip_ansi:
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
    strip_ansi: bool      = True,
    strip: bool           = True,
    truncate: bool        = True,
) -> str:
    """删除 ANSI 与控制字符后按字符和 UTF-8 字节双重限长。默认字节预算为字符数的四倍；禁止截断的协议字段超限时返回默认值。"""

    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError("max_chars must be a positive integer")
    if max_bytes is None:
        max_bytes = max_chars * 4
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if not isinstance(default, str) or not isinstance(suffix, str):
        raise TypeError("default and suffix must be strings")

    fallback = _normalize_external_text(default, strip_ansi=strip_ansi, strip=strip)
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        candidate = fallback
    elif isinstance(value, float) and not math.isfinite(value):
        candidate = fallback
    else:
        candidate = _normalize_external_text(str(value), strip_ansi=strip_ansi, strip=strip)
        if not candidate:
            candidate = fallback

    if len(candidate) <= max_chars and len(candidate.encode("utf-8")) <= max_bytes:
        return candidate
    if not truncate:
        candidate = fallback
        if len(candidate) <= max_chars and len(candidate.encode("utf-8")) <= max_bytes:
            return candidate

    bounded_suffix = _normalize_external_text(suffix, strip_ansi=True, strip=False)
    bounded_suffix = _utf8_prefix(bounded_suffix[:max_chars], max_bytes)
    char_budget    = max(0, max_chars - len(bounded_suffix))
    byte_budget    = max(0, max_bytes - len(bounded_suffix.encode("utf-8")))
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
