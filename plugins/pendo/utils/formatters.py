"""Pendo 的消息格式化、命令参数的提取和检查，以及命令列表的分页。"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, tzinfo
from typing import Any

from ..config import PendoConfig
from ..models.item import LedgerItem
from .validators import NAME_CHARS

UNSAFE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def single_line_text(value: Any) -> str:
    """移除控制字符并把用户可见字段压缩成安全单行。"""

    text = UNSAFE_CONTROL_RE.sub("", str(value or ""))
    return " ".join(text.split())


def check_length(text: str, label: str, limit: int) -> str:
    """命令参数超过 ``limit`` 字时报错，错误里写明是哪个字段（``label``）；不截断。"""

    if len(text) > limit:
        raise ValueError(f"{label}不能超过 {limit} 字")
    return text


def collection_node_title(collection_title: Any, node_title: Any) -> str:
    """集合标题和节点标题合成“集合 · 节点”；重复日程两者相同时只写一次。"""

    collection_text = str(collection_title or "") or "无标题"
    node_text       = str(node_title or "") or "无标题"
    return collection_text if collection_text == node_text else f"{collection_text} · {node_text}"


# 优先级图标映射
PRIORITY_ICONS = {
    1: "🔴",  # 紧急
    2: "🟠",  # 高
    3: "🟡",  # 中
    4: "🟢",  # 低
    5: "⚪",  # 最低
}

# 优先级名称
PRIORITY_NAMES = {1: "紧急", 2: "高", 3: "中", 4: "低", 5: "最低"}

# 优先级文本映射（图标 + 名称）
PRIORITY_LABELS = {
    level: f"{PRIORITY_ICONS[level]}{name}" for level, name in PRIORITY_NAMES.items()
}

# 任务状态图标
STATUS_ICONS = {"open": "⬜", "done": "✅", "cancelled": "❌"}

# 条目类型图标
TYPE_ICONS = {"event": "🗓️", "task": "✅", "note": "📝", "diary": "📔", "ledger": "💰"}

# 条目类型的叫法；搜索分组和导出章节按模块叫，账目那一类叫“记账”
TYPE_LABELS    = {"event": "日程", "task": "待办", "note": "笔记", "diary": "日记", "ledger": "账目"}
SECTION_LABELS = {**TYPE_LABELS, "ledger": "记账"}
TYPE_NAMES     = {kind: f"{TYPE_ICONS[kind]} {label}" for kind, label in SECTION_LABELS.items()}

# 账目交易类型名称，以及金额前表示收支方向的符号
TRANSACTION_TYPE_LABELS = {"income": "收入", "expense": "支出"}
TRANSACTION_SIGNS       = {"income": "+", "expense": "-"}


@dataclass(slots=True)
class LedgerTotals:
    """聊天和定时报告共用的收支分类汇总，金额按整数分累计。"""

    income_by_category : Counter[str] = field(default_factory=Counter)
    expense_by_category: Counter[str] = field(default_factory=Counter)
    top_expense        : LedgerItem | None = None

    @property
    def income_cents(self) -> int:
        return self.income_by_category.total()

    @property
    def expense_cents(self) -> int:
        return self.expense_by_category.total()


def summarize_ledger(items: Iterable[LedgerItem]) -> LedgerTotals:
    totals = LedgerTotals()
    for item in items:
        if item.transaction_type == "income":
            totals.income_by_category[item.ledger_category] += item.amount_cents
        else:
            totals.expense_by_category[item.ledger_category] += item.amount_cents
            if totals.top_expense is None or item.amount_cents > totals.top_expense.amount_cents:
                totals.top_expense = item
    return totals


# 改标题的说法：“标题改为 X”“名字：X”这类，以及“改名为 X”“重命名 X”；X 跟在后面
TITLE_EDIT_PREFIXES = (
    r"(?:标题|名字|名称)\s*(?:改为|改成|改到|设为|设置为|重命名为|:|：)",
    r"(?:改名|重命名)\s*(?:为|成)?",
)

# 标签名的写法：validators.validate_tag 允许的字符
TAG_NAME_PATTERN = rf"[{NAME_CHARS}]+"
TAG_TOKEN_RE     = re.compile(rf"(?<!\S)#({TAG_NAME_PATTERN})(?=\s|$)")


def extract_tags(text: str | None) -> list[str]:
    return TAG_TOKEN_RE.findall(text or "")


def is_tag_token(text: str | None) -> bool:
    return re.fullmatch(rf"#{TAG_NAME_PATTERN}", text or "") is not None


@dataclass(frozen=True, slots=True)
class ListPage:
    """命令列表的第 ``number`` 页，每页 ``LIST_PAGE_SIZE`` 条；``show_all`` 时一页列出全部。"""

    number  : int
    show_all: bool

    @property
    def offset(self) -> int:
        return 0 if self.show_all else (self.number - 1) * PendoConfig.LIST_PAGE_SIZE

    @property
    def limit(self) -> int | None:
        return None if self.show_all else PendoConfig.LIST_PAGE_SIZE

    @property
    def label(self) -> str:
        """标题里的页码说明：全部显示，或者从第 2 页起写出页码。"""
        if self.show_all:
            return " (全部显示)"
        return f" (第{self.number}页)" if self.number > 1 else ""

    def has_more(self, total: int) -> bool:
        """共 ``total`` 条时，这一页后面还有没有。"""
        return not self.show_all and self.number * PendoConfig.LIST_PAGE_SIZE < total


class ItemFormatter:
    """格式化条目在聊天中的显示。"""

    @staticmethod
    def format_priority(priority: int) -> str:
        """显示优先级名称和图标，未知值按中等优先级显示。"""
        return PRIORITY_LABELS.get(priority, PRIORITY_LABELS[3])

    @staticmethod
    def format_priority_icon(priority: int) -> str:
        """未知优先级使用中等图标。"""
        return PRIORITY_ICONS.get(priority, PRIORITY_ICONS[3])

    @staticmethod
    def format_status_icon(status: str) -> str:
        """未知任务状态使用空白图标。"""
        return STATUS_ICONS.get(status, "⬜")

    @staticmethod
    def format_datetime(dt_str: str, fmt: str = "%Y-%m-%d %H:%M", *, tz: tzinfo) -> str:
        """按用户时区显示 ISO 时间，解析失败时保留原值。"""
        try:
            parsed = datetime.fromisoformat(dt_str)
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(tz)
            return parsed.strftime(fmt)
        except (ValueError, TypeError):
            return dt_str

    @staticmethod
    def format_time(dt_str: str, *, tz: tzinfo) -> str:
        """以用户时区显示时分。"""
        return ItemFormatter.format_datetime(dt_str, "%H:%M", tz=tz)

    @staticmethod
    def format_tags(tags: list[str]) -> str:
        """用空格分隔带井号的标签。"""
        return " ".join(f"#{tag}" for tag in tags)

    @staticmethod
    def format_time_range(start_time: str | None, end_time: str | None, *, tz: tzinfo) -> str:
        """同日显示时分，跨日的结束时间包含日期。"""
        if not start_time:
            return ""

        start_str = ItemFormatter.format_time(start_time, tz=tz)

        if end_time:
            # 跨天的结束时间带上日期，避免“09:00 - 09:00”看起来像零时长。
            same_day = ItemFormatter.format_datetime(
                start_time, "%Y-%m-%d", tz=tz
            ) == ItemFormatter.format_datetime(end_time, "%Y-%m-%d", tz=tz)
            end_str = ItemFormatter.format_datetime(
                end_time, "%H:%M" if same_day else "%m-%d %H:%M", tz=tz
            )
            return f"{start_str} - {end_str}"

        return start_str

    @staticmethod
    def truncate_content(content: str, max_length: int) -> str:
        """超过 ``max_length`` 字时截断并加上省略号。"""
        if not content:
            return ""
        if len(content) <= max_length:
            return content
        return content[:max_length] + "..."
