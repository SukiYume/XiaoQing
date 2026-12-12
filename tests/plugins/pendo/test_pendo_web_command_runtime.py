"""Pendo Web 命令、搜索导入和数据展示边界。"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import pytest

from core.sdk.plugin_base import segments
from plugins.pendo.utils import db_ops
from plugins.pendo.web import auth, deps
from plugins.pendo.web import server as pendo_web_server
from plugins.pendo.web import server as web_server
from tests.helpers.app_test_support import app_with_plugin_commands
from tests.helpers.assertions import message_parts
from tests.helpers.pendo_test_support import insert_item, pendo_context


async def test_web_start_and_stop_require_bot_admin_dispatch(temp_app_root):
    async def web_command(request, context):
        return segments(request.args)

    app = app_with_plugin_commands(temp_app_root, "pendo", web_command)
    try:
        for action in ("start", "stop"):
            for user, expected in [(42, "权限不足"), (12345, "web " + action)]:
                result = await app.dispatcher.run_command_text(
                    "/pendo web " + action, user_id=user, group_id=None, request_id="web-admin"
                )
                assert result[0]["data"]["text"] == expected
    finally:
        await app.scheduler.shutdown_async()


async def test_private_code_opens_only_its_owners_browser_session(client, db):
    from plugins.pendo.handlers.web import WebHandler

    sent = []

    async def deliver(action):
        sent.append(action)
        return True

    result = await WebHandler(db=db).handle(
        "qq:1001", "token", context=pendo_context(send_action=deliver)
    )
    (action,) = sent
    code = message_parts(action)[0]["data"]["text"]
    assert result["status"] == "success" and code not in result["message"]
    assert (action.kind, action.target.kind) == (
        "send_message",
        "private",
    ) and action.target.user_id == "1001"
    exchange = client.post("/api/auth/exchange", json={"code": code})
    assert exchange.status_code == 200
    assert client.get("/api/auth/session").json()["data"]["owner_id"] == "qq:1001"
    assert client.post("/api/auth/exchange", json={"code": code}).status_code == 401


async def test_widget_command_credential_is_private_read_only_and_revocable(client, db):
    from plugins.pendo.handlers.web import WebHandler

    sent = []

    async def deliver(action):
        sent.append(action)
        return True

    handler = WebHandler(db=db)
    result = await handler.handle(
        "qq:1001", "widget-token", context=pendo_context(send_action=deliver)
    )
    token = message_parts(sent[0])[0]["data"]["text"].splitlines()[1]
    assert sent[0].target.user_id == "1001" and token not in result["message"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/widget/summary", headers=headers).status_code == 200
    assert client.get("/api/items", headers=headers).status_code == 403
    assert (
        client.post(
            "/api/items", headers=headers, json={"type": "note", "title": "修改"}
        ).status_code
        == 403
    )
    await handler.handle("1002", "widget-revoke", context=pendo_context())
    assert client.get("/api/widget/summary", headers=headers).status_code == 200
    await handler.handle("qq:1001", "widget-revoke", context=pendo_context())
    assert client.get("/api/widget/summary", headers=headers).status_code == 401


async def test_core_link_merge_and_web_principal(client, db, temp_app_root, monkeypatch):
    import asyncio
    import time
    from dataclasses import replace
    from functools import partial

    from core.app import XiaoQingApp
    from plugins.pendo.handlers.web import WebHandler
    from plugins.pendo.services.db_auth import migrate_database
    from plugins.pendo.web import deps

    app      = XiaoQingApp(temp_app_root)
    identity = app.identity_service
    identity.load_admins({"admin_user_ids": ["qq:123"]})
    registry = identity.registry
    link = partial(registry.command, hooks={"pendo": partial(migrate_database, db=db)}, loop=None)
    alias   = "telegram:123"
    primary = "qq:123"
    person  = app.plugin_context._build_plugin_capabilities(
        "pendo", identity.issue(kind="lifecycle"), declared_capabilities=frozenset({"web_person"})
    ).web_person
    monkeypatch.setattr(deps, "_web_person", person)

    async def check_admin(capabilities):
        return capabilities.is_bot_admin

    sent = []

    async def deliver(action):
        sent.append(action)
        return True

    async def login():
        context = pendo_context(
            current_user_id="123", current_channel_id="telegram", send_action=deliver
        )
        await WebHandler(db).handle(identity.resolve(alias), "token", context=context)
        assert sent[-1].channel_id == "telegram" and sent[-1].target.user_id == "123"
        code = message_parts(sent[-1])[0]["data"]["text"]
        response = client.post("/api/auth/exchange", json={"code": code})
        assert response.status_code == 200
        # Web 线程转回 Bot 事件循环，此处释放测试循环供主体签发执行。
        overview = await asyncio.to_thread(client.get, "/api/xiaoqing")
        assert overview.status_code == 200, overview.text

    try:
        assert not await person.run(("telegram", "123"), check_admin)
        await login()
        insert_item(db, alias, "note", "old", id="alias-note")
        with db.transaction(immediate=True) as conn:
            for owner in (primary, alias):
                conn.execute(
                    "INSERT INTO user_settings(user_id, timezone) VALUES (?,?)",
                    (owner, "UTC" if owner == primary else "Asia/Shanghai"),
                )
                conn.execute("INSERT INTO imported_bundles VALUES (?, 'same', 'now')", (owner,))
                conn.execute(
                    "INSERT INTO scheduled_delivery_outbox(task_name, owner_id, period_key, delivery_key, created_at, updated_at) VALUES ('digest',?,'today',?,'now','now')",
                    (owner, owner),
                )
        _, code = link(primary, "link", "code")
        with registry.transaction() as conn:
            digest, expires = conn.execute(
                "SELECT code_digest, expires_at FROM link_code_registry"
            ).fetchone()
            assert code != digest and len(digest) == 64 and 590 <= expires - time.time() <= 600
        with pytest.raises(ValueError, match="独立副账号"):
            link(primary, "link", code)
        with pytest.raises(ValueError, match="pendo"):
            link(alias, "link", code)
        link(alias, "link", code + " --merge")
        assert client.get("/api/auth/session").status_code == 401
        assert alias in link(primary, "link", "status")[0]
        assert identity.resolve(alias) == primary and await person.run(alias, check_admin)
        ticket = identity.issue_user_principal(
            {}, user_id="123", group_id=None, is_private=True, channel_id="telegram"
        )
        assert ticket.is_bot_admin and identity.owns(ticket) and not identity.owns(replace(ticket))
        await login()
        conn = db.get_connection()
        assert (
            conn.execute("SELECT owner_id FROM items WHERE id='alias-note'").fetchone()[0]
            == primary
        )
        assert [tuple(r) for r in conn.execute("SELECT user_id, timezone FROM user_settings")] == [
            (primary, "UTC")
        ]
        for table in ("imported_bundles", "scheduled_delivery_outbox"):
            assert [r[0] for r in conn.execute(f"SELECT owner_id FROM {table}")] == [primary]
        with pytest.raises(ValueError):
            link(alias, "link", "")
        with pytest.raises(ValueError):
            link("bridge:other", "link", code)
        _, other_code = link("bridge:other", "link", "")
        with pytest.raises(ValueError):
            link(primary, "link", other_code)
        with registry.transaction() as registry_db:
            registry_db.execute("UPDATE link_code_registry SET expires_at=0")
        with pytest.raises(ValueError):
            link("telegram:another", "link", other_code)
        link(alias, "unlink", "")
        assert not identity.owns(ticket) and not await person.run(alias, check_admin)
        assert identity.resolve(alias) == alias
        assert (
            conn.execute("SELECT owner_id FROM items WHERE id='alias-note'").fetchone()[0]
            == primary
        )
    finally:
        await app.scheduler.shutdown_async()


class _FakeThread:
    def __init__(self, *, stop_on_join: bool) -> None:
        self.alive        = True
        self.stop_on_join = stop_on_join

    def is_alive(self) -> bool:
        return self.alive

    def join(self, timeout: float) -> None:
        del timeout
        if self.stop_on_join:
            self.alive = False


class _NeverStartedServer:
    """替身 uvicorn.Server：不监听端口，``run`` 一直阻塞到被要求退出，且永远不报告已启动。"""

    def __init__(self, _config: object) -> None:
        self.started     = False
        self.should_exit = False
        self.force_exit  = False
        self.running     = threading.Event()
        self.finished    = threading.Event()

    def run(self) -> None:
        self.running.set()
        while not self.should_exit:
            time.sleep(0.001)
        self.finished.set()


def test_start_timeout_stops_thread_before_clearing_owned_state(monkeypatch, db):
    servers: list[_NeverStartedServer] = []

    def make_server(config: object) -> _NeverStartedServer:
        servers.append(_NeverStartedServer(config))
        return servers[0]

    # uvicorn 是第三方边界：用不监听端口的服务器替身，其余（应用、线程、状态锁）走真实代码。
    monkeypatch.setattr(web_server.uvicorn, "Server", make_server)
    for name in ("_server", "_thread", "_last_error"):
        monkeypatch.setattr(web_server, name, None)
    # create_app 会绑定数据库依赖，结束后把这些模块级引用还原。
    monkeypatch.setattr(deps, "_db_instance", None)
    monkeypatch.setattr(db_ops, "_db_singleton", None)
    monkeypatch.setattr(auth, "_AUTH_DATABASE", None)

    assert web_server.start(db) is False

    server = servers[0]
    assert server.running.is_set()
    assert server.should_exit is True
    assert server.finished.is_set()
    assert not web_server.is_managed_running()


def test_stop_keeps_owned_state_when_thread_cannot_be_reaped(monkeypatch):
    fake_server = SimpleNamespace(started=True, should_exit=False, force_exit=False)
    fake_thread = _FakeThread(stop_on_join=False)
    monkeypatch.setattr(web_server, "_server", fake_server)
    monkeypatch.setattr(web_server, "_thread", fake_thread)

    assert web_server.stop(timeout=0.01) is False
    assert fake_server.should_exit is True
    assert fake_server.force_exit is True
    assert web_server.is_managed_running()


def test_get_url_brackets_ipv6_loopback():
    web_server.PendoConfig.configure({"web_host": "::1", "web_port": 8765})

    assert web_server.get_url() == "http://[::1]:8765"


def test_static_images_and_fonts_carry_their_media_types(client):
    """登录页的夜景图和像素字体带着正确的类型送出，不依赖解释器自带的类型表认不认识它们。"""

    assert client.get("/assets/diary-desk.webp").headers["content-type"] == "image/webp"
    assert client.get("/assets/fusion-pixel.woff2").headers["content-type"] == "font/woff2"


CANARY = "SECRET_CANARY"


def test_pendo_web_start_error_never_stores_raw_exception_text():
    detail = pendo_web_server._format_start_error(
        "127.0.0.1", 8765, RuntimeError(f"C:\\private\\{CANARY}.txt")
    )

    assert "RuntimeError" in detail
    assert CANARY not in detail
    assert "C:\\private" not in detail
