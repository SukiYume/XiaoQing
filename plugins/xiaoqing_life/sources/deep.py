"""深读：把“扫了一眼”的 B 站条目读深一点——简介全文、UP 主置顶 / 回复；字幕、画面和语音由
``video.VideoReader`` 读。

读到多少说多少（``depth_of``）：取得视频内容或字幕的条目是“看了”，只有文字段的是“认真读了”，什么都
没有就还是“扫了一眼”。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import Any

from ..safety import is_blocked
from .base import SourceItem, SourcePassage, as_dict, as_list, segment_text

MAX_DESC_CHARS    = 800
MAX_DESC_SEGMENTS = 4
MAX_PINNED_CHARS  = 300
MAX_PINNED_SEGS   = 2
MAX_UP_REPLIES    = 3
UP_REPLY_CHARS    = 200

SKIM, READ, WATCHED = "skim", "read", "watched"


def assign_refs(passages: Iterable[SourcePassage], index: int) -> tuple[SourcePassage, ...]:
    """按条目序号重新编号 ``p<序号>.<n>``。"""

    return tuple(replace(p, ref=f"p{index}.{n}") for n, p in enumerate(passages, start=1))


def depth_of(item: SourceItem) -> str:
    """经历的 ``depth``：取得视频内容或字幕记为 watched，其他原文记为 read。"""

    if any(item.video.get(key) for key in ("captions", "frames", "audio")) or any(
        p.kind == "subtitle" for p in item.passages
    ):
        return WATCHED
    return READ if item.passages else SKIM


def _message(reply: Any) -> str:
    return str(as_dict(as_dict(reply).get("content")).get("message") or "")


def pinned_passages(page: dict[str, Any], blocked: Iterable[str]) -> list[SourcePassage]:
    """``data.top_replies[]`` 或 ``data.top.upper``（UP 主置顶，≤300 字切成 ≤2 段）。"""

    candidates = [*as_list(page.get("top_replies")), as_dict(page.get("top")).get("upper")]
    for reply in candidates:
        text = _message(reply)
        if not text:
            continue
        found = segment_text(
            text, "pinned", blocked, max_total=MAX_PINNED_CHARS, max_segments=MAX_PINNED_SEGS
        )
        if found:
            return found
    return []


def up_reply_passages(page: dict[str, Any], blocked: Iterable[str]) -> list[SourcePassage]:
    """楼中楼里 ``member.mid`` 等于 ``data.upper.mid`` 的回复（≤3 条）；结构缺失就没有。"""

    mid = as_dict(page.get("upper")).get("mid")
    if mid in (None, "", 0, "0"):
        return []
    blocked                    = tuple(blocked)
    found: list[SourcePassage] = []
    roots                      = [*as_list(page.get("top_replies")), *as_list(page.get("replies"))]
    for root in roots:
        for sub in as_list(as_dict(root).get("replies")):
            member = as_dict(as_dict(sub).get("member"))
            if str(member.get("mid")) != str(mid):
                continue
            text = segment_text(
                _message(sub), "up_reply", blocked, max_total=UP_REPLY_CHARS, max_segments=1
            )
            if text:
                found.append(text[0])
            if len(found) >= MAX_UP_REPLIES:
                return found
    return found


def deep_read(
    item: SourceItem, index: int, blocked: Iterable[str], reply_page: dict[str, Any] | None
) -> SourceItem:
    """补 ``passages``：简介全文，以及 ``reply_page``（已取到的热评接口 ``data``，没有就不读）里的 UP 主置顶和回复。"""

    blocked = tuple(blocked)
    # 简介全文是 ``watch`` 留下的原始 desc。
    found = segment_text(
        item.desc_raw, "desc", blocked, max_total=MAX_DESC_CHARS, max_segments=MAX_DESC_SEGMENTS
    )
    if reply_page:
        found += pinned_passages(reply_page, blocked)
        found += up_reply_passages(reply_page, blocked)
    kept = [p for p in found if not is_blocked(p.text, blocked)]
    return replace(item, passages=assign_refs(kept, index))
