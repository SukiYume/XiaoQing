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

from core.atomic_store import atomic_write_text, keyed_path_lock

from .utils import ARXIV_ID_RE

SCOPE_RE = re.compile(r"[gu][1-9][0-9]{0,19}")


def save_candidates(data_dir: Path, source_date: str, papers: list[dict[str, Any]]) -> None:
    """记下这一天筛出的论文和分数；同一天再筛一次时整份替换。"""

    path = data_dir / "candidates" / f"{source_date}.json"
    atomic_write_text(path, json.dumps(papers, ensure_ascii=False, indent=2))


def find_candidate(data_dir: Path, reference: str) -> dict[str, Any] | None:
    """序号只查最近一期。编号和链接按日期从新到旧查到第一篇即返回。"""

    paths = sorted((data_dir / "candidates").glob("*.json"), reverse=True)
    paper_id = ARXIV_ID_RE.search(reference)
    numbered = reference.isdecimal()
    if not numbered and paper_id is None:
        return None
    for path in paths:
        papers: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        if numbered:
            try:
                index = int(reference) - 1
            except ValueError:
                return None
            return papers[index] if 0 <= index < len(papers) else None
        for paper in papers:
            if paper_id is not None and paper["arxiv_id"] == paper_id.group():
                return paper
    return None


def record_feedback(data_dir: Path, scope: str, entry: dict[str, Any]) -> None:
    """往这本账的反馈文件末尾追加一条。"""

    path = data_dir / "feedback" / f"{scope}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with keyed_path_lock(path), path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(entry, ensure_ascii=False) + "\n")


def read_feedback(data_dir: Path, scope: str) -> list[dict[str, Any]]:
    """这本账的反馈，每篇论文一条：同一篇说过几次时按最后一次。"""

    path = data_dir / "feedback" / f"{scope}.jsonl"
    with keyed_path_lock(path):
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
    entries = [json.loads(line) for line in lines if line]
    return list({entry["arxiv_id"]: entry for entry in entries}.values())


def feedback_scopes(data_dir: Path) -> list[str]:
    """给过论文反馈的范围。"""

    return sorted(
        path.stem
        for path in (data_dir / "feedback").glob("*.jsonl")
        if SCOPE_RE.fullmatch(path.stem)
    )


def verdict_counts(data_dir: Path, scope: str) -> dict[str, int]:
    """这本账每种判断各有几篇：``{"relevant": 篇数, "irrelevant": 篇数}``，同一篇按最后一次算。"""

    counts = Counter(entry["verdict"] for entry in read_feedback(data_dir, scope))
    return {"relevant": counts["relevant"], "irrelevant": counts["irrelevant"]}


def forget(data_dir: Path, scope: str) -> None:
    """删掉这本账的反馈文件；范围不是 ``u<QQ号>`` 或 ``g<群号>`` 时抛出 ``ValueError``。"""

    if SCOPE_RE.fullmatch(scope) is None:
        raise ValueError(f"paper feedback scope must be u<QQ> or g<group>, not {scope!r}")
    path = data_dir / "feedback" / f"{scope}.jsonl"
    with keyed_path_lock(path):
        path.unlink(missing_ok=True)
