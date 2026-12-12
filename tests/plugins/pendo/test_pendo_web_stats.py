"""Pendo Web 统计接口的聚合、范围解析与校验。"""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from plugins.pendo.commands.settings import handle_settings_result
from plugins.pendo.web.analytics.ledger_insights import build_ledger_insights
from plugins.pendo.web.api import items as items_api
from plugins.pendo.web.api import settings as settings_api
from plugins.pendo.web.api import stats as stats_api
from tests.helpers.assertions import assert_http_error as _assert_http_error
from tests.helpers.pendo_test_support import insert_item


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
            "start_time": "2026-03-05T09:00:00",
            "end_time"  : "2026-03-06T10:00:00",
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
            category              = " 未分类 ",
            start_time            = start_time,
            event_role            = "multi_node_child",
            event_collection_id   = "stat-conf",
            event_collection_kind = "multi_node",
        )

    data = stats_api.event_stats(range_str="2026-03-01..2026-03-31", owner_id=owner_id, db=db)[
        "data"
    ]

    assert data["total"] == 2
    assert data["by_category"] == [{"category": "学术", "count": 2}]


def test_stats_range_requires_paired_explicit_bounds(db):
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


def test_settings_http_rejects_unknown_fields_and_returns_defaults(db):
    """真实 HTTP 层应拒绝未知键，并按认证所有者返回默认设置。"""

    owner_id = "owner-settings-http"
    app      = FastAPI()
    app.include_router(settings_api.router)
    session = SimpleNamespace(owner_id=owner_id)
    app.dependency_overrides[settings_api.get_current_user]    = lambda: owner_id
    app.dependency_overrides[settings_api.get_current_session] = lambda: session
    app.dependency_overrides[settings_api.get_db]              = lambda: db

    with TestClient(app) as client:
        defaults = client.get("/settings")
        invalid = client.put("/settings", json={"unknown_setting": True})
        wrong_type = client.put("/settings", json={"settings_json": []})

    assert defaults.status_code == 200
    assert defaults.json()["data"]["user_id"] == owner_id
    assert invalid.status_code == wrong_type.status_code == 422


def test_settings_update_rejects_empty_and_skips_normalized_noop(db):
    """空补丁返回 422，相同值不能写库或增加设置版本。"""

    owner_id = "owner-settings-noop"
    db.update_user_settings(
        owner_id, {"timezone": "Asia/Shanghai", "settings_json": {"reminder_enabled": True}}
    )
    version_before = (
        db.get_connection()
        .execute("SELECT version FROM user_settings WHERE user_id = ?", (owner_id,))
        .fetchone()[0]
    )
    _assert_http_error(
        422,
        lambda: settings_api.update_settings(
            settings_api.SettingsUpdate(), owner_id=owner_id, db=db
        ),
    )
    response = settings_api.update_settings(
        settings_api.SettingsUpdate(
            timezone=" Asia/Shanghai ", settings_json={"reminder_enabled": True}
        ),
        owner_id = owner_id,
        db       = db,
    )

    assert response["message"] == "无变化"
    version_after = (
        db.get_connection()
        .execute("SELECT version FROM user_settings WHERE user_id = ?", (owner_id,))
        .fetchone()[0]
    )
    assert version_after == version_before


def test_settings_update_persists_normalized_patch_and_maps_storage_failure(db, monkeypatch):
    """真实变化应持久化；存储层拒绝时路由统一返回 500。"""

    owner_id = "owner-settings-update"
    response = settings_api.update_settings(
        settings_api.SettingsUpdate(
            timezone          = " Asia/Shanghai ",
            daily_report_time = "8:15",
            settings_json     = {"weekly_report_enabled": True},
        ),
        owner_id = owner_id,
        db       = db,
    )
    data = response["data"]
    assert response["message"] == "设置已更新"
    assert data["timezone"] == "Asia/Shanghai"
    assert data["daily_report_time"] == "08:15"
    assert data["settings_json"]["weekly_report_enabled"] is True

    json_only = settings_api.update_settings(
        settings_api.SettingsUpdate(settings_json={"extension_only": "新值"}),
        owner_id = owner_id,
        db       = db,
    )
    json_data = json_only["data"]
    assert json_data["settings_json"]["extension_only"] == "新值"

    invalid = _assert_http_error(
        422,
        lambda: settings_api.update_settings(
            settings_api.SettingsUpdate(daily_report_time="25:00"), owner_id=owner_id, db=db
        ),
    )
    assert invalid.detail == "Invalid daily_report_time, expected HH:MM"


def test_concurrent_single_setting_patches_preserve_both_keys(db):
    """并发聊天设置写入只能合并各自键，不能回写陈旧全量快照。"""

    owner_id = "u-settings-concurrent"
    barrier  = threading.Barrier(2)

    def save(key: str) -> None:
        barrier.wait(timeout=5)
        db.update_user_settings(owner_id, {"settings_json": {key: True}})

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(save, ("extension_a", "extension_b")))

    custom = db.get_user_settings(owner_id)["settings_json"]
    assert custom["extension_a"] is True
    assert custom["extension_b"] is True


def test_web_saved_settings_reflect_in_plugin_settings_output(db):
    """Web 保存的设置应原样反映到聊天端设置说明。"""

    owner_id = "u-settings-plugin"

    db.update_user_settings(
        owner_id,
        {
            "timezone"         : "Asia/Shanghai",
            "quiet_hours_start": "23:00",
            "quiet_hours_end"  : "07:00",
            "daily_report_time": "08:00",
            "diary_remind_time": "21:30",
            "settings_json"    : {
                "reminder_enabled"         : False,
                "daily_briefing_enabled"   : False,
                "ai_sensitive_data_consent": True,
            },
        },
    )
    message = asyncio.run(handle_settings_result(owner_id, "", db))[1]

    assert "🔔 提醒: 关闭" in message
    assert "🗓️ 每日简报: 关闭 (08:00)" in message
    assert "🤖 日记 AI 数据共享: 允许" in message
    assert "默认视图" not in message


def test_plugin_settings_ai_privacy_alias_updates_same_consent_key(db):
    """旧 AI 隐私命令别名应复用同一设置键，避免产生重复配置。"""

    owner_id = "u-settings-ai-alias"
    message  = asyncio.run(handle_settings_result(owner_id, "ai_privacy off", db))[1]

    custom = db.get_user_settings(owner_id)["settings_json"]
    assert "🔒 已关闭" in message
    assert custom["ai_sensitive_data_consent"] is False
    assert "ai_privacy" not in custom


def test_plugin_settings_quiet_hours_are_written_atomically(db):
    """合法静默时段应一次写入起止时间，并允许两侧空白。"""

    owner_id = "u-settings-quiet-hours"
    message  = asyncio.run(handle_settings_result(owner_id, "quiet_hours 23:00 - 07:00", db))[1]

    settings = db.get_user_settings(owner_id)
    assert "🔕 静默时段: 23:00 - 07:00" in message
    assert settings["quiet_hours_start"] == "23:00"
    assert settings["quiet_hours_end"] == "07:00"


@pytest.mark.parametrize(
    ("command", "expected_text"),
    (
        ("timezone ../../etc/passwd", "❌ 无效的时区"),
        ("daily_report 24:00", "❌ 无效的时间格式"),
        ("diary_remind 9:00", "❌ 无效的时间格式"),
        ("reminder maybe", "请指定 on 或 off"),
        ("quiet_hours 23:00-07:00-extra", "请指定静默时段"),
        # Core 按空白解析不到设置项，停在 settings 上；插件也不把它当成 timezone。
        ("-- timezone Asia/Tokyo", "❌ 未知的设置项"),
        ('"timezone" Asia/Tokyo', "❌ 未知的设置项"),
    ),
)
def test_plugin_settings_invalid_values_do_not_change_defaults(
    db, command: str, expected_text: str
):
    """非法值必须失败关闭，不能把半成品配置写入数据库。"""

    owner_id = f"u-settings-invalid-{command.split()[0]}"
    before   = db.get_user_settings(owner_id)

    message = asyncio.run(handle_settings_result(owner_id, command, db))[1]

    assert expected_text in message
    assert db.get_user_settings(owner_id) == before


def test_note_and_event_handlers_apply_persisted_default_category(db):
    """聊天端创建笔记和日程时都应使用用户持久化的默认分类。"""
    from plugins.pendo.handlers.event import EventHandler
    from plugins.pendo.handlers.note import NoteHandler

    owner_id = "u-handler-default-category"
    db.update_user_settings(owner_id, {"default_category": "工作手稿"})

    note_result = asyncio.run(
        NoteHandler(db).create_note(owner_id, "默认分类笔记", cast(Any, None))
    )

    class _AIParser:
        @staticmethod
        def build_remind_times_from_offsets(*_args: object, **_kwargs: object) -> list[str]:
            return []

    class _ReminderService:
        @staticmethod
        def detect_conflicts(*_args: object, **_kwargs: object) -> list[object]:
            return []

    event_result = asyncio.run(
        EventHandler(db, cast(Any, _AIParser()), cast(Any, _ReminderService())).create_event(
            owner_id, {"title": "默认分类日程", "start_time": "2030-01-02T09:00:00"}
        )
    )

    assert note_result["status"] == "success"
    assert event_result["status"] == "success"
    note  = db.get_item(str(note_result["item_id"]), owner_id)
    event = db.get_item(str(event_result["item_id"]), owner_id)
    assert note is not None and note.category == "工作手稿"
    assert event is not None and event.category == "工作手稿"
