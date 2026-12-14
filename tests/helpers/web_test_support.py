"""经 Core 的登录入口访问插件站点，不启动机器人，也不占端口。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from starlette.testclient import TestClient

from core.app.web import WebHost
from core.runtime.identity import AppIdentityService, IdentityRegistry

SETTINGS = {"enabled": True, "host": "127.0.0.1", "port": 12001, "secure_cookie": False}


def web_host(root: Path, **settings: Any) -> WebHost:
    """登录会话和账号绑定存在 ``root`` 的网页服务。"""

    identity = AppIdentityService(IdentityRegistry(root / "identity.sqlite3", {}))
    return WebHost(SimpleNamespace(identity_service=identity, config={"web": SETTINGS | settings}))


def log_in(client: TestClient, host: WebHost, account: str) -> dict[str, str]:
    """让这个浏览器换成 ``account`` 登录，返回写请求要带的请求头。"""

    response = client.post("/session", json={"code": host.logins.issue_code(account)})
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": response.json()["data"]["csrf_token"]}
