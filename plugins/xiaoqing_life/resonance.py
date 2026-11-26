"""触动与心得：触动她的一刻（``resonances``）和睡前从中留下、会影响她待人说话的心得（``growth``）。

触动什么感觉都算，感觉是她自己说的词（``emotion``）：那一刻的原文已和材料逐字核对，为什么、想学的和
想带走的是她自己写的；同一条内容只留最近的一次，保留 90 天、至多 60 条。睡前整理把当天的触动给她看，
她可以留下至多一条心得；和已有的心得说的是一回事就加深那一条，30 天没再加深就淡了，同时至多 3 条。
聊天侧怎么取用在 ``turn_context``。触动和心得只是她自己的感受，不成为词条、表达或兴趣的来源。
"""

from __future__ import annotations

from datetime import tzinfo
from typing import Any

from .days import DAY, episode_day
from .digest import Resonance
from .safety import clean_text, is_blocked, is_profane, similar
from .stores import new_id

MAX_RESONANCES      = 60
RESONANCE_KEEP_DAYS = 90
MAX_GROWTH          = 3
GROWTH_KEEP_DAYS    = 30
MAX_GROWTH_CHARS    = 40


def add(
    resonances: list[dict[str, Any]], resonance: Resonance, episode: dict[str, Any], now: float
) -> dict[str, Any]:
    """记一次触动，连同那条经历的标题、UP 主、链接和话题；同一条内容之前的那次被替换。

    经历上也记一份（``episode["resonance"]``）：聊天说起这条经历、统一记忆写这条经历时不用再查触动。
    """

    episode["resonance"] = {
        "emotion"   : resonance.emotion,
        "why"       : resonance.why,
        "quote"     : resonance.quote,
        "quote_from": resonance.quote_from,
        "trait"     : resonance.trait,
        "carry"     : resonance.carry,
    }
    row = {
        "id"        : new_id("r"),
        "at"        : now,
        "episode_id": episode["id"],
        "item_id"   : resonance.item_id,
        "title"     : episode["title"],
        "uploader"  : episode["uploader"],
        "url"       : episode["url"],
        **episode["resonance"],
        "moment"   : resonance.at,
        "share"    : resonance.share,
        "topics"   : list(episode["topics"]),
        "reflected": False,
        "last_used": 0.0,
    }
    resonances[:] = [r for r in resonances if r["item_id"] != resonance.item_id] + [row]
    del resonances[:-MAX_RESONANCES]
    return row


def prune(resonances: list[dict[str, Any]], now: float) -> None:
    resonances[:] = [r for r in resonances if now - float(r["at"]) <= RESONANCE_KEEP_DAYS * DAY]


def for_review(
    resonances: list[dict[str, Any]], day: str, zone: tzinfo | None
) -> list[dict[str, Any]]:
    """这一天（她的一天，凌晨 5 点分界）还没在睡前回顾过的触动。"""

    return [r for r in resonances if not r["reflected"] and episode_day(r, zone) == day]


def active_growth(growth: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """30 天内加深过的心得里最近的 3 条，新的在前。"""

    fresh = [g for g in growth if now - float(g["updated_at"]) <= GROWTH_KEEP_DAYS * DAY]
    return sorted(fresh, key=lambda g: float(g["updated_at"]), reverse=True)[:MAX_GROWTH]


def reflect(
    growth: list[dict[str, Any]],
    reviewed: list[dict[str, Any]],
    raw: Any,
    now: float,
    blocked: tuple[str, ...],
) -> bool:
    """睡前写下的心得（``{"text", "from": [触动 ID]}``）：引用的都是给她看的那几条触动、文字 ≤40 字且干净
    才收；和一条还在的心得说的是一回事就加深那一条。给她看过的触动都标成已回顾。返回是否收下。"""

    for row in reviewed:
        row["reflected"] = True
    known = {r["id"]: r for r in reviewed}
    ids   = raw.get("from") if isinstance(raw, dict) else None
    if (
        not isinstance(ids, list)
        or not ids
        or not all(isinstance(i, str) and i in known for i in ids)
    ):
        return False
    text = clean_text(raw.get("text"), MAX_GROWTH_CHARS)
    if not text or is_blocked(text, blocked) or is_profane(text):
        return False
    titles = list(dict.fromkeys(known[i]["title"] for i in ids))
    same   = next((g for g in active_growth(growth, now) if similar(g["text"], text)), None)
    if same is not None:
        same.update(
            updated_at = now,
            times      = int(same["times"]) + 1,
            sources    = list(dict.fromkeys([*same["sources"], *ids])),
            titles     = list(dict.fromkeys([*same["titles"], *titles]))[-3:],
        )
    else:
        growth.append(
            {
                "id"        : new_id("g"),
                "text"      : text,
                "sources"   : list(ids),
                "titles"    : titles,
                "created_at": now,
                "updated_at": now,
                "times"     : 1,
            }
        )
    growth[:] = active_growth(growth, now)
    return True
