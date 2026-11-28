"""每天筛出的候选和每本账（``u<QQ号>`` / ``g<群号>``）自己的论文反馈，存在插件数据目录里。

``candidates/<源列表日期>.json`` 是这一天筛出的论文 ``[{arxiv_id, title, score}]``，顺序就是列表里的
序号；``feedback/<范围>.jsonl`` 一行一条反馈：arXiv 编号、标题、判断（``relevant`` / ``irrelevant``）、
时刻（Unix 秒）和原话。反馈按人按群分开，私聊里的反馈只在这个人的文件里，群里的只在这个群的文件里。
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from core.plugin_base import atomic_write_text

_SCOPE_RE = re.compile(r"[gu][1-9][0-9]{0,19}")


def save_candidates(data_dir: Path, source_date: str, papers: list[dict[str, Any]]) -> None:
    """记下这一天筛出的论文和分数；同一天再筛一次时整份替换。"""

    path = data_dir / "candidates" / f"{source_date}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(papers, ensure_ascii=False, indent=2))


def load_candidates(data_dir: Path, source_date: str) -> list[dict[str, Any]]:
    """这一天筛出的论文和分数，顺序就是列表里的序号。"""

    path = data_dir / "candidates" / f"{source_date}.json"
    papers: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return papers


def candidate_days(data_dir: Path) -> list[list[dict[str, Any]]]:
    """记下的每一天的候选，新的在前；还没有时为空。"""

    paths = sorted((data_dir / "candidates").glob("*.json"), reverse=True)
    return [load_candidates(data_dir, path.stem) for path in paths]


def record_feedback(data_dir: Path, scope: str, entry: dict[str, Any]) -> None:
    """往这本账的反馈文件末尾追加一条。"""

    path = data_dir / "feedback" / f"{scope}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_feedback(data_dir: Path, scope: str) -> list[dict[str, Any]]:
    """这本账的反馈，每篇论文一条：同一篇说过几次时按最后一次。"""

    path = data_dir / "feedback" / f"{scope}.jsonl"
    if not path.exists():
        return []
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    return list({entry["arxiv_id"]: entry for entry in entries}.values())


def feedback_scopes(data_dir: Path) -> list[str]:
    """给过论文反馈的范围。"""

    return sorted(path.stem for path in (data_dir / "feedback").glob("*.jsonl"))


def verdict_counts(data_dir: Path, scope: str) -> dict[str, int]:
    """这本账每种判断各有几篇：``{"relevant": 篇数, "irrelevant": 篇数}``，同一篇按最后一次算。"""

    counts = Counter(entry["verdict"] for entry in read_feedback(data_dir, scope))
    return {"relevant": counts["relevant"], "irrelevant": counts["irrelevant"]}


def forget(data_dir: Path, scope: str) -> None:
    """删掉这本账的反馈文件；范围不是 ``u<QQ号>`` 或 ``g<群号>`` 时抛出 ``ValueError``。"""

    if _SCOPE_RE.fullmatch(scope) is None:
        raise ValueError(f"paper feedback scope must be u<QQ> or g<group>, not {scope!r}")
    (data_dir / "feedback" / f"{scope}.jsonl").unlink(missing_ok=True)
