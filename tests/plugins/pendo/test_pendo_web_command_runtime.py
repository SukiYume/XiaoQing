"""``/pendo web`` 命令发出的凭据，以及绑定账号前后网页看到的数据。"""

from __future__ import annotations

import functools

import pytest

from core.sdk.interfaces import PluginCapabilities, PluginPrincipal
from plugins.pendo.handlers.web import WebHandler
from plugins.pendo.services.db_auth import migrate_database
from tests.helpers.assertions import message_parts
from tests.helpers.pendo_test_support import insert_item, pendo_context


@pytest.fixture
def web_command(web, db):
    """以某个人的身份私聊 ``/pendo web``；``answer`` 决定私聊发送的结果。"""

    async def run(user, command, answer):
        sent = []

        async def deliver(action):
            sent.append(action)
            return answer()

        principal = web.app.identity_service.issue_user_principal(
            {}, user_id=user, group_id=None, is_private=True, channel_id="qq"
        )
        context = pendo_context(
            send_action=deliver, capabilities=PluginCapabilities(web=web.access("/", principal))
        )
        return await WebHandler(db).handle(f"qq:{user}", command, context=context), sent

    return run


async def test_private_code_opens_only_its_owners_browser_session(client, web_command):
    result, (action,) = await web_command("1001", "token", lambda: True)
    code = message_parts(action)[0]["data"]["text"]
    assert result["status"] == "success" and code not in result["message"]
    assert (action.kind, action.target.kind) == (
        "send_message",
        "private",
    ) and action.target.user_id == "1001"
    assert client.post("/session", json={"code": code}).json()["data"]["owner_id"] == "qq:1001"


def _send_failure():
    raise RuntimeError("私聊发送失败")


@pytest.mark.parametrize("answer", [lambda: False, _send_failure])
async def test_web_private_delivery_failure_never_echoes_login_code(web_command, answer):
    """私聊 API 拒收或抛错时，公开回复均不得包含一次性登录码。"""

    result, (action,) = await web_command("1001", "token", answer)
    assert result["status"] == "error" and "无法通过私聊安全发送凭据" in result["message"]
    assert message_parts(action)[0]["data"]["text"] not in result["message"]


async def test_widget_command_credential_is_private_and_revocable_by_its_owner(client, web_command):
    result, (action,) = await web_command("1001", "widget-token", lambda: True)
    token = message_parts(action)[0]["data"]["text"].splitlines()[1]
    assert action.target.user_id == "1001" and token not in result["message"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/widget/summary", headers=headers).status_code == 200
    await web_command("1002", "widget-revoke", lambda: True)
    assert client.get("/api/widget/summary", headers=headers).status_code == 200
    await web_command("1001", "widget-revoke", lambda: True)
    assert client.get("/api/widget/summary", headers=headers).status_code == 401


async def test_linked_account_opens_the_primary_accounts_pages_until_unlinked(client, web, db):
    identity = web.app.identity_service
    hooks    = {
        "pendo"    : functools.partial(migrate_database, db=db),
        "web_login": web.logins.drop_alias,
    }
    link = functools.partial(identity.registry.command, hooks=hooks, loop=None)
    alias, primary = "telegram:123", "qq:123"
    sent = []

    async def deliver(action):
        sent.append(action)
        return True

    async def log_in_from_telegram():
        principal = identity.issue_user_principal(
            {}, user_id="123", group_id=None, is_private=True, channel_id="telegram"
        )
        context = pendo_context(
            current_user_id    = "123",
            current_channel_id = "telegram",
            send_action        = deliver,
            capabilities=PluginCapabilities(web=web.access("/", principal)),
        )
        await WebHandler(db).handle(identity.resolve(alias), "token", context=context)
        assert sent[-1].channel_id == "telegram" and sent[-1].target.user_id == "123"
        code = message_parts(sent[-1])[0]["data"]["text"]
        assert client.post("/session", json={"code": code}).status_code == 200
        return {note["id"] for note in client.get("/api/items?type=note").json()["data"]["items"]}

    insert_item(db, alias, "note", "副账号", id="alias-note")
    insert_item(db, primary, "note", "主账号", id="primary-note")
    assert await log_in_from_telegram() == {"alias-note"}
    with db.transaction(immediate=True) as conn:
        for owner in (primary, alias):
            conn.execute(
                "INSERT INTO user_settings(user_id, timezone) VALUES (?,?)",
                (owner, "UTC" if owner == primary else "Asia/Shanghai"),
            )
            conn.execute("INSERT INTO imported_bundles VALUES (?, 'same', 'now')", (owner,))
            conn.execute(
                "INSERT INTO scheduled_delivery_outbox(task_name, owner_id, period_key, delivery_key, created_at, updated_at) VALUES ('digest',?,'today',?,'now','now')",
                (owner, owner),
            )
    _, code = link(primary, "link", "")
    with pytest.raises(ValueError, match="pendo"):
        link(alias, "link", code)
    link(alias, "link", code + " --merge")
    assert client.get("/api/items?type=note").status_code == 401
    assert await log_in_from_telegram() == {"alias-note", "primary-note"}
    conn = db.get_connection()
    assert [tuple(row) for row in conn.execute("SELECT user_id, timezone FROM user_settings")] == [
        (primary, "UTC")
    ]
    for table in ("imported_bundles", "scheduled_delivery_outbox"):
        assert [row[0] for row in conn.execute(f"SELECT owner_id FROM {table}")] == [primary]

    link(alias, "unlink", "")
    assert client.get("/api/items?type=note").json()["data"]["items"] == []


async def test_web_command_says_when_the_service_is_off_or_failed_to_start(db, web):
    off = await WebHandler(db).handle("qq:1", "token", context=pendo_context())
    assert off["status"] == "error" and "没有开启" in off["message"]
    access = web.access("/", PluginPrincipal("lifecycle"))
    context = pendo_context(capabilities=PluginCapabilities(web=access))
    status = await WebHandler(db).handle("qq:1", "status", context=context)
    assert "没能启动" in status["message"] and "http://127.0.0.1:12001/" in status["message"]
