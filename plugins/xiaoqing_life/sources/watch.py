"""“点开”一个 B 站视频：详情、标签与弹幕（不下载视频、不看画面）。

这一步只有文字：简介、标签和弹幕。弹幕按归一化文本计频，高频句是流行语候选的统计预筛；
弹幕最密的几个 30 秒时间桶记成 ``peaks``（真正看视频时先看这几处），前两处写成 ``dense_moment``。
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from xml.etree import ElementTree

from core.shared.log import LogEvent

from ..safety import clean_text, is_blocked, is_profane, normalize_for_match
from .base import (
    TEXT_CHARS,
    Fetcher,
    SourceDanmaku,
    SourceError,
    SourceItem,
    as_dict,
    as_list,
    require_ok,
    to_int,
)
from .bilibili import API, REFERER, bvid_of
from .subtitle import format_at

log = logging.getLogger(__name__)

MAX_DANMAKU_REFS  = 20
MAX_DANMAKU_CHARS = 40
BUCKET_SECONDS    = 30
MAX_DENSE_MOMENTS = 2
MAX_PEAKS         = 6
MIN_DENSE_COUNT   = 3
MAX_TAGS          = 6
RAW_DESC_CHARS    = 4000
MAX_DANMAKU_ROWS  = 20000
_RUN_RE           = re.compile(r"(.)\1{2,}")


def process_danmaku(
    rows: Iterable[tuple[float, str]],
    item_index: int,
    blocked: Iterable[str],
    *,
    top: int = MAX_DANMAKU_REFS,
) -> tuple[tuple[SourceDanmaku, ...], tuple[float, ...]]:
    """去超长刷屏、纯符号与屏蔽词，按归一化文本计频取前 ``top`` 个；另返回最密的时间桶起点（秒）。"""

    blocked                 = tuple(blocked)
    counts : Counter[str]   = Counter()
    shown  : dict[str, str] = {}
    buckets: Counter[int]   = Counter()
    for seconds, raw in rows:
        if len(raw) > MAX_DANMAKU_CHARS:
            continue
        text = clean_text(raw, MAX_DANMAKU_CHARS)
        key  = _RUN_RE.sub(r"\1\1\1", normalize_for_match(text))
        if not key or is_blocked(text, blocked) or is_profane(text):
            continue
        counts[key] += 1
        shown.setdefault(key, text)
        buckets[int(seconds) // BUCKET_SECONDS] += 1
    ranked  = counts.most_common(top)
    danmaku = tuple(
        SourceDanmaku(f"d{item_index}.{n}", shown[key], count)
        for n, (key, count) in enumerate(ranked, start=1)
    )
    return danmaku, peak_times(buckets)


def peak_times(buckets: Counter[int]) -> tuple[float, ...]:
    """弹幕最密的 ≤6 个时间桶的起点（秒），密的在前。

    忽略开头 30 秒（来了 / 前排）和最后一个桶，除非它们是仅有的数据；开头那个桶永远不算。
    """

    last = max(buckets, default=0)
    interior = Counter({b: c for b, c in buckets.items() if b not in (0, last)})
    pool     = interior or Counter({b: c for b, c in buckets.items() if b != 0})
    return tuple(
        float(bucket * BUCKET_SECONDS)
        for bucket, count in pool.most_common(MAX_PEAKS)
        if count >= MIN_DENSE_COUNT
    )


def dense_text(peaks: tuple[float, ...]) -> str:
    """最密的两处按时间先后写成一句（“1:00、2:30 前后弹幕最密”）；没有就是空串。"""

    spots = [format_at(at) for at in sorted(peaks[:MAX_DENSE_MOMENTS])]
    return "、".join(spots) + " 前后弹幕最密" if spots else ""


def parse_danmaku_xml(body: bytes) -> list[tuple[float, str]]:
    """``<d p="时间秒,...">文本</d>``；解析失败返回空。"""

    try:
        root = ElementTree.fromstring(body)  # noqa: S314 - 已拒绝 DTD 与实体
    except ElementTree.ParseError:
        return []
    rows: list[tuple[float, str]] = []
    for node in root.iter("d"):
        try:
            seconds = float(str(node.get("p", "0")).split(",", 1)[0])
        except ValueError:
            continue
        if node.text:
            rows.append((seconds, node.text))
        if len(rows) >= MAX_DANMAKU_ROWS:
            break
    return rows


async def _view(fetch: Fetcher, bvid: str) -> dict[str, object]:
    payload = require_ok(
        "bili_view",
        await fetch.get_json(f"{API}/x/web-interface/view", params={"bvid": bvid}, referer=REFERER),
    )
    return as_dict(payload.get("data"))


async def _tags(fetch: Fetcher, bvid: str) -> list[str]:
    payload = require_ok(
        "bili_tags",
        await fetch.get_json(f"{API}/x/tag/archive/tags", params={"bvid": bvid}, referer=REFERER),
    )
    names = (as_dict(row).get("tag_name") for row in as_list(payload.get("data")))
    return [clean_text(n, 12) for n in names if n][:MAX_TAGS]


async def watch(
    fetch: Fetcher, item: SourceItem, item_index: int, blocked: Iterable[str]
) -> SourceItem:
    """补充详情、标签、弹幕；任何一步失败只是少一块材料，条目照常可用。

    已经解析过分 P 的条目（带 ``cid``，见 ``sources.video.resolve``）不再取详情，弹幕按那个分 P 取。
    """

    bvid = bvid_of(item)
    if not bvid:
        return item
    blocked = tuple(blocked)
    updated = item
    cid     = item.cid
    if not cid:
        try:
            view  = await _view(fetch, bvid)
            owner = as_dict(view.get("owner")).get("name")
            desc  = clean_text(view.get("desc"), TEXT_CHARS)
            cid   = to_int(view.get("cid"))
            if not is_blocked(desc, blocked):
                updated = replace(
                    updated,
                    text       = desc or updated.text,
                    uploader   = clean_text(owner, 20) or updated.uploader,
                    duration_s = to_int(view.get("duration")),
                    desc_raw   = str(view.get("desc") or "")[:RAW_DESC_CHARS],
                    cid        = cid,
                )
        except SourceError as exc:
            log.warning(LogEvent("source.failed", source="bili_view", reason_code=exc.reason))
    try:
        tags = await _tags(fetch, bvid)
        updated = replace(updated, tags=tuple(dict.fromkeys((*updated.tags, *tags)))[:8])
    except SourceError as exc:
        log.warning(LogEvent("source.failed", source="bili_tags", reason_code=exc.reason))
    if cid:
        try:
            body = await fetch.get_xml(
                f"{API}/x/v1/dm/list.so", params={"oid": str(cid)}, referer=REFERER
            )
            danmaku, peaks = process_danmaku(parse_danmaku_xml(body), item_index, blocked)
            updated = replace(updated, danmaku=danmaku, dense_moment=dense_text(peaks), peaks=peaks)
        except SourceError as exc:
            log.warning(LogEvent("source.failed", source="bili_danmaku", reason_code=exc.reason))
    return updated
