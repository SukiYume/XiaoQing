"""原子持久化已学习表达，并合并多实例的增量更新。"""

from __future__ import annotations

import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

from .baseline_store import BaselineMergeStore


@dataclass
class ExpressionRecord:
    """一个会话里学到的一句群友说法。"""

    expression_id: str
    chat_id      : str
    # 群友原话里的一小段，逐字照录。
    phrase: str
    # 这句话在什么时候说。
    situation: str
    # 群友说过这句话的条数。
    count           : int = 1
    last_active_time: float = field(default_factory=lambda: time.time())
    # 审核通过才会给她参考；被否决的留着，同一句不再学。
    checked : bool = False
    rejected: bool = False
    # 审核通过后算出的语义向量（``pack_vector`` 的结果）；还没算出来时为空，取用时这一句只看字面。
    vector: str = ""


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
            phrase           = item["phrase"],
            situation        = item["situation"],
            count            = item["count"],
            last_active_time = item["last_active_time"],
            checked          = item["checked"],
            rejected         = item["rejected"],
            vector           = item["vector"],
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
        # 两者都为空是新记录。键是随机编号，磁盘上已有而这次读到时没有的同一条不会出现。
        if latest is None or baseline is None:
            return deepcopy(desired)
        merged       = deepcopy(latest)
        merged.count = latest.count + desired.count - baseline.count
        for field_name in ("situation", "last_active_time", "checked", "rejected", "vector"):
            desired_value = getattr(desired, field_name)
            if desired_value != getattr(baseline, field_name):
                setattr(merged, field_name, desired_value)
        return merged

    def save(self, items: ExpressionSnapshot) -> None:
        desired = deepcopy({record.expression_id: record for record in items})
        self._merge_and_save(desired, items.baseline)
        items.baseline = desired
