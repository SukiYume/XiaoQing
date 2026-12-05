"""Pendo Web 演示空间、Cookie 会话和公开入口。"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest

from plugins.pendo.config import PendoConfig
from plugins.pendo.services.db import Database
from tests.helpers.pendo_test_support import reject_inserts

try:
    from plugins.pendo.web.auth import AuthError, create_web_session, issue_login_code
    from plugins.pendo.web.deps import SESSION_COOKIE_NAME
    from plugins.pendo.web.services import demo_space as demo_space_module
except ModuleNotFoundError as exc:
    if exc.name != "jwt":
        raise
    pytest.skip("pendo web demo requires PyJWT", allow_module_level=True)


@pytest.fixture(autouse=True)
def reset_pendo_config_state() -> Iterator[None]:
    """隔离每个用例修改的进程内演示限流状态。"""

    demo_space_module._DEMO_REQUESTS.clear()
    yield
    demo_space_module._DEMO_REQUESTS.clear()


@pytest.fixture()
def expired_demo_owner(temp_db: Database) -> str:
    """建立带一条任务的过期演示所有者，供直接和 API 拒绝路径复用。"""

    owner_id = "demo_web_expired01"
    temp_db.update_user_settings(
        owner_id,
        {
            "settings_json": {
                "demo_mode"             : True,
                "demo_expires_at"       : "2026-04-08T09:00:00",
                "reminder_enabled"      : False,
                "daily_briefing_enabled": False,
            },
        },
    )
    temp_db.insert_item(
        {
            "id"        : "demo_expired_task",
            "owner_id"  : owner_id,
            "type"      : "task",
            "title"     : "过期演示任务",
            "status"    : "open",
            "priority"  : 3,
            "created_at": "2026-04-08T08:00:00",
            "updated_at": "2026-04-08T08:00:00",
        }
    )
    return owner_id


def test_demo_auth_endpoint_is_disabled_by_default(client: Any) -> None:
    """未显式启用演示模式时，公开创建入口应保持不可发现。"""

    res = client.post("/api/auth/demo")

    assert res.status_code == 404
    assert "disabled" in res.json()["message"]


def test_login_code_exchange_is_single_use_and_creates_httponly_session(
    client: Any,
) -> None:
    """私聊登录码只能兑换一次，浏览器只得到 HttpOnly 会话 Cookie。"""

    code = issue_login_code("private-owner", expires_seconds=60)

    exchange = client.post("/api/auth/exchange", json={"code": code})

    assert exchange.status_code == 200
    assert "token" not in exchange.json()["data"]
    assert exchange.json()["data"]["csrf_token"]
    cookie = exchange.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    max_age = re.search(r"(?:^|;)\s*max-age=(\d+)", cookie)
    assert max_age is not None
    assert 7 * 24 * 60 * 60 - 2 <= int(max_age.group(1)) <= 7 * 24 * 60 * 60
    assert client.get("/api/auth/session").json()["data"]["owner_id"] == "private-owner"

    reused = client.post("/api/auth/exchange", json={"code": code})
    assert reused.status_code == 401


def test_production_session_cookie_is_marked_secure_when_configured(client: Any) -> None:
    """启用安全 Cookie 配置后，登录交换响应必须带 Secure 属性。"""

    PendoConfig.configure({"web_session_cookie_secure": True})

    response = client.post("/api/auth/exchange", json={"code": issue_login_code("secure-owner")})

    assert response.status_code == 200
    assert "secure" in response.headers["set-cookie"].lower()


def test_server_rejects_public_binding_without_secure_session_cookie(
    temp_db: Database,
) -> None:
    """公网监听不得与非安全会话 Cookie 组合启动。"""

    from plugins.pendo.web import server as server_module

    PendoConfig.configure(
        {
            "web_host"                 : "0.0.0.0",
            "web_session_cookie_secure": False,
        }
    )

    assert server_module.start(temp_db) is False
    assert "Secure session cookie" in server_module.get_last_error()


def test_logout_requires_csrf_and_revokes_session(client: Any) -> None:
    """登出写操作必须校验 CSRF，成功后当前会话立即失效。"""

    exchange = client.post("/api/auth/exchange", json={"code": issue_login_code("logout-owner")})
    csrf = exchange.json()["data"]["csrf_token"]

    denied = client.post("/api/auth/logout")
    assert denied.status_code == 403
    logged_out = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    assert logged_out.status_code == 200
    assert client.get("/api/auth/session").status_code == 401


def test_session_device_list_and_revoke_route_require_cookie_and_csrf(client: Any) -> None:
    """设备会话列表依赖 Cookie，撤销操作还必须携带正确 CSRF。"""

    exchange = client.post("/api/auth/exchange", json={"code": issue_login_code("device-owner")})
    csrf     = exchange.json()["data"]["csrf_token"]
    sessions = client.get("/api/auth/sessions")

    assert sessions.status_code == 200
    device_id = sessions.json()["data"]["sessions"][0]["device_id"]
    assert sessions.json()["data"]["sessions"][0]["current"] is True
    assert client.delete(f"/api/auth/sessions/{device_id}").status_code == 403
    assert (
        client.delete(
            f"/api/auth/sessions/{device_id}",
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 200
    )
    assert client.get("/api/auth/session").status_code == 401


def test_demo_auth_endpoint_creates_seeded_demo_space(
    client: Any,
    temp_db: Database,
) -> None:
    """演示入口应建立隔离会话、写入各类样例并关闭主动提醒。"""

    PendoConfig.configure({"web_demo_enabled": True})
    res = client.post("/api/auth/demo")

    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    owner_id = body["data"]["owner_id"]
    assert owner_id.startswith("demo_web_")
    assert body["data"]["expires_at"]
    assert body["data"]["csrf_token"]
    assert "token" not in body["data"]
    set_cookie = res.headers["set-cookie"].lower()
    assert "httponly" in set_cookie
    assert "samesite=strict" in set_cookie
    session = client.get("/api/auth/session")
    assert session.status_code == 200
    assert session.json()["data"]["owner_id"] == owner_id

    tasks = temp_db.get_items(owner_id, filters={"type": "task"}, limit=20)
    notes = temp_db.get_items(owner_id, filters={"type": "note"}, limit=20)
    ledger = temp_db.get_items(owner_id, filters={"type": "ledger"}, limit=20)
    diaries = temp_db.get_items(owner_id, filters={"type": "diary"}, limit=20)
    events = temp_db.get_items(owner_id, filters={"type": "event"}, limit=20)
    settings = temp_db.get_user_settings(owner_id)

    assert len(tasks) >= 3
    assert len(notes) >= 2
    assert len(ledger) >= 5
    assert len(diaries) >= 2
    assert len(events) >= 2
    assert settings["settings_json"]["demo_mode"] is True
    assert settings["settings_json"]["reminder_enabled"] is False
    assert settings["settings_json"]["daily_briefing_enabled"] is False


def test_demo_creation_enforces_per_client_rate_limit(temp_db: Database) -> None:
    """同一客户端在滚动一小时窗口内不得超过配置的创建次数。"""

    now = datetime(2030, 1, 1, 12, 0, 0)
    for minute in range(PendoConfig.WEB_DEMO_REQUESTS_PER_HOUR):
        demo_space_module.create_demo_session(
            temp_db, now=now + timedelta(minutes=minute), client_key="test-client"
        )

    with pytest.raises(demo_space_module.DemoCapacityError, match="rate limit"):
        demo_space_module.create_demo_session(
            temp_db, now=now + timedelta(minutes=10), client_key="test-client"
        )


def test_demo_seed_failure_removes_partial_owner_and_does_not_consume_rate_limit(
    temp_db: Database,
) -> None:
    """模板写入失败时应回滚演示所有者，且失败请求不计入限流。"""

    # 让数据库在写入第一条样例条目时报错，模拟模板写入中途失败。
    reject_inserts(temp_db, "items", "seed failed")

    with pytest.raises(RuntimeError, match="导入记录"):
        demo_space_module.create_demo_session(
            temp_db,
            now        = datetime(2030, 1, 1, 12, 0),
            client_key = "failed-client",
        )

    conn      = temp_db.get_connection()
    remaining = conn.execute(
        "SELECT COUNT(*) FROM user_settings WHERE user_id LIKE ?",
        (f"{demo_space_module._DEMO_PREFIX}%",),
    )
    assert remaining.fetchone()[0] == 0
    assert demo_space_module._DEMO_REQUESTS == {}
    assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_purge_demo_owner_deletes_every_owner_scoped_table(temp_db: Database) -> None:
    """演示回收应覆盖业务、审计、导入和 Web 认证记录。"""

    owner_id      = "demo_web_cleanup01"
    regular_owner = "regular-owner"
    for owner in (owner_id, regular_owner):
        temp_db.update_user_settings(
            owner,
            {"settings_json": {"demo_mode": True, "marker": owner}},
        )
        temp_db.insert_item(
            {
                "id"        : f"{owner}-task",
                "owner_id"  : owner,
                "type"      : "task",
                "title"     : "清理验证",
                "status"    : "open",
                "priority"  : 3,
                "created_at": "2030-01-01T12:00:00",
                "updated_at": "2030-01-01T12:00:00",
            }
        )

    temp_db.register_login_code("a" * 64, owner_id, issued_at=1, expires_at=2)
    temp_db.register_web_session(
        "b" * 64,
        "demo-device",
        owner_id,
        "demo-csrf",
        created_at = 1,
        expires_at = 2,
        demo       = True,
    )
    temp_db.register_widget_token("demo-widget", owner_id, issued_at=1, expires_at=2)

    conn = temp_db.get_connection()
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

    demo_space_module.purge_demo_owner(temp_db, regular_owner)
    demo_space_module.ensure_demo_access(
        temp_db,
        regular_owner,
        now=datetime(2030, 1, 1, 12, 0),
    )
    assert temp_db.get_user_settings(regular_owner)["settings_json"]["marker"] == regular_owner

    demo_space_module.purge_demo_owner(temp_db, owner_id)

    owner_queries = (
        ("items", "owner_id"),
        ("event_collections", "owner_id"),
        ("scheduled_delivery_outbox", "owner_id"),
        ("user_settings", "user_id"),
        ("operation_logs", "user_id"),
        ("transfer_logs", "owner_id"),
        ("imported_bundles", "owner_id"),
        ("login_code_registry", "owner_id"),
        ("web_session_registry", "owner_id"),
        ("widget_token_registry", "owner_id"),
    )
    for table, column in owner_queries:
        count = conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE {column} = ?",
            (owner_id,),
        ).fetchone()[0]
        assert count == 0, table
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM reminder_logs WHERE item_id = ?",
            (f"{owner_id}-task",),
        ).fetchone()[0]
        == 0
    )
    assert (
        conn.execute(
            "SELECT COUNT(*) FROM items_fts WHERE id = ?",
            (f"{owner_id}-task",),
        ).fetchone()[0]
        == 0
    )


def test_ensure_demo_access_purges_expired_demo_owner(
    temp_db: Database,
    expired_demo_owner: str,
) -> None:
    """直接访问过期演示空间时应失败关闭，并同步删除其数据。"""

    with pytest.raises(AuthError, match="expired"):
        demo_space_module.ensure_demo_access(
            temp_db,
            expired_demo_owner,
            now=datetime(2026, 4, 8, 10, 0, 0),
        )

    assert temp_db.get_items(expired_demo_owner, filters={"type": "task"}, limit=10) == []
    assert (
        temp_db.get_user_settings(expired_demo_owner)["settings_json"].get("demo_mode") is not True
    )


def test_expired_demo_token_is_rejected_and_demo_data_is_purged(
    client: Any,
    temp_db: Database,
    expired_demo_owner: str,
) -> None:
    """带过期演示主体的浏览器会话也必须被依赖层拒绝并清理。"""

    session = create_web_session(expired_demo_owner, demo=True)
    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)

    res = client.get("/api/auth/session")

    assert res.status_code == 401
    assert "expired" in res.json()["message"]
    assert temp_db.get_items(expired_demo_owner, filters={"type": "task"}, limit=10) == []
    assert (
        temp_db.get_user_settings(expired_demo_owner)["settings_json"].get("demo_mode") is not True
    )
