"""“小青”页：登录的人自己的 agent 任务、待批准项、定时任务、主动素材账本和记忆页。

每次请求都以他此刻在私聊里的身份取数据和动手，他是谁只看 Core 的登录会话。哪一块的插件没有安装或没有开启，
概览里那一项是 ``null``。找不到的待批准项和定时任务（别人的、已经用过、已经过期）一律 404。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi import Path as PathParam
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, StrictBool

from core.sdk.interfaces import PluginContextProtocol
from core.sdk.plugin_base import run_sync
from core.sdk.web import WebVisitor, web_visitor
from core.shared.constants import now_in_configured_timezone

from . import ledger
from .actions import ask, ledgers, switch
from .config import load_companion_config

SITE = Path(__file__).with_name("site")
# 待批准项和定时任务的编号：agent 和 Core 发的都是短的十六进制串。
RecordId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{1,32}$")]


class DecisionRequest(BaseModel):  # type: ignore[misc]
    """对一条待批准项的回答；网页上只有同意和不要，没有“以后不用问”。"""

    model_config = ConfigDict(extra="forbid")

    approve: StrictBool


class LedgerSwitch(BaseModel):  # type: ignore[misc]
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


def _visitor(request: Request) -> WebVisitor:
    visitor = web_visitor(request)
    if visitor is None:
        raise HTTPException(401, "请先登录")
    return visitor


Visitor = Annotated[WebVisitor, Depends(_visitor)]


def create_app() -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.get("/api/overview")(read_overview)
    app.post("/api/approvals/{record_id}")(decide_approval)
    app.delete("/api/schedules/{record_id}")(cancel_schedule)
    app.put("/api/ledger")(switch_ledger)
    app.mount("/", StaticFiles(directory=SITE, html=True))
    return app


async def read_overview(visitor: Visitor) -> dict[str, Any]:
    async def work(context: PluginContextProtocol) -> dict[str, Any]:
        async def part(name: str) -> dict[str, Any] | None:
            call = context.capabilities.services.get(name)
            return await ask(None if call is None else lambda: call({}))

        agent, book, memory = await asyncio.gather(
            part("agent.overview"), _read_ledger(context), part("memory.page")
        )
        timezone = str(now_in_configured_timezone(context).tzinfo)
        return {"agent": agent, "ledger": book, "memory": memory, "timezone": timezone}

    return {"data": await visitor.run(work)}


async def decide_approval(
    visitor: Visitor, body: DecisionRequest, record_id: RecordId
) -> dict[str, Any]:
    """同意就照存下来的那一次调用原样执行（权限按他此刻的身份），不要就作罢；每条只能回答一次。"""

    result = await _agent(visitor, "decide_approval", {"id": record_id, "approve": body.approve})
    if "error" in result:
        raise HTTPException(404, str(result["error"]))
    return {"data": result}


async def cancel_schedule(visitor: Visitor, record_id: RecordId) -> dict[str, Any]:
    result = await _agent(visitor, "cancel_schedule", {"id": record_id})
    if not result.get("cancelled"):
        raise HTTPException(404, "没有这条定时任务")
    return {"data": result}


async def switch_ledger(visitor: Visitor, body: LedgerSwitch) -> dict[str, Any]:
    """开关他自己的主动素材账本，返回开关后的样子。"""

    async def work(context: PluginContextProtocol) -> dict[str, Any]:
        await switch(context, context.principal.scope, body.enabled)
        return await _read_ledger(context)

    return {"data": await visitor.run(work)}


async def _read_ledger(context: PluginContextProtocol) -> dict[str, Any]:
    return await run_sync(
        ledger.view,
        ledgers(context),
        load_companion_config(context),
        {"scope": context.principal.scope},
        time.time(),
    )


async def _agent(visitor: WebVisitor, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    async def work(context: PluginContextProtocol) -> dict[str, Any]:
        call: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]] | None
        call = context.capabilities.services.get(f"agent.{action}")
        if call is None:
            raise HTTPException(503, "小青 agent 没有安装或没有开启")
        result: dict[str, Any] = await call(payload)
        return result

    answer: dict[str, Any] = await visitor.run(work)
    return answer
