"""词条、表达、经历、已看过条目与兴趣的生命周期规则（纯函数，时间由调用方传入）。

只认来自外部材料的证据：模型写的总结、日记、小青自己的回复都不是来源。
"""

from __future__ import annotations

import math
from typing import Any

from .config import LifeConfig
from .safety import normalize_for_match, similar
from .stats import DAY
from .stores import MAX_EXPRESSIONS, MAX_INTERESTS, MAX_TERMS, new_id

MAX_SOURCES             = 20
MAX_EVIDENCE            = 20
INTEREST_HALF_LIFE_DAYS = 30.0


# ───────────────────────────── 词条 ─────────────────────────────


def _add_source(entry: dict[str, Any], item_id: str) -> bool:
    """同一 item_id 不重复计数；返回是否新增了独立来源。"""

    sources: list[str] = entry["sources"]
    if item_id in sources:
        return False
    sources.append(item_id)
    del sources[:-MAX_SOURCES]
    return True


def upsert_term(
    terms: dict[str, dict[str, Any]],
    fields: dict[str, Any],
    item_id: str,
    now: float,
    *,
    verified: bool = False,
) -> None:
    """新词进 ``candidate``；已知词只追加来源与时间，不改含义。"""

    key = normalize_for_match(fields["term"])
    if not key:
        return
    entry = terms.get(key)
    if entry is None:
        entry = {
            "term"          : fields["term"][:24],
            "meaning"       : fields["meaning"][:120],
            "usage"         : fields["usage"][:80],
            "tone"          : fields["tone"][:6],
            "status"        : "candidate",
            "verified"      : False,
            "sources"       : [],
            "first_seen"    : now,
            "last_seen"     : now,
            "last_suggested": 0.0,
        }
        terms[key] = entry
    _add_source(entry, item_id)
    entry["last_seen"] = max(entry["last_seen"], now)
    entry["verified"]  = entry["verified"] or verified
    entry["voices"]    = max(entry.get("voices", 0), fields.get("voices", 0))


KNOWN_VOICES = 3
CHAT_SOURCE  = "chat"


def is_known(entry: dict[str, Any]) -> bool:
    """算不算“听懂了、可以用”：百科查实，或在两个地方见过，或一次就见到三处以上的人在用。

    群友在聊天里用到她收着的说法也算一个地方（``CHAT_SOURCE``）；她自己说的不算。
    """

    return entry["verified"] or len(entry["sources"]) >= 2 or entry.get("voices", 0) >= KNOWN_VOICES


def heard_in_chat(entry: dict[str, Any], now: float) -> None:
    """群友用到了这个说法：记一个来源，够条件就直接算听懂。"""

    if _add_source(entry, CHAT_SOURCE):
        entry["last_seen"] = max(entry["last_seen"], now)
    if entry["status"] == "candidate" and is_known(entry):
        entry["status"] = "known"


def _status_for(entry: dict[str, Any], now: float, cfg: LifeConfig) -> str | None:
    """None 表示该删除。"""

    idle = now - entry["last_seen"]
    if idle > cfg.term_forget_days * DAY:
        return None
    known = is_known(entry)
    if not known:
        age = now - entry["first_seen"]
        return None if age > cfg.term_candidate_days * DAY else "candidate"
    return "fading" if idle > cfg.term_fading_days * DAY else "known"


def refresh_terms(terms: dict[str, dict[str, Any]], now: float, cfg: LifeConfig) -> None:
    """重算状态、删除过期词条，并把总量压到上限（先丢最久没看到的）。"""

    for key in list(terms):
        status = _status_for(terms[key], now, cfg)
        if status is None:
            del terms[key]
        else:
            terms[key]["status"] = status
    if len(terms) > MAX_TERMS:
        oldest = sorted(terms, key=lambda k: terms[k]["last_seen"])
        for key in oldest[: len(terms) - MAX_TERMS]:
            del terms[key]


# ───────────────────────────── 表达 ─────────────────────────────


def upsert_expression(
    expressions: list[dict[str, Any]], fields: dict[str, Any], item_id: str, now: float
) -> None:
    key = normalize_for_match(fields["pattern"])
    if not key:
        return
    example = fields["example"][:80]
    for entry in expressions:
        if normalize_for_match(entry["pattern"]) == key:
            _add_source(entry, item_id)
            entry["last_seen"] = max(entry["last_seen"], now)
            entry.setdefault("example", example)
            return
    entry = {
        "id"            : new_id("x"),
        "situation"     : fields["situation"][:60],
        "pattern"       : fields["pattern"][:100],
        "example"       : example,
        "kind"          : fields["kind"] if fields["kind"] in ("move", "voice") else "phrase",
        "who"           : fields["who"][:12],
        "sources"       : [item_id],
        "first_seen"    : now,
        "last_seen"     : now,
        "last_suggested": 0.0,
    }
    expressions.append(entry)


def expression_status(entry: dict[str, Any], now: float, cfg: LifeConfig) -> str:
    idle = now - entry["last_seen"]
    if idle > cfg.term_fading_days * DAY:
        return "fading"
    return "known" if len(entry["sources"]) >= 2 else "candidate"


def refresh_expressions(expressions: list[dict[str, Any]], now: float, cfg: LifeConfig) -> None:
    expressions[:] = [e for e in expressions if now - e["last_seen"] <= cfg.term_forget_days * DAY]
    for entry in expressions:
        entry["status"] = expression_status(entry, now, cfg)
    if len(expressions) > MAX_EXPRESSIONS:
        expressions.sort(key=lambda e: e["last_seen"], reverse=True)
        del expressions[MAX_EXPRESSIONS:]


# ───────────────────────────── 经历与已看过 ─────────────────────────────


def is_experience(episode: dict[str, Any]) -> bool:
    """她自己刷到、看到的经历。研究时为一个小课题读到的条目带着 ``thread_id``，是那个小课题的材料：
    笔记引用它，可信度按它判断，但它不是她“最近刷到的”，近况、日记、分享和统一记忆里只说那个小课题。"""

    return not episode["thread_id"]


def prune_episodes(
    episodes: list[dict[str, Any]], now: float, cfg: LifeConfig, protected: set[str]
) -> None:
    """超过保留期的经历删除；进行中小课题引用的经历保留。"""

    cutoff      = now - cfg.episode_keep_days * DAY
    episodes[:] = [e for e in episodes if e["at"] >= cutoff or e["id"] in protected]


def mark_seen(seen: dict[str, float], item_ids: list[str], now: float, keep_days: int) -> None:
    for item_id in item_ids:
        seen[item_id] = now
    cutoff = now - keep_days * DAY
    for item_id in [k for k, at in seen.items() if at < cutoff]:
        del seen[item_id]


# ───────────────────────────── 兴趣 ─────────────────────────────


def _decay(age_seconds: float) -> float:
    return float(0.5 ** (max(0.0, age_seconds) / (INTEREST_HALF_LIFE_DAYS * DAY)))


# 话题词的长度上限：兴趣、好奇边界、小课题、作品、档案和群聊话题共用。
TOPIC_CHARS = 12


def merge_topic(interests: dict[str, dict[str, Any]], topic: str) -> str:
    """话题先并到已有的相近兴趣上（「天文」「天文观测」「看星星」不各占一项），否则用新键。"""

    key = topic.strip()[:TOPIC_CHARS]
    if not key or key in interests:
        return key
    return next((existing for existing in interests if similar(key, existing)), key)


def add_interest_evidence(
    interests: dict[str, dict[str, Any]],
    topic: str,
    *,
    episode_id: str,
    item_id: str,
    delta: float,
    now: float,
) -> None:
    """喜欢 +1、不喜欢 -1、又爱又嫌 +0.5；同一 item_id 只计一次。"""

    key = merge_topic(interests, topic)
    if not key or delta == 0:
        return
    entry = interests.setdefault(
        key, {"base": 0.0, "evidence": [], "updated_at": now, "stage": "none"}
    )
    if any(e["item"] == item_id for e in entry["evidence"]):
        return
    entry["evidence"].append({"episode": episode_id, "item": item_id, "at": now, "delta": delta})
    del entry["evidence"][:-MAX_EVIDENCE]
    entry["updated_at"] = now
    entry["stage"]      = interest_stage(entry, now)


def seed_interests(
    interests: dict[str, dict[str, Any]], seeds: tuple[str, ...], now: float
) -> None:
    """种子兴趣有一个不衰减的常量底分 1，不算证据；学来的证据照常衰减。"""

    for topic in seeds:
        entry = interests.setdefault(
            topic, {"base": 1.0, "evidence": [], "updated_at": now, "stage": "none"}
        )
        entry["seed"] = True
        entry["base"] = 1.0


def interest_score(entry: dict[str, Any], now: float) -> float:
    base         = entry["base"]
    total: float = base if entry.get("seed") else base * _decay(now - entry["updated_at"])
    for item in entry["evidence"]:
        total += item["delta"] * _decay(now - item["at"])
    return total


def _positive_times(entry: dict[str, Any], start: float, end: float) -> dict[Any, float]:
    """时间窗内正向证据：不同条目 → 最早的时间。"""

    times: dict[Any, float] = {}
    for e in entry["evidence"]:
        at = e["at"]
        if e["delta"] > 0 and start <= at < end:
            times[e["item"]] = min(at, times.get(e["item"], at))
    return times


# “常刷到”要是不同的几次上网：同一次刷到两条（或一次研究搜出好几条）只算试探。
REPEAT_SPREAD_SEC = 12 * 3600


def interest_stage(entry: dict[str, Any], now: float) -> str:
    """1 条证据 tentative；近 14 天 ≥2 条不同来源、且最早和最晚隔了半天以上 repeated；
    前后两个 14 天窗口各 ≥2 consistent。"""

    window = 14 * DAY
    recent = _positive_times(entry, now - window, now + 1)
    before = len(_positive_times(entry, now - 2 * window, now - window))
    spread = max(recent.values()) - min(recent.values()) if recent else 0.0
    if len(recent) >= 2 and before >= 2:
        return "consistent"
    if len(recent) >= 2 and spread >= REPEAT_SPREAD_SEC:
        return "repeated"
    return "tentative" if entry["evidence"] else "none"


def refresh_interests(interests: dict[str, dict[str, Any]], now: float) -> None:
    """重算阶段，删掉分数衰减到几乎为零且没有证据的话题，并压到上限。"""

    for key in list(interests):
        entry          = interests[key]
        entry["stage"] = interest_stage(entry, now)
        if not entry["evidence"] and not entry.get("seed") and interest_score(entry, now) < 0.05:
            del interests[key]
    if len(interests) > MAX_INTERESTS:
        ranked = sorted(interests, key=lambda k: interest_score(interests[k], now))
        for key in ranked[: len(interests) - MAX_INTERESTS]:
            del interests[key]


ESTABLISHED = ("repeated", "consistent")


def interest_weights(interests: dict[str, dict[str, Any]], now: float) -> dict[str, float]:
    """预选条目时认作她兴趣的话题和权重：种子兴趣（配置里的 ``seed_interests``）和攒够了证据（隔开的
    几次上网都喜欢）的兴趣，只取分数为正的。只刷到过一次的话题还不算她的兴趣（新话题由好奇边界去
    探索）；抽题时的搜索词另从全部话题里取（``planner``）。"""

    weights = {
        k: interest_score(v, now)
        for k, v in interests.items()
        if v.get("seed") or v["stage"] in ESTABLISHED
    }
    return {k: w for k, w in weights.items() if w > 0.0 and math.isfinite(w)}


STUDY_PREFIX = "thread:"  # 研究带来的兴趣证据（``research`` 每天给小课题的话题记一条）的条目前缀
