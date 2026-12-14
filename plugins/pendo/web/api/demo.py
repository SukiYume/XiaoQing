"""公开的演示空间：创建临时数据、看当前这份、退出。"""

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from core.sdk.web import WebAccess, csrf_token

from ...config import PendoConfig
from ...services.db import Database
from ..deps import DEMO_COOKIE, get_access, get_current_user, get_db, get_demo_owner
from ..services.demo_space import DemoCapacityError, create_demo_session

router = APIRouter()


def _session(owner_id: str) -> dict[str, object]:
    """和 Core 的 ``/session`` 同样的形式，页面用同一段代码处理。"""

    return {"ok": True, "data": {"owner_id": owner_id, "csrf_token": csrf_token(owner_id)}}


@router.get("/demo")
def read_demo(owner_id: str = Depends(get_demo_owner)) -> dict[str, object]:
    return _session(owner_id)


@router.post("/demo")
def create_demo(
    request: Request,
    response: Response,
    db: Database      = Depends(get_db),
    access: WebAccess = Depends(get_access),
) -> dict[str, object]:
    """演示容量允许时创建一份临时数据，并让这个浏览器进去。"""

    if not request.app.state.demo_enabled:
        raise HTTPException(status_code=404, detail="Demo mode is disabled")
    client = request.client.host if request.client else "unknown"
    try:
        owner_id = create_demo_session(db=db, client_key=client)
    except DemoCapacityError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    response.set_cookie(
        DEMO_COOKIE, owner_id, max_age=PendoConfig.WEB_DEMO_EXPIRE_HOURS * 60 * 60, **access.cookie
    )
    return _session(owner_id)


@router.delete("/demo")
def leave_demo(
    response: Response,
    _owner_id: str    = Depends(get_current_user),
    access: WebAccess = Depends(get_access),
) -> dict[str, object]:
    response.delete_cookie(DEMO_COOKIE, **access.cookie)
    return {"ok": True, "data": {}}
