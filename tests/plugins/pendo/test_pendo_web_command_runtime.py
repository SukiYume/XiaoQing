"""Pendo Web 命令、搜索导入和数据展示边界。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.plugin_base import segments
from tests.helpers.app_test_support import app_with_plugin_commands


@pytest.mark.asyncio
async def test_web_start_and_stop_require_bot_admin_dispatch(temp_app_root):
    async def web_command(request, context):
        return segments(request.args)

    app = app_with_plugin_commands(temp_app_root, "pendo", web_command)
    try:
        for action in ("start", "stop"):
            for user, expected in [(42, "权限不足"), (12345, "web " + action)]:
                result = await app.dispatcher.run_command_text(
                    "/pendo web " + action, user_id=user, group_id=None, request_id="web-admin"
                )
                assert result[0]["data"]["text"] == expected
    finally:
        await app.scheduler.shutdown_async()


@pytest.mark.asyncio
async def test_private_code_opens_only_its_owners_browser_session(client, db):
    from plugins.pendo.handlers.web import WebHandler

    sent = []

    async def deliver(action):
        sent.append(action)
        return True

    result = await WebHandler(db=db).handle(
        "1001", "token", context=SimpleNamespace(send_action=deliver)
    )
    (action,) = sent
    code = action["params"]["message"][0]["data"]["text"]
    assert result["status"] == "success" and code not in result["message"]
    assert action["action"] == "send_private_msg" and action["params"]["user_id"] == 1001
    exchange = client.post("/api/auth/exchange", json={"code": code})
    assert exchange.status_code == 200
    assert client.get("/api/auth/session").json()["data"]["owner_id"] == "1001"
    assert client.post("/api/auth/exchange", json={"code": code}).status_code == 401


@pytest.mark.asyncio
async def test_widget_command_credential_is_private_read_only_and_revocable(client, db):
    from plugins.pendo.handlers.web import WebHandler

    sent = []

    async def deliver(action):
        sent.append(action)
        return True

    handler = WebHandler(db=db)
    result = await handler.handle(
        "1001", "widget-token", context=SimpleNamespace(send_action=deliver)
    )
    token = sent[0]["params"]["message"][0]["data"]["text"].splitlines()[1]
    assert sent[0]["params"]["user_id"] == 1001 and token not in result["message"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/widget/summary", headers=headers).status_code == 200
    assert client.get("/api/items", headers=headers).status_code == 403
    assert (
        client.post(
            "/api/items", headers=headers, json={"type": "note", "title": "修改"}
        ).status_code
        == 403
    )
    await handler.handle("1002", "widget-revoke")
    assert client.get("/api/widget/summary", headers=headers).status_code == 200
    await handler.handle("1001", "widget-revoke")
    assert client.get("/api/widget/summary", headers=headers).status_code == 401
