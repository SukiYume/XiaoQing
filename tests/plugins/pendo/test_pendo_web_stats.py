"""Pendo Web 统计接口的聚合、范围解析与校验。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugins.pendo.services.db import Database
from plugins.pendo.web.analytics.ledger_insights import build_ledger_insights
from plugins.pendo.web.api import items as items_api
from plugins.pendo.web.api import stats as stats_api
from tests.helpers.assertions import assert_http_error as _assert_http_error


@pytest.mark.parametrize(
    ("timezone", "timestamp", "local_date"),
    [
        ("Asia/Shanghai", "2030-05-01T18:00:00+00:00", "2030-05-02"),
        ("America/Los_Angeles", "2030-05-02T01:00:00+00:00", "2030-05-01"),
    ],
)
def test_item_date_bounds_use_local_dates_and_independent_event_end(
    db: Database, timezone: str, timestamp: str, local_date: str
) -> None:
    owner = "range-owner"
    db.update_user_settings(owner, {"timezone": timezone})
    db.insert_item({"id": "range-note", "type": "note", "owner_id": owner, "created_at": timestamp})
    db.insert_item({"type": "note", "owner_id": "other", "created_at": "2000-01-01T00:00:00Z"})
    for identifier, start, end in [
        ("long", "2030-01-01T10:00:00", "2030-01-31T11:00:00"),
        ("short", "2030-01-10T10:00:00", "2030-01-11T11:00:00"),
    ]:
        db.insert_item(
            {
                "id"        : identifier,
                "type"      : "event",
                "owner_id"  : owner,
                "start_time": start,
                "end_time"  : end,
            }
        )
    app = FastAPI()
    app.include_router(items_api.router)
    app.dependency_overrides[items_api.get_current_user] = lambda: owner
    app.dependency_overrides[items_api.get_db]           = lambda: db
    with TestClient(app) as client:
        bounds = client.get("/items/date-bounds", params={"type": "note"}).json()["data"]
        assert bounds == {"start": local_date, "end": local_date}
        listed = client.get(
            "/items",
            params={"type": "note", "start_date": bounds["start"], "end_date": bounds["end"]},
        )
        assert listed.json()["data"]["total"] == 1
        event_bounds = client.get("/items/date-bounds", params={"type": "event"}).json()["data"]
        assert event_bounds == {"start": "2030-01-01", "end": "2030-01-31"}
        db.update_item(
            "short", {"start_time": "2031-02-01T10:00:00", "end_time": "2031-02-01T11:00:00"}, owner
        )
        assert (
            client.get("/items/date-bounds", params={"type": "event"}).json()["data"]["end"]
            == "2031-02-01"
        )
        assert client.get("/items/date-bounds", params={"type": "invalid"}).status_code == 422


def test_ledger_list_aggregate_insights_share_future_and_currency_bounds(db: Database) -> None:
    owner = "range-ledger"
    today = date.today()
    start, end = (today - timedelta(days=3)).isoformat(), (today + timedelta(days=3)).isoformat()
    for currency, amount, day in [("CNY", 10, start), ("CNY", 20, end), ("USD", 80, end)]:
        db.insert_item(
            {
                "type"            : "ledger",
                "owner_id"        : owner,
                "title"           : currency,
                "amount"          : amount,
                "currency"        : currency,
                "transaction_type": "expense",
                "ledger_date"     : day,
            }
        )
    app = FastAPI()
    app.include_router(items_api.router)
    app.include_router(stats_api.router)
    app.dependency_overrides[items_api.get_current_user] = lambda: owner
    app.dependency_overrides[items_api.get_db]           = lambda: db
    with TestClient(app) as client:
        for currency, total in [("CNY", 30), ("USD", 80)]:
            params = {"start_date": start, "end_date": end, "currency": currency}
            listed = client.get("/items", params={"type": "ledger", **params}).json()["data"]
            aggregate = client.get("/items/aggregate", params={"type": "ledger", **params}).json()[
                "data"
            ]
            insights = client.get("/stats/ledger/insights", params=params).json()["data"]
            assert sum(row["amount"] for row in listed["items"]) == total
            assert aggregate["expense"] == total
            assert insights["summary"]["expense_total"] == total
        bounds = client.get(
            "/items/date-bounds", params={"type": "ledger", "currency": "USD"}
        ).json()["data"]
        assert bounds == {"start": end, "end": end}


def test_event_stats_counts_graph_leaves_and_uses_trimmed_collection_category(
    db: Database,
) -> None:
    """事件图只统计叶子；未分类叶子应回退到清理后的集合分类。"""

    owner_id = "u-event-stats-graph"
    db.create_event_collection(
        {
            "id"        : "stat-conf",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "统计会议",
            "category"  : " 学术 ",
            "start_time": "2026-03-05T09:00:00",
            "end_time"  : "2026-03-06T10:00:00",
        }
    )
    for item_id, title, start_time in (
        ("stat-conf_m01", "摘要截止", "2026-03-05T09:00:00"),
        ("stat-conf_m02", "会议开始", "2026-03-06T10:00:00"),
    ):
        db.insert_item(
            {
                "id"                   : item_id,
                "type"                 : "event",
                "owner_id"             : owner_id,
                "title"                : title,
                "category"             : " 未分类 ",
                "start_time"           : start_time,
                "event_role"           : "multi_node_child",
                "event_collection_id"  : "stat-conf",
                "event_collection_kind": "multi_node",
            }
        )

    data = stats_api.event_stats(
        range_str = "2026-03-01..2026-03-31",
        owner_id  = owner_id,
        db        = db,
    )["data"]

    assert data["total"] == 2
    assert data["by_category"] == [{"category": "学术", "count": 2}]


def test_stats_range_requires_paired_explicit_bounds(db: Database) -> None:
    """显式开始和结束日期不能只给一端。"""

    error = _assert_http_error(
        422,
        lambda: stats_api._resolve_stats_range(
            "all",
            "2026-01-01",
            None,
            today     = date(2026, 5, 20),
            db        = db,
            owner_id  = "u",
            item_type = "ledger",
        ),
    )
    assert "同时提供" in error.detail


def test_insights_keep_currency_trends_separate(currency_db):
    result = build_ledger_insights(
        currency_db, "owner", start_date="2026-03-01", end_date="2026-03-02", currency="USD"
    )
    assert result["currency"] == "USD"
    assert result["summary"]["expense_total"] == 200
    assert sum(point["total"] for point in result["expense_timeline"]) == 200
    assert result["by_currency"]["CNY"]["expense"] == 100
    assert result["by_currency"]["USD"]["expense"] == 200


def test_five_summaries_apply_owner_and_local_dates(db: Database):
    owner     = "stats-owner"
    day       = "2026-03-31"
    timestamp = "2026-03-30T23:30:00+00:00"
    for user in (owner, "another-owner"):
        db.update_user_settings(user, {"timezone": "Asia/Shanghai"})
        for kind, fields in (
            ("task", {"created_at": timestamp, "completed_at": timestamp, "status": "done"}),
            (
                "task",
                {
                    "created_at"  : "2026-03-01T12:30:00+00:00",
                    "cancelled_at": timestamp,
                    "status"      : "cancelled",
                },
            ),
            ("event", {"start_time": timestamp}),
            ("note", {"created_at": timestamp, "content": "资料"}),
            ("diary", {"diary_date": day, "content": " 今天 "}),
            (
                "ledger",
                {
                    "currency"        : "USD",
                    "ledger_date"     : day,
                    "transaction_type": "income",
                    "amount"          : 25.50,
                },
            ),
            (
                "ledger",
                {"currency": "CNY", "ledger_date": day, "transaction_type": "expense", "amount": 6},
            ),
        ):
            db.insert_item({"owner_id": user, "type": kind, "title": "合成条目", **fields})
    app = FastAPI()
    app.include_router(stats_api.router)
    app.dependency_overrides[stats_api.get_current_user] = lambda: owner
    app.dependency_overrides[stats_api.get_db]           = lambda: db
    with TestClient(app) as client:
        period = {"range": f"{day}..{day}"}
        assert client.get("/stats/tasks", params=period).json()["data"] == {
            "created_count"  : 1,
            "completed_count": 1,
            "cancelled_count": 1,
        }
        assert client.get("/stats/events", params=period).json()["data"]["total"] == 1
        ledger = client.get("/stats/ledger", params={**period, "currency": "USD"}).json()["data"]
        assert ledger["currency"] == "USD"
        assert ledger["by_currency"]["USD"]["balance"] == 25.5
        assert ledger["by_currency"]["CNY"]["balance"] == -6
        for kind, field in (("notes", "total_count"), ("diary", "entry_count")):
            path   = f"/stats/{kind}/overview"
            bounds = {"start_date": day, "end_date": day}
            compact = client.get(path, params={**bounds, "summary_only": True}).json()["data"]
            full = client.get(path, params=bounds).json()["data"]
            assert compact == {"summary": full["summary"]}
            assert compact["summary"][field] == 1
        assert client.get("/stats/events", params={"range": "invalid"}).status_code == 422
