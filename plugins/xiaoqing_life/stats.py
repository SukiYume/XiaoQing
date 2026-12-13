"""每天的运行计数：上了几次网、各活动的结果、研究、小课题、查词，以及交给聊天的内容。

排查时不用再挨个翻 JSON：跨日时记一条 ``daily_summary`` 日志事件，``/life stats`` 看留着的全部日子。
只记数，不记内容；日子按 ``days.day_key``。留 14 天，够两周一次的复查（DESIGN 第 3 节）。
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta, tzinfo
from typing import Any

KEEP_DAYS = 14

# 研究 / 查词 / 浏览在 ``SessionOutcome.details`` 里报的数，原样计进当天。
_DETAIL_KEYS = ("rounds", "findings", "answered", "parked", "memes", "hits", "misses")


def bump(state: dict[str, Any], day: str, counts: Mapping[str, float]) -> None:
    if not day:
        return
    days: dict[str, dict[str, float]] = state.setdefault("stats", {})
    row                               = days.setdefault(day, {})
    for key, value in counts.items():
        row[key] = row.get(key, 0) + value
    for old in sorted(days)[:-KEEP_DAYS]:
        del days[old]


def record_session(
    state: dict[str, Any], day: str, choice: str, status: str, reason: str, outcome: Any
) -> None:
    counts: dict[str, float] = {
        f"session.{choice}"          : 1,
        f"outcome.{reason or status}": 1,
        "episodes"                   : outcome.episodes,
        "terms_seen"                 : outcome.terms,
    }
    prior = state.get("stats", {}).get(day, {})
    for key in _DETAIL_KEYS:
        value = outcome.details.get(key)
        if choice == "thread_continue" and key in ("rounds", "findings"):
            # 当天已有缺少明细的研究时，整天的总量仍然未知。
            if prior.get("session.thread_continue") and f"{choice}.{key}" not in prior:
                continue
            value = outcome.details.get(key, 0)
        if value is not None:
            counts[f"{choice}.{key}"] = float(value)
    bump(state, day, counts)


def day_counts(state: dict[str, Any], day: str) -> dict[str, float]:
    """这一天的计数，按键排序；没有记录给空字典。"""

    row = state.get("stats", {}).get(day) or {}
    return dict(sorted(row.items()))


def summary(state: dict[str, Any], day: str) -> str:
    """``key=value`` 一行，按键排序；没有记录给空串。"""

    return " ".join(f"{key}={_fmt(value)}" for key, value in day_counts(state, day).items())


def _fmt(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def stats_text(state: dict[str, Any]) -> str:
    days = state.get("stats", {})
    if not days:
        return "还没有运行计数。"
    return "\n".join(f"{day}：{summary(state, day)}" for day in sorted(days, reverse=True))


DAY               = 86400.0
DAY_ROLLOVER_HOUR = 5


def life_date(moment: datetime) -> date:
    return (moment - timedelta(hours=DAY_ROLLOVER_HOUR)).date()


def day_key(moment: datetime) -> str:
    return life_date(moment).strftime("%Y-%m-%d")


def episode_day(episode: dict[str, Any], tz: tzinfo | None) -> str:
    """经历属于她的哪一天：按时间戳现算（经历上不另存日子，免得和时间戳对不上）。"""

    return day_key(datetime.fromtimestamp(episode["at"], tz))


def today_episodes(episodes: list[dict[str, Any]], moment: datetime) -> list[dict[str, Any]]:
    """她这一天（起床到现在，凌晨 5 点前算前一天）刷过的经历。"""

    day, now = day_key(moment), moment.timestamp()
    return [e for e in episodes if episode_day(e, moment.tzinfo) == day and e["at"] <= now]


FAIL_THRESHOLD     = 2
UNRELIABLE_SECONDS = 6 * 3600
UNRELIABLE_FACTOR  = 0.2


def record_source(state: dict[str, Any], source: str, ok: bool, now: float) -> None:
    """同一来源连续失败 ≥2 次：6 小时内权重 ×0.2，之后自动恢复。不重试、不绕过风控。"""

    health = state.setdefault("source_health", {}).setdefault(source, {"fails": 0, "until": 0.0})
    if ok:
        health["fails"] = 0
        return
    if health["until"] and now >= health["until"]:
        health["fails"], health["until"] = 0, 0.0  # 上次惩罚已过期，从头数
    health["fails"] += 1
    if health["fails"] >= FAIL_THRESHOLD:
        health["until"] = now + UNRELIABLE_SECONDS


def health_factor(state: dict[str, Any], source: str, now: float) -> float:
    health = state.get("source_health", {}).get(source)
    if health and now < health["until"]:
        return UNRELIABLE_FACTOR
    return 1.0
