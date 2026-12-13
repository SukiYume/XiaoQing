"""Pendo Web 的数据库、浏览器会话、CSRF、Widget 权限和登录的人在 Core 里的身份依赖。"""

from __future__ import annotations

import secrets
from typing import Annotated, Final

from fastapi import Header, HTTPException, Request

from core.sdk.capabilities import WebPersonService

from ..services.db import Database
from .auth import AuthError, WebSession, get_web_session, verify_widget_token

SESSION_COOKIE_NAME   : Final = "pendo_web_session"
CSRF_HEADER_NAME      : Final = "X-CSRF-Token"
_SAFE_METHODS         : Final = frozenset({"GET", "HEAD", "OPTIONS"})
_REQUEST_SESSION_STATE: Final = "_pendo_web_session"

# 插件 ``init`` 绑定的 Core 能力：按网页上登录的人此刻在私聊里的身份调用别的插件（“小青”页用）。
_web_person: WebPersonService | None = None


def get_db(request: Request) -> Database:
    """取得 ``server.create_app`` 给这个应用的数据库。"""
    db: Database = request.app.state.db
    return db


def set_web_person(person: WebPersonService | None) -> None:
    """绑定这一代插件拿到的 ``capabilities.web_person``。"""
    global _web_person
    _web_person = person


def get_web_person() -> WebPersonService:
    """取得 Core 的 ``web_person`` 能力；插件还没绑定时返回 503。"""
    if _web_person is None:
        raise HTTPException(status_code=503, detail="XiaoQing services are not available")
    return _web_person


def data_owner(raw: str) -> str:
    return get_web_person().resolve(raw) if _web_person is not None else raw


def get_current_user(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> str:
    """认证 Widget Bearer 或浏览器 Cookie，并对写请求执行 CSRF 校验。"""
    try:
        if authorization:
            scheme, _, token = authorization.partition(" ")
            if scheme.casefold() != "bearer" or not token.strip():
                raise HTTPException(status_code=401, detail="Invalid authorization header")
            owner_id = verify_widget_token(token.strip(), db=get_db(request))
            if request.method != "GET" or not request.url.path.startswith("/api/widget/"):
                raise HTTPException(
                    status_code = 403,
                    detail      = "Widget token is limited to /api/widget/* read-only requests",
                )
            return data_owner(owner_id)

        session = get_current_session(request)
        if request.method not in _SAFE_METHODS:
            csrf = request.headers.get(CSRF_HEADER_NAME, "")
            if not csrf or not secrets.compare_digest(csrf, session.csrf_token):
                raise HTTPException(status_code=403, detail="Missing or invalid CSRF token")
        return session.owner_id if session.demo else data_owner(session.owner_id)
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc


def get_current_session(request: Request) -> WebSession:
    """只从 Cookie 读取浏览器会话，并确认 demo 工作区仍可访问。"""

    cached = getattr(request.state, _REQUEST_SESSION_STATE, None)
    if isinstance(cached, WebSession):
        return cached
    try:
        db = get_db(request)
        session = get_web_session(request.cookies.get(SESSION_COOKIE_NAME), db=db)
        if session.demo:
            from .services.demo_space import ensure_demo_access

            ensure_demo_access(db, session.owner_id)
        setattr(request.state, _REQUEST_SESSION_STATE, session)
        return session
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc
