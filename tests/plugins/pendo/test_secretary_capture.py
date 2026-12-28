# 使用独立 Pendo 账本验证私聊委托、跨日忙闲和并发查重。

import asyncio
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from core.sdk.address import format_owner_id, format_scope
from plugins.pendo import main as pendo
from plugins.pendo.services.db import Database

SCOPE = format_scope("test", "private", "owner")
OWNER = format_owner_id("test", "owner")


@pytest.fixture
def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    db = Database(str(tmp_path / "agenda.sqlite3"))
    monkeypatch.setattr(pendo, "get_database", lambda context: db)
    try:
        yield db
    finally:
        db.cleanup()


async def capture(action: str, **fields: Any) -> dict[str, str]:
    context: Any = SimpleNamespace(caller="wechat_secretary", principal=SimpleNamespace(scope=""))
    return await pendo.secretary_capture({"action": action, "scope": SCOPE, **fields}, context)


async def test_midnight_busy_and_adjacent(ledger: Database) -> None:
    slot    = {"title": "夜间会议", "start": "2030-06-01T23:30", "end": "2030-06-02T01:00"}
    results = await asyncio.gather(capture("event", **slot), capture("event", **slot))
    assert sorted(row["status"] for row in results) == ["created", "duplicate"]

    overlap = {"start": "2030-06-02T00:50", "end": "2030-06-02T02:00"}
    busy    = await capture("query", **overlap)
    assert busy["status"] == "conflict" and slot["title"] in busy["summary"]
    assert (await capture("event", title="临时会议", **overlap))["status"] == "conflict"
    adjacent = {"start": slot["end"], "end": overlap["end"]}
    assert (await capture("query", **adjacent))["status"] == "ok"
    assert (await capture("event", title="交接", **adjacent))["status"] == "created"
    assert ledger.count_items(OWNER) == 2


async def test_capture_scope_and_todo(ledger: Database) -> None:
    other = format_scope("test", "private", "other")
    for caller, subject in (("other", ""), ("wechat_secretary", other)):
        context: Any = SimpleNamespace(caller=caller, principal=SimpleNamespace(scope=subject))
        request = {"action": "todo", "scope": SCOPE, "title": "越权事项"}
        assert (await pendo.secretary_capture(request, context))["status"] == "invalid"
    for invalid in (
        {"action": "delete"},
        {"action": "todo", "scope": format_scope("test", "group", "room")},
        {"action": "todo", "scope": "invalid"},
        {"action": "event", "start": "2030-06-01T08:00"},
        {"action": "event", "start": "2030-06-01", "end": "2030-06-02"},
        {"action": "event", "start": "2030-06-01T09:00", "end": "2030-06-01T08:00"},
    ):
        assert (await capture(**invalid, title="无效事项"))["status"] == "invalid"
    assert ledger.count_items(OWNER) == 0

    results = await asyncio.gather(*(capture("todo", title="整理记录") for _ in range(3)))
    assert sorted(row["status"] for row in results) == ["created", "duplicate", "duplicate"]
    assert ledger.count_items(OWNER) == 1
    assert "整理记录" in (await capture("query"))["summary"]
    assert "整理记录" not in (await capture("query", scope=other))["summary"]
