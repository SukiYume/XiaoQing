"""Pendo Web 路由测试共用的客户端：只挂指定路由，认证固定为给定所有者。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from plugins.pendo.services.db import Database
from plugins.pendo.web.deps import get_current_session, get_current_user, get_db


@contextmanager
def api_client(
    db: Database, owner_id: str, *routers: APIRouter, session: Any = None
) -> Iterator[TestClient]:
    """跳过登录，让请求以 ``owner_id`` 的身份访问 ``routers``；需要会话对象时传 ``session``。"""

    app = FastAPI()
    for router in routers:
        app.include_router(router)
    app.dependency_overrides[get_current_user] = lambda: owner_id
    app.dependency_overrides[get_db]           = lambda: db
    if session is not None:
        app.dependency_overrides[get_current_session] = lambda: session
    with TestClient(app) as client:
        yield client
