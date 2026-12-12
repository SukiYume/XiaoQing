"""触动与心得：触动她的一刻（``resonances``）和睡前从中留下、会影响她待人说话的心得（``growth``）。

触动什么感觉都算，感觉是她自己说的词（``emotion``）：那一刻的原文已和材料逐字核对，为什么、想学的和
想带走的是她自己写的；同一条内容只留最近的一次，保留 90 天、至多 60 条。睡前整理把当天的触动和她还记着
的几条给她看，她可以留下至多一条。第一次留下的只是存着的念头；同一个意思在不同的两天（她的一天）都留下
才成为心得。心得和念头 30 天没再留下就淡了，心得至多 3 条、念头至多 10 条，各算各的。只有心得交给聊天，
怎么取用在 ``turn_context``。触动和心得只是她自己的感受，不成为词条、表达或兴趣的来源。

``growth`` 的每一行：``text``、引用的触动 ``sources``、那几条内容的标题 ``titles``（最近 3 个）、
``created_at`` / ``updated_at``（第一次和最近一次留下）、``times``（在几个不同的日子留下过）。
"""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Any

from .digest import Resonance
from .safety import clean_text, is_blocked, is_profane, similar
from .stats import DAY, day_key, episode_day
from .stores import new_id

MAX_RESONANCES      = 60
RESONANCE_KEEP_DAYS = 90
MAX_GROWTH          = 3
MAX_THOUGHTS        = 10
ROOT_DAYS           = 2
GROWTH_KEEP_DAYS    = 30
MAX_GROWTH_CHARS    = 40


def add(
    resonances: list[dict[str, Any]], resonance: Resonance, episode: dict[str, Any], now: float
) -> dict[str, Any]:
    """记一次触动，连同那条经历的标题、UP 主、链接、话题和 ``cues``；同一条内容之前的那次被替换。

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
        "cues"     : list(episode["cues"]),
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


def took_root(row: dict[str, Any]) -> bool:
    """在不同的两天都留下过：是心得；只留下过一天的还是念头。"""

    return int(row["times"]) >= ROOT_DAYS


def kept_growth(growth: list[dict[str, Any]], now: float) -> list[dict[str, Any]]:
    """30 天内留下过、她还记着的：心得（至多 3 条）在前，念头（至多 10 条）在后，各自最近留下的在前。
    两边各算各的上限，念头再多也挤不掉心得。"""

    fresh = sorted(
        (g for g in growth if now - float(g["updated_at"]) <= GROWTH_KEEP_DAYS * DAY),
        key     = lambda g: float(g["updated_at"]),
        reverse = True,
    )
    notes    = [g for g in fresh if took_root(g)][:MAX_GROWTH]
    thoughts = [g for g in fresh if not took_root(g)][:MAX_THOUGHTS]
    return [*notes, *thoughts]


def reflect(
    growth: list[dict[str, Any]],
    reviewed: list[dict[str, Any]],
    raw: Any,
    moment: datetime,
    blocked: tuple[str, ...],
) -> bool:
    """睡前写下想留下的一点（``{"text", "from": [触动 ID]}``）：引用的都是给她看的那几条触动、文字 ≤40 字且
    干净才收。和一条还在的心得或念头说的是一回事就记在那一条上，最近一次是另一天（她的一天）留下的才多算一天，
    到两天就成了心得；否则记成新的念头。给她看过的触动都标成已回顾。返回是否收下。"""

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
    now    = moment.timestamp()
    titles = list(dict.fromkeys(known[i]["title"] for i in ids))
    same   = next((g for g in kept_growth(growth, now) if similar(g["text"], text)), None)
    if same is not None:
        last = day_key(datetime.fromtimestamp(float(same["updated_at"]), moment.tzinfo))
        same.update(
            updated_at = now,
            times      = int(same["times"]) + int(last != day_key(moment)),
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
    growth[:] = kept_growth(growth, now)
    return True
