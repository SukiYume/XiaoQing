"""忘掉一个范围：一处触发（``/xc 重置``），磁盘上每个声明了 ``forget`` 的插件都清；清不掉的和没加载的
记下，加载着的到点重试，没加载的等它加载时清。

前几个用例装的是测试插件：一个只有 ``/xc`` 命令、经 ``capabilities.scope_forget`` 触发的聊天替身，和
Core 不认识的几个存数据的插件。最后一个用例装随仓库发行的八个插件，把同一个人的数据写满，重置一次：
各处都查不到他的数据，数据根下每个文件（``.bak`` 也算）里也找不到他的 QQ 号，只剩挡住重置前开始的
写入的两份代际记录；另一个人的照旧。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import time
from pathlib import Path
from typing import Any

import pytest

import tests.helpers.app_test_support as _fixture_support
from core.app_forget import FORGET_PENDING_FILE, FORGET_RETRY_JOB, FORGET_RETRY_SECONDS
from core.atomic_store import AtomicJsonStore
from core.models import PluginManifest
from core.user_schedules import UserScheduleLimits
from plugins.xiaoqing_agent.approvals import Approval
from tests.helpers.app_test_support import (
    PROBE,
    XiaoQingApp,
    load_plugin_dir,
    load_shipped_plugin,
    load_test_plugin,
)
from tests.helpers.plugin_manager_test_support import write_plugin

temp_app_root                               = _fixture_support.temp_app_root
_isolate_process_global_plugin_import_state = (
    _fixture_support._isolate_process_global_plugin_import_state
)

ME, FRIEND, MEMBER = 10001, 10002, 10003
GROUP = 20001

# 聊天替身：/xc reset（私聊）和 /xc reset confirm（群里，只给群管理员）都交给 Core 忘掉这个会话，
# 回复写出这次没清成的和没加载的插件名。
CHAT_SOURCE = """
async def handle(command, args, event, context):
    service = context.capabilities.scope_forget
    if service is None:
        return [{"type": "text", "data": {"text": "denied"}}]
    outcome = await service.forget()
    text = "failed:" + ",".join(outcome.failed) + " unloaded:" + ",".join(outcome.unloaded)
    return [{"type": "text", "data": {"text": text}}]
"""
CHAT_COMMANDS = [
    {
        "name"       : "xc",
        "triggers"   : ["xc"],
        "help"       : "测试命令",
        "effect"     : "write",
        "subcommands": [
            {
                "name"       : "reset",
                "help"       : "重置",
                "usage"      : "/xc reset",
                "subcommands": [
                    {
                        "name"      : "confirm",
                        "help"      : "确认",
                        "usage"     : "/xc reset confirm",
                        "permission": "group_admin",
                        "contexts"  : ["group"],
                    }
                ],
            }
        ],
    }
]
# 存了分人数据的插件：记下被要求忘掉的范围；flaky_demo 第一次清不掉，sleeping_demo 重置时是关着的。
STEADY_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def forget(scope, context):
    PROBE.log("steady").append((scope, context.principal.kind))
"""
FLAKY_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def forget(scope, context):
    PROBE.log("flaky").append(scope)
    if len(PROBE.log("flaky")) == 1:
        raise OSError("disk is busy")
"""
SLEEPING_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def forget(scope, context):
    PROBE.log("sleeping").append(scope)
"""


def _isolated_with_chat_route(app: XiaoQingApp) -> None:
    """不跑插件的定时任务；聊天的 /xc 处理器要能解析出 chat 路由（不会真的调用模型）。"""

    config = {
        **app.config_manager.config,
        "enable_plugin_schedules": False,
        "ai"                     : {
            "providers": {"fake": {"api_base": "http://127.0.0.1:9", "endpoint_path": "/chat"}},
            "models": {"fake-text": {"provider": "fake", "model": "fake", "modalities": ["text"]}},
        },
        "plugins": {
            "xiaoqing_chat": {"ai": {"routes": {"chat": {"models": ["fake-text"]}}}},
            # 端口不合法时不开网页，测试不占本机端口
            "xiaoqing_life": {"web_port": 0},
        },
    }
    secrets = {
        **app.config_manager.secrets,
        "ai": {"providers": {"fake": {"api_key": "<FAKE_API_KEY>"}}},
    }
    app.config_manager._replace_snapshot(config, secrets)


async def _say(
    app: XiaoQingApp, text: str, user_id: int, group_id: int | None = None, role: str = "member"
) -> str:
    reply = await app.dispatcher.run_command_text(
        text, user_id=user_id, group_id=group_id, request_id=None, group_role=role
    )
    return "".join(str(segment["data"].get("text", "")) for segment in reply)


def _pending(app: XiaoQingApp) -> dict[str, list[str]]:
    path = app.plugin_manager.data_root / FORGET_PENDING_FILE
    return json.loads(path.read_text(encoding="utf-8"))["pending"] if path.exists() else {}


async def _install(app: XiaoQingApp) -> None:
    await load_test_plugin(
        app, "xiaoqing_chat", CHAT_SOURCE, commands=CHAT_COMMANDS, capabilities=["forget_scope"]
    )
    await load_test_plugin(app, "steady_demo", STEADY_SOURCE, forget="forget")
    await load_test_plugin(app, "flaky_demo", FLAKY_SOURCE, forget="forget")


@pytest.mark.asyncio
@pytest.mark.unit
async def test_reset_reaches_every_declared_plugin_with_the_permission_of_reset(
    temp_app_root: Path,
) -> None:
    app = XiaoQingApp(temp_app_root)
    try:
        await _install(app)
        later = time.time() + 3600
        for owner in (ME, FRIEND):
            app.user_schedules.create(
                owner,
                {"at": later},
                "查新文章",
                {},
                now      = time.time(),
                limits   = UserScheduleLimits(),
                timezone = "Asia/Shanghai",
            )

        # 私聊里谁都能重置自己的；范围是 Core 按主体定的，Core 自己删掉他的定时任务
        assert await _say(app, "/xc reset", ME) == "failed:flaky_demo unloaded:"
        assert PROBE.log("steady") == [(f"u{ME}", "lifecycle")]
        assert app.user_schedules.entries(ME) == []
        assert len(app.user_schedules.entries(FRIEND)) == 1

        # 群里要群主、群管理员或 Bot 管理员确认；普通成员连处理器都到不了
        assert "denied" not in await _say(app, "/xc reset confirm", MEMBER, GROUP)
        assert [scope for scope, _kind in PROBE.log("steady")] == [f"u{ME}"]
        assert await _say(app, "/xc reset confirm", MEMBER, GROUP, "admin") == "failed: unloaded:"
        assert [scope for scope, _kind in PROBE.log("steady")] == [f"u{ME}", f"g{GROUP}"]
        assert _pending(app) == {"flaky_demo": [f"u{ME}"]}
    finally:
        await app.scheduler.shutdown_async()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_a_loaded_plugin_that_failed_is_retried_on_the_timer(temp_app_root: Path) -> None:
    app = XiaoQingApp(temp_app_root)
    try:
        await _install(app)
        assert await _say(app, "/xc reset", ME) == "failed:flaky_demo unloaded:"
        assert _pending(app) == {"flaky_demo": [f"u{ME}"]}
        assert app.scheduler.scheduler is not None
        job = app.scheduler.scheduler.get_job(FORGET_RETRY_JOB)
        assert job.next_run_time.timestamp() == pytest.approx(
            time.time() + FORGET_RETRY_SECONDS, abs=5
        )

        # 到点的重试：这一次清掉了，待清表空了，备份里也不再记着
        await job.func()
        assert _pending(app) == {}
        backup = app.plugin_manager.data_root / f"{FORGET_PENDING_FILE}.bak"
        assert f"u{ME}" not in backup.read_text(encoding="utf-8")
        assert PROBE.log("flaky") == [f"u{ME}", f"u{ME}"]
        assert PROBE.log("steady") == [(f"u{ME}", "lifecycle")], "清成了的不再重复"
    finally:
        await app.scheduler.shutdown_async()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_an_unloaded_plugin_that_stored_data_owes_the_scope_until_it_loads(
    temp_app_root: Path,
) -> None:
    app = XiaoQingApp(temp_app_root)
    try:
        await load_test_plugin(
            app, "xiaoqing_chat", CHAT_SOURCE, commands=CHAT_COMMANDS, capabilities=["forget_scope"]
        )
        await load_test_plugin(app, "steady_demo", STEADY_SOURCE, forget="forget")
        manager = app.plugin_manager
        # sleeping_demo 跑过、往自己的数据目录里存过东西后被关掉；blank_demo 一直关着，没存过数据
        await load_test_plugin(app, "sleeping_demo", SLEEPING_SOURCE, forget="forget")
        notes = manager.build_context("sleeping_demo").data_dir / "notes.json"
        notes.write_text("{}", encoding="utf-8")
        for name in ("sleeping_demo", "blank_demo"):
            await load_plugin_dir(
                manager,
                write_plugin(manager, name, SLEEPING_SOURCE, forget="forget", enabled=False),
            )
            assert manager.get(name) is None

        # 关着、存过数据的不调用，直接记下；没存过数据的没有东西可忘，不记也不算
        assert await _say(app, "/xc reset", ME) == "failed: unloaded:sleeping_demo"
        assert _pending(app) == {"sleeping_demo": [f"u{ME}"]}

        # 只欠着没加载的插件时不排定时重试；到点的重试也只试加载着的
        assert app.scheduler.scheduler is not None
        assert app.scheduler.scheduler.get_job(FORGET_RETRY_JOB) is None
        await app._retry_forgets()
        assert _pending(app) == {"sleeping_demo": [f"u{ME}"]}

        # 打开它：加载时马上重试，欠着的清掉
        await load_plugin_dir(
            manager, write_plugin(manager, "sleeping_demo", SLEEPING_SOURCE, forget="forget")
        )
        async with asyncio.timeout(5):
            while _pending(app):
                await asyncio.sleep(0.01)
        assert PROBE.log("sleeping") == [f"u{ME}"]
        assert PROBE.log("steady") == [(f"u{ME}", "lifecycle")]
    finally:
        await app.scheduler.shutdown_async()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_forget_entries_are_checked_at_load_and_only_chat_may_trigger(
    temp_app_root: Path,
) -> None:
    for invalid in ({"forget": "_private"}, {"forget": "two words"}):
        with pytest.raises(ValueError):
            PluginManifest.model_validate({"name": "steady_demo", **invalid})
    with pytest.raises(ValueError):
        PluginManifest(name="steady_demo", capabilities=["forget_scope"])

    app = XiaoQingApp(temp_app_root)
    try:
        plugin_dir = app.plugins_dir / "missing_demo"
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "plugin.json").write_text(
            json.dumps({"name": "missing_demo", "entry": "main.py", "forget": "forget"}),
            encoding="utf-8",
        )
        (plugin_dir / "main.py").write_text("", encoding="utf-8")
        await load_plugin_dir(app.plugin_manager, plugin_dir)
        assert app.plugin_manager.get("missing_demo") is None, "声明了入口却没有这个函数，不加载"
    finally:
        await app.scheduler.shutdown_async()


# ──────────────────── 随仓库发行的八个插件 ────────────────────

SHIPPED = (
    "xiaoqing_memory",
    "xiaoqing_companion",
    "arxiv_filter",
    "ads_paper",
    "xiaoqing_agent",
    "codex",
    "xiaoqing_chat",
    "xiaoqing_life",
)


def _context(app: XiaoQingApp, plugin: str, user_id: int) -> Any:
    principal = app.issue_user_principal(
        {"sender": {"user_id": user_id}}, user_id=user_id, group_id=None, is_private=True
    )
    return app.plugin_manager.build_context(plugin, user_id, None, None, principal)


async def _fill(app: XiaoQingApp, user_id: int) -> None:
    """把 ``user_id`` 的数据写进八个插件，各走它们自己的入口或存储。"""

    scope   = f"u{user_id}"
    chat    = app.plugin_manager.get("xiaoqing_chat").module
    context = _context(app, "xiaoqing_chat", user_id)
    package = chat.__name__.rsplit(".", 1)[0]

    # 聊天：会话历史、节律、学习水位和反思队列、推送记录、请她看的视频
    state = chat.bound_state(context)
    state.memory_store.append(
        scope, role="user", name="阿梨", user_id=user_id, content="我在写论文"
    )
    state.proactive_state.record(f"private:{user_id}", ts=time.time(), day="2026-11-26", text="早")
    state.bw_recorder.set_last_time(scope, time.time())
    state.bw_tracker_store.set_tracker(scope, "e1")
    push = importlib.import_module(f"{package}.life.push_log").Push
    state.push_log.append(
        scope, push(ts=time.time(), source="arxiv_filter", local_id="m0", text="推荐")
    )
    await importlib.import_module(f"{package}.life.watch_requests").remember(
        context, "w1", {"user_id": user_id, "sender": {"nickname": "阿梨"}}
    )
    # 统一记忆接收这个会话的事件，保存自我记录和到期事项。
    client = importlib.import_module(f"{package}.memory.client")
    pushed = await client.push_pending(context, state, scope, bot_name="小青")
    assert pushed is not None and pushed["seqs"]
    memory = app.plugin_manager.get("xiaoqing_memory").module
    store  = memory.get_runtime(_context(app, "xiaoqing_memory", user_id)).store
    note   = importlib.import_module(f"{memory.__package__}.model").Note
    store.put_notes(
        scope,
        [
            note(
                id      = f"state.{user_id}",
                scope   = scope,
                kind    = "self.state",
                subject = "self",
                text    = "在写论文",
            ),
            note(
                id      = f"loop.{user_id}",
                scope   = scope,
                kind    = "person.loop",
                subject = f"person:{user_id}",
                text    = "周五答辩",
            ),
        ],
    )

    # 账本、论文反馈、作者身份和研究兴趣：都走命令
    assert "打开了" in await _say(app, "/companion on", user_id)
    arxiv = app.plugin_manager.get("arxiv_filter").module
    arxiv.feedback.record_feedback(
        _context(app, "arxiv_filter", user_id).data_dir,
        scope,
        {"arxiv_id": "2511.00001", "title": "T", "verdict": "relevant", "at": 1.0, "words": "好"},
    )
    await _say(app, "/paper me 0000-0002-1825-0097", user_id)
    await _say(app, "/paper topics add fast radio burst", user_id)

    # agent：一条待批准项和这一串的免问清单；Core：他的定时任务
    approvals = (
        app.plugin_manager.get("xiaoqing_agent")
        .module.get_runtime(_context(app, "xiaoqing_agent", user_id))
        .approvals
    )
    await approvals.add(_approval(user_id), time.time())
    await approvals.exempt(user_id, "s1", "xiaoqing_companion.companion.on")
    app.user_schedules.create(
        user_id,
        {"at": time.time() + 3600},
        "查新文章",
        {},
        now      = time.time(),
        limits   = UserScheduleLimits(),
        timezone = "Asia/Shanghai",
    )

    # 停用功能留下的旧文件：人物资料和各会话共用的自我陈述
    data_dir = context.data_dir
    profile  = AtomicJsonStore(data_dir / "person_profiles" / scope / f"{user_id}.json")
    profile.write_with_backup({"chat_id": scope, "subject_id": user_id})
    timeline = AtomicJsonStore(data_dir / "life" / "self_timeline.json")
    timeline.write_with_backup([*timeline.read([]), {"chat_id": scope, "text": "在写论文"}])

    # 网上生活：他在私聊里发起的 /life watch
    life = app.plugin_manager.get("xiaoqing_life").module
    job  = {"key": f"0:{user_id}", "status": "completed", "text": "读过的内容"}
    await life.get_runtime(_context(app, "xiaoqing_life", user_id)).store.mutate(
        lambda s: s.state.setdefault("video_jobs", []).append(job)
    )

    # Codex：agent 在这个私聊用的会话，删过一次，留下了历史归档
    codex   = app.plugin_manager.get("codex").module
    label   = f"{codex.AGENT_SESSION_PREFIX}{scope}"
    manager = await codex.get_manager(_context(app, "codex", user_id))
    for _ in range(2):
        await manager.delete_session(label)
        assert "已创建" in await manager.create_session(label, None, user_id=user_id, group_id=None)


def _approval(user_id: int) -> Approval:
    return Approval(
        approval_id = "a1b2c3",
        owner       = user_id,
        chain       = "s1",
        task_id     = "t1",
        name        = "xiaoqing_command",
        args        = {"command": "/companion off"},
        code        = "xiaoqing_companion.companion.off",
        effect      = "write",
        expires_at  = time.time() + 3600,
    )


async def _remaining(app: XiaoQingApp, user_id: int) -> dict[str, Any]:
    """各处还剩下 ``user_id`` 的什么；全空时每一项都是假值。"""

    scope   = f"u{user_id}"
    plugins = app.plugin_manager
    codex   = plugins.build_context("codex").data_dir
    chat    = plugins.get("xiaoqing_chat").module
    state   = chat.bound_state(_context(app, "xiaoqing_chat", user_id))
    memory  = plugins.get("xiaoqing_memory").module.get_runtime(
        _context(app, "xiaoqing_memory", user_id)
    )
    agent = plugins.get("xiaoqing_agent").module.get_runtime(
        _context(app, "xiaoqing_agent", user_id)
    )
    paper = plugins.get("ads_paper").module._get_storage(_context(app, "ads_paper", user_id))
    arxiv = plugins.get("arxiv_filter").module
    life  = plugins.get("xiaoqing_life").module.get_runtime(_context(app, "xiaoqing_life", user_id))
    old   = plugins.build_context("xiaoqing_chat").data_dir
    return {
        "videos"  : [r for r in life.store.state["video_jobs"] if r["key"] == f"0:{user_id}"],
        "profile" : (old / "person_profiles" / scope / f"{user_id}.json").exists(),
        "timeline": [
            entry
            for entry in AtomicJsonStore(old / "life" / "self_timeline.json").read([])
            if entry["chat_id"] == scope
        ],
        "memory": memory.store.events.events(scope),
        "notes" : memory.store.notes(scope),
        "ledger": (
            _context(app, "xiaoqing_companion", user_id).data_dir / "ledgers" / f"{scope}.json"
        ).exists(),
        "feedback": arxiv.feedback.read_feedback(
            _context(app, "arxiv_filter", user_id).data_dir, scope
        ),
        "chat"     : state.memory_store.get(scope),
        "rhythm"   : state.proactive_state.get(f"private:{user_id}").last_ts,
        "identity" : paper.get_identity(user_id),
        "topics"   : paper.get_topics(user_id),
        "approvals": await agent.approvals.pending(user_id, time.time()),
        "exempt"   : await agent.approvals.exemptions(user_id, "s1"),
        "schedules": app.user_schedules.entries(user_id),
        "codex"    : (codex / "session" / f"agent-{scope}").exists(),
    }


def _mentions(root: Path, user_id: int) -> set[str]:
    """数据根下路径或内容里出现 ``user_id`` 这个 QQ 号的文件（``.bak`` 也算），相对路径。

    号码前后不能紧挨字母、数字或小数点（时间戳、哈希里碰巧有这几位不算），前面可以带 ``u``。
    """

    number = re.compile(rf"(?<![0-9A-Za-z.])u?{user_id}(?![0-9A-Za-z])")
    found  = set()
    for path in root.rglob("*"):
        name = path.relative_to(root).as_posix()
        if path.is_file() and (
            number.search(name) or number.search(path.read_bytes().decode("utf-8", "ignore"))
        ):
            found.add(name)
    return found


@pytest.mark.asyncio
@pytest.mark.integration
async def test_one_reset_clears_the_person_from_every_shipped_plugin(temp_app_root: Path) -> None:
    app = XiaoQingApp(temp_app_root)
    _isolated_with_chat_route(app)
    try:
        for name in SHIPPED:
            await load_shipped_plugin(app, name)
        await _fill(app, ME)
        await _fill(app, FRIEND)
        before = await _remaining(app, ME)
        assert all(before.values()), before

        reply = await _say(app, "/xc 重置", ME)

        assert reply.startswith("✅"), reply
        left = await _remaining(app, ME)
        assert not any(left.values()), left
        assert all((await _remaining(app, FRIEND)).values()), "别人的数据不动"
        assert _pending(app) == {}
        # 备份和记账里也没有他：只剩挡住重置前开始的写入的代际记录（聊天的代际标记，记忆里这个
        # 范围的代际），删掉它们，重置前开始的任务就会把旧内容写回来
        assert _mentions(app.plugin_manager.data_root, ME) == {
            f"xiaoqing_chat/person_profiles/u{ME}/.generation",
            "xiaoqing_memory/state.json",
            "xiaoqing_memory/state.json.bak",
        }
    finally:
        for name in list(app.plugin_manager.list_plugins()):
            await app.plugin_manager.unload_plugin(name)
        await app.scheduler.shutdown_async()
