"""Pendo Web 统计接口的聚合、范围解析与校验。"""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from plugins.pendo.web.analytics.ledger_insights import build_ledger_insights
from plugins.pendo.web.api import items as items_api
from plugins.pendo.web.api import stats as stats_api
from tests.helpers.pendo_test_support import api_client, insert_item, insert_record


@pytest.mark.parametrize(
    ("timezone", "timestamp", "local_date"),
    [
        ("Asia/Shanghai", "2030-05-01T18:00:00+00:00", "2030-05-02"),
        ("America/Los_Angeles", "2030-05-02T01:00:00+00:00", "2030-05-01"),
    ],
)
def test_item_date_bounds_use_local_dates_and_independent_event_end(
    db, timezone: str, timestamp: str, local_date: str
):
    owner = "range-owner"
    db.update_user_settings(owner, {"timezone": timezone})
    insert_record(
        db, {"id": "range-note", "type": "note", "owner_id": owner, "created_at": timestamp}
    )
    insert_record(db, {"type": "note", "owner_id": "other", "created_at": "2000-01-01T00:00:00Z"})
    for identifier, start, end in [
        ("long", "2030-01-01T10:00:00", "2030-01-31T11:00:00"),
        ("short", "2030-01-10T10:00:00", "2030-01-11T11:00:00"),
    ]:
        insert_record(
            db,
            {
                "id"        : identifier,
                "type"      : "event",
                "owner_id"  : owner,
                "start_time": start,
                "end_time"  : end,
            },
        )
    with api_client(db, owner, items_api.router) as client:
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
            "short",
            {"start_time": "2031-02-01T10:00:00+00:00", "end_time": "2031-02-01T11:00:00+00:00"},
            owner,
        )
        assert (
            client.get("/items/date-bounds", params={"type": "event"}).json()["data"]["end"]
            == "2031-02-01"
        )
        assert client.get("/items/date-bounds", params={"type": "invalid"}).status_code == 422


def test_ledger_list_aggregate_insights_share_future_and_currency_bounds(db):
    owner = "range-ledger"
    today = date.today()
    start, end = (today - timedelta(days=3)).isoformat(), (today + timedelta(days=3)).isoformat()
    for currency, amount, day in [("CNY", 10, start), ("CNY", 20, end), ("USD", 80, end)]:
        insert_item(
            db,
            owner,
            "ledger",
            currency,
            amount           = amount,
            currency         = currency,
            transaction_type = "expense",
            ledger_date      = day,
        )
    with api_client(db, owner, items_api.router, stats_api.router) as client:
        for currency, total in [("CNY", 30), ("USD", 80)]:
            params = {"start_date": start, "end_date": end, "currency": currency}
            listed = client.get("/items", params={"type": "ledger", **params}).json()["data"]
            aggregate = client.get("/items/aggregate", params={"type": "ledger", **params}).json()[
                "data"
            ]
            insights = client.get("/stats/ledger/insights", params=params).json()["data"]
            assert sum(row["amount"] for row in listed["items"]) == total
            assert aggregate["expense"] == total
            assert insights["summary"]["focus_total"] == total
        bounds = client.get(
            "/items/date-bounds", params={"type": "ledger", "currency": "USD"}
        ).json()["data"]
        assert bounds == {"start": end, "end": end}


def test_event_stats_counts_graph_leaves_and_uses_trimmed_collection_category(db):
    """事件图只统计叶子；未分类叶子应回退到清理后的集合分类。"""

    owner_id = "u-event-stats-graph"
    db.create_event_collection(
        {
            "id"        : "stat-conf",
            "owner_id"  : owner_id,
            "kind"      : "multi_node",
            "title"     : "统计会议",
            "category"  : " 学术 ",
            "start_time": "2026-03-05T01:00:00+00:00",
            "end_time"  : "2026-03-06T02:00:00+00:00",
        }
    )
    for item_id, title, start_time in (
        ("stat-conf_m01", "摘要截止", "2026-03-05T09:00:00"),
        ("stat-conf_m02", "会议开始", "2026-03-06T10:00:00"),
    ):
        insert_item(
            db,
            owner_id,
            "event",
            title,
            id                    = item_id,
            category              = "未分类",
            start_time            = start_time,
            event_role            = "multi_node_child",
            event_collection_id   = "stat-conf",
            event_collection_kind = "multi_node",
        )

    data = stats_api.stats_overview(
        start_date="2026-03-01", end_date="2026-03-31", owner_id=owner_id, db=db
    )["data"]["events"]

    assert data["total"] == 2
    assert data["categories"] == [{"name": "学术", "value": 2}]


def test_stats_range_requires_paired_explicit_bounds(db):
    """显式开始和结束日期不能只给一端。"""

    with api_client(db, "u", stats_api.router) as client:
        response = client.get(
            "/stats/overview", params={"range": "all", "start_date": "2026-01-01"}
        )

    assert response.status_code == 422
    assert "同时提供" in response.text


def test_insights_keep_currency_trends_separate(currency_db):
    result = build_ledger_insights(
        currency_db, "owner", start_date="2026-03-01", end_date="2026-03-02", currency="USD"
    )
    assert result["currency"] == "USD"
    assert result["summary"]["focus_total"] == 200
    assert sum(point["total"] for point in result["expense_timeline"]) == 200


def test_insights_category_filter_uses_the_ledger_category(db):
    for category, amount in (("餐饮", 10), ("交通", 30)):
        insert_item(
            db,
            "owner",
            "ledger",
            category,
            ledger_category  = category,
            transaction_type = "expense",
            amount           = amount,
            ledger_date      = "2026-03-01",
        )
    result = build_ledger_insights(
        db, "owner", category="餐饮", start_date="2026-03-01", end_date="2026-03-02"
    )
    assert result["summary"]["focus_total"] == 10
    assert [row["category"] for row in result["expense_categories"]] == ["餐饮"]


def test_five_summaries_apply_owner_and_local_dates(db):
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
    with api_client(db, owner, stats_api.router) as client:
        period = {"start_date": day, "end_date": day}
        overview = client.get("/stats/overview", params={**period, "currency": "USD"}).json()[
            "data"
        ]
        assert overview["tasks"]["totals"] == {"created": 1, "done": 1, "cancelled": 1, "open": 0}
        assert overview["events"]["total"] == 1
        assert overview["currencies"] == ["CNY", "USD"]
        assert overview["ledger"]["totals"]["balance"] == 25.5
        cny = client.get("/stats/overview", params=period).json()["data"]["ledger"]["totals"]
        assert cny["balance"] == -6
        activity = {row[0]: row[1:] for row in overview["activity"]["days"]}
        assert overview["activity"]["kinds"] == ["event", "task", "ledger", "note", "diary"]
        assert activity[day] == [1, 1, 2, 1, 1]
        assert overview["notes"]["summary"]["total_count"] == 1
        assert overview["diary"]["summary"]["entry_count"] == 1
        assert client.get("/stats/overview", params={"range": "invalid"}).status_code == 422
