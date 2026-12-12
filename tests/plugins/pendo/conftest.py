"""Pendo 测试数据库、Web 客户端与连接生命周期门禁。"""

from __future__ import annotations

import functools
import threading
from pathlib import Path

import pytest

from core.sdk.interfaces import PluginPrincipal
from tests.helpers.pendo_test_support import (
    insert_item,
    managed_pendo_database,
    reset_pendo_runtime_config,
)
from tests.helpers.pendo_web_transfer_test_support import auth_headers as auth_headers


@pytest.fixture(autouse=True)
def isolate_pendo_runtime_settings():
    """每个用例使用独立配置代际，关闭时复位 Cookie 与 Web 设置。"""

    reset_pendo_runtime_config()
    try:
        yield
    finally:
        reset_pendo_runtime_config()


@pytest.fixture(name="db")
def pendo_db(tmp_path: Path):
    """为只需要基础数据库的测试提供统一 fixture。"""

    with managed_pendo_database(tmp_path) as database:
        yield database


@pytest.fixture
def currency_db(db):
    """为看板、统计与小组件提供独立的人民币和美元账目。"""

    for currency, amount in [("CNY", 100), ("USD", 200)]:
        insert_item(
            db,
            "owner",
            "ledger",
            currency,
            id               = currency,
            currency         = currency,
            amount           = amount,
            amount_cents     = amount * 100,
            transaction_type = "expense",
            ledger_category  = "餐饮",
            ledger_date      = "2026-03-01",
        )
    return db


@functools.lru_cache(maxsize=1)
def _pendo_web_test_dependencies():
    """只解析一次 Web 依赖，避免模块隔离测试污染后续 fixture。"""

    from fastapi.testclient import TestClient

    from plugins.pendo.web.server import create_app

    return TestClient, create_app


@pytest.fixture
def client(db):
    """创建并关闭 Pendo FastAPI 测试客户端。"""

    from plugins.pendo.utils import db_ops
    from plugins.pendo.web import auth, deps

    try:
        test_client_class, create_app = _pendo_web_test_dependencies()
    except ModuleNotFoundError as exc:
        if exc.name not in {"fastapi", "httpx"}:
            raise
        pytest.skip(f"{exc.name} is not installed in this environment")
    except RuntimeError as exc:
        if "requires the httpx package" not in str(exc):
            raise
        pytest.skip("httpx is not installed in this environment")

    previous_singleton = db_ops._db_singleton
    previous_web_db    = deps._db_instance
    with auth._AUTH_LOCK:
        previous_auth_db = auth._AUTH_DATABASE
    try:
        with test_client_class(create_app(db)) as test_client:
            yield test_client
    finally:
        db_ops.set_database_singleton(previous_singleton)
        deps._db_instance = previous_web_db
        with auth._AUTH_LOCK:
            auth._AUTH_DATABASE = previous_auth_db


@pytest.fixture(autouse=True)
def pendo_database_leak_guard(monkeypatch):
    """检查每个测试实际打开的连接，报告遗留的数据库与线程并释放句柄。"""

    from plugins.pendo.services.db import Database

    databases     = {}
    lock          = threading.Lock()
    original_init = Database.__init__

    @functools.wraps(original_init)
    def tracked_init(database, db_path, *args, **kwargs):
        try:
            original_init(database, db_path, *args, **kwargs)
        finally:
            with lock:
                databases[id(database)] = (database, db_path)

    monkeypatch.setattr(Database, "__init__", tracked_init)
    yield
    with lock:
        records = list(databases.values())
    problems = []
    for database, path in records:
        try:
            with database._lock:
                threads = sorted(
                    thread_id for thread_id, _connection in database._all_connections.values()
                )
            if not threads:
                continue
            problems.append(f"{path}: {len(threads)} unclosed connections in threads {threads}")
        except Exception as exc:
            problems.append(f"{path}: connection inspection failed: {exc!r}")
        try:
            database.cleanup()
        except BaseException as exc:
            problems.append(f"{path}: database cleanup failed: {exc!r}")

    if problems:
        pytest.fail("\n".join(problems), pytrace=False)


@pytest.fixture
def pendo_chat(db, tmp_path):
    from unittest.mock import AsyncMock

    from core.sdk.message import PluginRequest
    from core.sdk.session import SessionManager
    from plugins.pendo import main as pendo
    from tests.helpers.assertions import text_segments_text
    from tests.helpers.pendo_test_support import pendo_service_context

    sessions = SessionManager()
    with pendo_service_context(db, tmp_path, session_manager=sessions) as context:
        context.send_action = AsyncMock(return_value=True)

        async def send(text, *, owner=1001, followup=False):
            context.principal = PluginPrincipal(kind="user", user_id=owner, is_private=True)
            event                  = {"user_id": owner, "message_type": "private"}
            context.create_session = functools.partial(sessions.create, owner, None, "pendo")
            context.end_session    = functools.partial(sessions.delete, owner, None)
            if followup:

                async def deliver(session):
                    request = PluginRequest(event=event, text=text, active_session=session)
                    return await pendo.handle_session(request, context)

                result = await sessions.update(owner, None, deliver)
                assert result is not None
            else:
                request = PluginRequest(event=event, command="pendo", args=text)
                result = await pendo.handle(request, context)
            return text_segments_text(result)

        yield send, context
