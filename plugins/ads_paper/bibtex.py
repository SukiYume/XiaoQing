"""用于安全识别条目边界和展示字段的小型结构化 BibTeX 解析器。"""

from __future__ import annotations

import re
from dataclasses import dataclass


class BibTeXParseError(ValueError):
    """非空 BibTeX 文档的条目边界或引用键无效。"""


@dataclass(frozen=True, slots=True)
class BibTeXEntry:
    entry_type  : str
    citation_key: str
    text        : str

    @property
    def title(self) -> str:
        return _entry_title(self.text)


_ENTRY_HEADER       = re.compile(r"@\s*([A-Za-z]+)\s*([({])")
_FIELD_START        = re.compile(r"([A-Za-z][A-Za-z0-9_:-]*)\s*=\s*")
_NON_CITATION_TYPES = frozenset({"comment", "preamble", "string"})


def _find_entry_end(text: str, opening_index: int) -> int:
    opening     = text[opening_index]
    closing     = "}" if opening == "{" else ")"
    depth       = 1
    quoted      = False
    escaped     = False
    brace_depth = 0
    index       = opening_index + 1
    while index < len(text):
        char = text[index]
        if escaped:
            escaped = False
            index += 1
            continue
        if char == "\\":
            escaped = True
            index += 1
            continue
        if char == '"':
            quoted = not quoted
            index += 1
            continue
        if not quoted:
            if opening == "(" and char == "{":
                brace_depth += 1
            elif opening == "(" and char == "}" and brace_depth:
                brace_depth -= 1
            elif brace_depth == 0:
                if char == opening:
                    depth += 1
                elif char == closing:
                    depth -= 1
                    if depth == 0:
                        return index + 1
        index += 1
    raise BibTeXParseError("unterminated BibTeX entry")


def _citation_key(entry_text: str, opening_index: int, entry_type: str) -> str:
    if entry_type in _NON_CITATION_TYPES:
        return ""
    index = opening_index + 1
    while index < len(entry_text) and entry_text[index].isspace():
        index += 1
    comma = entry_text.find(",", index)
    if comma < 0:
        raise BibTeXParseError("BibTeX citation entry is missing its key separator")
    key = entry_text[index:comma].strip()
    if not key or any(char.isspace() for char in key):
        raise BibTeXParseError("invalid BibTeX citation key")
    return key


def parse_bibtex_entries(text: str) -> list[BibTeXEntry]:
    """读取完整条目，保留字段里的 @ 符号。"""

    document                   = str(text or "")
    entries: list[BibTeXEntry] = []
    position                   = 0
    while True:
        marker = document.find("@", position)
        if marker < 0:
            break
        header = _ENTRY_HEADER.match(document, marker)
        if header is None:
            position = marker + 1
            continue
        entry_type    = header.group(1).lower()
        opening_index = header.end() - 1
        end           = _find_entry_end(document, opening_index)
        entry_text    = document[marker:end]
        local_opening = opening_index - marker
        entries.append(
            BibTeXEntry(
                entry_type   = entry_type,
                citation_key = _citation_key(entry_text, local_opening, entry_type),
                text         = entry_text,
            )
        )
        position = end
    if document.strip() and not entries:
        raise BibTeXParseError("document contains no valid BibTeX entries")
    return entries


def citation_entries(text: str) -> list[BibTeXEntry]:
    return [
        entry for entry in parse_bibtex_entries(text) if entry.entry_type not in _NON_CITATION_TYPES
    ]


def _value_end(text: str, start: int) -> int:
    if start >= len(text):
        return start
    opening = text[start]
    if opening in "{(":
        return _find_entry_end(text, start)
    if opening == '"':
        escaped = False
        for index in range(start + 1, len(text)):
            char = text[index]
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                return index + 1
        raise BibTeXParseError("unterminated quoted BibTeX field")
    # 裸值（数字、宏名）到逗号或条目结束括号为止。
    ends = [index for index in (text.find(char, start) for char in ",})") if index >= 0]
    return min(ends) if ends else len(text)


def _entry_title(entry_text: str) -> str:
    """按字段边界寻找标题，保留标题内部的嵌套花括号。"""

    # 只在顶层字段边界上顺序扫描，并整体跳过每个字段值：abstract={... title={x} ...}
    # 里出现的同名文本不会被当成顶层标题。
    position = entry_text.find(",") + 1
    if not position:
        return ""
    while position < len(entry_text):
        while position < len(entry_text) and (
            entry_text[position].isspace() or entry_text[position] == ","
        ):
            position += 1
        match = _FIELD_START.match(entry_text, position)
        if match is None:
            return ""
        start = match.end()
        end   = _value_end(entry_text, start)
        if match.group(1).lower() == "title":
            value = entry_text[start:end].strip()
            if len(value) >= 2 and (
                (value[0] == "{" and value[-1] == "}") or (value[0] == '"' and value[-1] == '"')
            ):
                value = value[1:-1]
            return " ".join(value.split())
        position = max(end, start + 1)
    return ""
