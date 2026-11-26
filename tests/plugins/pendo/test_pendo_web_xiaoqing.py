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
from pathlib import Path
from typing import Any

import pytest

import tests.helpers.app_test_support as _fixture_support
from core.user_schedules import UserScheduleLimits
from plugins.xiaoqing_agent.approvals import Approval
from plugins.xiaoqing_memory.model import Page, PageLine
from tests.helpers.app_test_support import XiaoQingApp, load_shipped_plugin, set_app_config
from tests.helpers.xiaoqing_agent_test_support import run_unattended_schedule

temp_app_root                               = _fixture_support.temp_app_root
_isolate_process_global_plugin_import_state = (
    _fixture_support._isolate_process_global_plugin_import_state
)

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
        owner,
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


@pytest.mark.asyncio
async def test_the_xiaoqing_page_shows_and_acts_on_the_logged_in_persons_own_things(
    temp_app_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
        memory = app.plugin_manager.get("xiaoqing_memory").module.get_runtime(
            app.plugin_manager.build_context("xiaoqing_memory")
        )
        memory.store.put_page(
            Page(
                subject  = f"person:{ME}",
                scope    = f"u{ME}",
                sections = {"work": (PageLine(PAGE_LINE, ("n1",)),)},
            )
        )

        db, create_app, auth = await _web_app(app)
        session = auth.create_web_session(str(ME), db=db)
        with TestClient(create_app(db)) as client:
            anonymous = _Browser(client, "")
            assert (await anonymous.call("GET", "/xiaoqing")).status_code == 401

            client.cookies.set("pendo_web_session", session.session_id)
            browser = _Browser(client, session.csrf_token)

            # 看：只有他自己的
            page  = (await browser.call("GET", "/xiaoqing")).json()["data"]
            agent = page["agent"]
            assert [item["id"] for item in agent["approvals"]] == [mine.approval_id]
            assert "/companion off" in agent["approvals"][0]["what"]
            assert [entry["id"] for entry in agent["schedules"]] == [my_schedule]
            assert page["ledger"]["scope"] == f"u{ME}" and page["ledger"]["enabled"] is True
            assert page["memory"]["scope"] == f"u{ME}" and PAGE_LINE in page["memory"]["page"]

            # 别人的待批准项、没带 CSRF、写错了的回答：都不执行
            approve = {"json": {"approve": True}}
            assert (
                await browser.call("POST", f"/xiaoqing/approvals/{theirs.approval_id}", **approve)
            ).status_code == 404
            assert (
                await browser.call(
                    "POST", f"/xiaoqing/approvals/{mine.approval_id}", csrf=False, **approve
                )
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
            assert (await browser.call("GET", "/xiaoqing")).json()["data"]["ledger"][
                "enabled"
            ] is False
            replay = await browser.call(
                "POST", f"/xiaoqing/approvals/{mine.approval_id}", **approve
            )
            assert replay.status_code == 404
            recent = (await browser.call("GET", "/xiaoqing")).json()["data"]["agent"]["recent"]
            assert recent[0]["source"] == "web" and recent[0]["status"] == "done"

            # 过期的不执行
            agent_runtime = app.plugin_manager.get("xiaoqing_agent").module.get_runtime(
                app.plugin_manager.build_context("xiaoqing_agent")
            )
            stale = Approval(
                approval_id = "0ff1ce",
                owner       = ME,
                chain       = "s1",
                task_id     = "t1",
                name        = "xiaoqing_command",
                args        = {"command": "/companion on"},
                code        = "xiaoqing_companion.companion.on",
                effect      = "write",
                expires_at  = time.time() - 1,
            )
            await agent_runtime.approvals.add(stale, time.time() - 60)
            expired = await browser.call("POST", "/xiaoqing/approvals/0ff1ce", **approve)
            assert expired.status_code == 404
            assert (await browser.call("GET", "/xiaoqing")).json()["data"]["ledger"][
                "enabled"
            ] is False

            # 删定时任务：只删得掉自己的
            assert (
                await browser.call("DELETE", f"/xiaoqing/schedules/{their_schedule}")
            ).status_code == 404
            assert (
                await browser.call("DELETE", f"/xiaoqing/schedules/{my_schedule}", csrf=False)
            ).status_code == 403
            assert (
                await browser.call("DELETE", f"/xiaoqing/schedules/{my_schedule}")
            ).status_code == 200
            assert app.user_schedules.entries(ME) == []
            assert [entry["id"] for entry in app.user_schedules.entries(FRIEND)] == [their_schedule]

            # 开关账本：只动他自己的
            assert (
                await browser.call("PUT", "/xiaoqing/ledger", csrf=False, json={"enabled": True})
            ).status_code == 403
            switched = await browser.call("PUT", "/xiaoqing/ledger", json={"enabled": True})
            assert switched.status_code == 200 and switched.json()["data"]["enabled"] is True
            assert "账本 u10002：关着" in await _say(app, "/companion", FRIEND)
            assert [
                item.approval_id
                for item in await agent_runtime.approvals.pending(FRIEND, time.time())
            ] == [theirs.approval_id], "别人的待批准项原样留着"

            # 不是用 QQ 号登录的会话没有这一页
            other = auth.create_web_session("alice", db=db)
            client.cookies.set("pendo_web_session", other.session_id)
            assert (await browser.call("GET", "/xiaoqing")).status_code == 403
    finally:
        for name in list(app.plugin_manager.list_plugins()):
            await app.plugin_manager.unload_plugin(name)
        await app.scheduler.shutdown_async()
