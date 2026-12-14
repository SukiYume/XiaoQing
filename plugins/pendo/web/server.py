"""Pendo 的网页应用。监听端口、登录和安全响应头由 Core 负责。"""

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from core.sdk.web import WebAccess

from ..core.exceptions import AmbiguousIdentifierException, PendoException
from ..services.db import Database
from .api import create_api_router

STATIC_DIR = Path(__file__).parent / "static"


def create_app(db: Database, access: WebAccess, *, demo_enabled: bool = False) -> FastAPI:
    app = FastAPI(title="Pendo Web UI", docs_url=None, redoc_url=None)

    app.state.db           = db
    app.state.access       = access
    app.state.demo_enabled = demo_enabled

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request, exc):
        return JSONResponse(
            status_code = exc.status_code,
            content     = {"ok": False, "message": exc.detail, "error_code": str(exc.status_code)},
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_exception_handler(request, exc):
        errors = [
            {
                "loc" : err.get("loc", []),
                "msg" : err.get("msg", "Invalid value"),
                "type": err.get("type", "value_error"),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code = 422,
            content     = {
                "ok"        : False,
                "message"   : "请求参数校验失败",
                "error_code": "validation_error",
                "errors"    : errors,
            },
        )

    @app.exception_handler(PendoException)
    async def pendo_exception_handler(request, exc):
        status_code = 409 if isinstance(exc, AmbiguousIdentifierException) else 400
        return JSONResponse(
            status_code = status_code,
            content     = {"ok": False, "message": exc.user_message, "error_code": exc.error_code},
        )

    app.include_router(create_api_router(), prefix="/api")

    # 单页应用：静态文件挂在根路径，目录请求回落到 index.html。
    app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")

    return app
