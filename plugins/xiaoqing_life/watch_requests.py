"""朋友请她看的视频：登记、排队、开看、看完留下回话，等聊天侧取走。

聊天侧只交来链接，拿回一个不透明的请求编号；请求里没有任何用户 ID、群号，谁请她看的、看完找谁说都记在
聊天那边。这里记链接、什么时候请的、看到哪一步、看完的经历 ID。看完或看不成时，聊天侧用 ``followups``
取走要回话的请求，发出后回执（``mark_told``），同一件事只说一次；回执丢了隔一阵再给，最多给三次。

同一个视频排着队时不重复登记；每天最多开看 ``max_watch_requests_per_day`` 个，排队最多 ``MAX_QUEUED``
个，排了 ``EXPIRE_SECONDS``（三天）还没开看的过期；进程退出时正在看的，重新读进来时放回队列。状态在
``state["watch_requests"]``，按需出现。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from .sources.video import locate
from .stats import DAY
from .stores import new_id

MAX_QUEUED     = 8
MAX_KEPT       = 20
EXPIRE_SECONDS = 3 * DAY  # 排着队的请求三天没开看就过期
RETRY_SECONDS  = 1800.0  # 回话交出去以后没收到回执，隔这么久再给
MAX_HANDS      = 3
KEEP_SECONDS   = 3 * DAY  # 说完或过期的请求留多久再删
LINK_CHARS     = 200

QUEUED, WATCHING, DONE, FAILED, TOLD, EXPIRED = (
    "queued",
    "watching",
    "done",
    "failed",
    "told",
    "expired",
)
OPEN = frozenset({QUEUED, WATCHING})


def video_key(link: str) -> str:
    """同一个视频的键：BV／av 号加分 P；b23 短链接用它自己的路径。认不出来时为空。"""

    try:
        identity, page = locate(link)
    except ValueError:
        return ""
    if identity:
        return f"{identity}:p{page}"
    return "b23:" + urlsplit(link).path.strip("/")


def _rows(state: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = state.setdefault("watch_requests", [])
    return rows


def get(state: dict[str, Any], request_id: str) -> dict[str, Any] | None:
    return next((r for r in state.get("watch_requests", []) if r["id"] == request_id), None)


def started_today(state: dict[str, Any], day: str) -> int:
    return sum(1 for r in state.get("watch_requests", []) if r.get("started_on") == day)


def register(state: dict[str, Any], link: str, now: float) -> tuple[dict[str, Any] | None, bool]:
    """登记一个请她看的链接。返回（请求, 是否新登记）；链接认不出来或排队满了返回 (None, False)。

    同一个视频已经在排队或正在看时返回那一条，不重复登记。
    """

    key = video_key(link)
    if not key:
        return None, False
    rows = _rows(state)
    same = next((r for r in rows if r["key"] == key and r["status"] in OPEN), None)
    if same is not None:
        return same, False
    if sum(1 for r in rows if r["status"] == QUEUED) >= MAX_QUEUED:
        return None, False
    row = {
        "id"        : new_id("w"),
        "link"      : link[:LINK_CHARS],
        "key"       : key,
        "at"        : now,
        "status"    : QUEUED,
        "started_on": "",
        "episode_id": "",
        "reason"    : "",
        "handed_at" : 0.0,
        "hands"     : 0,
    }
    rows.append(row)
    return row, True


def next_pending(state: dict[str, Any], now: float) -> dict[str, Any] | None:
    """最早登记、还没过期的排队请求。"""

    queued = [
        r
        for r in state.get("watch_requests", [])
        if r["status"] == QUEUED and now - float(r["at"]) < EXPIRE_SECONDS
    ]
    return min(queued, key=lambda r: float(r["at"]), default=None)


def start(state: dict[str, Any], request_id: str, day: str) -> None:
    row = get(state, request_id)
    if row is not None:
        row.update(status=WATCHING, started_on=day)


def finish(state: dict[str, Any], request_id: str, episode_id: str) -> None:
    row = get(state, request_id)
    if row is not None:
        row.update(status=DONE, episode_id=episode_id)


def fail(state: dict[str, Any], request_id: str, reason: str) -> None:
    row = get(state, request_id)
    if row is not None:
        row.update(status=FAILED, reason=reason)


def requeue_interrupted(state: dict[str, Any]) -> None:
    """进程退出时正在看的请求没看完：放回队列重新看，开看次数不算那一回。只在没有任务在跑时调用。"""

    for row in state.get("watch_requests", []):
        if row["status"] == WATCHING:
            row.update(status=QUEUED, started_on="")


def followups(state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """看完或看不成、还没说给对方听的请求；交出去后没收到回执的，隔 ``RETRY_SECONDS`` 再给，最多三次。"""

    return [
        r
        for r in state.get("watch_requests", [])
        if r["status"] in (DONE, FAILED)
        and r["hands"] < MAX_HANDS
        and now - float(r["handed_at"]) >= RETRY_SECONDS
    ]


def hand(rows: list[dict[str, Any]], now: float) -> None:
    """这几条回话交给聊天侧了：记下时间和次数，等回执。"""

    for row in rows:
        row["handed_at"] = now
        row["hands"] += 1


def mark_told(state: dict[str, Any], request_ids: list[str]) -> bool:
    """聊天侧说过了（回话发出，或对方先问、她当场说了）：之后不再交回话。返回是否有改动。"""

    changed = False
    for request_id in request_ids:
        row = get(state, request_id)
        if row is not None and row["status"] in (DONE, FAILED):
            row["status"] = TOLD
            changed       = True
    return changed


def _settled(row: dict[str, Any]) -> bool:
    """不会再有动静的请求：说完了、过期了，或回话给满了次数。"""

    return row["status"] in (TOLD, EXPIRED) or row["hands"] >= MAX_HANDS


def prune(state: dict[str, Any], now: float) -> None:
    """排了三天没开看的过期；不会再有动静的留三天后删，总数超过 ``MAX_KEPT`` 时先删其中最早的。

    还在排队、正在看、等着回话的不删：它们各自有上限（``MAX_QUEUED``、一次只看一个、``MAX_HANDS``）。
    """

    rows = _rows(state)
    for row in rows:
        if row["status"] == QUEUED and now - float(row["at"]) >= EXPIRE_SECONDS:
            row["status"] = EXPIRED
    kept    = [r for r in rows if not (_settled(r) and now - float(r["at"]) >= KEEP_SECONDS)]
    extra   = {r["id"] for r in [r for r in kept if _settled(r)][: max(0, len(kept) - MAX_KEPT)]}
    rows[:] = [r for r in kept if r["id"] not in extra]
