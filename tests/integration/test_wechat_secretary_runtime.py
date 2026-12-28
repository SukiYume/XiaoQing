"""微信秘书经真实 Core 运行：加载、同步服务、定时任务、记忆和 Pendo 服务、``/wx`` 命令、执行时限和卸载。

模型回答、QQ 发送和本机 codex 由替身给出，其余都是发行的插件代码和 Core 自己的路径。
"""

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web

from tests.helpers import private_scope
from tests.helpers.app_test_support import (
    attach_test_channel,
    configured_app,
    load_shipped_plugin,
    run_schedule,
    say,
)
from tests.helpers.assertions import message_event
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.wechat_test_support import message

pytestmark = pytest.mark.integration

OWNER   = 12345
TOKEN   = "sync-token"
TIMEOUT = 0.4  # 秒，代替 Core 默认的 60 秒回调时限
LATER   = 4_000_000_000  # 晚于镜像第一次启动的发送时间
SLOT    = {"start": "2030-01-01T10:00", "end": "2030-01-01T11:00"}
EVENT   = {"action": "event", "assigned": True, "summary": "约会", "title": "项目讨论", **SLOT}
REVIEW  = {"confirmed": True, "reply": "收到，我先看一下安排。"}


def _job(kind: str) -> dict[str, Any]:
    job = {"kind": kind, "task": "汇总进度", "path": "project"}
    return {"action": "reply", "assigned": True, "summary": "要进度", "job": job}


class Office:
    """装好三个插件的应用，加上一台经真实 WebSocket 连上来的本机节点。"""

    def __init__(self, app: Any, root: Path) -> None:
        self.app                           = app
        self.root                          = root
        self.answers: list[dict[str, Any]] = []
        self.sent: list[Any]               = []
        self.execute = AsyncMock(return_value={"text": "处理完成"})
        self.node: asyncio.Task[None] | None = None

    async def complete(self, *, route_name: str, **_options: Any) -> SimpleNamespace:
        assert route_name == "triage"
        return SimpleNamespace(content=json.dumps(self.answers.pop(0)))

    async def send(self, action: Any) -> bool:
        self.sent.append(action)
        return True

    async def load(self, monkeypatch: pytest.MonkeyPatch | None = None) -> None:
        for name in ("pendo", "xiaoqing_memory", "wechat_secretary"):
            await load_shipped_plugin(self.app, name)
        self.plugin = self.app.plugin_manager.get("wechat_secretary")
        if monkeypatch is not None:
            monkeypatch.setattr(
                sys.modules["plugins.wechat_secretary.secretary"], "QUIET_SECONDS", 0
            )

    async def connect(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 装载的是临时目录里的插件副本，本机一侧用同一份代码。
        transport = sys.modules["plugins.wechat_secretary.transport"]
        monkeypatch.setattr(transport, "execute", self.execute)
        self.local = transport.Mirror(self.root / "local.sqlite3")
        self.local.finish_import()
        desk = self.root / "desk"
        (desk / "project").mkdir(parents=True)
        (desk / ".ssh").mkdir()
        port = self.plugin.state["runner"].addresses[0][1]
        self.node = asyncio.create_task(transport.sync(self.local, TOKEN, port, roots=[desk]))

    async def receive(self, local_id: int, **fields: Any) -> None:
        self.local.ingest([message(local_id, **{"time": LATER, **fields})])
        await wait_until(lambda: self.plugin.state["mirror"].cursor() == self.local.cursor())

    async def ticks(self, condition: Callable[[], bool]) -> None:
        """反复到点执行收件箱任务，直到条件成立。"""

        async with asyncio.timeout(8):
            while not condition():
                await run_schedule(self.app, "wechat_secretary", "wechat_secretary.inbox")
                await asyncio.sleep(0.02)

    async def type(self, text: str, user_id: int = OWNER) -> str:
        """机主在 QQ 私聊里亲手发出的命令。"""

        reply = await self.app.dispatcher.handle_event(
            message_event({"user_id": user_id, "message": text, "raw_message": text})
        )
        return "".join(str(segment["data"].get("text", "")) for segment in reply)

    @property
    def cards(self) -> list[str]:
        return [action.segments[0].data["text"] for action in self.sent]


@pytest.fixture
async def office(temp_app_root: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Office]:
    app = configured_app(
        temp_app_root,
        secrets={"plugins": {"wechat_secretary": {"owner_qq": str(OWNER), "token": TOKEN}}},
        plugins={"wechat_secretary": {"enabled": True}, "xiaoqing_memory": {"enabled": True}},
        plugin_execution={"overrides": {"wechat_secretary": {"timeout_seconds": TIMEOUT}}},
    )
    office = Office(app, temp_app_root)
    # 开发机上可能正运行着小青，同步服务换用空闲端口。
    site = web.TCPSite
    monkeypatch.setattr(web, "TCPSite", lambda runner, host, _port: site(runner, host, 0))
    monkeypatch.setattr("core.app.plugin_context.complete_configured_route", office.complete)
    attach_test_channel(app).send_action = office.send
    async with aiohttp.ClientSession() as session:
        app.http_session = session
        try:
            yield office
        finally:
            for name in list(app.plugin_manager.list_plugins()):
                await app.plugin_manager.unload_plugin(name)
            await app.plugin_manager.close(timeout_seconds=2)
            if office.node:
                await asyncio.gather(office.node, return_exceptions=True)
                office.local.close()


async def test_message_becomes_event_and_card(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    await office.load(monkeypatch)
    assert "离线" in await office.type("/wx status")
    await office.connect(monkeypatch)
    office.answers = [EVENT, REVIEW, {**EVENT, "title": "另一场"}, REVIEW]
    await office.receive(1, text="明天十点项目讨论")
    await office.ticks(lambda: bool(office.sent))
    target = office.sent[0].target
    assert (target.kind, str(target.target_id), target.channel_id) == ("private", str(OWNER), "qq")
    assert "已记日程 项目讨论" in office.cards[0]

    # 同一时段再来一场，Pendo 报告冲突，说明上一场真的写进了机主的账本。
    await office.receive(2, chat="other", text="明天十点另一场")
    await office.ticks(lambda: len(office.sent) == 2)
    assert "时间冲突" in office.cards[1] and "项目讨论" in office.cards[1]

    assert "已连接" in (status := await office.type("/wx status")) and "待处理草稿 2" in status
    assert "已同步 2 / 2 条，已追平" in status
    assert office.plugin.state["secretary"].link.folders == ["desk", "desk/project"]
    assert "明天十点项目讨论" in await office.type("/wx search 项目")
    assert "明天十点另一场" in await office.type("/wx recent")
    assert "明天十点另一场" not in await office.type("/wx recent room")
    assert "#1" in (drafts := await office.type("/wx pending")) and "#2" in drafts
    assert "仅限机主" in await office.type("/wx status", 67890)
    assert "已连接" not in await office.type("/wx status", 555)
    # agent 代发的命令可以查询，不能忽略或批准。
    assert "已连接" in await say(office.app, "/wx status", OWNER)
    assert "直接" in await say(office.app, "/wx drop 1", OWNER)
    assert "直接" in await say(office.app, "/wx tier other mute", OWNER)
    assert "改为 mute" in await office.type("/wx tier other mute")
    assert "[mute] other" in await say(office.app, "/wx chats", OWNER)
    assert "已忽略" in await office.type("/wx drop 1")


async def test_local_jobs_outlive_callback_timeout(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow(job: dict[str, Any], *_args: Any) -> dict[str, str]:
        await asyncio.sleep(TIMEOUT * 3)
        return {"text": f"{job['kind']} 完成"}

    office.execute.side_effect = slow
    await office.load(monkeypatch)
    await office.connect(monkeypatch)
    office.answers = [_job("prepare"), REVIEW, EVENT, REVIEW, _job("modify"), REVIEW]
    await office.receive(1)
    await office.receive(2, chat="other")
    await office.ticks(lambda: len(office.sent) == 2)
    # 预办比回调时限长，后来的信先处理完，预办结果随后送到，只执行一次。
    assert "已记日程" in office.cards[0] and "prepare 完成" in office.cards[1]
    assert office.execute.await_count == 1

    await office.receive(3, chat="third")
    await office.ticks(lambda: len(office.sent) == 3)
    assert "已交给本机" in await office.type("/wx run 3")
    assert "没有可批准" in await office.type("/wx run 3")
    await office.ticks(lambda: len(office.sent) == 4)
    assert "modify 完成" in office.cards[3] and office.execute.await_count == 2


async def test_unload_cancels_local_job_and_reload_reports_it(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = asyncio.Event()

    async def endless(*_args: Any) -> dict[str, str]:
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
        raise AssertionError

    office.execute.side_effect = endless
    await office.load(monkeypatch)
    await office.connect(monkeypatch)
    office.answers = [_job("prepare"), REVIEW]
    await office.receive(1)
    await office.ticks(lambda: office.execute.await_count == 1)
    await office.app.plugin_manager.unload_plugin("wechat_secretary")
    async with asyncio.timeout(3):
        await stopped.wait()
        await asyncio.gather(office.node, return_exceptions=True)
    assert not office.sent

    await office.app.plugin_manager.load_plugin(office.app.plugins_dir / "wechat_secretary")
    office.plugin = office.app.plugin_manager.get("wechat_secretary")
    await office.ticks(lambda: bool(office.sent))
    assert "小青重启" in office.cards[0] and office.execute.await_count == 1


async def test_disabled_plugin_stays_idle(temp_app_root: Path) -> None:
    app = configured_app(temp_app_root, plugins={"wechat_secretary": {"enabled": False}})
    attach_test_channel(app)
    try:
        plugin = await load_shipped_plugin(app, "wechat_secretary")
        await run_schedule(app, "wechat_secretary", "wechat_secretary.inbox")
        assert not plugin.state
        assert "未启用" in await say(app, "/wx status", OWNER)
        assert not list(app.plugin_manager.data_root.rglob("*.sqlite3"))
    finally:
        await app.plugin_manager.unload_plugin("wechat_secretary")
        await app.plugin_manager.close(timeout_seconds=2)


async def test_services_check_caller_and_principal(office: Office) -> None:
    await office.load()
    manager = office.app.plugin_manager
    issue   = office.app.identity_service.issue
    names   = {"memory.recall", "pendo.secretary_capture"}
    scope   = private_scope(OWNER)
    query   = {"scope": scope, "action": "query"}

    tick = manager.build_context(
        "wechat_secretary",
        principal=issue(kind="scheduled_system", schedule_delivery="targeted"),
    )
    assert names <= set(tick.capabilities.services)
    assert (await tick.capabilities.services["pendo.secretary_capture"](query))["status"] == "ok"
    request = {"scope": scope, "speaker": {"user_id": f"qq:{OWNER}"}, "text": "会议"}
    assert "blocks" in await tick.capabilities.services["memory.recall"](request)

    # 机主的命令上下文拿不到写账本的服务，别的插件也调不动它。
    user = manager.build_context(
        "wechat_secretary",
        user_id   = OWNER,
        principal = office.app.identity_service.issue_user_principal(
            {"sender": {"user_id": OWNER}}, user_id=OWNER, group_id=None, is_private=True
        ),
    )
    assert "pendo.secretary_capture" not in user.capabilities.services
    with pytest.raises(PermissionError):
        manager.resolve_service(
            caller_plugin="xiaoqing_memory", service_name="pendo.secretary_capture"
        )
