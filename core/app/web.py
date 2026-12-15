"""网页服务。需要登录的站点共用一个端口和一套登录，公开站点各用自己的端口。

站点由插件在 ``plugin.json`` 的 ``web`` 里声明。两类站点分开端口，部署时才能放到不同的域名下。
"""

from __future__ import annotations

import asyncio
import functools
import logging
import socket
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, cast

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import BaseRoute, Mount, Route
from starlette.types import ASGIApp, Receive, Scope, Send

from core.runtime.plugin_execution import invoke_loaded_plugin
from core.runtime.web_login import LOGIN_SECONDS, WebLogins
from core.sdk.address import channel_context, format_owner_id, parse_owner_id, peer_text
from core.sdk.capabilities import require_permission
from core.sdk.interfaces import PluginPrincipal, plugin_namespace
from core.sdk.web import (
    SHARED_ASSETS,
    SITE_HEADERS,
    ResponseHeaders,
    WebAccess,
    WebVisitor,
    csrf_accepted,
    csrf_token,
    public_site,
)
from core.shared.log import LogEvent, log_scope, new_request_id

if TYPE_CHECKING:
    from core.app import XiaoQingApp

logger = logging.getLogger(__name__)

SESSION_COOKIE = "xiaoqing_session"
_LOGIN_SITES   = "login"
_STOP_SECONDS  = 5
# 登录站点在同一个来源下，任何一页都只能运行自己的脚本；只有同一来源的页面能把它嵌进框架里。
_LOGIN_HEADERS = {
    **SITE_HEADERS,
    "Content-Security-Policy": (
        "default-src 'self'; base-uri 'self'; object-src 'none'; frame-ancestors 'self'; "
        "form-action 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; connect-src 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy"       : "no-referrer",
}


class _Server(uvicorn.Server):
    """和机器人共用事件循环，退出信号仍由主程序处理。"""

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        yield


class _LoginSite:
    """一个登录站点的入口：认出登录的人，核对写请求的令牌，再交给插件的站点。"""

    def __init__(self, host: WebHost, plugin: str, title: str, hint: str, site: ASGIApp) -> None:
        self.host, self.plugin, self.title, self.hint, self.site = host, plugin, title, hint, site

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope)
        visitor = self.host.visitor(self.plugin, request.cookies.get(SESSION_COOKIE, ""))
        if visitor and not csrf_accepted(request, visitor.csrf_token):
            await _refuse(403, "请求缺少有效的 CSRF 令牌，请刷新页面")(scope, receive, send)
            return
        scope.setdefault("state", {})["visitor"] = visitor
        await self.site(scope, receive, send)


class WebHost:
    def __init__(self, app: XiaoQingApp) -> None:
        self.app = app
        self.logins = WebLogins(app.identity_service.registry)
        self._login_sites: dict[str, _LoginSite] = {}  # 位置 -> 站点
        self._servers: dict[str, tuple[uvicorn.Server, asyncio.Task[None]]] = {}

    @property
    def settings(self) -> Any:
        return self.app.config["web"]

    @property
    def url(self) -> str:
        host = self.settings["host"]
        return f"http://{f'[{host}]' if ':' in host else host}:{self.settings['port']}"

    @property
    def cookie(self) -> dict[str, Any]:
        return {"httponly": True, "secure": self.settings["secure_cookie"], "samesite": "strict"}

    async def start(self) -> None:
        """挂上已加载插件的站点。某个站点建不起来或端口被占用时记下来，机器人照常运行。"""

        if not self.settings["enabled"]:
            return
        manager     = self.app.plugin_manager
        public_port = self.settings["port"]
        for loaded in manager.loaded_plugins():
            web, name = loaded.definition.web, loaded.definition.name
            if web is None:
                continue
            if web.path in self._login_sites:
                logger.error(LogEvent("web.path_taken", plugin=name))
                continue
            try:
                site = getattr(loaded.module, web.app)(manager.build_context(name))
            except Exception as exc:
                logger.exception(LogEvent("web.site_failed", plugin=name, error=exc))
                continue
            if web.path is not None:
                self.mount(web.path, name, web.title, web.hint, site)
            else:
                # 公开站点默认依次用登录端口之后的端口，plugins.<插件>.web_port 可以指定
                public_port += 1
                settings = plugin_namespace(self.app.config, name)
                self._listen(name, public_site(site), settings.get("web_port", public_port))
        if self._login_sites:
            self._listen(_LOGIN_SITES, self.login_app(), self.settings["port"])

    async def stop(self) -> None:
        servers, self._servers, self._login_sites = self._servers, {}, {}
        for server, _task in servers.values():
            server.should_exit = True
        await asyncio.gather(*(task for _server, task in servers.values()))

    def _listen(self, name: str, site: ASGIApp, port: int) -> None:
        host   = self.settings["host"]
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            listener = socket.create_server((host, port), family=family)
        except (OSError, OverflowError, TypeError) as exc:
            logger.error(LogEvent("web.start_failed", component=name, port=port, error=exc))
            return
        server = _Server(
            uvicorn.Config(
                site,
                lifespan                  = "off",
                log_config                = None,
                log_level                 = "warning",
                access_log                = False,
                timeout_graceful_shutdown = _STOP_SECONDS,
            )
        )
        self._servers[name] = (server, asyncio.create_task(server.serve([listener])))
        logger.info(LogEvent("web.started", component=name, port=port))

    # ──────────────────── 登录站点 ────────────────────

    def mount(self, path: str, plugin: str, title: str, hint: str, site: ASGIApp) -> None:
        self._login_sites[path] = _LoginSite(self, plugin, title, hint, site)

    def login_app(self) -> ASGIApp:
        routes: list[BaseRoute] = [
            Route("/session", self._session, methods=["GET", "POST", "DELETE"]),
            SHARED_ASSETS,
        ]
        for path, site in sorted(self._login_sites.items(), reverse=True):
            if path != "/":
                # 页面用相对地址，少了结尾的斜杠会指错；跳转也写相对地址，反向代理加的前缀才不会丢
                routes.append(Route(path, functools.partial(_add_slash, path)))
            routes.append(Mount(path, site))
        return ResponseHeaders(Starlette(routes=routes), _LOGIN_HEADERS)

    async def _session(self, request: Request) -> Response:
        """``GET`` 看登录的人和能去的站点，``POST`` 用登录码登录，``DELETE`` 退出。"""

        session = request.cookies.get(SESSION_COOKIE, "")
        if request.method == "POST":
            # 跨站表单发不出 JSON，别的网站不能替人登录
            if not request.headers.get("content-type", "").startswith("application/json"):
                return _refuse(415, "需要 JSON 请求")
            try:
                code = str((await request.json())["code"]).strip()
            except (KeyError, TypeError, ValueError):
                code = ""
            session = await asyncio.to_thread(self.logins.log_in, code) or ""
        account = self.logins.account(session)
        if account is None:
            return _refuse(401, "登录码无效或已过期，请重新获取")
        token = csrf_token(session)
        if request.method == "DELETE":
            if not csrf_accepted(request, token):
                return _refuse(403, "请求缺少有效的 CSRF 令牌，请刷新页面")
            await asyncio.to_thread(self.logins.log_out, session)
            response = JSONResponse({"ok": True, "data": {}})
            response.delete_cookie(SESSION_COOKIE, **self.cookie)
            return response
        data = {
            "owner_id"  : self.app.identity_service.resolve(account),
            "csrf_token": token,
            "sites"     : [
                {
                    "path" : path[1:] + "/" if path != "/" else "",
                    "title": site.title,
                    "hint" : site.hint,
                }
                for path, site in sorted(self._login_sites.items())
            ],
        }
        response = JSONResponse({"ok": True, "data": data})
        if request.method == "POST":
            response.set_cookie(SESSION_COOKIE, session, max_age=LOGIN_SECONDS, **self.cookie)
        return response

    def visitor(self, plugin: str, session: str) -> WebVisitor | None:
        account = self.logins.account(session)
        if account is None:
            return None
        return WebVisitor(
            account    = account,
            owner      = self.app.identity_service.resolve(account),
            csrf_token = csrf_token(session),
            _run       = functools.partial(self._run_as, plugin, account),
        )

    def access(self, path: str, principal: PluginPrincipal) -> WebAccess:
        """``capabilities.web``。登录码记的是 ``principal`` 现在用的账号。"""

        identity = self.app.identity_service

        async def issue_login_code() -> str:
            require_permission(lambda: principal.user_id is not None and identity.owns(principal))
            account = format_owner_id(principal.channel_id, cast(str, principal.user_id))
            return await asyncio.to_thread(self.logins.issue_code, account)

        return WebAccess(
            self.url + path,
            _LOGIN_SITES in self._servers,
            self.cookie,
            identity.resolve,
            issue_login_code,
        )

    async def _run_as(
        self, plugin: str, account: str, work: Callable[[Any], Awaitable[Any]]
    ) -> Any:
        """签发 ``account`` 此刻在私聊里的当面主体，管理员身份按现在的配置判断。"""

        request_id = new_request_id()
        channel, peer = parse_owner_id(account)
        with channel_context(channel), log_scope(request_id):
            principal = self.app.identity_service.issue_user_principal(
                {}, user_id=peer_text(peer), group_id=None, is_private=True
            )
            context = self.app.plugin_manager.build_context(
                plugin, principal.user_id, None, request_id, principal
            )
            loaded = self.app.plugin_manager.get(plugin)
            return await asyncio.shield(
                invoke_loaded_plugin(loaded, functools.partial(work, context))
            )


def _refuse(status: int, message: str) -> Response:
    return JSONResponse({"ok": False, "message": message}, status)


async def _add_slash(path: str, _request: Request) -> Response:
    return RedirectResponse(f"{path[1:]}/")
