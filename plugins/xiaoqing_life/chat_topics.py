"""朋友们在聊什么（学 dafeiyu 的 chat_topics：朋友聊过的是她上网的方向，不是她自己的兴趣证据）。

1. **听到**：xiaoqing_chat 每轮回复带来本群最近的话题词（它自己的话题摘要里，只取话题和关键词，不是
   原话，没有任何 ID；只来自群聊，只取可以自然提起的）。这里只记话题词、听到几次和时间。
2. **挑**：睡前整理时她从这两三天听到的里挑 0–2 个自己也想去网上看看的公开话题（游戏、番剧、梗、新闻、
   作品……），写下到 B站搜什么；谁的私事、工作、身体、感情不挑。搜索词只来自这一步，原来的话题词不会
   直接发给任何网站。
3. **去看**：按兴趣上网时可以从挑出来的话题里抽一个去搜（``planner``），每个只看一次；刚挑出来、还没
   看过的话题让下一次上网不用再掷骰子（像 dafeiyu 的好奇火花）。这样看到的是朋友的话题：经历照常记下
   （带着是因为哪个话题去搜的），学说法照常，但不给她记兴趣证据、不开小课题、不长好奇边界，也不因为
   没看到喜欢的就记负面证据。

群里的说法：聊天侧每轮交来本群还没确认意思的说法（只有词本身）。这里记下它们出现在哪几天，两天以上
都出现过才拿单个词去百科查；她没在公开材料里见过的这些说法不进外部搜索词。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .lifecycle import TOPIC_CHARS
from .safety import clean_text, is_blocked, normalize_for_match, similar
from .stats import DAY

KEYWORD_CHARS       = 8
MAX_KEYWORDS        = 3
MAX_TOPICS_PER_TURN = 3
MAX_TOPICS_KNOWN    = 20
MAX_HEARD           = 40
HEARD_KEEP_DAYS     = 14
REVIEW_DAYS         = 3
MAX_REVIEW          = 8
SKIP_DAYS           = 7
MAX_PICKS           = 2
PICK_FRESH_DAYS     = 7
PICK_KEEP_DAYS      = 14
QUERY_CHARS         = 20
WHY_CHARS           = 30
TRY_GAP_HOURS       = 12  # 两次顺着朋友的话题去搜至少隔这么久


def clean_topics(value: Any, limit: int = MAX_TOPICS_PER_TURN) -> list[dict[str, Any]]:
    """聊天发来的 ``topics``：``[{"topic": str, "keywords": [str]}]``，类型不对的丢掉。"""

    if not isinstance(value, list):
        return []
    found: list[dict[str, Any]] = []
    for row in value[:limit]:
        if not isinstance(row, dict):
            continue
        topic    = clean_text(row.get("topic"), TOPIC_CHARS)
        words    = row.get("keywords")
        keywords = [
            k
            for k in (
                clean_text(w, KEYWORD_CHARS) for w in (words if isinstance(words, list) else [])
            )
            if k
        ][:MAX_KEYWORDS]
        if len(topic) >= 2:
            found.append({"topic": topic, "keywords": keywords})
    return found


def match(heard: list[dict[str, Any]], topic: str) -> dict[str, Any] | None:
    """``heard`` 里和 ``topic`` 是同一个话题（写法一样或相近）的那一条。"""

    key = normalize_for_match(topic)
    return next(
        (
            h
            for h in heard
            if normalize_for_match(str(h.get("topic", ""))) == key
            or similar(str(h["topic"]), topic)
        ),
        None,
    )


def record_heard(
    state: dict[str, Any], topics: Iterable[dict[str, Any]], now: float, blocked: tuple[str, ...]
) -> bool:
    """记下这一轮听到的话题词；返回是否改了状态。"""

    heard: list[dict[str, Any]] = state.setdefault("heard_topics", [])
    changed                     = False
    for row in topics:
        topic = str(row.get("topic") or "")
        if not topic or is_blocked(" ".join([topic, *row.get("keywords", [])]), blocked):
            continue
        entry = match(heard, topic)
        if entry is None:
            heard.append(
                {
                    "topic"      : topic,
                    "keywords"   : list(row.get("keywords", [])),
                    "first_at"   : now,
                    "last_at"    : now,
                    "turns"      : 1,
                    "status"     : "new",
                    "reviewed_at": 0.0,
                }
            )
        else:
            entry["last_at"]  = now
            entry["turns"]    = int(entry.get("turns", 0)) + 1
            merged            = [*entry.get("keywords", []), *row.get("keywords", [])]
            entry["keywords"] = list(dict.fromkeys(merged))[:MAX_KEYWORDS]
        changed = True
    if changed:
        prune(state, now)
    return changed


def prune(state: dict[str, Any], now: float) -> None:
    heard = [
        h
        for h in state.get("heard_topics", [])
        if now - float(h.get("last_at", 0.0)) <= HEARD_KEEP_DAYS * DAY
    ]
    heard.sort(key=lambda h: float(h.get("last_at", 0.0)))
    state["heard_topics"] = heard[-MAX_HEARD:]
    state["chat_topics"]  = [
        p
        for p in state.get("chat_topics", [])
        if now - float(p.get("picked_at", 0.0)) <= PICK_KEEP_DAYS * DAY
    ]


def for_review(state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """睡前给她看的：这两三天听到、还没挑过的（挑剩下的过一周又听到才再给）。听到次数多的在前。"""

    rows = []
    for h in state.get("heard_topics", []):
        if now - float(h.get("last_at", 0.0)) > REVIEW_DAYS * DAY:
            continue
        status = h.get("status")
        if status == "picked":
            continue
        reviewed = float(h.get("reviewed_at", 0.0))
        if status == "skipped" and (
            now - reviewed < SKIP_DAYS * DAY or float(h.get("last_at", 0.0)) <= reviewed
        ):
            continue
        rows.append(h)
    rows.sort(key=lambda h: (-int(h.get("turns", 0)), -float(h.get("last_at", 0.0))))
    return rows[:MAX_REVIEW]


def review_payload(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "topic"   : h["topic"],
            "keywords": list(h.get("keywords", [])),
            "times"   : int(h.get("turns", 0)),
        }
        for h in rows
    ]


def public_query(query: str, private: set[str]) -> str:
    """搜索词里去掉含群里说法的那几个词（``private_words``）；全去掉了返回空串。"""

    kept = [word for word in query.split() if not any(p in word for p in private)]
    return " ".join(kept)


def apply_review(
    state: dict[str, Any],
    offered: list[dict[str, Any]],
    raw: Any,
    now: float,
    blocked: tuple[str, ...],
    private: set[str],
) -> int:
    """睡前整理的 ``friends_topics``：只认给她看过的话题；给过的都标成挑了 / 没挑。返回挑出的个数。

    ``private`` 是群里在用、她没在公开材料里见过的说法：搜索词里含它们的词去掉，去光了就不挑。
    """

    picks: list[dict[str, Any]] = state.setdefault("chat_topics", [])
    by_key                      = {normalize_for_match(str(h["topic"])): h for h in offered}
    chosen: set[str]            = set()
    for row in raw if isinstance(raw, list) else []:
        if len(chosen) >= MAX_PICKS or not isinstance(row, dict):
            break
        key   = normalize_for_match(clean_text(row.get("topic"), TOPIC_CHARS))
        query = public_query(clean_text(row.get("query"), QUERY_CHARS), private)
        why   = clean_text(row.get("why"), WHY_CHARS)
        if key not in by_key or key in chosen or not query or is_blocked(f"{query} {why}", blocked):
            continue
        chosen.add(key)
        topic    = str(by_key[key]["topic"])
        picks[:] = [p for p in picks if p.get("topic") != topic]
        picks.append(
            {"topic": topic, "query": query, "why": why, "picked_at": now, "tried_at": 0.0}
        )
    for key, entry in by_key.items():
        entry["status"]      = "picked" if key in chosen else "skipped"
        entry["reviewed_at"] = now
    return len(chosen)


def fresh(state: dict[str, Any], now: float) -> list[dict[str, Any]]:
    """挑出来、还没去看过的话题，新挑的在前。离上一次顺着朋友的话题去搜还不到半天时先不给：她会去看看
    朋友们在聊什么，但上网的时间大多还是她自己的（生产里一天三次兴趣上网有两次是群聊话题）。"""

    picks = state.get("chat_topics", [])
    last = max((float(p.get("tried_at") or 0.0) for p in picks), default=0.0)
    if now - last < TRY_GAP_HOURS * 3600:
        return []
    rows = [
        p
        for p in picks
        if not p.get("tried_at") and now - float(p.get("picked_at", 0.0)) <= PICK_FRESH_DAYS * DAY
    ]
    return sorted(rows, key=lambda p: -float(p.get("picked_at", 0.0)))


def spark(state: dict[str, Any], now: float) -> bool:
    """有在上一次上网之后才挑出来、还没看过的话题：这次不用掷骰子。"""

    since = float(state.get("last_session_end", 0.0))
    return any(float(p.get("picked_at", 0.0)) > since for p in fresh(state, now))


def mark_tried(state: dict[str, Any], topic: str, now: float) -> None:
    for pick in state.get("chat_topics", []):
        if pick.get("topic") == topic:
            pick["tried_at"] = now


# ───────────────────────────── 群里的说法 ─────────────────────────────

# 两天以上都出现过才算群里真在用的说法（只出现一回的多半是一句话里的临时说法、名字或指令），才拿去
# 百科查；记 30 天，最多 200 个。
WORD_LOOKUP_DAYS = 2
WORD_KEEP_DAYS   = 30
MAX_WORDS        = 200


def heard_word(state: dict[str, Any], word: str, day: str, now: float) -> tuple[int, bool]:
    """记下群里这个没确认意思的说法今天出现过（只记词和日期，不记会话）。返回（出现过几天, 是否改了状态）。"""

    words: dict[str, dict[str, Any]] = state.setdefault("group_words", {})
    entry                            = words.setdefault(word, {"days": [], "at": now})
    if day in entry["days"]:
        return len(entry["days"]), False
    entry["days"] = [*entry["days"], day][-WORD_LOOKUP_DAYS:]
    entry["at"]   = now
    kept          = sorted(
        ((w, e) for w, e in words.items() if now - float(e["at"]) <= WORD_KEEP_DAYS * DAY),
        key=lambda pair: float(pair[1]["at"]),
    )
    state["group_words"] = dict(kept[-MAX_WORDS:])
    return len(entry["days"]), True


def private_words(state: dict[str, Any], terms: Mapping[str, Any]) -> set[str]:
    """群里在用、她没在公开材料里见过（不在她的词条里）的说法。"""

    return {word for word in state.get("group_words", {}) if normalize_for_match(word) not in terms}
