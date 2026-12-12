"""提供有界、可校验的天文学中英词典查询。"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Literal, NamedTuple

from core.sdk.args import quote_token, tokenize
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, run_sync, segments
from core.shared.log import LogEvent
from core.shared.text import has_control_characters

logger = logging.getLogger(__name__)

MAX_ARGUMENT_CHARS = 512
MAX_QUERY_CHARS    = 256
MAX_RESULTS        = 100
DEFAULT_RESULTS    = 10
MAX_PAGE           = 50_000

_HELP_ALIASES    = frozenset({"help", "帮助"})
_EXACT_OPTIONS   = frozenset({"-e", "--exact"})
_LIMIT_OPTIONS   = frozenset({"-n", "--num", "--size", "--page-size"})
_PAGE_OPTIONS    = frozenset({"-p", "--page"})
_LIMIT_PATTERN   = re.compile(r"[1-9][0-9]{0,2}\Z")
_PAGE_PATTERN    = re.compile(r"[1-9][0-9]{0,4}\Z")
_CHINESE_PATTERN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002fa1f]")

HELP_TEXT = """📖 天文学词典

查询中国天文学会天文学名词审定委员会发布的中英天文学名词。

用法
/dict <词汇>  直接查询；最相关词条优先
/dict <词汇> --exact  只看完整匹配
/dict <词汇> --page <页码>  查看指定页
/dict <词汇> --size <1-100>  指定每页条数
/dict help  显示完整帮助

示例
/dict galaxy
/dict 星系
/dict "fast radio burst" --exact
/dict galaxy --page 2
/dict star --size 20 --page 3

直接查询会自动判断中英方向；多词按“全部包含”匹配。
结果末尾会给出可直接复制的上一页、下一页命令。"""


class DictionaryEntry(NamedTuple):
    """保存原始词条及用于不区分大小写查询的源词。"""

    source       : str
    destination  : str
    source_folded: str


@dataclass(frozen=True)
class DictionaryRequest:
    """一次已经消除选项歧义的词典请求。"""

    action     : Literal["help", "query"]
    query      : str  = ""
    exact_match: bool = False
    max_results: int  = DEFAULT_RESULTS
    page       : int  = 1


def _clean_query(value: str) -> str:
    """规范化用户查询，同时阻止巨型或不可显示的扫描请求。"""

    cleaned = value.strip()
    if not cleaned:
        raise ValueError("请提供要查询的词汇")
    if len(cleaned) > MAX_QUERY_CHARS:
        raise ValueError(f"查询词不能超过 {MAX_QUERY_CHARS} 个字符")
    if has_control_characters(cleaned):
        raise ValueError("查询词不能包含控制字符")
    return cleaned


def _parse_ascii_int(value: str, *, pattern: re.Pattern[str], maximum: int, label: str) -> int:
    """解析 1 到 ``maximum`` 的 ASCII 整数；``pattern`` 先限制位数，再比较上限。"""

    if pattern.fullmatch(value) is None or int(value) > maximum:
        raise ValueError(f"{label}必须是 1 到 {maximum} 的 ASCII 整数")
    return int(value)


def _parse_request(args: str) -> DictionaryRequest:
    """解析词典的分页、精确匹配和选项终止符。"""

    if len(args) > MAX_ARGUMENT_CHARS:
        raise ValueError(f"命令参数不能超过 {MAX_ARGUMENT_CHARS} 个字符")
    if has_control_characters(args):
        raise ValueError("命令参数不能包含控制字符")
    try:
        tokens = tokenize(args, strict=True)
    except ValueError as exc:
        raise ValueError("命令中的引号没有闭合") from exc
    if not tokens:
        return DictionaryRequest("help")
    if tokens[0].casefold() in _HELP_ALIASES:
        if len(tokens) == 1:
            return DictionaryRequest("help")
        raise ValueError("help 子命令不接受额外参数；用法：/dict help")

    exact_match             = False
    limit_seen              = False
    page_seen               = False
    max_results             = DEFAULT_RESULTS
    page                    = 1
    query_tokens: list[str] = []
    options_enabled         = True
    index                   = 0
    while index < len(tokens):
        token = tokens[index]
        if options_enabled and token == "--":
            options_enabled = False
        elif options_enabled and token in _EXACT_OPTIONS:
            if exact_match:
                raise ValueError("精确匹配选项不能重复")
            exact_match = True
        elif options_enabled and token in _LIMIT_OPTIONS:
            if limit_seen:
                raise ValueError("每页条数选项不能重复")
            index += 1
            if index >= len(tokens):
                raise ValueError("每页条数选项缺少数值")
            max_results = _parse_ascii_int(
                tokens[index], pattern=_LIMIT_PATTERN, maximum=MAX_RESULTS, label="每页条数"
            )
            limit_seen = True
        elif options_enabled and token in _PAGE_OPTIONS:
            if page_seen:
                raise ValueError("页码选项不能重复")
            index += 1
            if index >= len(tokens):
                raise ValueError("页码选项缺少数值")
            page = _parse_ascii_int(
                tokens[index], pattern=_PAGE_PATTERN, maximum=MAX_PAGE, label="页码"
            )
            page_seen = True
        elif options_enabled and token.startswith("-") and token != "-":
            raise ValueError(f"未知选项：{token}")
        else:
            query_tokens.append(token)
        index += 1

    return DictionaryRequest(
        "query",
        query       = _clean_query(" ".join(query_tokens)),
        exact_match = exact_match,
        max_results = max_results,
        page        = page,
    )


def _query_command(
    query: str, *, exact_match: bool, max_results: int, page: int | None = None
) -> str:
    """构造查询词优先、可复制执行且无歧义的规范命令。"""

    parts              = ["/dict"]
    options: list[str] = []
    if exact_match:
        options.append("--exact")
    if max_results != DEFAULT_RESULTS:
        options.extend(("--size", str(max_results)))
    if page is not None:
        options.extend(("--page", str(page)))
    if query.startswith("-"):
        parts.extend(options)
        parts.append("--")
        parts.append(quote_token(query))
    else:
        parts.append(quote_token(query))
        parts.extend(options)
    return " ".join(parts)


@lru_cache(maxsize=4)
def _load_dictionary(path: Path) -> tuple[DictionaryEntry, ...]:
    """每行是制表符分隔的源词和译词；来源、版本和校验值记在同目录的 ``manifest.json``。"""

    pairs = (line.split("\t") for line in path.read_text(encoding="utf-8").splitlines())
    return tuple(
        DictionaryEntry(source, destination, source.casefold()) for source, destination in pairs
    )


def _contains_at_word_boundary(source: str, value: str) -> bool:
    """判断子串是否从字符串开头或非字母数字字符之后开始。"""

    start = 0
    while True:
        position = source.find(value, start)
        if position < 0:
            return False
        if position == 0 or not source[position - 1].isalnum():
            return True
        start = position + 1


def _relevance_key(
    entry: DictionaryEntry, query: str, folded: str, keywords: list[str]
) -> tuple[int, int]:
    """把原样精确、忽略大小写精确、前缀和词边界匹配依次前置。"""

    source = entry.source_folded
    if entry.source == query:
        rank = 0
    elif source == folded:
        rank = 1
    elif entry.source.startswith(query):
        rank = 2
    elif source.startswith(folded):
        rank = 3
    elif _contains_at_word_boundary(source, folded):
        rank = 4
    elif folded in source:
        rank = 5
    elif all(_contains_at_word_boundary(source, keyword) for keyword in keywords):
        rank = 6
    else:
        rank = 7
    return rank, len(entry.source)


def _sorted_fuzzy_matches(
    entries: tuple[DictionaryEntry, ...], query: str, folded: str, keywords: list[str]
) -> list[DictionaryEntry]:
    """返回满足全部关键词的词条，并按用户感知的相关度稳定排序。"""

    matches = [
        entry for entry in entries if all(keyword in entry.source_folded for keyword in keywords)
    ]
    matches.sort(key=lambda entry: _relevance_key(entry, query, folded, keywords))
    return matches


def _exact_miss_message(
    query: str, direction_label: str, suggestions: list[DictionaryEntry]
) -> str:
    """为没有完整匹配的查询提供少量模糊结果和可复制命令。"""

    lines = [f"❌ 没有完全匹配“{query}”的词条（{direction_label}）"]
    if not suggestions:
        lines.append("试试去掉 --exact、缩短查询词或检查拼写")
        return "\n".join(lines)

    shown = suggestions[:5]
    lines.extend(("", f"相近词条（模糊匹配共 {len(suggestions)} 条）"))
    lines.extend(
        f"{index}. {entry.source} → {entry.destination}" for index, entry in enumerate(shown, 1)
    )
    lines.append(
        "\n查看全部：" + _query_command(query, exact_match=False, max_results=DEFAULT_RESULTS)
    )
    return "\n".join(lines)


def _query_astrodict_sync(
    query: str, plugin_dir: Path, exact_match: bool, max_results: int, page: int
) -> str:
    """在内置词条中执行确定性的精确或多关键词查询。"""

    if _CHINESE_PATTERN.search(query) is not None:
        filename, direction_label = "astrodict_ce.txt", "中译英"
    else:
        filename, direction_label = "astrodict_ec.txt", "英译中"
    try:
        entries = _load_dictionary(plugin_dir / "assets" / filename)
    except FileNotFoundError:
        return f"天文学词典数据文件不存在: {filename}；请重新安装包含 package data 的发行包"

    folded   = query.casefold()
    keywords = folded.split()
    if exact_match:
        all_matches = [entry for entry in entries if entry.source_folded == folded]
        all_matches.sort(key=lambda entry: _relevance_key(entry, query, folded, keywords))
        if not all_matches:
            suggestions = _sorted_fuzzy_matches(entries, query, folded, keywords)
            return _exact_miss_message(query, direction_label, suggestions)
    else:
        all_matches = _sorted_fuzzy_matches(entries, query, folded, keywords)
        if not all_matches:
            return (
                f"❌ 没有找到与“{query}”相关的词条（{direction_label}）\n"
                "试试缩短查询词或检查拼写；帮助：/dict help"
            )

    total_found = len(all_matches)

    total_pages = (total_found + max_results - 1) // max_results
    if page > total_pages:
        return f"❌ 第 {page} 页超出范围（共 {total_pages} 页）\n最后一页：" + _query_command(
            query, exact_match=exact_match, max_results=max_results, page=total_pages
        )

    page_start = (page - 1) * max_results
    page_end   = page_start + max_results
    matches    = all_matches[page_start:page_end]
    mode       = "｜精确匹配" if exact_match else ""
    lines      = [f"📖 “{query}”｜{direction_label}{mode}", ""]
    lines.extend(
        f"{index}. {entry.source} → {entry.destination}"
        for index, entry in enumerate(matches, page_start + 1)
    )
    lines.append(
        f"\n共找到 {total_found} 条结果｜第 {page}/{total_pages} 页｜每页 {max_results} 条"
    )
    navigation: list[str] = []
    if page > 1:
        navigation.append(
            "上一页："
            + _query_command(query, exact_match=exact_match, max_results=max_results, page=page - 1)
        )
    if page < total_pages:
        navigation.append(
            "下一页："
            + _query_command(query, exact_match=exact_match, max_results=max_results, page=page + 1)
        )
    lines.extend(navigation)
    return "\n".join(lines)


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """解析一条词典命令，并返回稳定的公开消息。"""

    try:
        query = _parse_request(request.args)
    except ValueError as exc:
        return segments(f"❌ {exc}")
    if query.action == "help":
        return segments(HELP_TEXT)
    logger.info(
        LogEvent(
            "dict.query",
            query_length = len(query.query),
            exact        = query.exact_match,
            page         = query.page,
            page_size    = query.max_results,
        )
    )
    result = await run_sync(
        _query_astrodict_sync,
        query.query,
        context.plugin_dir,
        query.exact_match,
        query.max_results,
        query.page,
    )
    return segments(result)
