"""先核对作息与预算，再从当前可以执行的活动中选一项。"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from . import chat_topics, reinforce, watch_requests
from .config import LifeConfig
from .days import day_key, episode_day
from .persona_bridge import Presence
from .stores import OWN_CALLS, WATCH_CALLS, calls_today, done_today
from .works import WORK_ON, best_candidate

REST        = "rest"
WIND_DOWN   = "wind_down"
THREAD      = "thread_continue"
HOT_SCROLL  = "hot_scroll"
INTEREST    = "interest_dive"
TERM_LOOKUP = "term_lookup"
REQUESTED   = "requested_watch"

EXPLORATION_QUERIES = (
    "天文摄影",
    "物理实验",
    "动画制作幕后",
    "独立游戏开发",
    "历史文物",
    "乐器演奏",
    "城市建筑",
    "开源软件",
    "动物行为",
    "地方美食",
)
# 热榜源的抽取权重（只在已开启的里面抽）。
HOT_SOURCE_WEIGHTS = {
    "bili_popular": 0.3,
    "bili_ranking": 0.3,
    "zhihu_hot"   : 0.15,
    "weibo_hot"   : 0.15,
    "baidu_hot"   : 0.1,
}
# 翻排行榜时进哪个分区（B站 rid）：动画、游戏各占两份，知识、音乐、鬼畜、科技各一份。
# 全站热门什么都有，刷出来的常常和她没关系；分区榜才是她平时会逛的地方。按小时轮换，不占随机数。
RANKING_ZONES = ("1", "4", "36", "1", "3", "4", "119", "188")


@dataclass(frozen=True, slots=True)
class Decision:
    choice: str
    reason: str
    params: dict[str, Any] = field(default_factory=dict)

    def record(self, at: float) -> dict[str, Any]:
        return {"at": at, "choice": self.choice, "reason": self.reason}


def _rest(reason: str) -> Decision:
    return Decision(REST, reason)


# ───────────────────────────── 门控 ─────────────────────────────


def _window_minutes(state: dict[str, Any], now: float, window_minutes: float) -> float:
    """滚动窗口内累计上网分钟数（与窗口相交的部分）。

    时段先按并集合并：手动触发的一次浏览和还没走完的名义时段重叠时，重叠部分只算一次。
    """

    start = now - window_minutes * 60.0
    spans = sorted(
        (max(float(span.get("start", 0.0)), start), min(float(span.get("end", 0.0)), now))
        for span in state.get("activity_log", [])
    )
    total  = 0.0
    cursor = start
    for a, b in spans:
        a = max(a, cursor)
        if b > a:
            total += b - a
            cursor = b
    return total / 60.0


def _affinity_hit(cfg: LifeConfig, presence: Presence | None, kind: str) -> bool:
    """作息活动文字是否含该类关键词。"""

    activity = presence.activity if presence is not None else ""
    return bool(activity) and any(word in activity for word in cfg.activity_affinity.get(kind, ()))


def _available(
    cfg: LifeConfig,
    state: dict[str, Any],
    episodes: list[dict[str, Any]],
    moment: datetime,
    presence: Presence,
    *,
    running: bool,
) -> Decision | None:
    """开关、正在上网、睡觉、上课（忙）、睡前时段：挡住时返回休息或睡前整理，都过了返回 None。"""

    day = day_key(moment)
    if not cfg.enabled:
        return _rest("disabled")
    if running:
        return _rest("session_running")
    if presence.availability == "asleep":
        return _rest("asleep")
    if presence.availability == "busy" and not cfg.browse_when_busy:
        return _rest("busy")
    until = presence.minutes_until_sleep
    if until is not None and until <= cfg.wind_down_minutes:
        today = any(
            episode_day(e, moment.tzinfo) == day and e["at"] <= moment.timestamp() for e in episodes
        )
        if today and not done_today(state, "wind_down", day):
            return Decision(WIND_DOWN, "before_sleep")
        return _rest("winding_down")
    return None


def _watch_blocked(cfg: LifeConfig, state: dict[str, Any], presence: Presence, day: str) -> str:
    """朋友请她看的视频这会儿开不了看的原因（作息活动不让上网、今天开看的够数了、看视频的预算用完了）；
    能看是空串。"""

    if _affinity_hit(cfg, presence, "no_browse"):
        return "activity_busy"
    if watch_requests.started_today(state, day) >= cfg.max_watch_requests_per_day:
        return "requests_exhausted"
    if calls_today(state, WATCH_CALLS, day) >= cfg.max_watch_llm_calls_per_day:
        return "llm_exhausted"
    return ""


def watch_readiness(
    cfg: LifeConfig,
    state: dict[str, Any],
    episodes: list[dict[str, Any]],
    moment: datetime,
    presence: Presence,
    *,
    running: bool,
) -> str:
    """朋友这会儿请她看视频，能不能马上开看：能就是 "now"，否则是现在不行的原因（同休息原因）。"""

    blocked = _available(cfg, state, episodes, moment, presence, running=running)
    if blocked is not None:
        return blocked.reason
    return _watch_blocked(cfg, state, presence, day_key(moment)) or "now"


def gate(
    cfg: LifeConfig,
    state: dict[str, Any],
    episodes: list[dict[str, Any]],
    moment: datetime,
    presence: Presence,
    rng: random.Random,
    *,
    running: bool,
    manual: bool,
) -> Decision | None:
    """依次检查，任何一项不满足就结束；全部通过返回 None，由 ``choose`` 继续。

    朋友请她看的视频排着队、她这会儿能看时直接去看：用看视频的那份预算，不受当天上网次数、她自己的
    模型预算、滚动时长、间隔、失败退避和骰子限制。睡前整理和她自己上网用她自己的那份预算。
    """

    now       = moment.timestamp()
    day       = day_key(moment)
    own_spent = cfg.max_llm_calls_per_day <= calls_today(state, OWN_CALLS, day)
    blocked = _available(cfg, state, episodes, moment, presence, running=running)
    if blocked is not None:
        # 睡前整理用她自己的那份预算
        return _rest("llm_exhausted") if blocked.choice == WIND_DOWN and own_spent else blocked
    request = watch_requests.next_pending(state, now)
    if request is not None and not _watch_blocked(cfg, state, presence, day):
        return Decision(REQUESTED, "requested", params={"request_id": request["id"]})
    if cfg.max_sessions_per_day <= (
        state.get("sessions_today", 0) if state.get("day") == day else 0
    ):
        return _rest("sessions_exhausted")
    if own_spent:
        return _rest("llm_exhausted")
    if _window_minutes(state, now, cfg.activity_window_minutes) >= cfg.activity_limit_minutes:
        return _rest("activity_limit")
    if _affinity_hit(cfg, presence, "no_browse"):
        return _rest("activity_busy")
    if manual:
        return None
    ended = float(state.get("last_session_end", 0.0))
    if now < ended:
        return _rest("in_session")
    if now - ended < cfg.min_session_gap_minutes * 60.0:
        return _rest("min_gap")
    if now - float(state.get("last_failure_at", 0.0)) < cfg.failure_backoff_minutes * 60.0:
        return _rest("failure_backoff")
    if cfg.source_on("bili_search") and chat_topics.spark(state, now):
        return None  # 刚挑出来想去看看的群聊话题：这次不掷骰子
    if rng.random() >= cfg.session_probability:
        return _rest("dice")
    return None


# ───────────────────────────── 话题 ─────────────────────────────


def choose(
    cfg: LifeConfig,
    state: dict[str, Any],
    threads: list[dict[str, Any]],
    interests: dict[str, dict[str, Any]],
    moment: datetime,
    rng: random.Random,
    presence: Presence | None             = None,
    works: list[dict[str, Any]] | None    = None,
    episodes: list[dict[str, Any]] | None = None,
) -> Decision:
    """候选由实际开启的来源和当前任务决定，同一课题一天最多接续一次。"""
    now         = moment.timestamp()
    day         = day_key(moment)
    activities  = []
    research_ok = any(
        cfg.source_on(source) for source in ("bili_search", "baike_lookup", "wiki_read")
    )
    thread = next(
        (
            t
            for t in threads
            if t.get("last_session_day") != day
            and int(t.get("steps", 0)) < cfg.thread_max_steps
            and (
                t.get("status") == "open"
                or t.get("status") == "parked"
                and float(t.get("parked_until", 0)) <= now
            )
        ),
        None,
    )
    if research_ok and thread:
        activities.append(THREAD)
    hot = [source for source in HOT_SOURCE_WEIGHTS if cfg.source_on(source)]
    if hot:
        activities.append(HOT_SCROLL)
    if cfg.source_on("bili_search"):
        activities.append(INTEREST)
    work = best_candidate(cfg, works, state, episodes or [], threads, now) if works else None
    if work:
        activities.append(WORK_ON)
    terms = state.get("lookup_queue", [])
    if terms and cfg.source_on("baike_lookup"):
        activities.append(TERM_LOOKUP)
    if not activities:
        return _rest("no_candidate")

    kind = rng.choice(activities)
    params: dict[str, Any]
    if kind == THREAD and thread:
        params = {
            "thread_id": thread["id"],
            "query"    : thread.get("next_query") or thread.get("title", ""),
        }
    elif kind == WORK_ON and work:
        params = {"work_id": work[0]["id"], "query": work[0].get("title", "")}
    elif kind == TERM_LOOKUP:
        params = {"terms": list(terms[:3])}
    elif kind == HOT_SCROLL:
        source = rng.choices(
            hot,
            weights=[
                HOT_SOURCE_WEIGHTS[key] * reinforce.health_factor(state, key, now) for key in hot
            ],
        )[0]
        params = {"source": source, "zone": RANKING_ZONES[int(now // 3600) % len(RANKING_ZONES)]}
        if _affinity_hit(cfg, presence, "meal"):
            params["item_cap"] = max(1, cfg.max_items_per_session // 2)
    else:
        picks = chat_topics.fresh(state, now)
        if picks:
            params = {"query": picks[0]["query"], "chat_topic": picks[0]["topic"], "explored": True}
        else:
            topics = list(dict.fromkeys((*cfg.seed_interests, *interests)))
            query  = rng.choice(topics or EXPLORATION_QUERIES)
            params = {"query": query, "explored": not topics}
    return Decision(kind, "available", params)


def decide(
    cfg: LifeConfig,
    state: dict[str, Any],
    episodes: list[dict[str, Any]],
    threads: list[dict[str, Any]],
    interests: dict[str, dict[str, Any]],
    moment: datetime,
    presence: Presence,
    rng: random.Random,
    *,
    running: bool                      = False,
    manual: bool                       = False,
    works: list[dict[str, Any]] | None = None,
) -> Decision:
    blocked = gate(cfg, state, episodes, moment, presence, rng, running=running, manual=manual)
    if blocked is not None:
        return blocked
    return choose(cfg, state, threads, interests, moment, rng, presence, works, episodes)
