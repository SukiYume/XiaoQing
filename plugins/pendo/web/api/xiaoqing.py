"""Pendo Web 的“小青”页：登录的人自己的 agent 任务、待批准项、定时任务、主动素材账本和记忆页。

这些数据不在 Pendo 里。每次请求经 Core 的 ``web_person`` 能力，以登录的人此刻在私聊里的当面身份
调用 xiaoqing_agent、xiaoqing_companion 和 xiaoqing_memory 的服务；他是谁只从浏览器会话取
（``get_current_user``），请求参数里没有身份，写请求另要 CSRF 令牌。演示空间和 Widget 令牌没有这一页。

- ``GET /xiaoqing``：``{"agent", "ledger", "memory"}``，哪个插件不在或关着，那一项是 ``null``；
- ``POST /xiaoqing/approvals/{id}``：``{"approve": true|false}``，同意（照存下来的原样执行）或不要；
- ``DELETE /xiaoqing/schedules/{id}``：删掉一条定时任务；
- ``PUT /xiaoqing/ledger``：``{"enabled": true|false}``，开关他自己的账本。

找不到的待批准项和定时任务（不是他的、已经用过、已经过期）一律 404。
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, StrictBool

from core.sdk.address import format_owner_id, parse_owner_id
from core.sdk.interfaces import PluginCapabilities
from core.shared.log import LogEvent

from ..auth import WebSession
from ..deps import get_current_session, get_current_user, get_web_person

log = logging.getLogger(__name__)

router = APIRouter()

# 待批准项和定时任务的编号：agent 和 Core 发的都是短的十六进制串。
RecordId = Annotated[str, PathParam(pattern=r"^[0-9a-f]{1,32}$")]


class DecisionRequest(BaseModel):  # type: ignore[misc]
    """对一条待批准项的回答；网页上只有同意和不要，没有“以后不用问”。"""

    model_config = ConfigDict(extra="forbid")

    approve: StrictBool


class LedgerSwitch(BaseModel):  # type: ignore[misc]
    model_config = ConfigDict(extra="forbid")

    enabled: StrictBool


def _person_id(
    session: WebSession = Depends(get_current_session), _owner: str = Depends(get_current_user)
) -> int | str:
    if session.demo:
        raise HTTPException(status_code=403, detail="演示空间仅提供 Pendo 数据。")
    try:
        # 数据归属由 get_current_user 通过 Core 解析。签发能力保留登录来源，以便每次操作复核解绑。
        parse_owner_id(_owner)
        raw = format_owner_id(*parse_owner_id(session.owner_id))
        return raw
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="需要已认证的平台账号。") from exc


async def _as_person(
    person_id: int | str, work: Callable[[PluginCapabilities], Awaitable[dict[str, Any] | None]]
) -> dict[str, Any] | None:
    """以 ``person_id`` 此刻在私聊里的身份做 ``work``；对方插件不在时是 503。"""

    try:
        result: dict[str, Any] | None = await get_web_person().run(person_id, work)
    except (RuntimeError, PermissionError) as exc:
        log.warning(LogEvent("xiaoqing.unavailable", error=exc))
        raise HTTPException(status_code=503, detail="这项服务现在不可用") from exc
    return result


async def _optional(call: Callable[[], Awaitable[dict[str, Any] | None]] | None) -> Any:
    """概览里的一项：能力没签发、插件不在、关着或出错时为 ``None``，页面上这一块不显示。"""

    if call is None:
        return None
    try:
        result = await call()
    except Exception as exc:
        log.info(LogEvent("xiaoqing.part_unavailable", error=exc))
        return None
    return result if isinstance(result, dict) and "error" not in result else None


@router.get("/xiaoqing")
async def get_overview(person_id: int | str = Depends(_person_id)) -> dict[str, object]:
    """他的任务、待批准项和定时任务，他的账本，她记着的关于他的那一页。"""

    async def work(capabilities: PluginCapabilities) -> dict[str, Any]:
        agent, companion, memory = (
            capabilities.services.get("agent.overview"),
            capabilities.companion,
            capabilities.memory,
        )
        return {
            "agent" : await _optional(None if agent is None else lambda: agent({})),
            "ledger": await _optional(None if companion is None else lambda: companion.ledger({})),
            "memory": await _optional(None if memory is None else lambda: memory.page({})),
        }

    return {"ok": True, "data": await _as_person(person_id, work), "message": ""}


@router.post("/xiaoqing/approvals/{approval_id}")
async def decide_approval(
    body: DecisionRequest, approval_id: RecordId, person_id: int | str = Depends(_person_id)
) -> dict[str, object]:
    """同意就照存下来的那一次调用原样执行（权限按他此刻的身份），不要就作罢；每条只能回答一次。"""

    async def work(capabilities: PluginCapabilities) -> dict[str, Any] | None:
        agent = capabilities.services.get("agent.decide_approval")
        if agent is None:
            raise RuntimeError("agent owner services are not granted")
        result: dict[str, Any] | None = await agent({"id": approval_id, "approve": body.approve})
        return result

    result = await _as_person(person_id, work) or {}
    if "error" in result:
        raise HTTPException(status_code=404, detail=str(result["error"]))
    return {"ok": True, "data": result, "message": ""}


@router.delete("/xiaoqing/schedules/{schedule_id}")
async def cancel_schedule(
    schedule_id: RecordId, person_id: int | str = Depends(_person_id)
) -> dict[str, object]:
    """删掉他自己的一条定时任务。"""

    async def work(capabilities: PluginCapabilities) -> dict[str, Any] | None:
        agent = capabilities.services.get("agent.cancel_schedule")
        if agent is None:
            raise RuntimeError("agent owner services are not granted")
        result: dict[str, Any] | None = await agent({"id": schedule_id})
        return result

    result = await _as_person(person_id, work) or {}
    if not result.get("cancelled"):
        raise HTTPException(status_code=404, detail="没有这条定时任务")
    return {"ok": True, "data": result, "message": ""}


@router.put("/xiaoqing/ledger")
async def switch_ledger(
    body: LedgerSwitch, person_id: int | str = Depends(_person_id)
) -> dict[str, object]:
    """开关他自己的主动素材账本，返回开关后的样子。"""

    async def work(capabilities: PluginCapabilities) -> dict[str, Any] | None:
        companion = capabilities.companion
        if companion is None:
            raise RuntimeError("companion ledger services are not granted")
        result: dict[str, Any] | None = await companion.switch({"on": body.enabled})
        return result

    result = await _as_person(person_id, work) or {}
    if "error" in result:
        raise HTTPException(status_code=400, detail=str(result["error"]))
    return {"ok": True, "data": result, "message": ""}
