"""Pendo Web 演示空间、Cookie 会话和公开入口。"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from core.sdk.interfaces import PluginPrincipal
from plugins.pendo.config import PendoConfig
from plugins.pendo.services.db import Database
from plugins.pendo.web.server import create_app
from plugins.pendo.web.services import demo_space as demo_space_module
from tests.helpers.pendo_test_support import insert_item, reject_inserts


@pytest.fixture(autouse=True)
def reset_pendo_config_state() -> Iterator[None]:
    """隔离每个用例修改的进程内演示限流状态。"""

    demo_space_module._DEMO_REQUESTS.clear()
    yield
    demo_space_module._DEMO_REQUESTS.clear()


@pytest.fixture()
def expired_demo_owner(db: Database) -> str:
    """建立带一条任务的过期演示所有者，供直接和 API 拒绝路径复用。"""

    owner_id = "demo_web_expired01"
    db.update_user_settings(
        owner_id,
        {
            "settings_json": {
                "demo_mode"             : True,
                "demo_expires_at"       : "2026-04-08T09:00:00",
                "reminder_enabled"      : False,
                "daily_briefing_enabled": False,
            }
        },
    )
    insert_item(
        db,
        owner_id,
        "task",
        "过期演示任务",
        id         = "demo_expired_task",
        status     = "open",
        priority   = 3,
        created_at = "2026-04-08T08:00:00",
        updated_at = "2026-04-08T08:00:00",
    )
    return owner_id


def test_demo_auth_endpoint_is_disabled_by_default(client):
    """未显式启用演示模式时，公开创建入口应保持不可发现。"""

    res = client.post("/api/demo")

    assert res.status_code == 404
    assert "disabled" in res.json()["message"]


def test_demo_auth_endpoint_creates_seeded_demo_space(web, db):
    """演示入口应建立隔离会话、写入各类样例并关闭主动提醒。"""

    access = web.access("/", PluginPrincipal("lifecycle"))
    web.mount("/", "pendo", "Pendo", "", create_app(db, access, demo_enabled=True))
    client = TestClient(web.login_app())
    res    = client.post("/api/demo")

    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    owner_id = body["data"]["owner_id"]
    assert owner_id.startswith("demo_web_")
    assert body["data"]["csrf_token"]
    assert "token" not in body["data"]
    set_cookie = res.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    assert client.get("/api/demo").json() == body
    assert client.get("/session").status_code == 401, "演示空间不是登录"
    headers = {"X-CSRF-Token": body["data"]["csrf_token"]}
    note    = {"type": "note", "content": "试写一条"}
    assert client.post("/api/items", json=note).status_code == 403
    assert client.post("/api/items", json=note, headers=headers).status_code == 201
    calendar = client.post("/api/settings/calendar-subscription", headers=headers)
    assert calendar.status_code == 403

    tasks = db.get_items(owner_id, filters={"type": "task"}, limit=20)
    notes = db.get_items(owner_id, filters={"type": "note"}, limit=20)
    ledger = db.get_items(owner_id, filters={"type": "ledger"}, limit=20)
    diaries = db.get_items(owner_id, filters={"type": "diary"}, limit=20)
    events = db.get_items(owner_id, filters={"type": "event"}, limit=20)
    settings = db.get_user_settings(owner_id)

    assert len(tasks) >= 3
    assert len(notes) >= 2
    assert len(ledger) >= 5
    assert len(diaries) >= 2
    assert len(events) >= 2
    assert settings["settings_json"]["demo_mode"] is True
    assert settings["settings_json"]["reminder_enabled"] is False
    assert settings["settings_json"]["daily_briefing_enabled"] is False


def test_demo_creation_enforces_per_client_rate_limit(db):
    """同一客户端在滚动一小时窗口内不得超过配置的创建次数。"""

    for _ in range(PendoConfig.WEB_DEMO_REQUESTS_PER_HOUR):
        demo_space_module.create_demo_session(db, client_key="test-client")

    with pytest.raises(demo_space_module.DemoCapacityError, match="rate limit"):
        demo_space_module.create_demo_session(db, client_key="test-client")


def test_demo_seed_failure_removes_partial_owner_and_does_not_consume_rate_limit(
    db,
):
    """模板写入失败时应回滚演示所有者，且失败请求不计入限流。"""

    conn          = db.get_connection()
    owners_before = conn.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0]
    # 让数据库在写入第一条样例条目时报错，模拟模板写入中途失败。
    reject_inserts(db, "items", "seed failed")

    with pytest.raises(sqlite3.DatabaseError, match="seed failed"):
        demo_space_module.create_demo_session(db, client_key="failed-client")

    assert conn.execute("SELECT COUNT(*) FROM user_settings").fetchone()[0] == owners_before
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_purge_demo_owner_deletes_every_owner_scoped_table(db):
    """演示回收应覆盖业务、审计、导入和 Web 认证记录。"""

    owner_id      = "demo_web_cleanup01"
    regular_owner = "regular-owner"
    for owner in (owner_id, regular_owner):
        db.update_user_settings(owner, {"settings_json": {"demo_mode": True, "marker": owner}})
        insert_item(
            db,
            owner,
            "task",
            "清理验证",
            id         = f"{owner}-task",
            status     = "open",
            priority   = 3,
            created_at = "2030-01-01T12:00:00",
            updated_at = "2030-01-01T12:00:00",
        )

    db.register_widget_token("demo-widget", owner_id, issued_at=1, expires_at=2)

    conn = db.get_connection()
    with conn:
        conn.execute(
            "INSERT INTO reminder_logs (item_id, remind_time) VALUES (?, ?)",
            (f"{owner_id}-task", "2030-01-01T13:00:00"),
        )
        conn.execute(
            """
            INSERT INTO event_collections
                (id, owner_id, kind, title, created_at, updated_at)
            VALUES (?, ?, 'multi_node', '演示集合', ?, ?)
            """,
            ("demo-collection", owner_id, "2030-01-01T12:00:00", "2030-01-01T12:00:00"),
        )
        conn.execute(
            """
            INSERT INTO scheduled_delivery_outbox
                (task_name, owner_id, period_key, delivery_key, created_at, updated_at)
            VALUES ('daily', ?, '2030-01-01', 'demo-delivery', ?, ?)
            """,
            (owner_id, "2030-01-01T12:00:00", "2030-01-01T12:00:00"),
        )
        conn.execute(
            "INSERT INTO operation_logs (user_id, action, created_at) VALUES (?, 'test', ?)",
            (owner_id, "2030-01-01T12:00:00"),
        )
        conn.execute(
            "INSERT INTO transfer_logs (owner_id, action, created_at) VALUES (?, 'test', ?)",
            (owner_id, "2030-01-01T12:00:00"),
        )
        conn.execute(
            "INSERT INTO imported_bundles (owner_id, bundle_id, imported_at) VALUES (?, ?, ?)",
            (owner_id, "demo-bundle", "2030-01-01T12:00:00"),
        )

    demo_space_module.purge_demo_owner(db, regular_owner)
    assert db.get_user_settings(regular_owner)["settings_json"]["marker"] == regular_owner

    demo_space_module.purge_demo_owner(db, owner_id)

    owner_queries = (
        ("items", "owner_id"),
        ("event_collections", "owner_id"),
        ("scheduled_delivery_outbox", "owner_id"),
        ("user_settings", "user_id"),
        ("operation_logs", "user_id"),
        ("transfer_logs", "owner_id"),
        ("imported_bundles", "owner_id"),
        ("widget_token_registry", "owner_id"),
    )
    for table, column in owner_queries:
        count = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {column} = ?", (owner_id,)
        ).fetchone()[0]
        assert count == 0, table
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM reminder_logs WHERE item_id = ?", (f"{owner_id}-task",)
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM items_fts WHERE id = ?", (f"{owner_id}-task",)
        ).fetchone()[0]
        == 0
    )


def test_demo_cookie_opens_only_an_unexpired_demo_space(client, db, expired_demo_owner: str):
    """Cookie 由浏览器保管，写成过期的演示空间或别人的账号都进不去。"""

    insert_item(db, "qq:1001", "note", "真实数据", id="real-note")
    for owner in (expired_demo_owner, "demo_web_unknown", "qq:1001", ""):
        client.cookies.set("pendo_demo", owner)
        assert client.get("/api/demo").status_code == 401
        assert client.get("/api/items?type=note").status_code == 401
