"""原子持久化已学习表达，并合并多实例的增量更新。"""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .baseline_store import BaselineMergeStore


@dataclass
class ExpressionRecord:
    expression_id   : str
    chat_id         : str
    situation       : str
    style           : str
    content_list    : list[str] = field(default_factory=list)
    count           : int = 1
    last_active_time: float = field(default_factory=lambda: time.time())
    checked         : bool = False
    rejected        : bool = False


class ExpressionSnapshot(list[ExpressionRecord]):
    """随数据一起跨任务或线程传递基线，保存时只提交这次快照的增量。"""

    def __init__(self, records: dict[str, ExpressionRecord]) -> None:
        super().__init__(deepcopy(list(records.values())))
        self.baseline = records


class ExpressionStore(BaselineMergeStore[ExpressionRecord]):
    _FILE = "expressions.json"

    @staticmethod
    def _key(record: ExpressionRecord) -> str:
        return record.expression_id

    @staticmethod
    def _parse(item: dict[str, Any]) -> ExpressionRecord:
        return ExpressionRecord(
            expression_id    = item["expression_id"],
            chat_id          = item["chat_id"],
            situation        = item["situation"],
            style            = item["style"],
            content_list     = item["content_list"],
            count            = item["count"],
            last_active_time = item["last_active_time"],
            checked          = item["checked"],
            rejected         = item["rejected"],
        )

    def load(self) -> ExpressionSnapshot:
        return ExpressionSnapshot(self._read_records())

    def clear(self, chat_id: str) -> None:
        """删除一个会话的表达学习记录，并保留其它会话的记录。"""

        self._rewrite(
            lambda latest: {
                key: record for key, record in latest.items() if record.chat_id != chat_id
            }
        )

    @classmethod
    def _merge_record(
        cls,
        latest: ExpressionRecord | None,
        baseline: ExpressionRecord | None,
        desired: ExpressionRecord,
    ) -> ExpressionRecord:
        if latest is None:
            return deepcopy(desired)
        merged = deepcopy(latest)
        original_count = baseline.count if baseline is not None else 0
        merged.count = max(0, latest.count + (desired.count - original_count))
        original_content = baseline.content_list if baseline is not None else []
        removed = set(original_content) - set(desired.content_list)
        additions = [item for item in desired.content_list if item not in original_content]
        merged.content_list = [item for item in latest.content_list if item not in removed]
        merged.content_list.extend(item for item in additions if item not in merged.content_list)
        for field_name in (
            "chat_id",
            "situation",
            "style",
            "last_active_time",
            "checked",
            "rejected",
        ):
            original      = getattr(baseline, field_name) if baseline is not None else None
            desired_value = getattr(desired, field_name)
            if baseline is None or desired_value != original:
                setattr(merged, field_name, desired_value)
        return merged

    def save(self, items: ExpressionSnapshot) -> None:
        desired = deepcopy({record.expression_id: record for record in items})
        self._merge_and_save(desired, items.baseline)
        items.baseline = desired
