"""存储（损坏恢复、重启保留、并发、预算跨日）、词条/兴趣/经历生命周期与小课题状态机。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from plugins.xiaoqing_life import lifecycle as lc
from plugins.xiaoqing_life.config import LifeConfig
from plugins.xiaoqing_life.stores import (
    reserve_llm_call,
    roll_day,
)
from tests.helpers.xiaoqing_life_test_support import new_store

DAY = lc.DAY
NOW = 1_800_000_000.0


@pytest.mark.asyncio
async def test_state_survives_restart_and_writes_a_backup(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    await store.mutate(lambda s: s.episodes.append({"id": "e1", "at": NOW}))
    await store.mutate(lambda s: s.terms.update({"k": {"term": "k"}}))
    again = new_store(tmp_path)
    assert again.episodes == [{"id": "e1", "at": NOW}] and "k" in again.terms
    assert (tmp_path / "life" / "episodes.json.bak").exists()


@pytest.mark.asyncio
async def test_corrupt_main_file_recovers_from_backup(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    await store.mutate(lambda s: s.episodes.append({"id": "e1", "at": NOW}))
    (tmp_path / "life" / "episodes.json").write_text("{not json", encoding="utf-8")
    assert new_store(tmp_path).episodes == [{"id": "e1", "at": NOW}]


def test_unreadable_files_are_quarantined_and_start_empty(tmp_path: Path) -> None:
    folder = tmp_path / "life"
    folder.mkdir()
    (folder / "terms.json").write_text("garbage", encoding="utf-8")
    (folder / "episodes.json").write_text(json.dumps({"wrong": "type"}), encoding="utf-8")
    store = new_store(tmp_path)
    assert store.terms == {} and store.episodes == []
    assert (folder / "terms.json.corrupt").exists() and (folder / "episodes.json.corrupt").exists()
    assert store.state["llm_calls_today"] == 0


@pytest.mark.asyncio
async def test_concurrent_mutations_serialize_and_readers_see_a_consistent_snapshot(
    tmp_path: Path,
) -> None:
    store = new_store(tmp_path)

    def add(n: int):
        return lambda s: s.episodes.append({"id": f"e{n}", "at": NOW + n})

    await asyncio.gather(*(store.mutate(add(n)) for n in range(25)))
    assert {row["id"] for row in store.episodes} == {f"e{n}" for n in range(25)}
    assert new_store(tmp_path).episodes == store.episodes


@pytest.mark.asyncio
async def test_llm_budget_is_counted_before_the_call_and_resets_by_day(tmp_path: Path) -> None:
    store = new_store(tmp_path)
    assert await reserve_llm_call(store, "2026-11-05", 2)
    assert await reserve_llm_call(store, "2026-11-05", 2)
    assert not await reserve_llm_call(store, "2026-11-05", 2)
    assert new_store(tmp_path).state["llm_calls_today"] == 2  # 重启不清零
    assert await reserve_llm_call(store, "2026-11-06", 2)  # 跨日重置
    assert store.state["llm_calls_today"] == 1
    state = {
        "day"                  : "2026-11-05",
        "sessions_today"       : 3,
        "llm_calls_today"      : 9,
        "watch_llm_calls_today": 4,
        "activity_log"         : [1],
    }
    roll_day(state, "2026-11-06")
    counts = state["sessions_today"], state["llm_calls_today"], state["watch_llm_calls_today"]
    assert counts == (0, 0, 0) and state["activity_log"] == [1]


def test_episodes_expire_unless_a_live_thread_cites_them() -> None:
    cfg      = LifeConfig()
    episodes = [
        {"id": "old", "at": NOW - 46 * DAY},
        {"id": "kept", "at": NOW - 46 * DAY},
        {"id": "new", "at": NOW - 44 * DAY},
    ]
    lc.prune_episodes(episodes, NOW, cfg, {"kept"})
    assert [e["id"] for e in episodes] == ["kept", "new"]
