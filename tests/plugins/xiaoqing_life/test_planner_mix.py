"""活动比例：14 天、每 15 分钟一次决策、一直有一个能续做的小课题时，查资料只是她上网的一小部分。

同一个小课题一天只查一次，不是每天都查，最多隔 3 天接着查；起床后两小时内偏向续做，其余时间照常刷热门、
按兴趣搜。这里不跑真的上网，按会话开始和结束时的状态写法（``session._start`` /
``activity.remember_activity``）推进时钟。
"""

from __future__ import annotations

import random
from collections import Counter
from datetime import date, datetime, timedelta
from itertools import pairwise
from typing import Any

from plugins.xiaoqing_life import planner
from plugins.xiaoqing_life.days import day_key
from plugins.xiaoqing_life.persona_bridge import Presence
from plugins.xiaoqing_life.stores import default_state, roll_day
from tests.helpers.xiaoqing_life_test_support import SHANGHAI, make_cfg

START = datetime(2026, 11, 2, 10, 30, tzinfo=SHANGHAI)
DAYS = 14


def _presence(moment: datetime) -> Presence:
    """01:30–10:30 睡觉，其余时间有空；醒来后两小时内带上醒了多久（和人设卡〔作息〕读出来的一样）。"""

    hour = moment.hour + moment.minute / 60
    if 1.5 <= hour < 10.5:
        return Presence("asleep", "睡觉", 0)
    if hour < 1.5:
        return Presence("free", "", int((1.5 - hour) * 60))
    awake = (hour - 10.5) * 60
    return Presence("free", "", int((25.5 - hour) * 60), int(awake) if awake <= 120 else None)


def _thread() -> dict[str, Any]:
    return {
        "id"        : "t1",
        "title"     : "猫为什么爱纸箱",
        "topic"     : "猫",
        "kind"      : "fact",
        "next_query": "猫 纸箱",
        "status"    : "open",
        "steps"     : 0,
        "notes"     : [],
        "created_at": START.timestamp(),
        "updated_at": START.timestamp(),
    }


def test_two_weeks_with_an_open_thread_research_is_a_small_part_of_her_day() -> None:
    cfg                              = make_cfg()
    state                            = default_state()
    thread                           = _thread()
    rng                              = random.Random(7)
    moment                           = START
    picks  : Counter[str]            = Counter()
    per_day: dict[str, Counter[str]] = {}
    while moment < START + timedelta(days=DAYS):
        day = day_key(moment)
        roll_day(state, day)
        decision = planner.decide(cfg, state, [], [thread], {}, moment, _presence(moment), rng)
        if decision.choice not in (planner.REST, planner.WIND_DOWN):
            low, high = cfg.session_minutes.get(decision.choice, (10, 10))
            start, end = moment.timestamp(), moment.timestamp() + rng.randint(low, high) * 60.0
            state["sessions_today"]   = int(state.get("sessions_today", 0)) + 1
            state["last_session_end"] = end
            state["activity_log"].append({"start": start, "end": end})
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
    gaps    = [(b - a).days for a, b in pairwise([date.fromisoformat(day_key(START)), *studied])]
    assert all(c[planner.THREAD] <= 1 for c in per_day.values())  # 同一个小课题一天最多一次
    assert 0.1 <= picks[planner.THREAD] / total <= 0.2  # 查资料是一小部分，也没被饿死
    assert len(studied) < len(per_day)  # 不是每天都查
    assert max(gaps) <= 3  # 从开题那天起，最多隔 3 天就接着查
    assert picks[planner.HOT_SCROLL] and picks[planner.INTEREST]  # 其余时间照常刷、照常按兴趣搜
    assert total >= DAYS * 2  # 一天至少上两三次网
