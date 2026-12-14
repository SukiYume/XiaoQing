"""网页接口的数据库和用户依赖。是谁只看 Core 的登录会话、演示空间的 Cookie 或 Widget 令牌，不看请求参数。"""

from __future__ import annotations

from typing import Annotated, Final

from fastapi import Header, HTTPException, Request

from core.sdk.web import WebAccess, csrf_accepted, csrf_token, web_visitor

from ..services.db import Database
from .auth import AuthError, verify_widget_token
from .services.demo_space import demo_available

DEMO_COOKIE: Final = "pendo_demo"


def get_db(request: Request) -> Database:
    """取得 ``server.create_app`` 给这个应用的数据库。"""

    db: Database = request.app.state.db
    return db


def get_access(request: Request) -> WebAccess:
    access: WebAccess = request.app.state.access
    return access


def get_current_user(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> str:
    """数据归谁：Widget 令牌的主人、登录的人，或者演示空间。登录的人的写请求由 Core 核对过。"""

    if authorization:
        return _widget_owner(request, authorization)
    visitor = web_visitor(request)
    if visitor is not None:
        return visitor.owner
    owner = get_demo_owner(request)
    if not csrf_accepted(request, csrf_token(owner)):
        raise HTTPException(status_code=403, detail="请求缺少有效的 CSRF 令牌，请刷新页面")
    return owner


def get_demo_owner(request: Request) -> str:
    """Cookie 里的演示空间编号是随机的，拿得出来的就是进去的那个浏览器。"""

    owner: str = request.cookies.get(DEMO_COOKIE, "")
    if not demo_available(get_db(request), owner):
        raise HTTPException(status_code=401, detail="请先登录")
    return owner


def get_account(request: Request) -> str:
    """登录时用的账号。日历订阅记在它名下，解绑后就读不到主账号的日程。"""

    get_current_user(request)
    visitor = web_visitor(request)
    if visitor is None:
        raise HTTPException(status_code=403, detail="演示空间没有这项功能")
    return visitor.account


def _widget_owner(request: Request, authorization: str) -> str:
    scheme, _, token = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not token.strip():
        raise HTTPException(status_code=401, detail="Invalid authorization header")
    try:
        owner = verify_widget_token(token.strip(), db=get_db(request))
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc
    if request.method != "GET" or not request.url.path.startswith("/api/widget/"):
        raise HTTPException(
            status_code = 403,
            detail      = "Widget token is limited to /api/widget/* read-only requests",
        )
    resolved: str = get_access(request).resolve_owner(owner)
    return resolved
