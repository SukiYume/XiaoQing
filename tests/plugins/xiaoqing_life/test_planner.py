"""门控与活动选择：睡眠/忙/空闲、睡前、预算、间隔、退避、概率、冷却、无候选即休息。"""

from __future__ import annotations

import random
from collections import Counter
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any

from plugins.xiaoqing_life import lifecycle as lc
from plugins.xiaoqing_life import planner
from plugins.xiaoqing_life.days import DAY, day_key
from plugins.xiaoqing_life.persona_bridge import Presence
from plugins.xiaoqing_life.stores import default_state, roll_day
from tests.helpers.xiaoqing_life_test_support import FREE, SHANGHAI, at, make_cfg

MOMENT = at(14, 0)
NOW    = MOMENT.timestamp()


class Always(random.Random):
    """掷骰固定：``value`` 越小越容易通过概率门。"""

    def __init__(self, value: float = 0.0) -> None:
        super().__init__(1)
        self._value = value
        self._calls = 0

    def random(self) -> float:
        # 第一次是概率门（受 value 控制），之后是抽样：取中位数，分数占优的活动必被选中。
        self._calls += 1
        return self._value if self._calls == 1 else 0.5


def _decide(
    cfg=None, *, state=None, episodes=(), threads=(), interests=None, presence=FREE, rng=None, **kw
):
    return planner.decide(
        cfg or make_cfg(choice_temperature=0.5),
        state if state is not None else default_state(),
        list(episodes),
        list(threads),
        interests if interests is not None else {},
        MOMENT,
        presence,
        rng or Always(0.0),
        **kw,
    )


def test_disabled_asleep_busy_and_running_do_nothing() -> None:
    assert _decide(make_cfg(enabled=False)).reason == "disabled"
    assert _decide(running=True).reason == "session_running"
    assert _decide(presence=Presence("asleep", "睡觉", 0)).reason == "asleep"
    busy = Presence("busy", "收拾宿舍", 120)
    assert _decide(presence=busy).reason == "busy"
    assert _decide(make_cfg(browse_when_busy=True), presence=busy).choice != planner.REST


def test_wind_down_is_chosen_only_with_todays_episodes_and_not_yet_done() -> None:
    near  = Presence("free", "", 30)
    today = [{"id": "e1", "at": NOW - 600}]
    assert _decide(presence=near, episodes=today).choice == planner.WIND_DOWN
    done = default_state() | {"done_on": {"wind_down": "2026-11-05"}}
    assert _decide(presence=near, episodes=today, state=done).reason == "winding_down"
    assert (
        _decide(presence=near, episodes=[{"id": "x", "at": NOW - 86400}]).reason == "winding_down"
    )
    far = Presence("free", "", 61)
    assert _decide(presence=far, episodes=today).choice != planner.WIND_DOWN


def test_daily_budgets_and_rolling_activity_window() -> None:
    state = default_state() | {"day": "2026-11-05", "sessions_today": 5}
    assert _decide(state=state).reason == "sessions_exhausted"
    calls = make_cfg().max_llm_calls_per_day
    state = default_state() | {"day": "2026-11-05", "llm_calls_today": calls}
    assert _decide(state=state).reason == "llm_exhausted"
    # 昨天的计数不算今天
    stale = default_state() | {"day": "2026-11-04", "sessions_today": 5, "llm_calls_today": calls}
    assert _decide(state=stale).choice != planner.REST

    busy_log = default_state() | {"activity_log": [{"start": NOW - 3000, "end": NOW - 300}]}
    assert _decide(state=busy_log).reason == "activity_limit"  # 45 分钟
    old_log = default_state() | {"activity_log": [{"start": NOW - 20000, "end": NOW - 12000}]}
    assert _decide(state=old_log).choice != planner.REST  # 窗口外


def test_overlapping_activity_spans_count_once() -> None:
    """时段重叠、嵌套的部分只算一次：滚动窗口里 13+37 分钟的两段重叠 10 分钟，实际占 40 分钟。"""

    start   = NOW - 50 * 60
    overlap = default_state() | {
        "activity_log": [
            {"start": start, "end": start + 13 * 60},
            {"start": start + 3 * 60, "end": start + 40 * 60},
        ]
    }
    assert round(planner._window_minutes(overlap, NOW, 180)) == 40
    assert _decide(state=overlap).reason != "activity_limit"
    nested = default_state() | {
        "activity_log": [
            {"start": NOW - 3000, "end": NOW - 300},
            {"start": NOW - 2000, "end": NOW - 1000},
        ]
    }
    assert round(planner._window_minutes(nested, NOW, 180)) == 45


def test_gap_and_failure_backoff_are_skipped_by_manual_runs_only() -> None:
    recent = default_state() | {"last_session_end": NOW - 60 * 60}
    assert _decide(state=recent).reason == "min_gap"
    assert _decide(state=recent, manual=True).choice != planner.REST
    failed = default_state() | {"last_failure_at": NOW - 30 * 60}
    assert _decide(state=failed).reason == "failure_backoff"
    assert _decide(state=failed, manual=True).choice != planner.REST
    # 手动也不跳过预算
    full = recent | {"day": "2026-11-05", "sessions_today": 5}
    assert _decide(state=full, manual=True).reason == "sessions_exhausted"


def test_probability_roll() -> None:
    assert _decide(rng=Always(0.99)).reason == "dice"
    assert _decide(rng=Always(0.1)).choice != planner.REST
    assert _decide(make_cfg(session_probability=0.0), rng=Always(0.0)).reason == "dice"
    assert _decide(rng=Always(0.99), manual=True).choice != planner.REST


def _thread(**kw: Any) -> dict[str, Any]:
    return {
        "id"        : "t1",
        "title"     : "猎户座",
        "next_query": "猎户座 拍摄",
        "status"    : "open",
        "steps"     : 0,
        "updated_at": NOW,
        **kw,
    }


def test_a_thread_wins_after_days_away_and_scores_are_recorded() -> None:
    fresh = _decide(threads=[_thread(updated_at=NOW - 3600)])
    assert fresh.scores[planner.THREAD] < fresh.scores[planner.HOT_SCROLL]  # 刚查过，先刷别的
    day_ago = _decide(threads=[_thread(updated_at=NOW - DAY)]).scores[planner.THREAD]
    decision = _decide(threads=[_thread(updated_at=NOW - 3 * DAY)])
    assert fresh.scores[planner.THREAD] < day_ago < decision.scores[planner.THREAD]
    assert decision.choice == planner.THREAD
    assert decision.params == {"thread_id": "t1", "query": "猎户座 拍摄"}
    # 搁满 3 天封顶
    assert _decide(threads=[_thread(updated_at=NOW - 9 * DAY)]).scores == decision.scores
    record = decision.record(NOW)
    assert record["choice"] == planner.THREAD and record["reason"] == "sampled"


def test_thread_penalties_cooldown_and_step_limit() -> None:
    recent = [{"choice": planner.THREAD, "thread_id": "t1", "query": "q"}] * 3
    state  = default_state() | {"recent": recent}
    away = _thread(updated_at=NOW - 3 * DAY)
    decision = _decide(threads=[away], state=state)
    assert decision.scores[planner.THREAD] < _decide(threads=[away]).scores[planner.THREAD]
    assert decision.scores[planner.HOT_SCROLL] == 40.0 > decision.scores[planner.THREAD]
    assert decision.choice == planner.INTEREST  # 连续续做课题后插入按兴趣搜 (35+20)
    assert planner.THREAD not in _decide(threads=[_thread(last_session_day="2026-11-05")]).scores
    assert planner.THREAD not in _decide(threads=[_thread(steps=3)]).scores
    assert planner.THREAD not in _decide(threads=[_thread(status="reviewing")]).scores


def test_hot_scroll_penalty_and_interest_dive_after_a_grind() -> None:
    hots  = [{"choice": planner.HOT_SCROLL}] * 3
    state = default_state() | {"recent": hots}
    decision = _decide(state=state)
    assert decision.scores[planner.HOT_SCROLL] == 25.0
    assert decision.scores[planner.INTEREST] == 55.0 and decision.choice == planner.INTEREST
    two = default_state() | {"recent": hots[:2]}
    assert _decide(state=two).scores[planner.HOT_SCROLL] == 40.0


def test_interest_dive_gets_bonus_for_positive_evidence() -> None:
    plain = _decide().scores[planner.INTEREST]
    liked = {
        "猫": {"base": 0.0, "evidence": [{"delta": 1, "at": NOW, "item": "a"}], "updated_at": NOW}
    }
    assert _decide(interests=liked).scores[planner.INTEREST] == plain + 8


def test_term_lookup_scores_by_queue_length_and_needs_baike() -> None:
    state = default_state() | {"lookup_queue": ["甲", "乙", "丙", "丁"]}
    decision = _decide(state=state)
    assert decision.scores[planner.TERM_LOOKUP] == 45.0
    assert decision.choice == planner.TERM_LOOKUP and decision.params["terms"] == ["甲", "乙", "丙"]
    off = make_cfg(sources={"baike_lookup": False})
    assert planner.TERM_LOOKUP not in _decide(off, state=state).scores


def test_no_candidates_means_rest_without_records() -> None:
    off = dict.fromkeys(
        (
            "bili_popular",
            "bili_ranking",
            "bili_search",
            "zhihu_hot",
            "weibo_hot",
            "baidu_hot",
            "baike_lookup",
        ),
        False,
    )
    decision = _decide(make_cfg(sources=off))
    assert decision.choice == planner.REST and decision.reason == "no_candidate"


def test_hot_source_is_drawn_from_enabled_ones_by_weight() -> None:
    cfg = make_cfg(
        choice_temperature = 0.5,
        sources            = {"bili_popular": False, "zhihu_hot": False, "bili_ranking": False},
    )
    sources = {
        planner.choose(cfg, default_state(), [], {}, MOMENT, random.Random(n)).params.get("source")
        for n in range(40)
    }
    assert sources == {"weibo_hot"}
    default_sources = {
        planner.choose(make_cfg(), default_state(), [], {}, MOMENT, random.Random(n)).params.get(
            "source"
        )
        for n in range(80)
    }
    assert {"bili_popular", "zhihu_hot", "weibo_hot"} <= default_sources
    assert "baidu_hot" not in default_sources


def test_topic_choice_mixes_interests_and_exploration_and_demotes_repeats() -> None:
    cfg = make_cfg(seed_interests=["猫", "狗"])
    topics = [
        planner.choose_topic(cfg, default_state(), {}, NOW, random.Random(n))[0] for n in range(200)
    ]
    assert "猫" in topics and any(t in planner.EXPLORATION_QUERIES for t in topics)
    explore_share = sum(t in planner.EXPLORATION_QUERIES for t in topics) / len(topics)
    assert 0.15 < explore_share < 0.45

    state   = default_state() | {"recent": [{"choice": planner.INTEREST, "query": "猫"}]}
    demoted = [planner.choose_topic(cfg, state, {}, NOW, random.Random(n))[0] for n in range(200)]
    assert demoted.count("猫") < topics.count("猫")  # 降权但没有封禁
    assert "猫" in demoted


def test_interest_dives_mostly_follow_her_hobbies_then_what_she_grew_into() -> None:
    """不探索时一半以上按核心兴趣（种子兴趣），其余按攒够证据的兴趣；只刷到过一次的话题不当搜索词。"""

    cfg = make_cfg(seed_interests=["猫", "狗"])
    interests: dict[str, dict[str, Any]] = {}
    lc.seed_interests(interests, ("猫", "狗"), NOW)
    for n, ago in enumerate((13 * 3600, 0)):  # 隔半天以上两次喜欢：repeated
        lc.add_interest_evidence(
            interests, "装机", episode_id=f"e{n}", item_id=f"i{n}", delta=1, now=NOW - ago
        )
    lc.add_interest_evidence(interests, "黄仁勋", episode_id="e9", item_id="i9", delta=1, now=NOW)
    topics = [
        planner.choose_topic(cfg, default_state(), interests, NOW, random.Random(n))[0]
        for n in range(2000)
    ]
    share = {
        "core"   : sum(t in ("猫", "狗") for t in topics) / len(topics),
        "grown"  : topics.count("装机") / len(topics),
        "explore": sum(t in planner.EXPLORATION_QUERIES for t in topics) / len(topics),
    }
    assert abs(share["core"] - 0.5) < 0.05 and abs(share["grown"] - 0.2) < 0.05
    assert abs(share["explore"] - 0.3) < 0.05 and "黄仁勋" not in topics


def test_similar_topics_are_recognised_and_unrelated_ones_are_not() -> None:
    assert planner.similar("猎户座大星云", "猎户座大星云怎么拍")
    assert planner.similar("独立游戏开发", "独立游戏开发幕后")
    assert not planner.similar("天文摄影", "地方美食")
    assert not planner.similar("", "x")


def _presence(moment: datetime) -> Presence:
    """01:30–10:30 睡觉，其余时间有空；醒来后两小时内带上醒了多久（和人设卡〔作息〕读出来的一样）。"""

    hour = moment.hour + moment.minute / 60
    if 1.5 <= hour < 10.5:
        return Presence("asleep", "睡觉", 0)
    if hour < 1.5:
        return Presence("free", "", int((1.5 - hour) * 60))
    awake = (hour - 10.5) * 60
    return Presence("free", "", int((25.5 - hour) * 60), int(awake) if awake <= 120 else None)


def test_two_weeks_with_an_open_thread_research_is_a_small_part_of_her_day() -> None:
    start = datetime(2026, 11, 2, 10, 30, tzinfo=SHANGHAI)
    cfg    = make_cfg()
    state  = default_state()
    thread = {
        "id"        : "t1",
        "title"     : "猫为什么爱纸箱",
        "topic"     : "猫",
        "kind"      : "fact",
        "next_query": "猫 纸箱",
        "status"    : "open",
        "steps"     : 0,
        "notes"     : [],
        "created_at": start.timestamp(),
        "updated_at": start.timestamp(),
    }
    rng                              = random.Random(7)
    moment                           = start
    picks  : Counter[str]            = Counter()
    per_day: dict[str, Counter[str]] = {}
    while moment < start + timedelta(days=14):
        day = day_key(moment)
        roll_day(state, day)
        decision = planner.decide(cfg, state, [], [thread], {}, moment, _presence(moment), rng)
        if decision.choice not in (planner.REST, planner.WIND_DOWN):
            low, high = cfg.session_minutes.get(decision.choice, (10, 10))
            session_start             = moment.timestamp()
            end                       = session_start + rng.randint(low, high) * 60.0
            state["sessions_today"]   = int(state.get("sessions_today", 0)) + 1
            state["last_session_end"] = end
            state["activity_log"].append({"start": session_start, "end": end})
            state["recent"] = [
                *state["recent"],
                {"choice": decision.choice, **decision.params, "at": end},
            ][-12:]
            if decision.choice == planner.THREAD:
                thread["last_session_day"] = day
                thread["updated_at"]       = end  # 一直有进展，但不答完、不卡住
            picks[decision.choice] += 1
            per_day.setdefault(day, Counter())[decision.choice] += 1
        moment += timedelta(minutes=15)
    total   = sum(picks.values())
    studied = [date.fromisoformat(d) for d, c in sorted(per_day.items()) if c[planner.THREAD]]
    gaps    = [(b - a).days for a, b in pairwise([date.fromisoformat(day_key(start)), *studied])]
    assert all(c[planner.THREAD] <= 1 for c in per_day.values())  # 同一个小课题一天最多一次
    assert 0.1 <= picks[planner.THREAD] / total <= 0.2  # 查资料是一小部分，也没被饿死
    assert len(studied) < len(per_day)  # 不是每天都查
    assert max(gaps) <= 3  # 从开题那天起，最多隔 3 天就接着查
    assert picks[planner.HOT_SCROLL] and picks[planner.INTEREST]  # 其余时间照常刷、照常按兴趣搜
    assert total >= 14 * 2  # 一天至少上两三次网
