"""通道启动、协议回发与跨平台数据归属。"""

import asyncio
import json
import time
from contextlib import closing
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from core.app import XiaoQingApp
from core.runtime.identity import IdentityRegistry
from core.sdk.address import channel_context, format_scope, owner_context
from core.sdk.delivery import DeliveryReceipt
from core.sdk.plugin_base import build_action, text
from core.sdk.types import CanonicalEvent
from plugins.xiaoqing_agent.delivery import deliver_outcome
from plugins.xiaoqing_agent.tasks import ChatRef, Outcome
from tests.helpers import private_scope
from tests.helpers.app_test_support import (
    command_declaration,
    load_shipped_plugin,
    load_test_plugin,
)
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.plugin_manager_test_support import shipped_service
from tests.helpers.xiaoqing_chat_test_support import QUIET_CHAT_CONFIG, ScriptedChatModel


@dataclass
class Channels:
    app              : XiaoQingApp
    client           : aiohttp.ClientSession
    qq               : str
    webhook          : str
    bridge           : str
    qq_messages      : list[dict[str, Any]]
    telegram_messages: list[dict[str, Any]]
    model            : ScriptedChatModel
    ids              : count = field(default_factory=lambda: count(100))

    async def say(self, channel, command, message_id=None, *, user=None):
        ident = message_id if message_id is not None else next(self.ids)
        if channel == "qq":
            user    = user or 123
            url     = self.qq
            headers = {"Authorization": "Bearer key"}
            payload = {
                "post_type"   : "message",
                "message_type": "private",
                "user_id"     : user,
                "message_id"  : ident,
                "message"     : command,
            }
            received = self.qq_messages
        else:
            assert channel == "tg"
            user    = user or 456
            url     = self.webhook
            headers = {"X-Telegram-Bot-Api-Secret-Token": "secret"}
            message = {
                "message_id": ident,
                "chat"      : {"type": "private", "id": user},
                "from"      : {"id": user},
                "text"      : command,
            }
            if command.endswith("@test_bot"):
                message["entities"] = [{"type": "bot_command", "offset": 0, "length": len(command)}]
            payload  = {"message": message}
            received = self.telegram_messages

        before = len(received)
        async with self.client.post(url + "/event", headers=headers, json=payload) as response:
            assert response.status == 200
        # Telegram 收下更新就应答，回复随后才发出
        while self.app.channel_manager.tasks:
            await asyncio.sleep(0.01)
        assert len(received) > before
        if channel == "qq":
            assert received[-1]["user_id"] == user
            return received[-1]["message"][0]["data"]["text"]
        assert received[-1]["chat_id"] == str(user)
        return received[-1]["text"]

    async def issue_code(self):
        response = await self.say("qq", "/link")
        code     = self.qq_messages[-2]["message"][0]["data"]["text"]
        assert len(code) >= 40 and code not in response
        return code


@pytest.fixture(autouse=True)
def message_channel():
    """集成测试通过真实入口绑定通道，启动与定时任务在空上下文运行。"""
    with channel_context(""):
        yield


@pytest.fixture
async def channels(temp_app_root: Path, unused_tcp_port_factory, monkeypatch):
    telegram_messages: list[dict[str, Any]] = []
    qq_messages      : list[dict[str, Any]] = []

    async def telegram(request: web.Request) -> web.Response:
        payload = await request.json()
        if request.match_info["method"] == "getMe":
            result = {"id": 88, "username": "test_bot"}
        else:
            telegram_messages.append(payload)
            result = {"message_id": len(telegram_messages)}
        return web.json_response({"ok": True, "result": result})

    async def onebot(request: web.Request) -> web.Response:
        qq_messages.append(await request.json())
        return web.json_response({"status": "ok", "retcode": 0, "data": {"message_id": 1}})

    upstream = web.Application()
    upstream.add_routes(
        [web.post("/botTOKEN/{method}", telegram), web.post("/send_private_msg", onebot)]
    )
    async with TestServer(upstream) as remote:
        base        = str(remote.make_url("")).rstrip("/")
        webhook     = f"http://127.0.0.1:{unused_tcp_port_factory()}"
        bridge      = f"http://127.0.0.1:{unused_tcp_port_factory()}"
        qq          = f"http://127.0.0.1:{unused_tcp_port_factory()}"
        config_path = temp_app_root / "config/config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["ai"] = {
            "providers": {"test": {"api_base": "https://model.invalid"}},
            "models"   : {"test": {"provider": "test"}},
        }
        config["plugins"] = {
            "smalltalk_provider": "xiaoqing_chat",
            "xiaoqing_chat"     : {**QUIET_CHAT_CONFIG, "ai": {"routes": {"chat": "test"}}},
        }
        config["web"]      = {"port": unused_tcp_port_factory()}
        config["channels"] = {
            "qq": {
                "type"                 : "onebot",
                "onebot_http_base"     : base,
                "enable_ws_client"     : False,
                "enable_inbound_server": True,
                "inbound_http_base"    : qq,
            },
            "tg": {
                "type"          : "telegram",
                "api_base"      : base,
                "mode"          : "webhook",
                "webhook_listen": webhook,
            },
            "bridge": {"type": "generic", "listen": bridge},
        }
        config_path.write_text(json.dumps(config), encoding="utf-8")
        (temp_app_root / "config/secrets.json").write_text(
            json.dumps(
                {
                    "channels": {
                        "tg"    : {"bot_token": "TOKEN", "webhook_secret_token": "secret"},
                        "qq"    : {"inbound_token": "key"},
                        "bridge": {"inbound_token": "key"},
                    },
                    "ai": {"providers": {"test": {"api_key": "key"}}},
                }
            ),
            encoding="utf-8",
        )
        app   = XiaoQingApp(temp_app_root)
        model = ScriptedChatModel(
            reply=["我也喜欢月亮", "拍到了吗", "一起看星图吧[想发内置表情：微笑]"]
        )

        async def scripted(
            *, route_name, messages, plugin_name, session, config, secrets, **options
        ):
            return await model.complete(route_name, messages, **options)

        monkeypatch.setattr("core.app.plugin_context.complete_configured_route", scripted)
        await app.start()
        try:
            async with aiohttp.ClientSession() as client:
                yield Channels(
                    app, client, qq, webhook, bridge, qq_messages, telegram_messages, model
                )
        finally:
            await app.stop()
        assert not app.shutdown_errors


async def test_app_channels_round_trip(channels):
    app = channels.app
    client, bridge = channels.client, channels.bridge
    await load_test_plugin(
        app,
        "probe",
        "async def handle(request, context):\n    return [{'type':'text','data':{'text':context.principal.scope}}]\n",
        commands=[{"name": "where", "triggers": ["where"], "help": "显示范围"}],
    )
    auth    = {"Authorization": "Bearer key"}
    replies = await asyncio.gather(
        channels.say("qq", "/where", 1), channels.say("tg", "/where@test_bot", 1, user=123)
    )
    assert replies == [private_scope(123), format_scope("tg", "private", 123)]
    assert channels.qq_messages[-1]["message"] == [text(private_scope(123))]
    assert (await client.post(bridge + "/event", json={})).status == 401
    async with client.ws_connect(bridge + "/ws", headers=auth) as ws:
        event = CanonicalEvent(
            channel_id = "bridge",
            platform   = "generic",
            chat_type  = "private",
            user_id    = "abc",
            raw_text   = "/where",
            segments   = [text("/where")],
        )
        accepted = asyncio.create_task(
            client.post(bridge + "/event", json=event.model_dump(), headers=auth)
        )
        frame = await ws.receive_json(timeout=5)
        assert frame["segments"] == [text(format_scope("bridge", "private", "abc"))]
        await ws.send_json({"echo": frame["echo"], "delivered": True, "message_id": "bridge-1"})
        assert (await accepted).status == 200
        await ws.send_json(event.model_copy(update={"message_id": "ws-event"}).model_dump())
        reply = await ws.receive_json(timeout=5)
        assert reply["target"] == {"kind": "private", "target_id": "abc", "channel_id": "bridge"}
        await ws.send_json({"echo": reply["echo"], "delivered": False})
    with channel_context("tg"):
        await app.session_manager.create(123, None, "probe")
        app.dispatcher.mute_group(456, 1)
    with channel_context("qq"):
        assert await app.session_manager.peek(123, None) is None
        assert not app.dispatcher.is_muted(456)


@pytest.fixture
async def with_timer(channels):
    app = channels.app
    await load_test_plugin(
        app,
        "xiaoqing_agent",
        "from core.sdk.plugin_base import build_action, text\nasync def on_timer(payload, context):\n    assert context.principal.unattended\n    await context.send_action(build_action([text(payload['task'])], context.current_user_id, None))\n    return {}\n",
        services=[shipped_service("agent.run_schedule", "on_timer")],
    )
    return channels


async def test_scheduled_recipient_and_split_receipt(with_timer):
    app, telegram_messages = with_timer.app, with_timer.telegram_messages
    entry = await app._create_user_schedule("tg:123", {"at": time.time() + 3600}, "timer", {})
    await app._run_user_schedule(entry["id"])
    assert telegram_messages[-1] == {"chat_id": "123", "text": "timer"}
    outcomes = []
    receipt  = DeliveryReceipt(
        commit   = lambda: outcomes.append(True),
        rollback = lambda: outcomes.append(False),
        unknown  = lambda: outcomes.append(None),
    )
    action = build_action([text("a" * 4097)], 123, None, "tg")
    assert action
    action.receipt = receipt
    context        = app.plugin_context.build("probe", app.root, app.root, {})
    assert await context.send_action(action) is True
    assert outcomes == [True] and receipt.message_ids == (2, 3)
    assert [len(msg["text"]) for msg in telegram_messages[-2:]] == [4096, 1]


@pytest.fixture
async def linked_app(with_timer):
    await load_shipped_plugin(with_timer.app, "bot_core")
    with_timer.app.identity_service.load_admins({"admin_user_ids": ["qq:123"]})
    return with_timer


async def test_same_numeric_id_requires_a_link_for_admin_access(linked_app):
    app      = linked_app.app
    identity = app.identity_service
    assert not identity.is_admin("123", "tg")
    code = await linked_app.issue_code()
    await linked_app.say("tg", "/link " + code, user=123)
    await linked_app.say("tg", "/link status", user=123)
    assert identity.is_admin("123", "tg")
    assert not identity.is_admin("123", "bridge")

    principal = identity.issue(kind="scheduled_system", schedule_delivery="targeted")
    context = app.plugin_manager.build_context("bot_core", principal=principal)
    action = build_action([text("个人通知")], 123, None, "tg")
    assert await context.send_action(action)
    assert linked_app.qq_messages[-1]["message"] == [text("个人通知")]

    await load_test_plugin(
        app,
        "probe",
        "from core.sdk.address import scoped_owner\nasync def tick(context):\n    context.state['owner'] = scoped_owner('tg', '123')\n    return []\n",
        schedule=[{"id": "t", "handler": "tick", "delivery": "silent", "cron": {"hour": "3"}}],
    )
    probe = app.plugin_manager.get("probe")
    await app._run_job(probe, probe.definition.schedule[0])
    assert app.plugin_manager.build_context("probe").state["owner"] == "qq:123"

    assert "没有可由" in await linked_app.say("qq", "/unlink tg:456")
    assert "已解除" in await linked_app.say("qq", "/unlink tg:123")
    assert not identity.is_admin("123", "tg")
    assert await context.send_action(action)
    assert linked_app.telegram_messages[-1] == {"chat_id": "123", "text": "个人通知"}


async def test_command_queued_before_unlink_does_not_run_as_the_primary(linked_app):
    app = linked_app.app
    await load_test_plugin(
        app,
        "probe",
        "from core.sdk.plugin_base import segments\nasync def handle(request, context):\n    return segments('ran')\n",
        commands=[command_declaration("probe", permission="bot_admin")],
        concurrency="sequential",
    )
    await linked_app.say("tg", "/link " + await linked_app.issue_code())
    assert await linked_app.say("tg", "/probe") == "ran"

    # 另一条命令占着插件的执行位，副账号的命令还在排队时主账号解绑
    gate, finish = app.plugin_manager.get("probe").execution_gate, asyncio.Event()
    running = asyncio.create_task(gate.run(finish.wait))
    queued  = asyncio.create_task(linked_app.say("tg", "/probe"))
    await wait_until(lambda: gate.admitted_operations == 2)
    app.identity_service.registry.command("qq:123", "unlink", "tg:456", {}, None)
    finish.set()
    assert await queued != "ran"
    await running


async def test_admin_account_keeps_its_rights_by_staying_primary(linked_app):
    """管理员不能绑到别人的普通账号；绑定后各端都有管理权限，解绑后只留配置里写了的那一端。"""

    identity = linked_app.app.identity_service
    identity.load_admins({"admin_user_ids": ["tg:456"]})
    code = await linked_app.issue_code()
    assert "admin_user_ids" in await linked_app.say("tg", "/link " + code)
    assert identity.resolve("tg:456") == "tg:456"
    identity.load_admins({"admin_user_ids": ["tg:456", "qq:123"]})
    assert "已绑定" in await linked_app.say("tg", "/link " + code)
    identity.load_admins({"admin_user_ids": ["tg:456"]})
    assert identity.is_admin("123", "qq") and identity.is_admin("456", "tg")
    assert "已解除" in await linked_app.say("tg", "/unlink")
    assert not identity.is_admin("123", "qq") and identity.is_admin("456", "tg")


async def test_only_a_linked_account_can_become_the_primary(linked_app):
    app, say = linked_app.app, linked_app.say
    registry = app.identity_service.registry
    assert "没有绑定其他账号" in await say("tg", "/link primary")
    await say("tg", "/link " + await linked_app.issue_code())
    _, code = registry.command("qq:123", "link", "", {}, None)
    registry.command("bridge:Alice Bob", "link", code, {}, None)
    assert "已经是主账号" in await say("qq", "/link primary")
    assert "没有绑定到" in await say("qq", "/link primary tg:789")
    assert "写法不对" in await say("qq", "/link primary 456")
    assert "上切换" in await say("tg", "/link primary bridge:Alice Bob")
    assert app.identity_service.resolve("tg:456") == "qq:123"

    static = IdentityRegistry(app.root / "static.sqlite3", {"tg:1": "qq:1"})
    for account, target in (("tg:1", ""), ("qq:1", " tg:1")):
        with pytest.raises(ValueError, match="identity_links"):
            static.command(account, "link", "primary" + target, {}, None)


@pytest.fixture
async def profiles(linked_app):
    from importlib import import_module
    from types import SimpleNamespace

    app = linked_app.app
    for name in (
        "xiaoqing_chat",
        "xiaoqing_memory",
        "xiaoqing_companion",
        "pendo",
        "ads_paper",
        "qingpet",
        "arxiv_filter",
    ):
        await load_shipped_plugin(app, name)
    await app.web.start()
    alias  = "tg:456"
    source = format_scope("tg", "private", 456)
    target = private_scope(123)

    def chat_context(channel, group=None, user=None):
        user      = user or (123 if channel == "qq" else "456")
        principal = app.identity_service.issue_user_principal(
            {}, user_id=user, group_id=group, is_private=group is None, channel_id=channel
        )
        return app.plugin_manager.build_context("xiaoqing_chat", user, group, principal=principal)

    def memory_service(channel, group=None):
        return chat_context(channel, group).capabilities.memory

    async def remember(channel, scope, value, group=None):
        service = memory_service(channel, group)
        actor   = 123 if channel == "qq" else "456"
        result  = await service.record(
            {
                "scope" : scope,
                "events": [
                    {
                        "kind"  : "message",
                        "origin": "user",
                        "actor" : {"role": "user", "user_id": actor},
                        "text"  : value,
                        "key"   : value,
                    }
                ],
                "ops": [
                    {"op": "add", "kind": "person.pref", "text": value, "data": {"user_id": actor}}
                ],
            }
        )
        assert result["seqs"][0] and result["ids"][0] and not result["rejected"], result
        return result["ids"][0]

    memory = (
        app.plugin_manager.get("xiaoqing_memory")
        .module.get_runtime(app.plugin_manager.build_context("xiaoqing_memory"))
        .store
    )
    chat       = app.plugin_manager.get("xiaoqing_chat").module
    sync       = import_module(chat.__package__ + ".memory.client")
    ctx        = chat_context("qq")
    state      = chat.bound_state(ctx)
    paper      = app.plugin_manager.get("arxiv_filter").module.feedback
    paper_root = app.plugin_manager.build_context("arxiv_filter").data_dir
    return SimpleNamespace(
        memory     = memory,
        chat       = chat,
        sync       = sync,
        context    = chat_context,
        state      = state,
        remember   = remember,
        paper      = paper,
        paper_root = paper_root,
        alias      = alias,
        source     = source,
        target     = target,
        proactive  = import_module(chat.__package__ + ".life.proactive"),
    )


async def _seed_history(channels, p):
    from plugins.xiaoqing_memory.model import Page, PageLine

    say = channels.say
    ctx = p.context("qq")
    source, target = p.source, p.target
    memory, remember = p.memory, p.remember
    sync, state, chat_context = p.sync, p.state, p.context
    paper, paper_root = p.paper, p.paper_root
    alias_note = await remember("tg", source, "喜欢拍月亮")
    await remember("qq", target, "喜欢看星图")
    assert "我也喜欢" in await say("qq", "昨晚看到了月亮", 801)
    await sync.push_pending(ctx, state, target, bot_name="小青")
    assert any(e.text == "昨晚看到了月亮" and e.seq for e in memory.events.events(target))
    assert "拍到了" in await say("tg", "我买了望远镜", 802)
    await sync.push_pending(chat_context("tg"), state, source, bot_name="小青")
    before = len(memory.events.events(source))
    assert before >= 3
    paper.save_candidates(paper_root, "2026-01-01", [{"arxiv_id": "2601.00001", "title": "星图"}])
    assert "记下了" in await say("tg", "/arxiv feedback 1 相关")
    memory.put_page(
        Page(
            subject  = "person:tg:456",
            scope    = source,
            sections = {"stable": (PageLine("喜欢拍月亮", (alias_note,)),)},
        )
    )
    assert "打开了" in await say("tg", "/companion on")


async def _merge_after_conflict(channels, p):
    import sqlite3

    app, say = channels.app, channels.say
    alias, source = p.alias, p.source
    memory   = p.memory
    before   = len(memory.events.events(source))
    schedule = await app._create_user_schedule(alias, {"at": time.time() + 4000}, "主账号投递", {})
    assert "已添加" in await say("tg", "/paper note paper 副账号笔记")
    ads = app.plugin_manager.get("ads_paper").module.PaperStorage(
        app.plugin_manager.build_context("ads_paper").data_dir
    )
    pet_db = app.plugin_manager.build_context("qingpet").data_dir / "qingpet" / "qingpet.db"
    with closing(sqlite3.connect(pet_db)) as conn, conn:
        for owner in (alias, "qq:123"):
            conn.execute(
                "INSERT INTO pets(user_id,group_id,name,stage) VALUES (?,77,?,'幼年')",
                (owner, owner),
            )
    code    = await channels.issue_code()
    refused = await say("tg", "/link " + code)
    assert all(
        name in refused
        for name in (
            "xiaoqing_memory",
            "xiaoqing_chat",
            "arxiv_filter",
            "xiaoqing_companion",
            "ads_paper",
            "qingpet",
            "user_schedules",
        )
    ), refused
    assert app.identity_service.resolve(alias) == alias
    assert "冲突" in await say("tg", "/link " + code + " --merge")
    assert app.identity_service.resolve(alias) == alias
    assert len(memory.events.events(source)) == before and ads.get_paper_notes("paper", alias)
    assert app.user_schedules.entries(alias)[0]["id"] == schedule["id"]
    with closing(sqlite3.connect(pet_db)) as conn, conn:
        assert conn.execute("SELECT count(*) FROM pets WHERE group_id=77").fetchone()[0] == 2
        conn.execute("UPDATE pets SET group_id=78 WHERE user_id=?", (alias,))
    result = await say("tg", "/link " + code + " --merge")
    assert "已绑定" in result, result
    assert ads.get_paper_notes("paper", "qq:123")[0]["content"] == "副账号笔记"
    assert app.user_schedules.entries("qq:123")[0]["owner"] == "qq:123"
    with closing(sqlite3.connect(pet_db)) as conn, conn:
        assert conn.execute("SELECT count(*) FROM pets WHERE user_id='qq:123'").fetchone()[0] == 2
    await app._run_user_schedule(schedule["id"])
    assert channels.qq_messages[-1]["user_id"] == 123 and "主账号" in str(
        channels.qq_messages[-1]["message"]
    )


async def _check_shared_chat(channels, p):
    app, say, model = channels.app, channels.say, channels.model
    target, source = p.target, p.source
    state, memory, ctx = p.state, p.memory, p.context("qq")
    paper, paper_root = p.paper, p.paper_root
    assert not paper.read_feedback(paper_root, source)
    assert len(paper.read_feedback(paper_root, target)) == 1
    assert not state.memory_store.get(source)
    assert not (ctx.data_dir / f"{source}.json").exists()
    assert [m.content for m in state.memory_store.get(target) if m.role == "user"] == [
        "昨晚看到了月亮",
        "我买了望远镜",
    ]
    companion = app.plugin_manager.get("xiaoqing_companion").module
    book      = app.plugin_manager.build_context(
        "xiaoqing_companion", 123, None, principal=ctx.principal
    )
    book.caller = "arxiv_filter"
    offered     = await companion.offer(
        {"scope": target, "kind": "paper", "title": "月亮星图", "dedupe_key": "moon"}, book
    )
    state.proactive_state.record(
        target, ts=time.time() - 1, day="today", offers=[(offered["id"], "月亮星图")]
    )
    answer = await say("tg", "月亮星图怎么用", 801)
    assert "一起看" in answer and "[sticker]" not in answer and "表情" not in answer
    assert "昨晚看到了月亮" in model.calls_of("reply")[-1].text
    assert "想发内置表情" not in model.calls_of("reply")[-1].text
    await p.sync.push_pending(p.context("tg"), state, target, bot_name="小青")
    history = state.memory_store.get(target)
    assert len({m.local_id for m in history}) == len(history)
    assert {m.channel_id for m in history if str(m.message_id) == "801"} == {"qq", "tg"}
    saved = [e for e in memory.events.events(target) if e.text == "月亮星图怎么用"]
    assert len(saved) == 1 and saved[0].seq and saved[0].user_id == "qq:123"
    active = state.proactive_state.get(target)
    assert (saved[0].refs["channel_id"], saved[0].refs["target_id"]) == ("tg", "456")
    assert sum(map(sum, active.rhythm)) >= 1
    with owner_context(app.identity_service.resolve):
        assert p.proactive.route_is_current(target, source)
    status = await say("tg", "/companion")
    assert (
        "账本 u-2-qq-gezdg" in status and "arxiv_filter · paper：说了 1 次，有人接 1 次" in status
    )
    assert "账本 u-2-qq-gezdg" in await say("qq", "/companion")


async def _check_group_attribution(channels, p):
    from plugins.xiaoqing_memory.scopes import event_visible, note_visible

    target, source, memory, remember = p.target, p.source, p.memory, p.remember
    await remember("tg", source, "喜欢红色星云")
    assert {e.text for e in memory.events.events(target)} >= {
        "喜欢拍月亮",
        "喜欢看星图",
        "喜欢红色星云",
    }
    assert memory.events.events(source) == []
    assert {n.subject for n in memory.notes(target).values() if n.kind == "person.pref"} == {
        "person:qq:123"
    }
    for channel, scope in (("qq", target), ("tg", source)):
        found = await p.context(channel).capabilities.memory.recall(
            {
                "scope"  : scope,
                "speaker": {"user_id": 123 if channel == "qq" else "456"},
                "query"  : "月亮",
            }
        )
        assert "喜欢拍月亮" in str(found), found
    group_scope = format_scope("tg", "group", "-77")
    group_note  = await remember("tg", group_scope, "喜欢在群里聊观测", "-77")
    note        = memory.note(group_scope, group_note)
    event       = memory.events.events(group_scope)[0]
    assert note.subject == "person:qq:123" and event.user_id == "qq:123"
    assert note_visible(note, target) and event_visible(event, target)
    for other in (private_scope(456), format_scope("bridge", "private", "456")):
        assert not note_visible(note, other) and not event_visible(event, other)
    await check_group_sync(channels.app, p.chat, p.context, p.state, p.sync, memory, group_scope)
    assert await deliver_outcome(
        p.context("tg", "-77"), ChatRef("456", "-77", "tg"), Outcome("已完成"), mention=True
    )
    assert channels.telegram_messages[-1] == {"chat_id": "-77", "text": "@456 已完成"}
    return group_scope


async def test_cross_channel_history_reminder_and_web_session_after_unlink(
    linked_app, profiles, monkeypatch
):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    import httpx

    from tests.helpers.pendo_test_support import freeze_pendo_reminder_clock

    await _seed_history(linked_app, profiles)
    await _merge_after_conflict(linked_app, profiles)
    await _check_shared_chat(linked_app, profiles)
    group_scope = await _check_group_attribution(linked_app, profiles)

    app, say = linked_app.app, linked_app.say
    qq_messages, telegram_messages = linked_app.qq_messages, linked_app.telegram_messages
    target, source = profiles.target, profiles.source
    state, memory = profiles.state, profiles.memory
    noon = datetime(2031, 6, 20, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
    freeze_pendo_reminder_clock(monkeypatch, noon)
    await check_reminder_delivery(app, say, noon + timedelta(minutes=29))
    assert qq_messages[-1]["user_id"] == 123 and "跨端观测" in str(qq_messages[-1])
    await say("tg", "/pendo web token")
    pendo_code = telegram_messages[-2]["text"]
    await say("tg", "/companion web")
    assert f"{app.web.url}/xiaoqing/" in telegram_messages[-1]["text"]
    async with httpx.AsyncClient(base_url=app.web.url, trust_env=False) as browser:
        for code in (telegram_messages[-2]["text"], pendo_code):
            login = await browser.post("/session", json={"code": code})
            assert login.json()["data"]["owner_id"] == "qq:123", login.text
        for page in ("/", "/xiaoqing/"):
            assert (await browser.get(page)).status_code == 200
        view = (await browser.get("/xiaoqing/api/overview")).json()["data"]
        assert view["ledger"]["scope"] == target and view["ledger"]["enabled"]
        assert view["memory"]["scope"] == target
        assert any(
            row["text"] == "喜欢拍月亮"
            for section in view["memory"]["page"]["sections"]
            for row in section["items"]
        )
        assert "已重置：" in await say("tg", "/xc reset")
        assert not state.memory_store.get(target) and not state.memory_store.get(source)
        assert not memory.events.events(target) and not profiles.paper.read_feedback(
            profiles.paper_root, target
        )
        with owner_context(app.identity_service.resolve):
            state.memory_store.append(
                group_scope, role="user", name="甲", user_id="456", local_id="m4", content="解绑前"
            )
        await check_reminder_delivery(app, say, noon + timedelta(minutes=30), unlink=True)
        assert qq_messages[-1]["user_id"] == 123 and "跨端观测" in str(qq_messages[-1])
        assert not profiles.proactive.route_is_current(target, source)
        state.memory_store.append(
            group_scope, role="user", name="甲", user_id="456", local_id="m5", content="解绑后"
        )
        await profiles.sync.push_pending(
            profiles.context("tg", "-77"), state, group_scope, bot_name="小青"
        )
        assert [e.user_id for e in memory.events.events(group_scope)[-2:]] == ["qq:123", "tg:456"]
        independent = (await browser.get("/xiaoqing/api/overview")).json()["data"]
        assert independent["memory"]["scope"] == source and all(
            row["text"] != "喜欢拍月亮"
            for section in independent["memory"]["page"]["sections"]
            for row in section["items"]
        )
        assert independent["ledger"]["scope"] == source and not independent["ledger"]["enabled"]


async def test_switching_the_primary_moves_deliveries_and_keeps_everyone_signed_in(
    linked_app, profiles, monkeypatch
):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    import httpx

    from tests.helpers.pendo_test_support import freeze_pendo_reminder_clock

    app, say = linked_app.app, linked_app.say
    identity, memory = app.identity_service, profiles.memory
    new, old = profiles.source, profiles.target

    # QQ 是主账号，Telegram 和自定义通道是副账号
    assert "打开了" in await say("qq", "/companion on")
    await say("tg", "/link " + await linked_app.issue_code())
    _, code = identity.registry.command("qq:123", "link", "", {}, None)
    identity.registry.command("bridge:abc", "link", code, {}, None)
    _, unused = identity.registry.command("qq:123", "link", "", {}, None)
    assert "已添加" in await say("qq", "/paper note paper 主账号笔记")
    group = format_scope("tg", "group", "-77")
    notes = {
        scope: await profiles.remember("tg", scope, "喜欢拍月亮", peer)
        for scope, peer in ((new, None), (group, "-77"))
    }
    task = await app._create_user_schedule("qq:123", {"at": time.time() + 4000}, "到点", {})
    noon = datetime(2031, 6, 20, 12, tzinfo=ZoneInfo("Asia/Shanghai"))
    freeze_pendo_reminder_clock(monkeypatch, noon)

    codes = []
    for channel, received in (("qq", linked_app.qq_messages), ("tg", linked_app.telegram_messages)):
        await say(channel, "/pendo web token")
        codes.append(
            received[-2]["message"][0]["data"]["text"] if channel == "qq" else received[-2]["text"]
        )
    await say("qq", "/pendo web widget-token")
    widget         = linked_app.qq_messages[-2]["message"][0]["data"]["text"].splitlines()[1]
    widget_headers = {"Authorization": f"Bearer {widget}"}
    async with (
        httpx.AsyncClient(base_url=app.web.url, trust_env=False) as qq_browser,
        httpx.AsyncClient(base_url=app.web.url, trust_env=False) as tg_browser,
    ):
        browsers = (qq_browser, tg_browser)
        for browser, login in zip(browsers, codes, strict=True):
            session = (await browser.post("/session", json={"code": login})).json()["data"]
            assert session["owner_id"] == "qq:123"

        assert "主账号已换成 tg:456" in await say("tg", "/link primary")

        assert identity.registry.aliases("tg:456") == ["bridge:abc", "qq:123"]
        for browser in browsers:
            assert (await browser.get("/session")).json()["data"]["owner_id"] == "tg:456"
        view = (await qq_browser.get("/xiaoqing/api/overview")).json()["data"]
        assert view["ledger"]["scope"] == view["memory"]["scope"] == new
        assert view["ledger"]["enabled"]
        summary = await qq_browser.get("/api/widget/summary", headers=widget_headers)
        assert summary.status_code == 200, "以前发出去的小组件令牌照常可用"

    # 数据归新主账号，Telegram 群里以前记的也一样；作废的认领码不能再用
    ads = app.plugin_manager.get("ads_paper").module.PaperStorage(
        app.plugin_manager.build_context("ads_paper").data_dir
    )
    assert ads.get_paper_notes("paper", "tg:456")[0]["content"] == "主账号笔记"
    assert memory.events.events(old) == []
    for scope, note in notes.items():
        assert memory.note(scope, note).subject == "person:tg:456"
        assert {event.user_id for event in memory.events.events(scope)} == {"tg:456"}
    with pytest.raises(ValueError, match="认领码"):
        identity.registry.command("bridge:other", "link", unused, {}, None)

    # 定时任务和提醒发到 Telegram，命令仍在哪端发就回哪端
    await app._run_user_schedule(task["id"])
    assert linked_app.telegram_messages[-1] == {"chat_id": "456", "text": "到点"}
    await check_reminder_delivery(app, say, noon + timedelta(minutes=29), channel="tg")
    reminder = linked_app.telegram_messages[-1]
    assert reminder["chat_id"] == "456" and "跨端观测" in reminder["text"]
    assert f"账本 {new}：开着" in await say("qq", "/companion")
    assert f"账本 {new}：开着" in await say("tg", "/companion")

    # 主账号写明账号换回去，再解绑：只有配置里写了的 QQ 还是管理员
    assert identity.is_admin("123", "qq") and identity.is_admin("456", "tg")
    assert "主账号已换成 qq:123" in await say("tg", "/link primary qq:123")
    assert app.user_schedules.entries("tg:456") == []
    assert "主账号已换成 tg:456" in await say("qq", "/link primary tg:456")
    assert "已解除" in await say("tg", "/unlink qq:123")
    assert identity.is_admin("123", "qq") and not identity.is_admin("456", "tg")
    assert not identity.is_admin("abc", "bridge")


async def check_group_sync(app, chat, chat_context, state, sync, memory, scope):
    import time

    from plugins.xiaoqing_memory.consolidate.extract import parse

    system = app.identity_service.issue(kind="scheduled_system", schedule_delivery="silent")
    scheduled = app.plugin_manager.build_context("xiaoqing_chat", principal=system)
    store = state.memory_store
    for index, statement in enumerate(("我喜欢天文摄影", "我喜欢深空观测"), 1):
        store.append(
            scope, role="user", name="甲", user_id="456", local_id=f"m{index}", content=statement
        )
        store.persist(scope)
        if index == 1:
            await chat.scheduled_memory_sync(scheduled)
        else:
            store.append(
                scope, role="user", name="乙", user_id="789", local_id="m3", content="一起去吧"
            )
            await sync.push_pending(chat_context("tg", "-77", "789"), state, scope, bot_name="小青")
        event = next(e for e in memory.events.events(scope) if e.text == statement)
        assert event.user_id == "qq:123"
        result = parse(
            {
                "notes": [
                    {
                        "kind"  : "person.fact",
                        "about" : "qq:123",
                        "text"  : statement,
                        "quote" : statement,
                        "source": f"e{event.seq}",
                    }
                ]
            },
            scope = scope,
            batch = [event],
            known = {},
            now   = time.time(),
        )
        assert result.added and result.added[0].subject == "person:qq:123"
        memory.put_notes(scope, result.added)
        for channel in ("tg", "qq"):
            ctx      = chat_context(channel)
            recalled = await ctx.capabilities.memory.recall(
                {
                    "scope"  : ctx.principal.scope,
                    "query"  : statement,
                    "speaker": {"user_id": ctx.principal.user_id},
                }
            )
            assert statement in str(recalled), recalled
    assert memory.events.events(scope)[-1].user_id == "tg:789"


async def check_reminder_delivery(app, say, start, *, channel="qq", unlink=False):
    event = {
        "kind"          : "single",
        "title"         : "跨端观测",
        "start_time"    : start.strftime("%Y-%m-%dT%H:%M"),
        "remind_offsets": ["提前30分钟"],
    }
    reply = await say("tg", "/pendo event record " + json.dumps(event, ensure_ascii=False))
    if unlink:
        assert "冲突" in reply
        reply = await say("tg", "是")
        assert "解除" in await say("tg", "/unlink")
    pendo = app.plugin_manager.get("pendo").module
    principal = app.identity_service.issue(kind="scheduled_system", schedule_delivery="targeted")
    ctx = app.plugin_manager.build_context("pendo", principal=principal)
    deliveries = await pendo.scheduled(ctx)
    assert deliveries and deliveries[0].target.channel_id == channel, reply
    await app._deliver_schedule_result(deliveries, "pendo", principal, "test-reminder")


async def test_second_adapter_failure_releases_first_listener(temp_app_root, unused_tcp_port):
    config_file = temp_app_root / "config/config.json"
    config = json.loads(config_file.read_text(encoding="utf-8"))
    config["channels"] = {
        "bridge"  : {"type": "generic", "listen": f"http://127.0.0.1:{unused_tcp_port}"},
        "telegram": {"type": "telegram"},
    }
    config_file.write_text(json.dumps(config), encoding="utf-8")
    (temp_app_root / "config/secrets.json").write_text(
        json.dumps({"channels": {"bridge": {"inbound_token": "test"}}}), encoding="utf-8"
    )
    app = XiaoQingApp(temp_app_root)
    with pytest.raises(ValueError, match="bot_token"):
        await app.start()
    await app.stop()
    assert not app.shutdown_errors
    async with await asyncio.start_server(lambda _r, _w: None, "127.0.0.1", unused_tcp_port):
        pass


@pytest.mark.parametrize("kind", ["telegram", "generic"])
async def test_single_channel_boot_imports_only_selected_transport(
    temp_app_root, unused_tcp_port, kind
):
    import subprocess
    import sys

    async def get_me(_request):
        return web.json_response({"ok": True, "result": {"id": 42, "username": "test_bot"}})

    upstream = web.Application()
    upstream.router.add_post("/botTEST/getMe", get_me)
    async with TestServer(upstream) as remote:
        listen   = f"http://127.0.0.1:{unused_tcp_port}"
        settings = (
            {"type": "generic", "listen": listen}
            if kind == "generic"
            else {
                "type"          : "telegram",
                "mode"          : "webhook",
                "api_base"      : str(remote.make_url("")).rstrip("/"),
                "webhook_listen": listen,
            }
        )
        (temp_app_root / "config/config.json").write_text(
            json.dumps({"channels": {"primary": settings}}), encoding="utf-8"
        )
        (temp_app_root / "config/secrets.json").write_text(
            json.dumps(
                {
                    "channels": {
                        "primary": {
                            "bot_token"           : "TEST",
                            "webhook_secret_token": "test",
                            "inbound_token"       : "test",
                        }
                    }
                }
            ),
            encoding="utf-8",
        )
        script = """
import asyncio, sys
from pathlib import Path
from core.app import XiaoQingApp
async def boot():
    app = XiaoQingApp(Path(sys.argv[1]))
    await app.start()
    try:
        assert list(app.channel_manager.adapters) == ["primary"]
        assert app.channel_manager.adapters["primary"].platform == sys.argv[2]
        assert not [name for name in sys.modules if name.startswith("core.channels.onebot")]
    finally:
        await app.stop()
    assert not app.shutdown_errors
asyncio.run(boot())
"""
        done = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", script, str(temp_app_root), kind],
            capture_output = True,
            timeout        = 30,
        )
        assert done.returncode == 0, done.stderr.decode(errors="replace")
