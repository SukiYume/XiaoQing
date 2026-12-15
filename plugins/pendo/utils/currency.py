"""账目币种边界：无汇率时分别统计，各币种金额保持独立。"""

from collections import defaultdict
from collections.abc import Iterable

from ..models.item import LedgerItem


def currency_label(code: str) -> str:
    """人民币保留既有符号，其他币种使用无歧义的 ISO 代码。"""
    return "¥" if code == "CNY" else f"{code} "


def group_by_currency(items: Iterable[LedgerItem]) -> dict[str, list[LedgerItem]]:
    """按币种分组后再聚合，禁止先相加再补单位。"""
    groups: dict[str, list[LedgerItem]] = defaultdict(list)
    for item in items:
        groups[item.currency].append(item)
    return dict(sorted(groups.items()))
