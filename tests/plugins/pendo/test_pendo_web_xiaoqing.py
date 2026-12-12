"""Pendo Web 的“小青”页：登录的人只看、只动他自己的任务、待批准项、定时任务、账本和记忆页。

经真实加载路径装入随仓库发行的 pendo、xiaoqing_agent、xiaoqing_companion、xiaoqing_memory（agent 的人设卡读
聊天的配置，xiaoqing_chat 也装上），Pendo 的 Web 应用用它这一代自己的模块建出来，浏览器会话按 Pendo
的一次性登录建好。待批准项由 Core 到点交给真 agent 的无人值守运行记下（模型边界换成脚本）。请求在另一个
线程里发：Web 服务有自己的事件循环，调用要回到 Bot 的事件循环上执行。
"""

from __future__ import annotations

import asyncio
import importlib
import time
from types import SimpleNamespace
from typing import Any

import pytest

from core.runtime.user_schedules import UserScheduleLimits
from plugins.xiaoqing_agent.approvals import Approval
from plugins.xiaoqing_memory.model import Note, Page, PageLine
from tests.helpers import private_scope
from tests.helpers.app_test_support import XiaoQingApp, load_shipped_plugin, set_app_config
from tests.helpers.xiaoqing_agent_test_support import run_unattended_schedule

ME, FRIEND = 10001, 10002
# 记忆页里一行从聊天里来的文字：服务端原样交出，页面上转义后显示。
PAGE_LINE = "在写<script>alert(1)</script>论文"


class _Browser:
    """一个登录了的浏览器：带着会话 Cookie；写请求要不要带 CSRF 由用例决定。"""

    def __init__(self, client: Any, csrf: str) -> None:
        self.client = client
        self.csrf   = csrf

    async def call(self, method: str, path: str, *, csrf: bool = True, **kwargs: Any) -> Any:
        headers = {"X-CSRF-Token": self.csrf} if csrf and method != "GET" else {}
        return await asyncio.to_thread(
            self.client.request, method, f"/api{path}", headers=headers, **kwargs
        )


def _schedule(app: XiaoQingApp, owner: int) -> str:
    entry = app.user_schedules.create(
        f"qq:{owner}",
        {"at": time.time() + 7200},
        "下周一查新文章",
        {"kind": "task", "repeat": "once"},
        now      = time.time(),
        limits   = UserScheduleLimits(),
        timezone = "Asia/Shanghai",
    )
    return str(entry["id"])


async def _say(app: XiaoQingApp, text: str, user_id: int) -> str:
    reply = await app.dispatcher.run_command_text(
        text, user_id=user_id, group_id=None, request_id=None
    )
    return "".join(str(segment["data"].get("text", "")) for segment in reply)


async def _web_app(app: XiaoQingApp) -> tuple[Any, Any, Any]:
    """这一代 Pendo 的数据库、Web 应用工厂和认证模块（都用插件自己加载的那份）。"""

    package = app.plugin_manager.get("pendo").module.__name__.rpartition(".")[0]
    server  = importlib.import_module(f"{package}.web.server")
    auth    = importlib.import_module(f"{package}.web.auth")
    runtime = app.plugin_manager.get("pendo").module._runtime_service
    return runtime.database, server.create_app, auth


@pytest.fixture
async def dashboard(temp_app_root, monkeypatch):
    from fastapi.testclient import TestClient

    app = XiaoQingApp(temp_app_root)
    set_app_config(
        app,
        enable_plugin_schedules = False,
        plugins                 = {
            "pendo"         : {"web_enabled": False},
            "xiaoqing_agent": {"enabled": True, "use_memory": False},
        },
    )
    try:
        for name in (
            "xiaoqing_memory",
            "xiaoqing_companion",
            "xiaoqing_chat",
            "xiaoqing_agent",
            "pendo",
        ):
            await load_shipped_plugin(app, name)

        # 两个人各有一条无人值守运行记下的待批准项（关掉自己的账本），他还有一条定时任务和一页记忆
        assert "打开了" in await _say(app, "/companion on", ME)
        (mine,) = await run_unattended_schedule(app, monkeypatch, ME, ["/companion off"])
        (theirs,) = await run_unattended_schedule(app, monkeypatch, FRIEND, ["/companion off"])
        my_schedule, their_schedule = _schedule(app, ME), _schedule(app, FRIEND)
        _save_memory(app)
        db, create_app, auth = await _web_app(app)
        session = auth.create_web_session(f"qq:{ME}", db=db)
        with TestClient(create_app(db)) as client:
            anonymous = _Browser(client, "")
            assert (await anonymous.call("GET", "/xiaoqing")).status_code == 401

            client.cookies.set("pendo_web_session", session.session_id)
            browser = _Browser(client, session.csrf_token)
            yield SimpleNamespace(
                app            = app,
                browser        = browser,
                auth           = auth,
                db             = db,
                mine           = mine,
                theirs         = theirs,
                my_schedule    = my_schedule,
                their_schedule = their_schedule,
            )
    finally:
        for name in list(app.plugin_manager.list_plugins()):
            await app.plugin_manager.unload_plugin(name)
        await app.scheduler.shutdown_async()


def _save_memory(app):
    memory = app.plugin_manager.get("xiaoqing_memory").module.get_runtime(
        app.plugin_manager.build_context("xiaoqing_memory")
    )
    memory.store.put_notes(
        private_scope(ME),
        [
            Note(
                id      = "n1",
                subject = f"person:qq:{ME}",
                scope   = private_scope(ME),
                kind    = "person.work",
                text    = PAGE_LINE,
            )
        ],
    )
    memory.store.put_page(
        Page(
            subject  = f"person:qq:{ME}",
            scope    = private_scope(ME),
            sections = {"work": (PageLine(PAGE_LINE, ("n1",)),)},
        )
    )


async def test_session_and_linked_alias_see_the_same_private_dashboard(dashboard):
    app, browser, auth, db = dashboard.app, dashboard.browser, dashboard.auth, dashboard.db
    mine, theirs, my_schedule = dashboard.mine, dashboard.theirs, dashboard.my_schedule
    client = browser.client
    # 看：只有他自己的
    page  = (await browser.call("GET", "/xiaoqing")).json()["data"]
    agent = page["agent"]
    assert [item["id"] for item in agent["approvals"]] == [mine.approval_id]
    assert "/companion off" in agent["approvals"][0]["what"]
    assert [entry["id"] for entry in agent["schedules"]] == [my_schedule]
    assert page["ledger"]["scope"] == private_scope(ME) and page["ledger"]["enabled"] is True
    assert (
        page["memory"]["scope"] == private_scope(ME)
        and page["memory"]["page"]["sections"][0]["items"][0]["text"] == PAGE_LINE
    )

    # 已有待审批和工作区文件的 Telegram 副账号，通过同一认领码合并后登录。
    identity = app.identity_service
    alias    = "tg:456"
    tg       = identity.issue_user_principal(
        {}, user_id="456", group_id=None, is_private=True, channel_id="tg"
    )
    qq = identity.issue_user_principal(
        {}, user_id=ME, group_id=None, is_private=True, channel_id="qq"
    )
    runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(
        app.plugin_manager.build_context("xiaoqing_agent")
    )
    from dataclasses import replace

    from core.sdk.address import owner_scope

    extra = replace(theirs, approval_id="a497c1", owner=alias)
    await runtime.approvals.add(extra, time.time())
    source_file = runtime.data_dir / "workspaces" / owner_scope(alias) / "result.txt"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("共享结果", encoding="utf-8")
    _, code = await app.plugin_context._link_account(qq, "link", "")
    with pytest.raises(ValueError, match="xiaoqing_agent"):
        await app.plugin_context._link_account(tg, "link", code)
    await app.plugin_context._link_account(tg, "link", code + " --merge")
    assert not source_file.exists()
    assert (runtime.data_dir / "workspaces" / private_scope(ME) / "result.txt").read_text(
        "utf-8"
    ) == "共享结果"
    alias_session = auth.create_web_session(alias, db=db)
    client.cookies.set("pendo_web_session", alias_session.session_id)
    linked = (await browser.call("GET", "/xiaoqing")).json()["data"]
    assert {a["id"] for a in linked["agent"]["approvals"]} == {
        mine.approval_id,
        extra.approval_id,
    }
    assert linked["ledger"] == page["ledger"] and linked["memory"] == page["memory"]
    assert await runtime.approvals.pending(alias, time.time()) == []
    # 非平台账号登录的会话没有访问权限。
    other = auth.create_web_session("alice", db=db)
    client.cookies.set("pendo_web_session", other.session_id)
    assert (await browser.call("GET", "/xiaoqing")).status_code == 403


async def test_approval_requires_ownership_csrf_and_exact_body(dashboard):
    app, browser, mine, theirs = dashboard.app, dashboard.browser, dashboard.mine, dashboard.theirs
    approve = {"json": {"approve": True}}
    assert (
        await browser.call("POST", f"/xiaoqing/approvals/{theirs.approval_id}", **approve)
    ).status_code == 404
    assert (
        await browser.call("POST", f"/xiaoqing/approvals/{mine.approval_id}", csrf=False, **approve)
    ).status_code == 403
    assert (
        await browser.call(
            "POST", f"/xiaoqing/approvals/{mine.approval_id}", json={"approve": "yes"}
        )
    ).status_code == 422
    assert (
        await browser.call(
            "POST",
            f"/xiaoqing/approvals/{mine.approval_id}",
            json={"approve": True, "always": True},
        )
    ).status_code == 422

    # 同意：照存下来的原样以他现在的身份执行一次，再点就没有了
    done = await browser.call("POST", f"/xiaoqing/approvals/{mine.approval_id}", **approve)
    assert done.status_code == 200, done.text
    assert done.json()["data"]["state"] == "ok"
    assert (await browser.call("GET", "/xiaoqing")).json()["data"]["ledger"]["enabled"] is False
    replay = await browser.call("POST", f"/xiaoqing/approvals/{mine.approval_id}", **approve)
    assert replay.status_code == 404
    recent = (await browser.call("GET", "/xiaoqing")).json()["data"]["agent"]["recent"]
    assert recent[0]["source"] == "web" and recent[0]["status"] == "done"
    agent_runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(
        app.plugin_manager.build_context("xiaoqing_agent")
    )
    stale = Approval(
        approval_id = "0ff1ce",
        owner       = ME,
        chain       = "s1",
        name        = "xiaoqing_command",
        args        = {"command": "/companion on"},
        code        = "xiaoqing_companion.companion.on",
        effect      = "write",
        expires_at  = time.time() - 1,
    )
    await agent_runtime.approvals.add(stale, time.time() - 60)
    expired = await browser.call("POST", "/xiaoqing/approvals/0ff1ce", **approve)
    assert expired.status_code == 404
    assert (await browser.call("GET", "/xiaoqing")).json()["data"]["ledger"]["enabled"] is False
    assert [
        item.approval_id
        for item in await agent_runtime.approvals.pending(f"qq:{FRIEND}", time.time())
    ] == [theirs.approval_id], "别人的待批准项原样留着"


async def test_dashboard_changes_only_own_schedules_and_ledger(dashboard):
    app, browser = dashboard.app, dashboard.browser
    my_schedule, their_schedule = dashboard.my_schedule, dashboard.their_schedule
    assert (
        await browser.call("PUT", "/xiaoqing/ledger", json={"enabled": False})
    ).status_code == 200
    # 删定时任务：只删得掉自己的
    assert (
        await browser.call("DELETE", f"/xiaoqing/schedules/{their_schedule}")
    ).status_code == 404
    assert (
        await browser.call("DELETE", f"/xiaoqing/schedules/{my_schedule}", csrf=False)
    ).status_code == 403
    assert (await browser.call("DELETE", f"/xiaoqing/schedules/{my_schedule}")).status_code == 200
    assert app.user_schedules.entries(f"qq:{ME}") == []
    assert [entry["id"] for entry in app.user_schedules.entries(f"qq:{FRIEND}")] == [their_schedule]

    # 开关账本：只动他自己的
    assert (
        await browser.call("PUT", "/xiaoqing/ledger", csrf=False, json={"enabled": True})
    ).status_code == 403
    switched = await browser.call("PUT", "/xiaoqing/ledger", json={"enabled": True})
    assert switched.status_code == 200 and switched.json()["data"]["enabled"] is True
    assert "账本 u-2-qq-geydambs：关着" in await _say(app, "/companion", FRIEND)
