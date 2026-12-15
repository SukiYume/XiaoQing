"""网页服务：登录、两类站点、以登录的人的身份办事，以及启动和停止。"""

from __future__ import annotations

import functools
import json
import socket

import pytest
from aiohttp import ClientConnectorError, ClientSession
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from core.app import XiaoQingApp
from core.app.config import normalize_config
from core.runtime.models import PluginManifest
from core.sdk.interfaces import PluginPrincipal
from core.sdk.web import web_visitor
from core.shared.exceptions import ConfigLoadError
from tests.helpers.app_test_support import configured_app, load_test_plugin, log_in, web_host

SITE = """
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route


def create(context):
    async def name(request):
        return JSONResponse(context.plugin_name)

    return Starlette(routes=[Route("/name", name)])
"""


@pytest.fixture
async def app(temp_app_root):
    running = XiaoQingApp(temp_app_root)
    yield running
    await running.stop()


def test_login_code_works_once_and_the_session_survives_a_restart(tmp_path):
    host = web_host(tmp_path, secure_cookie=True)
    code = host.logins.issue_code("qq:1")
    with TestClient(host.login_app(), base_url="https://testserver") as client:
        assert client.get("/session").status_code == 401
        assert client.post("/session", data={"code": code}).status_code == 415
        assert client.post("/session", json=["code"]).status_code == 401
        login = client.post("/session", json={"code": code})
        cookie = login.headers["set-cookie"].lower()
        assert all(part in cookie for part in ("httponly", "samesite=strict", "secure"))
        assert login.headers["content-security-policy"] and code not in login.text
        assert client.post("/session", json={"code": code}).status_code == 401
        saved = login.cookies["xiaoqing_session"]
        assert saved.encode() not in (tmp_path / "identity.sqlite3").read_bytes()

    with TestClient(web_host(tmp_path).login_app(), cookies={"xiaoqing_session": saved}) as client:
        session = client.get("/session").json()["data"]
        assert session["owner_id"] == "qq:1"
        assert client.delete("/session").status_code == 403
        headers = {"X-CSRF-Token": session["csrf_token"]}
        assert client.delete("/session", headers=headers).status_code == 200
    with TestClient(web_host(tmp_path).login_app(), cookies={"xiaoqing_session": saved}) as client:
        assert client.get("/session").status_code == 401


def test_each_site_gets_the_visitor_and_writes_need_the_token(tmp_path):
    host = web_host(tmp_path)

    def site(name):
        async def answer(request):
            visitor = web_visitor(request)
            return JSONResponse([name, visitor and visitor.account])

        return Starlette(routes=[Route("/", answer, methods=["GET", "POST"])])

    host.mount("/", "one", "第一个", "", site("one"))
    host.mount("/two", "two", "第二个", "第二个站点", site("two"))
    with TestClient(host.login_app()) as client:
        assert client.get("/").json() == ["one", None]
        headers = log_in(client, host, "tg:2")
        assert client.get("/two/").json() == ["two", "tg:2"]
        assert client.get("/two", follow_redirects=False).headers["location"] == "two/"
        assert client.post("/").status_code == 403
        assert client.post("/", headers=headers).json() == ["one", "tg:2"]
        assert client.get("/session").json()["data"]["sites"] == [
            {"path": "", "title": "第一个", "hint": ""},
            {"path": "two/", "title": "第二个", "hint": "第二个站点"},
        ]
        font = client.get("/shared/fusion-pixel.woff2")
        assert font.headers["content-type"] == "font/woff2"
        styles = client.get("/shared/theme.css")
        assert styles.headers["cache-control"] == "no-cache"
        known = {"If-None-Match": styles.headers["etag"]}
        assert client.get("/shared/theme.css", headers=known).status_code == 304


async def test_a_visitor_acts_as_the_linked_account_with_present_rights(app):
    await load_test_plugin(app, "pages", SITE, web={"app": "create", "path": "/", "title": "页"})
    identity = app.identity_service

    def log_in_as(account):
        return app.web.logins.log_in(app.web.logins.issue_code(account))

    async def look(context):
        return context.principal.person_id, context.capabilities.is_bot_admin

    admin, member = log_in_as("qq:12345"), log_in_as("tg:2")
    assert await app.web.visitor("pages", member).run(look) == ("tg:2", False)
    assert await app.web.visitor("pages", admin).run(look) == ("qq:12345", True)
    identity.load_admins({"admin_user_ids": []})
    assert await app.web.visitor("pages", admin).run(look) == ("qq:12345", False)

    link = functools.partial(
        identity.registry.command, hooks={"web_login": app.web.logins.drop_alias}, loop=None
    )
    _, code = link("qq:12345", "link", "")
    link("tg:2", "link", code)
    assert app.web.visitor("pages", member) is None, "绑定时，副账号以前的登录作废"
    member = log_in_as("tg:2")
    assert await app.web.visitor("pages", member).run(look) == ("qq:12345", False)
    link("tg:2", "unlink", "")
    assert app.web.visitor("pages", member).owner == "tg:2"


async def test_login_codes_go_only_to_people_core_has_identified(tmp_path):
    host   = web_host(tmp_path)
    person = {"user_id": "2", "is_private": True, "channel_id": "tg"}
    with pytest.raises(PermissionError):
        await host.access("/", PluginPrincipal(kind="user", **person)).issue_login_code()
    issued = host.app.identity_service.issue_user_principal({}, group_id=None, **person)
    code = await host.access("/", issued).issue_login_code()
    assert host.logins.account(host.logins.log_in(code)) == "tg:2"


async def test_sites_listen_while_the_bot_runs_and_a_busy_port_stops_nothing_else(
    temp_app_root, unused_tcp_port_factory
):
    login, public = unused_tcp_port_factory(), unused_tcp_port_factory()
    app = configured_app(
        temp_app_root,
        web     = {"enabled": True, "host": "127.0.0.1", "port": login, "secure_cookie": False},
        plugins = {"station": {"web_port": public}},
    )
    await load_test_plugin(app, "pages", SITE, web={"app": "create", "path": "/", "title": "页"})
    await load_test_plugin(
        app,
        "broken",
        "def create(context):\n    raise RuntimeError\n",
        web={"app": "create", "path": "/broken", "title": "坏"},
    )
    await load_test_plugin(app, "station", SITE, web={"app": "create", "port": 12002})

    async with ClientSession() as client:
        with socket.create_server(("127.0.0.1", login)):
            await app.web.start()
            async with client.get(f"http://127.0.0.1:{public}/name") as response:
                assert await response.json() == "station"
            assert not app.web.access("/", PluginPrincipal(kind="lifecycle")).running
            await app.web.stop()
        await app.web.start()
        assert app.web.access("/", PluginPrincipal(kind="lifecycle")).running
        async with client.get(f"http://127.0.0.1:{login}/name") as response:
            assert await response.json() == "pages"
        async with client.get(f"http://127.0.0.1:{login}/broken/") as response:
            assert response.status == 404
        await app.web.stop()
        for port in (login, public):
            with pytest.raises(ClientConnectorError):
                await client.get(f"http://127.0.0.1:{port}/name")


async def test_a_public_site_uses_the_manifest_port_without_any_plugin_settings(
    temp_app_root, unused_tcp_port
):
    path   = temp_app_root / "config/config.json"
    config = json.loads(path.read_text("utf-8"))
    config.pop("plugins", None)
    path.write_text(json.dumps({**config, "web": {"enabled": True}}), "utf-8")
    app = XiaoQingApp(temp_app_root)
    await load_test_plugin(app, "station", SITE, web={"app": "create", "port": unused_tcp_port})
    await app.web.start()
    async with (
        ClientSession() as client,
        client.get(f"http://127.0.0.1:{unused_tcp_port}/name") as response,
    ):
        assert await response.json() == "station"
    await app.web.stop()


def test_exposed_login_needs_a_secure_cookie():
    normalize_config({"web": {"host": "0.0.0.0", "secure_cookie": True}})
    with pytest.raises(ConfigLoadError, match="secure_cookie"):
        normalize_config({"web": {"host": "0.0.0.0"}})


@pytest.mark.parametrize(
    "web",
    [
        {"app": "create"},
        {"app": "create", "path": "/x"},
        {"app": "create", "path": "/session", "title": "x"},
        {"app": "create", "path": "/a/b", "title": "x"},
        {"app": "create", "path": "/x", "title": "x", "port": 1},
        {"app": "_create", "port": 1},
    ],
)
def test_manifest_accepts_only_a_login_site_or_a_public_port(web):
    with pytest.raises(ValidationError):
        PluginManifest(name="pages", web=web)
