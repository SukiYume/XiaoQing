"""“小青”页：登录的人只看、只动他自己的任务、待批准项、定时任务、账本和记忆页。

经真实加载路径装入随仓库发行的 xiaoqing_agent、xiaoqing_companion、xiaoqing_memory（agent 的人设卡读聊天的
配置，xiaoqing_chat 也装上），不装 Pendo。待批准项由 Core 到点交给真 agent 的无人值守运行记下（模型边界换成脚本）。
"""

from __future__ import annotations

import time
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from core.runtime.user_schedules import UserScheduleLimits
from core.sdk.address import owner_scope
from plugins.xiaoqing_agent.approvals import Approval
from plugins.xiaoqing_memory.model import Note, Page, PageLine
from tests.helpers import private_scope
from tests.helpers.app_test_support import (
    XiaoQingApp,
    configured_app,
    load_shipped_plugin,
    plugin_context_for,
    say,
)
from tests.helpers.xiaoqing_agent_test_support import run_unattended_schedule

ME, FRIEND = 10001, 10002
# 记忆页里一行从聊天里来的文字：服务端原样交出，页面上转义后显示。
PAGE_LINE = "在写<script>alert(1)</script>论文"


class _Browser:
    """一个浏览器，请求和机器人在同一个事件循环里处理；写请求要不要带 CSRF 由用例决定。"""

    def __init__(self, app: XiaoQingApp) -> None:
        transport = httpx.ASGITransport(app=app.web.login_app())
        self.client = httpx.AsyncClient(transport=transport, base_url="http://xiaoqing.test")
        self.logins = app.web.logins
        self.csrf   = ""

    async def log_in(self, account: str) -> None:
        code = self.logins.issue_code(account)
        session = await self.client.post("/session", json={"code": code})
        self.csrf = session.json()["data"]["csrf_token"]

    async def call(self, method: str, path: str, *, csrf: bool = True, **kwargs: Any) -> Any:
        headers = {"X-CSRF-Token": self.csrf} if csrf else {}
        return await self.client.request(method, f"/xiaoqing/api{path}", headers=headers, **kwargs)


def _schedule(app: XiaoQingApp, owner: int) -> str:
    task = "下周一查新文章"
    data = {
        "kind"         : "task",
        "request_texts": [task],
        "chain"        : "",
        "depth"        : 0,
        "on_time"      : False,
        "repeat"       : "once",
    }
    entry = app.user_schedules.create(
        f"qq:{owner}",
        {"at": time.time() + 7200},
        task,
        data,
        now      = time.time(),
        limits   = UserScheduleLimits(),
        timezone = "Asia/Shanghai",
    )
    return str(entry["id"])


@pytest.fixture
async def dashboard(temp_app_root, monkeypatch):
    app = configured_app(
        temp_app_root, plugins={"xiaoqing_agent": {"enabled": True, "use_memory": False}}
    )
    try:
        for name in ("xiaoqing_memory", "xiaoqing_companion", "xiaoqing_chat", "xiaoqing_agent"):
            await load_shipped_plugin(app, name)

        # 两个人各有一条无人值守运行记下的待批准项（关掉自己的账本），他还有一条定时任务和一页记忆
        assert "打开了" in await say(app, "/companion on", ME)
        (mine,) = await run_unattended_schedule(app, monkeypatch, ME, ["/companion off"])
        (theirs,) = await run_unattended_schedule(app, monkeypatch, FRIEND, ["/companion off"])
        my_schedule, their_schedule = _schedule(app, ME), _schedule(app, FRIEND)
        _save_memory(app)
        companion = app.plugin_manager.get("xiaoqing_companion").module
        site      = companion.create_web(app.plugin_manager.build_context("xiaoqing_companion"))
        app.web.mount("/xiaoqing", "xiaoqing_companion", "小青", "", site)
        browser = _Browser(app)
        assert (await browser.call("GET", "/overview")).status_code == 401
        await browser.log_in(f"qq:{ME}")
        yield SimpleNamespace(
            app            = app,
            browser        = browser,
            mine           = mine,
            theirs         = theirs,
            my_schedule    = my_schedule,
            their_schedule = their_schedule,
        )
        await browser.client.aclose()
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
    app, browser = dashboard.app, dashboard.browser
    mine, theirs, my_schedule = dashboard.mine, dashboard.theirs, dashboard.my_schedule
    # 看：只有他自己的
    page  = (await browser.call("GET", "/overview")).json()["data"]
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
    extra = replace(theirs, approval_id="a497c1", owner=alias)
    await runtime.approvals.add(extra, time.time())
    source_file = runtime.data_dir / "workspaces" / owner_scope(alias) / "result.txt"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("共享结果", encoding="utf-8")

    async def link(principal, command, args):
        context = plugin_context_for(
            app,
            "bot_core",
            principal             = principal,
            manifest_capabilities = frozenset({"identity_link"}),
        )
        return await context.capabilities.identity_link(command, args)

    _, code = await link(qq, "link", "")
    with pytest.raises(ValueError, match="xiaoqing_agent"):
        await link(tg, "link", code)
    await link(tg, "link", code + " --merge")
    assert not source_file.exists()
    assert (runtime.data_dir / "workspaces" / private_scope(ME) / "result.txt").read_text(
        "utf-8"
    ) == "共享结果"
    await browser.log_in(alias)
    linked = (await browser.call("GET", "/overview")).json()["data"]
    assert {a["id"] for a in linked["agent"]["approvals"]} == {
        mine.approval_id,
        extra.approval_id,
    }
    assert linked["ledger"] == page["ledger"] and linked["memory"] == page["memory"]
    assert await runtime.approvals.pending(alias, time.time()) == []


async def test_approval_requires_ownership_csrf_and_exact_body(dashboard):
    app, browser, mine, theirs = dashboard.app, dashboard.browser, dashboard.mine, dashboard.theirs
    approve = {"json": {"approve": True}}
    assert (
        await browser.call("POST", f"/approvals/{theirs.approval_id}", **approve)
    ).status_code == 404
    assert (
        await browser.call("POST", f"/approvals/{mine.approval_id}", csrf=False, **approve)
    ).status_code == 403
    assert (
        await browser.call("POST", f"/approvals/{mine.approval_id}", json={"approve": "yes"})
    ).status_code == 422
    assert (
        await browser.call(
            "POST",
            f"/approvals/{mine.approval_id}",
            json={"approve": True, "always": True},
        )
    ).status_code == 422

    # 同意：照存下来的原样以他现在的身份执行一次，再点就没有了
    done = await browser.call("POST", f"/approvals/{mine.approval_id}", **approve)
    assert done.status_code == 200, done.text
    assert done.json()["data"]["state"] == "ok"
    assert (await browser.call("GET", "/overview")).json()["data"]["ledger"]["enabled"] is False
    replay = await browser.call("POST", f"/approvals/{mine.approval_id}", **approve)
    assert replay.status_code == 404
    recent = (await browser.call("GET", "/overview")).json()["data"]["agent"]["recent"]
    assert recent[0]["source"] == "web" and recent[0]["status"] == "done"
    agent_runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(
        app.plugin_manager.build_context("xiaoqing_agent")
    )
    stale = Approval(
        approval_id   = "0ff1ce",
        owner         = ME,
        chain         = "s1",
        name          = "xiaoqing_command",
        args          = {"command": "/companion on"},
        code          = "xiaoqing_companion.companion.on",
        effect        = "write",
        expires_at    = time.time() - 1,
        request_texts = ["每周一帮我打开账本"],
        keep_seconds  = 3600,
    )
    await agent_runtime.approvals.add(stale, time.time() - 60)
    expired = await browser.call("POST", "/approvals/0ff1ce", **approve)
    assert expired.status_code == 404
    assert (await browser.call("GET", "/overview")).json()["data"]["ledger"]["enabled"] is False
    assert [
        item.approval_id
        for item in await agent_runtime.approvals.pending(f"qq:{FRIEND}", time.time())
    ] == [theirs.approval_id], "别人的待批准项原样留着"


async def test_dashboard_changes_only_own_schedules_and_ledger(dashboard):
    app, browser = dashboard.app, dashboard.browser
    my_schedule, their_schedule = dashboard.my_schedule, dashboard.their_schedule
    assert (await browser.call("PUT", "/ledger", json={"enabled": False})).status_code == 200
    # 删定时任务：只删得掉自己的
    assert (await browser.call("DELETE", f"/schedules/{their_schedule}")).status_code == 404
    assert (
        await browser.call("DELETE", f"/schedules/{my_schedule}", csrf=False)
    ).status_code == 403
    assert (await browser.call("DELETE", f"/schedules/{my_schedule}")).status_code == 200
    assert app.user_schedules.entries(f"qq:{ME}") == []
    assert [entry["id"] for entry in app.user_schedules.entries(f"qq:{FRIEND}")] == [their_schedule]

    # 开关账本：只动他自己的
    assert (
        await browser.call("PUT", "/ledger", csrf=False, json={"enabled": True})
    ).status_code == 403
    switched = await browser.call("PUT", "/ledger", json={"enabled": True})
    assert switched.status_code == 200 and switched.json()["data"]["enabled"] is True
    assert "账本 u-2-qq-geydambs：关着" in await say(app, "/companion", FRIEND)

    # agent 不在：待批准项和定时任务回 503，概览里 agent 一项是 null，账本照常
    await app.plugin_manager.unload_plugin("xiaoqing_agent")
    approval = f"/approvals/{dashboard.mine.approval_id}"
    assert (await browser.call("POST", approval, json={"approve": True})).status_code == 503
    assert (await browser.call("DELETE", f"/schedules/{their_schedule}")).status_code == 503
    page = (await browser.call("GET", "/overview")).json()["data"]
    assert page["agent"] is None and page["ledger"]["enabled"] is True
