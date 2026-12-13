"""方法复用：她自己摸索出的查法（做完一个小课题后提炼），下次相近的小课题照着做。

方法是模型写的文字，**不是**词条、表达、兴趣的来源；提炼必须对得上真实的行动记录。
"""

from __future__ import annotations

from typing import Any

from .safety import clean_text, is_blocked, similar
from .stores import done_today, mark_done, new_id

MAX_METHODS   = 30
TEXT_CHARS    = 40
APPLIES_CHARS = 20


def active(methods: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in methods if m["status"] == "active"]


def action_rows(thread: dict[str, Any]) -> list[dict[str, Any]]:
    """睡前整理输入里的行动记录：下标、行动、参数、是否有用。"""

    return [
        {
            "index" : n,
            "action": row["action"],
            "arg"   : row["arg"],
            "useful": row["useful"],
        }
        for n, row in enumerate(thread["actions"])
    ]


def apply_extracted(
    methods: list[dict[str, Any]],
    raw: Any,
    finished: list[dict[str, Any]],
    blocked: tuple[str, ...],
    day: str,
    state: dict[str, Any],
    now: float,
) -> None:
    """当天 done 的小课题可以写一条查法（全天 ≤1 条）。

    核对：小课题这次确实 done；下标都存在且至少一个 ``useful``；文字不命中屏蔽词；与已有 active 方法
    相似时不新建。
    """

    if not isinstance(raw, list) or done_today(state, "method", day):
        return
    for row in raw:
        if not isinstance(row, dict):
            continue
        thread  = next((t for t in finished if t.get("id") == row.get("thread_id")), None)
        indices = row.get("actions")
        if thread is None or not isinstance(indices, list) or not indices:
            continue
        log = thread["actions"]
        if not all(type(i) is int and 0 <= i < len(log) for i in indices):
            continue
        if not any(log[i]["useful"] for i in indices):
            continue
        text    = clean_text(row.get("text"), TEXT_CHARS)
        applies = clean_text(row.get("applies_to"), APPLIES_CHARS)
        if not text or is_blocked(f"{text} {applies}", blocked):
            continue
        mark_done(state, "method", day)
        twin = next((m for m in active(methods) if similar(text, m["text"])), None)
        if twin is not None:
            return
        methods.append(
            {
                "id"         : new_id("m"),
                "text"       : text,
                "applies_to" : applies or thread["topic"][:APPLIES_CHARS],
                "from_thread": thread["id"],
                "created_at" : now,
                "status"     : "active",
            }
        )
        _trim(methods)
        return


def _trim(methods: list[dict[str, Any]]) -> None:
    """总量 ≤30：先丢最旧的退役方法，再丢最旧的。"""

    while len(methods) > MAX_METHODS:
        pool = [m for m in methods if m["status"] == "retired"] or methods
        methods.remove(min(pool, key=lambda m: m["created_at"]))
