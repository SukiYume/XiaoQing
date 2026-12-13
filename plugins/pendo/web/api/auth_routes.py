"""提供短期登录码交换、浏览器会话和公共演示认证路由。"""

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from ...config import PendoConfig
from ...services.db import Database
from ..auth import (
    AuthError,
    WebSession,
    consume_login_code,
    create_web_session,
    revoke_web_session,
)
from ..deps import SESSION_COOKIE_NAME, data_owner, get_current_session, get_current_user, get_db
from ..services.demo_space import DemoCapacityError, create_demo_session, purge_demo_owner

router = APIRouter()


# 当前 Pydantic 运行依赖没有向 Mypy 暴露基类类型，模型字段仍由请求验证覆盖。
class LoginExchangeRequest(BaseModel):  # type: ignore[misc]
    """浏览器提交的一次性登录码请求。"""

    code: str


def _session_payload(session: WebSession) -> dict[str, object]:
    """序列化会话启动所需的非秘密字段。"""

    return {"owner_id": data_owner(session.owner_id), "csrf_token": session.csrf_token}


def _cookie_attributes() -> dict[str, Any]:
    """会话 Cookie 的写入与删除共用的属性；删除必须带同样的属性才能命中同一个 Cookie。"""

    return {
        "httponly": True,
        "secure"  : PendoConfig.runtime().web_session_cookie_secure,
        "samesite": "strict",
        "path"    : "/",
    }


def _create_cookie_session(
    response: Response, db: Database, owner_id: str, *, expires_seconds: int, demo: bool = False
) -> WebSession:
    """建立服务端会话，并写入与它同寿命、脚本不可读的 Cookie。"""

    session = create_web_session(owner_id, expires_seconds=expires_seconds, demo=demo, db=db)
    response.set_cookie(
        key     = SESSION_COOKIE_NAME,
        value   = session.session_id,
        max_age = max(1, int(session.expires_at - time.time())),
        **_cookie_attributes(),
    )
    return session


@router.post("/auth/exchange")
def exchange_login_code(
    body: LoginExchangeRequest, response: Response, db: Database = Depends(get_db)
) -> dict[str, object]:
    """原子消费私聊登录码，并交换为服务端浏览器会话。"""

    try:
        with db.transaction(immediate=True):
            owner_id = consume_login_code(body.code, db=db)
            session = _create_cookie_session(
                response, db, owner_id, expires_seconds=PendoConfig.WEB_SESSION_EXPIRE_SECONDS
            )
    except AuthError as exc:
        raise HTTPException(status_code=401, detail=exc.message) from exc
    return {"ok": True, "data": _session_payload(session), "message": ""}


@router.post("/auth/demo")
def create_demo_auth(
    request: Request, response: Response, db: Database = Depends(get_db)
) -> dict[str, object]:
    """在演示容量允许时创建临时数据空间及不超期的浏览器会话。"""

    if not PendoConfig.runtime().web_demo_enabled:
        raise HTTPException(status_code=404, detail="Demo mode is disabled")
    client = request.client.host if request.client else "unknown"
    try:
        owner_id = create_demo_session(db=db, client_key=client)
    except DemoCapacityError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    try:
        session = _create_cookie_session(
            response,
            db,
            owner_id,
            expires_seconds=min(
                PendoConfig.WEB_SESSION_EXPIRE_SECONDS, PendoConfig.WEB_DEMO_EXPIRE_HOURS * 60 * 60
            ),
            demo=True,
        )
    except Exception:
        purge_demo_owner(db, owner_id)
        raise
    return {"ok": True, "data": _session_payload(session), "message": ""}


@router.get("/auth/session")
def get_auth_session(session: WebSession = Depends(get_current_session)) -> dict[str, object]:
    """返回应用启动所需的当前浏览器会话元数据。"""

    return {"ok": True, "data": _session_payload(session), "message": ""}


@router.post("/auth/logout")
def logout(
    response: Response,
    session: WebSession = Depends(get_current_session),
    _owner_id: str      = Depends(get_current_user),
    db: Database        = Depends(get_db),
) -> dict[str, object]:
    """撤销当前服务端会话，并使用相同属性删除浏览器 Cookie。"""

    revoke_web_session(session.session_id, db=db)
    response.delete_cookie(key=SESSION_COOKIE_NAME, **_cookie_attributes())
    return {"ok": True, "data": {}, "message": ""}
