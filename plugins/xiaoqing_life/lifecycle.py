"""词条、表达、经历、已看过条目与兴趣的生命周期规则（纯函数，时间由调用方传入）。

只认来自外部材料的证据：模型写的总结、日记、小青自己的回复都不是来源。
"""

from __future__ import annotations

import math
from typing import Any

from .config import LifeConfig
from .days import DAY
from .safety import normalize_for_match, similar
from .stores import MAX_EXPRESSIONS, MAX_INTERESTS, MAX_TERMS, SEEN_DAYS, new_id

MAX_SOURCES             = 20
MAX_EVIDENCE            = 20
INTEREST_HALF_LIFE_DAYS = 30.0


# ───────────────────────────── 词条 ─────────────────────────────


def term_key(term: str) -> str:
    return normalize_for_match(term)


def _add_source(entry: dict[str, Any], item_id: str) -> bool:
    """同一 item_id 不重复计数；返回是否新增了独立来源。"""

    sources: list[str] = entry.setdefault("sources", [])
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
) -> dict[str, Any] | None:
    """新词进 ``candidate``；已知词只追加来源与时间，不改含义。"""

    key = term_key(str(fields.get("term", "")))
    if not key:
        return None
    entry = terms.get(key)
    if entry is None:
        entry = {
            "term"          : str(fields["term"])[:24],
            "meaning"       : str(fields.get("meaning", ""))[:120],
            "usage"         : str(fields.get("usage", ""))[:80],
            "tone"          : str(fields.get("tone", "中性"))[:6],
            "status"        : "candidate",
            "verified"      : False,
            "sources"       : [],
            "first_seen"    : now,
            "last_seen"     : now,
            "last_suggested": 0.0,
        }
        terms[key] = entry
    _add_source(entry, item_id)
    entry["last_seen"] = max(float(entry.get("last_seen", 0.0)), now)
    entry["verified"]  = bool(entry.get("verified")) or verified
    entry["voices"]    = max(int(entry.get("voices", 0)), int(fields.get("voices", 0)))
    return entry


KNOWN_VOICES = 3
CHAT_SOURCE  = "chat"


def is_known(entry: dict[str, Any]) -> bool:
    """算不算“听懂了、可以用”：百科查实，或在两个地方见过，或一次就见到三处以上的人在用。

    群友在聊天里用到她收着的说法也算一个地方（``CHAT_SOURCE``）；她自己说的不算。
    """

    return (
        bool(entry.get("verified"))
        or len(entry.get("sources", [])) >= 2
        or int(entry.get("voices", 0)) >= KNOWN_VOICES
    )


def heard_in_chat(entry: dict[str, Any], now: float) -> None:
    """群友用到了这个说法：记一个来源，够条件就直接算听懂。"""

    if _add_source(entry, CHAT_SOURCE):
        entry["last_seen"] = max(float(entry.get("last_seen", 0.0)), now)
    if entry.get("status") == "candidate" and is_known(entry):
        entry["status"] = "known"


def _status_for(entry: dict[str, Any], now: float, cfg: LifeConfig) -> str | None:
    """None 表示该删除。"""

    idle = now - float(entry.get("last_seen", now))
    if idle > cfg.term_forget_days * DAY:
        return None
    known = is_known(entry)
    if not known:
        age = now - float(entry.get("first_seen", now))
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
        oldest = sorted(terms, key=lambda k: float(terms[k].get("last_seen", 0.0)))
        for key in oldest[: len(terms) - MAX_TERMS]:
            del terms[key]


# ───────────────────────────── 表达 ─────────────────────────────


def upsert_expression(
    expressions: list[dict[str, Any]],
    fields: dict[str, Any],
    item_id: str,
    now: float,
) -> dict[str, Any] | None:
    key = normalize_for_match(str(fields.get("pattern", "")))
    if not key:
        return None
    example = str(fields.get("example", ""))[:80]
    for entry in expressions:
        if normalize_for_match(str(entry.get("pattern", ""))) == key:
            _add_source(entry, item_id)
            entry["last_seen"] = max(float(entry.get("last_seen", 0.0)), now)
            entry.setdefault("example", example)
            return entry
    entry = {
        "id"            : new_id("x"),
        "situation"     : str(fields.get("situation", ""))[:60],
        "pattern"       : str(fields.get("pattern", ""))[:100],
        "example"       : example,
        "kind"          : fields["kind"] if fields.get("kind") in ("move", "voice") else "phrase",
        "who"           : str(fields.get("who") or "")[:12],
        "sources"       : [item_id],
        "first_seen"    : now,
        "last_seen"     : now,
        "last_suggested": 0.0,
    }
    expressions.append(entry)
    return entry


def expression_status(entry: dict[str, Any], now: float, cfg: LifeConfig) -> str:
    idle = now - float(entry.get("last_seen", now))
    if idle > cfg.term_fading_days * DAY:
        return "fading"
    return "known" if len(entry.get("sources", [])) >= 2 else "candidate"


def refresh_expressions(expressions: list[dict[str, Any]], now: float, cfg: LifeConfig) -> None:
    expressions[:] = [
        e for e in expressions if now - float(e.get("last_seen", now)) <= cfg.term_forget_days * DAY
    ]
    for entry in expressions:
        entry["status"] = expression_status(entry, now, cfg)
    if len(expressions) > MAX_EXPRESSIONS:
        expressions.sort(key=lambda e: float(e.get("last_seen", 0.0)), reverse=True)
        del expressions[MAX_EXPRESSIONS:]


# ───────────────────────────── 经历与已看过 ─────────────────────────────


def is_experience(episode: dict[str, Any]) -> bool:
    """她自己刷到、看到的经历。研究时为一个小课题读到的条目带着 ``thread_id``，是那个小课题的材料：
    笔记引用它，可信度按它判断，但它不是她“最近刷到的”，近况、日记、分享和统一记忆里只说那个小课题。"""

    return not episode.get("thread_id")


def prune_episodes(
    episodes: list[dict[str, Any]], now: float, cfg: LifeConfig, protected: set[str]
) -> None:
    """超过保留期的经历删除；进行中小课题引用的经历保留。"""

    cutoff      = now - cfg.episode_keep_days * DAY
    episodes[:] = [
        e for e in episodes if float(e.get("at", 0.0)) >= cutoff or e.get("id") in protected
    ]


def mark_seen(seen: dict[str, float], item_ids: list[str], now: float) -> None:
    for item_id in item_ids:
        seen.setdefault(item_id, now)
    cutoff = now - SEEN_DAYS * DAY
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
    aspect_like: str    = "",
    aspect_dislike: str = "",
) -> bool:
    """喜欢 +1、不喜欢 -1、又爱又嫌 +0.5（带 aspect）；同一 item_id 只计一次。返回是否真的新增了证据。"""

    key = merge_topic(interests, topic)
    if not key or delta == 0:
        return False
    entry = interests.setdefault(
        key, {"base": 0.0, "evidence": [], "updated_at": now, "stage": "none"}
    )
    if any(e.get("item") == item_id for e in entry["evidence"]):
        return False
    record: dict[str, Any] = {"episode": episode_id, "item": item_id, "at": now, "delta": delta}
    if aspect_like and aspect_dislike:
        record.update(mixed=True, aspect_like=aspect_like, aspect_dislike=aspect_dislike)
    entry["evidence"].append(record)
    del entry["evidence"][:-MAX_EVIDENCE]
    entry["updated_at"] = now
    entry["stage"]      = interest_stage(entry, now)
    return True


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
    base  = float(entry.get("base", 0.0))
    total = base if entry.get("seed") else base * _decay(now - float(entry.get("updated_at", now)))
    for item in entry.get("evidence", []):
        total += float(item.get("delta", 0)) * _decay(now - float(item.get("at", now)))
    return total


def _positive_times(entry: dict[str, Any], start: float, end: float) -> dict[Any, float]:
    """时间窗内正向证据：不同条目 → 最早的时间。"""

    times: dict[Any, float] = {}
    for e in entry.get("evidence", []):
        at = float(e.get("at", 0.0))
        if e.get("delta", 0) > 0 and start <= at < end:
            times[e.get("item")] = min(at, times.get(e.get("item"), at))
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
    return "tentative" if entry.get("evidence") else "none"


def _count(entry: dict[str, Any], start: float, end: float, kind: str) -> int:
    """时间窗 ``[start, end)`` 内某类证据的不同条目数：pos 正向、neg 负向、mixed 又爱又嫌。"""

    items = set()
    for e in entry.get("evidence", []):
        if not start <= float(e.get("at", 0.0)) < end:
            continue
        delta = float(e.get("delta", 0))
        got   = "mixed" if e.get("mixed") else ("pos" if delta > 0 else "neg" if delta < 0 else "")
        if got == kind:
            items.add(e.get("item"))
    return len(items)


def interest_tone(entry: dict[str, Any], now: float) -> str:
    """兴趣走向（确定性）：14 天为一期，``recent = [now−14d, now]``，``before = [now−28d, now−14d)``。

    - mixed：近 21 天 mixed ≥2，或正向 ≥1 且负向 ≥1 且合计 ≥3；
    - cooling：前一期正向 ≥2、这一期正向 0 且有负向或 mixed；
    - warming：前一期正向 ≥1、这一期正向 ≥ 前一期 + 2。
    """

    window = 14 * DAY
    end    = now + 1
    wide   = now - 21 * DAY
    mixed  = _count(entry, wide, end, "mixed")
    pos    = _count(entry, wide, end, "pos")
    neg    = _count(entry, wide, end, "neg")
    if mixed >= 2 or (pos >= 1 and neg >= 1 and pos + neg + mixed >= 3):
        return "mixed"
    pos_now    = _count(entry, now - window, end, "pos")
    pos_before = _count(entry, now - 2 * window, now - window, "pos")
    if pos_before >= 2 and pos_now == 0:
        if _count(entry, now - window, end, "neg") or _count(entry, now - window, end, "mixed"):
            return "cooling"
    if pos_before >= 1 and pos_now >= pos_before + 2:
        return "warming"
    return ""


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
    """抽题和预选条目用的权重：种子兴趣（配置里的 ``seed_interests``）和攒够了证据（隔开的几次上网都
    喜欢）的兴趣，只取分数为正的。只刷到过一次的话题还不算她的兴趣（新话题由好奇边界去探索）。"""

    weights = {
        k: interest_score(v, now)
        for k, v in interests.items()
        if v.get("seed") or v.get("stage") in ESTABLISHED
    }
    return {k: w for k, w in weights.items() if w > 0.0 and math.isfinite(w)}


# ───────────────────────────── 巩固快照 ─────────────────────────────

SNAPSHOT_TIERS = (2, 4, 8)


STUDY_PREFIX = "thread:"  # 研究带来的兴趣证据（``research`` 每天给小课题的话题记一条）的条目前缀


def _snapshot_text(
    topic: str, stage: str, total: int, liked: int, span: float, studied: bool
) -> str:
    # 次数留在快照字段里给 /life 和测试看；交给她的文字只说程度，免得被当成报数念出来。
    # 证据大半来自研究时，她是在查这件事，不是“常刷到”。证据只跨了几天就别说“这两周”。
    when = "这阵子" if stage == "consistent" else "这两周" if span >= 7 * DAY else "最近几天"
    if studied:
        return f"{when}一直在查{topic}相关的事"
    mood  = "大多挺喜欢" if liked * 2 > total else "看是看了，没那么喜欢"
    often = "一直常刷到" if stage == "consistent" else "常刷到"
    return f"{when}{often}{topic}相关的内容，{mood}"


def consolidate(
    interests: dict[str, dict[str, Any]], snapshots: list[dict[str, Any]], now: float
) -> int:
    """兴趣到 repeated / consistent 时生成确定性快照（不调模型）；同一话题同一档位只生成一次。

    快照只是“最近的自己”的依据，不是任何学习的来源。返回新增条数。
    """

    made = 0
    for topic, entry in interests.items():
        stage = interest_stage(entry, now)
        if stage not in ("repeated", "consistent"):
            continue
        evidence = entry.get("evidence", [])
        tier = max((t for t in SNAPSHOT_TIERS if len(evidence) >= t), default=0)
        if not tier or any(s["topic"] == topic and s["tier"] == tier for s in snapshots):
            continue
        liked = sum(1 for e in evidence if e.get("delta", 0) > 0)
        study = sum(1 for e in evidence if str(e.get("item", "")).startswith(STUDY_PREFIX))
        times = [float(e.get("at", now)) for e in evidence]
        span  = max(times) - min(times)
        snapshots.append(
            {
                "topic"         : topic,
                "tier"          : tier,
                "stage"         : stage,
                "evidence_count": len(evidence),
                "liked"         : liked,
                "since"         : min(times),
                "until"         : max(times),
                "created_at"    : now,
                "text"          : _snapshot_text(
                    topic, stage, len(evidence), liked, span, 2 * study > len(evidence)
                ),
            }
        )
        made += 1
    return made + _tone_snapshots(interests, snapshots, now)


TONE_COOLDOWN_DAYS = 14


def _tone_text(topic: str, tone: str, entry: dict[str, Any]) -> str:
    if tone == "mixed":
        aspects = [
            e for e in entry.get("evidence", []) if e.get("aspect_like") and e.get("aspect_dislike")
        ]
        if aspects:
            last = max(aspects, key=lambda e: float(e.get("at", 0.0)))
            return (
                f"对{topic}有点又爱又嫌：{last['aspect_like']}还挺喜欢，"
                f"{last['aspect_dislike']}有点看不下去"
            )
        return f"对{topic}的感觉有点复杂"
    if tone == "cooling":
        return f"前阵子挺爱看{topic}的，这两周没那么上头了"
    return f"{topic}最近越看越上头"


def _tone_snapshots(
    interests: dict[str, dict[str, Any]], snapshots: list[dict[str, Any]], now: float
) -> int:
    """兴趣走向快照：同话题同走向 14 天内只一次。"""

    made = 0
    for topic, entry in interests.items():
        tone = interest_tone(entry, now)
        if not tone:
            continue
        if any(
            s.get("topic") == topic
            and s.get("tone") == tone
            and now - float(s.get("created_at", 0.0)) < TONE_COOLDOWN_DAYS * DAY
            for s in snapshots
        ):
            continue
        evidence = entry.get("evidence", [])
        times    = [float(e.get("at", now)) for e in evidence] or [now]
        snapshots.append(
            {
                "topic"         : topic,
                "tier"          : 0,
                "kind"          : "tone",
                "tone"          : tone,
                "stage"         : tone,
                "evidence_count": len(evidence),
                "liked"         : sum(1 for e in evidence if e.get("delta", 0) > 0),
                "since"         : min(times),
                "until"         : max(times),
                "created_at"    : now,
                "text"          : _tone_text(topic, tone, entry),
            }
        )
        made += 1
    return made
