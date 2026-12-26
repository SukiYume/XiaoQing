"""插件入口：开关、按发起人权限做事、判断分流、当轮回复与 /agent 命令。"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.runtime.context import PluginContext
from core.sdk.ai import AIRequestError
from core.sdk.delivery import CommandOutcome, DeliverySegments
from core.sdk.message import PluginRequest
from core.sdk.router import build_command_catalog_node
from plugins.pendo.handlers.ledger import LedgerHandler
from plugins.xiaoqing_agent import main as agent_main
from plugins.xiaoqing_agent.approvals import Approval
from plugins.xiaoqing_agent.config import AgentConfig
from plugins.xiaoqing_agent.sessions import Session, SessionStore, settle_turn
from plugins.xiaoqing_agent.tasks import Actor, AgentTask, ChatRef
from tests.helpers import private_scope
from tests.helpers.app_test_support import configured_app, load_shipped_plugin, say
from tests.helpers.assertions import message_parts, text_segments_text
from tests.helpers.asyncio_tools import wait_until
from tests.helpers.pendo_test_support import managed_pendo_database, pendo_catalog
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.xiaoqing_agent_test_support import (
    ADMIN_ID,
    GROUP_ID,
    MEMBER_ID,
    FakeAI,
    agent_context,
    ai_response,
    run_unattended_schedule,
    script_model,
    sent_texts,
    tool_call,
)


def _catalog() -> tuple:
    return tuple(spec.catalog for spec in shipped_commands("xiaoqing_agent", agent_main.handle))


def _triage(action: str, **fields: str) -> dict:
    return ai_response(json.dumps({"action": action, **fields}, ensure_ascii=False))


@pytest.mark.parametrize("write", [False, True])
async def test_one_flow_for_reads_and_writes_with_a_persona_reply(tmp_path, write):
    """分流选服务 → 说明已在上下文 → 写出命令执行 → final_answer 按人设回复；查询和写入同一条路。"""

    root = build_command_catalog_node(
        "inventory",
        {
            "name"       : "stock",
            "triggers"   : ["stock"],
            "help"       : "管理库存",
            "subcommands": [
                {
                    "name"  : "save" if write else "list",
                    "help"  : "库存条目",
                    "usage" : "/stock save <标题>" if write else "/stock list",
                    "effect": "write" if write else "read",
                }
            ],
        },
        root=True,
    )
    runner = SimpleNamespace(
        run=AsyncMock(
            return_value=DeliverySegments(
                [{"type": "text", "data": {"text": "库存：甲，数量 1"}}],
                outcome=CommandOutcome("completed"),
            )
        )
    )
    catalog = [root]
    context = agent_context(tmp_path, catalog=catalog, command_runner=runner.run)

    def act(_route, messages, kwargs):
        assert root.children[0].usage in messages[0]["content"]
        assert {item["function"]["name"] for item in kwargs["tools"]} >= {
            "xiaoqing_command",
            "final_answer",
        }
        command = "/stock save 甲" if write else "/stock list"
        return ai_response("", [tool_call("xiaoqing_command", {"commands": [command]})])

    def persona(_route, messages, _kwargs):
        assert messages[-1]["role"] == "tool" and "库存：甲，数量 1" in messages[-1]["content"]
        reply = "甲记上了，1 个。" if write else "库存里就一样：甲，1 个。"
        return ai_response("", [tool_call("final_answer", {"text": reply, "state": "done"})])

    context.ai.script = [
        ai_response(json.dumps({"action": "task", "plugins": ["inventory"]})),
        act,
        persona,
    ]
    decision = await agent_main.handle_turn(
        _turn("保存甲" if write else "查看库存", phase="decide"), context
    )
    reply = await agent_main.handle_turn(
        _turn("保存甲" if write else "查看库存", phase="act", decision=decision["decision"]),
        context,
    )
    assert text_segments_text(reply["segments"]) == (
        "甲记上了，1 个。" if write else "库存里就一样：甲，1 个。"
    )
    assert len(context.ai.calls) == 3 and runner.run.await_count == 1
    # 同一会话换了插件声明，旧结果仍能引用，参数用法来自当前目录。
    revised = replace(root.children[0], usage=root.children[0].usage + " [位置]")
    catalog[0] = replace(root, children=(revised,))
    context.ai.script = [_triage("task"), ai_response("可以指定位置")]
    await agent_main.handle_turn(_turn("这个还能指定位置吗"), context)
    messages = context.ai.calls[-1][1]
    assert revised.usage in messages[0]["content"]
    assert "库存：甲，数量 1" in str(messages[1:])
    assert root.children[0].usage not in messages[1]["content"]
    assert not context.ai.script
    await agent_main.shutdown(context)


async def test_plugin_confirmation_is_a_normal_follow_up_in_the_same_session(tmp_path):
    command = "/reserve accept reservation-123"
    root    = build_command_catalog_node(
        "reservation",
        {
            "name"    : "reserve",
            "triggers": ["reserve"],
            "usage"   : "/reserve <动作>",
            "help"    : "预约服务",
            "effect"  : "write",
        },
        root=True,
    )
    runner = SimpleNamespace(
        run=AsyncMock(
            side_effect=[
                DeliverySegments(
                    [{"type": "text", "data": {"text": "预约甲需要确认，价格为 10。"}}],
                    outcome=CommandOutcome("incomplete", confirmation_command=command),
                ),
                DeliverySegments(
                    [{"type": "text", "data": {"text": "预约甲已成功。"}}],
                    outcome=CommandOutcome("completed"),
                ),
            ]
        )
    )
    context = agent_context(tmp_path, catalog=(root,), command_runner=runner.run)
    context.ai.script = [
        _triage("task"),
        ai_response("", [tool_call("xiaoqing_commands", {"query": "reserve"})]),
        ai_response("", [tool_call("xiaoqing_command", {"commands": ["/reserve create 甲"]})]),
        ai_response(
            "",
            [
                tool_call(
                    "final_answer", {"text": "预约甲要 10 元，确认预约吗？", "state": "needs_user"}
                )
            ],
        ),
    ]
    first = await agent_main.handle_turn(_turn("预约甲"), context)
    # 待确认回报里的交互提示不直接发给发起人，由执行阶段问清楚。
    assert text_segments_text(first["segments"]) == "预约甲要 10 元，确认预约吗？"
    # 当轮结果带着结局：聊天侧据此知道这是一句在等发起人回答的话。
    assert first["status"] == "needs_user"
    before = len(context.ai.calls)

    def run_confirmed(_route, messages, _kwargs):
        # 上一轮的冲突回报和插件给的确认命令都在会话里，模型照原样执行。
        assert command in str(messages[:-1])
        assert messages[-1]["content"].endswith("本轮原话：同意这个预约")
        return ai_response("", [tool_call("xiaoqing_command", {"commands": [command]})])

    context.ai.script = [_triage("task"), run_confirmed, ai_response("约好了，预约甲成功。")]
    confirmed         = await agent_main.handle_turn(_turn("同意这个预约"), context)
    assert text_segments_text(confirmed["segments"]) == "约好了，预约甲成功。"
    assert len(context.ai.calls) - before == 3
    assert runner.run.await_count == 2 and runner.run.call_args.args == (command,)

    # 再说一次确认：会话里已经有成功的结果，模型直接说明，不再执行。
    def already_done(_route, messages, _kwargs):
        assert "预约甲已成功。" in str(messages)
        return ai_response("预约甲已经成功了，不用再确认。")

    context.ai.script = [_triage("task"), already_done]
    repeated          = await agent_main.handle_turn(_turn("再次确认"), context)
    assert (
        text_segments_text(repeated["segments"]) == "预约甲已经成功了，不用再确认。"
        and runner.run.await_count == 2
    )
    await agent_main.shutdown(context)


def _final(text: str) -> dict:
    return ai_response("", [tool_call("final_answer", {"text": text})])


def _turn(text: str, **extra) -> dict:
    return {
        "text"       : text,
        "bot_name"   : "小青",
        "sender_name": "主人",
        "history"    : [{"role": "user", "name": "主人", "text": "之前聊的"}],
        "images"     : [],
        **extra,
    }


@pytest.fixture
def context(tmp_path: Path) -> PluginContext:
    return agent_context(tmp_path, catalog=_catalog())


async def test_disabled_or_empty_turns_stay_ordinary_chat(tmp_path):
    disabled = agent_context(tmp_path / "a", agent_config={"enabled": False})
    assert await agent_main.handle_turn(_turn("画个图"), disabled) is None
    empty = agent_context(tmp_path / "c")
    assert await agent_main.handle_turn(_turn("   "), empty) is None
    assert disabled.ai.calls == empty.ai.calls == []


async def test_a_member_cannot_stop_or_steer_the_admins_task(tmp_path):
    release = asyncio.Event()

    async def slow_final(_route, _messages, _kwargs):
        await release.wait()
        return _final("画好了")

    admin = agent_context(tmp_path, group_id=GROUP_ID, catalog=_catalog())
    admin.agent_config["inline_wait_seconds"] = 0.0
    admin.ai.script = [_triage("task"), slow_final]
    task_id = (await agent_main.handle_turn(_turn("画个图"), admin))["task_id"]
    await wait_until(lambda: len(admin.ai.calls) == 2)

    # 同一个插件实例共享任务运行时：群友的这一轮看到的是同一批任务。
    member = agent_context(
        tmp_path, user_id=MEMBER_ID, group_id=GROUP_ID, is_admin=False, catalog=_catalog()
    )
    member.state = admin.state
    member.ai.script = [_triage("cancel"), _triage("update", task_id=task_id), _triage("status")]
    # 即使输入携带任务发起人的 ID，成员仍只拥有 Core 签发的身份。
    said = {"user_id": ADMIN_ID, "sender_name": "路人"}
    await agent_main.handle_turn(_turn("别跑了", **said), member)
    await agent_main.handle_turn(_turn("顺便把服务器关了", **said), member)
    # 群里谁都能问进度：她说是哪件事还在弄，不给带任务 ID 的状态清单。
    progress = text_segments_text(
        (await agent_main.handle_turn(_turn("弄到哪了", **said), member))["segments"]
    )
    assert "画个图" in progress and task_id not in progress
    stop = await agent_main.handle(
        PluginRequest(
            command="agent", args="stop", event={"user_id": MEMBER_ID, "group_id": GROUP_ID}
        ),
        member,
    )

    runtime = agent_main.get_runtime(admin)
    assert runtime.running[task_id].notes == []
    assert stop.command_outcome.state == "error"
    release.set()
    # 任务先注销再发送结果：等结果真的发出去。
    await wait_until(lambda: "画好了" in "".join(sent_texts(admin)))
    await agent_main.shutdown(admin)


async def test_chat_decision_and_triage_failure_fall_back_to_chat(context):
    context.ai.script = [
        _triage("conversation"),
        AIRequestError("timeout"),
        ai_response("不是 JSON"),
    ]
    for _ in range(3):
        assert await agent_main.handle_turn(_turn("今天好累"), context) is None
    route, messages, _kwargs = context.ai.calls[0]
    assert route == "agent"
    assert "说话人现在说：今天好累" in messages[1]["content"]
    assert "主人: 之前聊的" in messages[1]["content"]


class _SlowMemory:
    """办完以后写记忆很慢的统一记忆：``record`` 一直等到 ``release``。"""

    def __init__(self, working: asyncio.Event, release: asyncio.Event) -> None:
        self.working = working
        self.release = release

    async def recall(self, _payload: dict) -> None:
        return None

    async def record(self, _payload: dict) -> dict:
        self.working.set()
        await self.release.wait()
        return {"ids": []}


@pytest.mark.parametrize("slow_step", ["model", "memory"])
@pytest.mark.parametrize("said", ["", "我先跑起来，跑完告诉你"])
async def test_slow_task_ignores_pregenerated_completion_and_delivers_once(
    tmp_path, said, slow_step, monkeypatch
):
    """当轮等不到结果：这一轮只回模型动手时顺带说的那句（没说就不回），结果办完再发一次。

    任务已经有了结局、还在写记忆时等待到点，也是转入后台：当轮还没有结局。
    """

    release, working = asyncio.Event(), asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        working.set()
        await release.wait()
        return _final("跑完了")

    start_work = ai_response(
        said, [tool_call("update_plan", {"steps": [{"step": "跑", "status": "in_progress"}]})]
    )
    if slow_step == "model":
        context = agent_context(tmp_path, catalog=_catalog())
        context.ai.script = [_triage("task"), start_work, slow]
    else:
        memory = _SlowMemory(working, release)
        context = agent_context(tmp_path, catalog=_catalog(), memory=memory)
        context.ai.script = [_triage("task"), start_work, _final("跑完了")]
    context.agent_config["inline_wait_seconds"] = 20
    turn = asyncio.create_task(agent_main.handle_turn(_turn("帮我跑个长任务"), context))
    # 模型动手、顺带的那句已经说出后，把事件循环的时钟拨过当轮的等待时间，让这一轮等不到结果
    await working.wait()
    loop      = asyncio.get_running_loop()
    real_time = loop.time
    monkeypatch.setattr(loop, "time", lambda: real_time() + 20)
    result = await turn
    # 转入后台的任务当轮还没有结局。
    assert result is not None
    assert (
        text_segments_text(result["segments"]) == said
        and result["status"] == ""
        and context.actions == []
    )

    release.set()
    await wait_until(lambda: sent_texts(context) == ["跑完了"])
    action = context.actions[0]
    assert (action.kind, action.target.kind) == ("send_message", "private")
    assert action.target.user_id == str(ADMIN_ID)
    await agent_main.shutdown(context)


@pytest.mark.parametrize(
    "add_args,edit_args,expected_cents,expected_category",
    [
        (
            '98 "DEEPSEEK 会员" cat:软件订阅',
            'amount:96.80 cat:"按月 订阅"',
            9680,
            "按月 订阅",
        ),
        ("32 打车", "cat:交通", 3200, "交通"),
        ("1200 兼职 in cat:兼职", "amount:1300", 130000, "兼职"),
    ],
)
async def test_help_to_ledger_write_and_followup_edit_preserves_one_row(
    tmp_path, add_args, edit_args, expected_cents, expected_category
):
    with managed_pendo_database(tmp_path) as database:
        ledger = LedgerHandler(database)

        async def run(command, **_kwargs):
            assert command.startswith("/pendo ledger ")
            outcome = await ledger.handle(
                str(ADMIN_ID), command.removeprefix("/pendo ledger "), SimpleNamespace()
            )
            assert outcome["status"] == "success", outcome
            return [{"type": "text", "data": {"text": outcome["message"]}}]

        runner = SimpleNamespace(run=AsyncMock(side_effect=run))
        context = agent_context(
            tmp_path / "agent", is_admin=False, catalog=pendo_catalog(), command_runner=runner.run
        )

        def write_from_help(_route, messages, _kwargs):
            help_text = messages[-1]["content"]
            assert all(field in help_text for field in ("type:", "cat:", "date:"))
            assert "expense" in help_text and "income" in help_text
            return ai_response(
                "", [tool_call("xiaoqing_command", {"commands": ["/pendo ledger add " + add_args]})]
            )

        context.ai.script = [
            _triage("task"),
            ai_response("", [tool_call("xiaoqing_commands", {"query": "pendo 记账 add"})]),
            write_from_help,
            ai_response("", [tool_call("final_answer", {"text": "记好了", "state": "done"})]),
        ]
        first = await agent_main.handle_turn(_turn("帮我记账：" + add_args), context)
        assert text_segments_text(first["segments"]) == "记好了"
        items = database.get_all_items(str(ADMIN_ID), {"type": "ledger"})
        assert len(items) == 1
        item_id = items[0].id
        await agent_main.get_runtime(context).report_delivery(first["task_id"], True)

        context.ai.script = [
            _triage("task"),
            ai_response("", [tool_call("xiaoqing_commands", {"query": "pendo ledger edit"})]),
            ai_response(
                "",
                [
                    tool_call(
                        "xiaoqing_command",
                        {"commands": [f"/pendo ledger edit {item_id} {edit_args}"]},
                    )
                ],
            ),
            ai_response("", [tool_call("final_answer", {"text": "改好了", "state": "done"})]),
        ]
        second = await agent_main.handle_turn(_turn("刚才那笔改一下：" + edit_args), context)
        assert text_segments_text(second["segments"]) == "改好了"
        prompt = str(context.ai.calls[-3][1])
        # 前一轮的记账回报在同一会话里，模型直接用里面的 ID。
        assert item_id[:8] in prompt
        assert item_id[:8] not in text_segments_text(first["segments"])
        items = database.get_all_items(str(ADMIN_ID), {"type": "ledger"})
        assert len(items) == 1 and items[0].id == item_id
        assert items[0].amount_cents == expected_cents
        assert items[0].ledger_category == expected_category
        assert database.get_connection().execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert runner.run.await_count == 2
        assert context.actions == []
        await agent_main.shutdown(context)


async def _command(context: PluginContext, args: str, group_id: int | None = None) -> str:
    event = {"user_id": ADMIN_ID, "group_id": group_id}
    return text_segments_text(
        await agent_main.handle(PluginRequest(command="agent", args=args, event=event), context)
    )


async def test_init_sweeps_unfinished_records_and_shutdown_stops_tasks(tmp_path):
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    unfinished = AgentTask("aaaaaa", ChatRef(ADMIN_ID, None), "旧任务", "chat").record()
    (tasks_dir / "u-2-qq-geydambr.json").write_text(
        json.dumps({"tasks": [unfinished]}), encoding="utf-8"
    )
    context = agent_context(tmp_path)
    await agent_main.init(context)
    records = json.loads((tasks_dir / "u-2-qq-geydambr.json").read_text(encoding="utf-8"))["tasks"]
    assert records[0]["status"] == "interrupted"

    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("x")

    context.ai.script = [slow]
    runtime           = agent_main.get_runtime(context)
    task              = runtime.start(
        context, AgentConfig(enabled=True), ChatRef(ADMIN_ID, None), request_text="g", source="chat"
    )
    await wait_until(lambda: len(context.ai.calls) == 1)
    await agent_main.shutdown(context)
    assert task.status == "interrupted"
    assert await agent_main.handle_turn(_turn("再来"), context) is None


async def test_quoted_message_and_images_reach_triage_and_the_task(context, tmp_path):
    picture = tmp_path / "quoted.png"
    picture.write_bytes(b"png")
    context.ai.script = [_triage("task"), _final("转好了")]
    turn              = _turn(
        "把这张图转成黑白",
        quoted_text = "甲: 看这张图",
        images      = ["https://img.example/q.png"],
        image_files = [str(picture)],
        style_note  = "你最近几条回复的开头是：“转好了”。这条换一种开头和句式。",
    )
    result = await agent_main.handle_turn(turn, context)
    assert result is not None and text_segments_text(result["segments"]) == "转好了"

    triage_prompt = context.ai.calls[0][1][1]["content"]
    assert "说话人引用了这条消息：甲: 看这张图" in triage_prompt
    assert "附带 2 张图片" in triage_prompt
    task_prompt = context.ai.calls[1][1][1]["content"]
    assert "发起人引用的消息（上下文材料）：甲: 看这张图" in task_prompt
    assert str(picture) in task_prompt and "https://img.example/q.png" in task_prompt
    # 聊天侧交来的“她最近反复用的说法”随这一轮交给执行模型。
    assert turn["style_note"] in task_prompt
    await agent_main.shutdown(context)


async def test_undelivered_inline_reply_is_reported_into_history(context):
    context.ai.script = [_triage("task"), _final("合计 2468 条")]
    result            = await agent_main.handle_turn(_turn("算一下"), context)
    assert result is not None and text_segments_text(result["segments"]) == "合计 2468 条"

    with pytest.raises(TypeError):
        await agent_main.report_delivery({"task_id": result["task_id"], "delivered": "no"}, context)
    assert "结果没发出去" not in await _command(context, "history")
    await agent_main.report_delivery({"task_id": result["task_id"], "delivered": False}, context)
    history = await _command(context, "history")
    assert "结果没发出去" in history and "合计 2468 条" in history
    await _command(context, "new")
    context.ai.script = [_triage("task"), _final("重新算过了")]
    await agent_main.handle_turn(_turn("再算一次"), context)
    for _, messages, _ in context.ai.calls[-2:]:
        assert "算一下" in str(messages) and "结果没发出去" in str(messages)
        assert "合计 2468 条" not in str(messages)
    await agent_main.shutdown(context)


async def test_only_the_initiators_own_updates_are_recorded_as_requirements(tmp_path):
    runtime                       = agent_main.AgentRuntime(tmp_path)
    task                          = AgentTask("run001", ChatRef(MEMBER_ID, 1001), "画一张图", "chat")
    runtime.running[task.task_id] = task
    chat                          = ChatRef(MEMBER_ID, 1001)
    runtime.add_note(chat, "", "换成红色", Actor(f"qq:{MEMBER_ID}"), "群友")
    runtime.add_note(chat, "", "再加个边框", Actor(f"qq:{ADMIN_ID}", admin=True), "管理员")
    assert len(task.notes) == 2  # 两条都交给运行中的任务
    assert task.updates == ["换成红色"] and task.record()["updates"] == ["换成红色"]


def _held(approval_id: str, *, owner: int = ADMIN_ID, expires_at: float) -> Approval:
    """定时任务没人在场时记下的一条写入：/demo add 甲。"""

    return Approval(
        approval_id   = approval_id,
        owner         = f"qq:{owner}",
        chain         = "s1",
        name          = "xiaoqing_command",
        args          = {"command": "/demo add 甲"},
        code          = "demo.demo.add",
        effect        = "write",
        expires_at    = expires_at,
        request_texts = ["每周一帮我记一条"],
        keep_seconds  = 3600,
    )


async def test_agent_approve_and_reject_answer_only_the_owners_live_approvals(tmp_path):
    """/agent approve 照原样执行他自己的一条，用过就没了；reject 作罢；别人的、过期的都不动。"""

    demo = build_command_catalog_node(
        "demo",
        {
            "name"       : "demo",
            "triggers"   : ["demo"],
            "help"       : "示例插件",
            "subcommands": [{"name": "add", "help": "记", "usage": "/demo add", "effect": "write"}],
        },
        root=True,
    )
    runner = SimpleNamespace(
        run=AsyncMock(return_value=[{"type": "text", "data": {"text": "已记下"}}])
    )
    context = agent_context(tmp_path, catalog=(*_catalog(), demo), command_runner=runner.run)
    store = agent_main.get_runtime(context).approvals
    now   = time.time()
    for item in (
        _held("a1a1a1", expires_at=now + 3600),
        _held("b2b2b2", expires_at=now + 3600),
        _held("c3c3c3", owner=MEMBER_ID, expires_at=now + 3600),
        _held("d4d4d4", expires_at=now - 1),
    ):
        await store.add(item, now - 60)

    assert "用法" in await _command(context, "approve")
    assert "a1a1a1" in await _command(context, "approve a1a1a1")
    assert runner.run.await_args.args == ("/demo add 甲",)
    assert "每周一帮我记一条" in runner.run.await_args.kwargs["request_texts"]
    for args in ("approve a1a1a1", "同意 c3c3c3", "approve d4d4d4", "拒绝 b2b2b2"):
        await _command(context, args)
    assert runner.run.await_count == 1
    assert await store.pending(f"qq:{ADMIN_ID}", now) == []
    assert [item.approval_id for item in await store.pending(f"qq:{MEMBER_ID}", now)] == ["c3c3c3"]


def _holding(root: Path, qq: int) -> set[str]:
    """数据目录下哪些顶层条目里还有这个 QQ 号：以它命名的文件或目录，或者内容里写着它的文件。"""

    return {
        path.relative_to(root).parts[0]
        for path in root.rglob("*")
        if private_scope(qq) in path.name
        or (path.is_file() and str(qq).encode() in path.read_bytes())
    }


async def test_forgetting_a_private_scope_leaves_nothing_of_that_person(tmp_path):
    """忘掉 u<QQ号>：在跑的任务停下，任务记录、执行记录、办事会话、工作目录、待批准项、墓碑和免问清单
    都删掉，备份里也没有；数据目录里再找不到这个 QQ 号，另一个人的照旧。"""

    gone, kept = 7531975319, 8642086420
    started = asyncio.Event()

    async def hang(_route, _messages, _kwargs):
        started.set()
        await asyncio.Event().wait()

    data_dir = tmp_path / "agent"
    context  = agent_context(
        data_dir, ai=FakeAI([ai_response("查好了。"), ai_response("也查好了。"), hang])
    )
    runtime = agent_main.get_runtime(context)
    config = AgentConfig(enabled=True)
    for owner, text in ((gone, "帮我查一下明天的天气"), (kept, "帮我查一下后天的天气")):
        task = runtime.start(
            context, config, ChatRef(owner, None), request_text=text, source="chat"
        )
        await task.runner
    running = runtime.start(
        context, config, ChatRef(gone, None), request_text="再查一下", source="chat"
    )
    await started.wait()

    now = time.time()
    for owner, approval_id in ((gone, "a1a1a1"), (gone, "b2b2b2"), (kept, "c3c3c3")):
        await runtime.approvals.add(_held(approval_id, owner=owner, expires_at=now + 3600), now)
    await runtime.approvals.take(f"qq:{gone}", "b2b2b2", now, approve=True, always=True)
    grant = _held("d4d4d4", owner=kept, expires_at=now + 3600)
    grant.chain = "s2"
    await runtime.approvals.add(grant, now)
    await runtime.approvals.take(f"qq:{kept}", grant.approval_id, now, approve=True, always=True)
    assert _holding(data_dir, gone) == {
        "tasks",
        "transcripts",
        "sessions",
        "workspaces",
        "approvals.json",
    }

    await agent_main.forget(private_scope(gone), context)
    assert running.runner.done() and running.status == "cancelled"
    assert _holding(data_dir, gone) == set()
    assert [
        record["request_text"] for record in await runtime.store.recent(private_scope(kept), 5)
    ] == ["帮我查一下后天的天气"]
    assert [item.approval_id for item in await runtime.approvals.pending(f"qq:{kept}", now)] == [
        "c3c3c3"
    ]
    assert await runtime.approvals.exemptions(f"qq:{kept}", "s2") == {"demo.demo.add"}


CHAT = ChatRef(ADMIN_ID, GROUP_ID, "qq")


def _call(call_id: str, name: str = "xiaoqing_command") -> dict:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": "{}"}}


def _session_turn(task_id: str, text: str) -> dict:
    return {
        "task_id" : task_id,
        "request" : text,
        "updates" : [],
        "reply"   : f"回复：{text}",
        "plugins" : [],
        "messages": [
            {"role": "user", "content": text},
            {"role": "assistant", "content": f"回复：{text}"},
        ],
    }


def test_settle_turn_closes_unfinished_calls_and_records_what_was_sent():
    messages = [
        {"role": "user", "content": "记两笔"},
        {"role": "assistant", "content": "", "tool_calls": [_call("a"), _call("b")]},
        {"role": "tool", "tool_call_id": "a", "content": "已记下甲"},
    ]
    settled = settle_turn(messages, "这件事超时了，没能做完。")
    # 停下时没有结果的调用补一条回报，接口要求每个调用都有回报。
    assert settled[3] == {"role": "tool", "tool_call_id": "b", "content": settled[3]["content"]}
    # 最后不是模型的回复：把实际发出的话补成一条模型回复。
    assert settled[-1] == {"role": "assistant", "content": "这件事超时了，没能做完。"}


@pytest.mark.parametrize(
    "ending",
    [
        [{"role": "assistant", "content": "记好了"}],
        [
            {"role": "assistant", "content": "", "tool_calls": [_call("f", "final_answer")]},
            {"role": "tool", "tool_call_id": "f", "content": "已交付"},
        ],
    ],
)
def test_settle_turn_keeps_a_turn_the_model_finished(ending):
    messages = [{"role": "user", "content": "记一笔"}, *ending]
    assert settle_turn(messages, "记好了") == messages


async def test_turns_append_per_initiator_and_trim_oldest(tmp_path):
    store = SessionStore(tmp_path)
    base  = Session({"role": "system", "content": "系统"})
    for index in range(4):
        turn            = _session_turn(f"t{index}", f"第{index}件")
        turn["plugins"] = ["inventory"] if index == 0 else []
        await store.append(CHAT, base, turn, max_turns=3)
        if index == 0:
            loaded = await store.load(CHAT, idle_seconds=60)
            assert loaded.plugins == ["inventory"]
    session = await store.load(CHAT, idle_seconds=60)
    assert session is not None and [turn["task_id"] for turn in session.turns] == ["t1", "t2", "t3"]
    assert session.plugins == [] and session.messages()[0]["content"] == "系统"
    assert await store.load(ChatRef(MEMBER_ID, GROUP_ID), idle_seconds=60) is None
    assert await store.load(CHAT, idle_seconds=0) is None


async def test_tasks_finishing_together_both_keep_their_turns(tmp_path):
    store = SessionStore(tmp_path)
    base  = Session({"role": "system", "content": "系统"})
    await store.append(CHAT, base, _session_turn("t0", "先"), max_turns=8)
    loaded = await store.load(CHAT, idle_seconds=60)
    assert loaded is not None
    # 两个任务从同一份会话开始；先结束的追加后，后结束的接在它后面，不互相覆盖。
    await store.append(CHAT, loaded, _session_turn("a", "甲"), max_turns=8)
    await store.append(CHAT, loaded, _session_turn("b", "乙"), max_turns=8)
    session = await store.load(CHAT, idle_seconds=60)
    assert session is not None and [turn["task_id"] for turn in session.turns] == ["t0", "a", "b"]


async def test_a_turn_carrying_a_progress_summary_takes_over_the_messages_before_it(tmp_path):
    """压缩过的一轮带着进度摘要：任务开始时会话里已有的各轮只留原话和回复，消息由它接替；
    任务开始以后别的任务追加的一轮不动。"""

    store  = SessionStore(tmp_path)
    loaded = await _saved_session(store, "t0")
    await store.append(CHAT, loaded, _session_turn("a", "甲"), max_turns=8)
    await store.append(CHAT, loaded, _session_turn("b", "乙"), max_turns=8, absorbs=True)
    session = await store.load(CHAT, idle_seconds=60)
    assert session is not None
    assert [(turn["task_id"], len(turn["messages"])) for turn in session.turns] == [
        ("t0", 0),
        ("a", 2),
        ("b", 2),
    ]
    assert (session.turns[0]["request"], session.turns[0]["reply"]) == (
        "t0 的话",
        "回复：t0 的话",
    )


async def test_a_new_session_replaces_an_expired_one(tmp_path):
    store = SessionStore(tmp_path)
    old   = Session({"role": "system", "content": "旧"})
    await store.append(CHAT, old, _session_turn("old", "旧事"), max_turns=8)
    await store.pin_model(CHAT, "strong", idle_seconds=60)
    path = store.root / CHAT.key / f"{private_scope(CHAT.user_id)}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["updated_at"] = time.time() - 3600
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    assert await store.load(CHAT, idle_seconds=60) is None

    fresh = await store.new_session(CHAT)
    await store.append(CHAT, fresh, _session_turn("next", "新的一件事"), max_turns=8)
    session = await store.load(CHAT, idle_seconds=60)
    # 过期的会话不会被接上，它固定的模型也不沿用。
    assert session is not None and session.session_id == fresh.session_id
    assert [turn["task_id"] for turn in session.turns] == ["next"] and session.model == ""
    await store.clear(CHAT)
    assert await store.load(CHAT, idle_seconds=60) is None


async def _saved_session(store: SessionStore, task_id: str) -> Session:
    """开一份新会话并存下一轮，返回之后任务开始时读到的那份会话。"""

    base = await store.new_session(CHAT)
    await store.append(CHAT, base, _session_turn(task_id, f"{task_id} 的话"), max_turns=8)
    loaded = await store.load(CHAT, idle_seconds=60)
    assert loaded is not None
    return loaded


async def test_a_task_that_ends_after_agent_new_does_not_bring_the_old_session_back(tmp_path):
    store       = SessionStore(tmp_path)
    old_session = await _saved_session(store, "old")

    await store.clear(CHAT)
    await store.append(CHAT, old_session, _session_turn("late", "迟到的一轮"), max_turns=8)

    assert await store.load(CHAT, idle_seconds=60) is None


@pytest.mark.parametrize("replaced_by", ["clear", "expiration"])
async def test_late_task_keeps_the_replacement_session(tmp_path, replaced_by):
    store       = SessionStore(tmp_path)
    old_session = await _saved_session(store, "old")
    if replaced_by == "clear":
        await store.clear(CHAT)
    else:
        path = store.root / CHAT.key / f"{private_scope(CHAT.user_id)}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["updated_at"] = time.time() - 3600
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        assert await store.load(CHAT, idle_seconds=60) is None

    fresh = await store.new_session(CHAT)
    await store.append(CHAT, fresh, _session_turn("new", "新的一件事"), max_turns=8)
    await store.append(CHAT, old_session, _session_turn("late", "迟到的一轮"), max_turns=8)

    session = await store.load(CHAT, idle_seconds=60)
    assert session is not None and session.session_id == fresh.session_id
    assert [turn["task_id"] for turn in session.turns] == ["new"]


async def test_a_model_pinned_while_an_errand_runs_stays_with_the_session(tmp_path):
    """任务进行中固定的模型不被任务结束时的写回盖掉；第一件事还没办完、会话还没存下时也一样。"""

    store   = SessionStore(tmp_path)
    session = await store.new_session(CHAT)
    for number, model in enumerate(["strong", "fast@high", ""], start=1):
        await store.pin_model(CHAT, model, idle_seconds=60)
        await store.append(CHAT, session, _session_turn(f"t{number}", "一件事"), max_turns=8)
        session = await store.load(CHAT, idle_seconds=60)
        assert session is not None
        assert (session.model, len(session.turns)) == (model, number)


async def test_an_admin_pins_the_model_for_their_own_errands(temp_app_root, monkeypatch):
    """/agent model 列出此刻能固定的简称；固定后接下来的事都用它，reset 和 /agent new 恢复 agent 路由。
    用不了的模型不写进会话；不是 Bot 管理员的人调不动这条命令，他的任务也不用固定过的模型。"""

    app = configured_app(
        temp_app_root,
        plugins = {"xiaoqing_agent": {"enabled": True}},
        ai      = {
            "providers": {
                "north": {"api_base": "https://north.example/v1"},
                "south": {"api_base": "https://south.example/v1"},
            },
            "models": {"fast": "north/f-1", "strong": "north/s-1", "keyless": "south/k-1"},
            "routes": {"agent": "fast@low"},
        },
        secrets={
            "admin_user_ids": [f"qq:{ADMIN_ID}"],
            "ai"            : {"providers": {"north": {"api_key": "<NORTH_API_KEY>"}}},
        },
    )
    try:
        # agent 的人设卡读聊天的配置，聊天也装上
        for name in ("xiaoqing_memory", "xiaoqing_chat", "xiaoqing_agent"):
            await load_shipped_plugin(app, name)
        model = script_model(app, monkeypatch, [ai_response("办好了")] * 8)

        async def pinned_for(text: str, user_id: int = ADMIN_ID) -> str | None:
            """办一件事，返回它的模型调用固定在哪个模型上。"""

            before = len(model.calls)
            await say(app, f"/agent run {text}", user_id, GROUP_ID)
            (call,) = model.calls[before:]
            return call[2]["pinned_model"]

        async def switch(model_name: str = "", user_id: int = ADMIN_ID) -> str:
            return await say(app, f"/agent model {model_name}", user_id, GROUP_ID)

        shown = await switch()
        assert "fast@low" in shown and "strong" in shown and "keyless" not in shown
        for unusable in ("keyless", "unlisted", "north/s-1", "strong@max", "strong fast"):
            await switch(unusable)
        await switch("strong", MEMBER_ID)
        assert await pinned_for("数一数箱子", MEMBER_ID) is None
        assert await pinned_for("数一数杯子") is None

        await say(app, "/agent new", ADMIN_ID, GROUP_ID)
        await switch("strong@high")
        assert "strong@high" in await switch()
        assert await pinned_for("数一数碗") == "strong@high"
        assert await pinned_for("再数一遍") == "strong@high"

        await switch("reset")
        assert await pinned_for("最后数一遍") is None
        assert "数一数碗" in str(model.calls[-1][1])
        await switch("strong")
        await say(app, "/agent new", ADMIN_ID, GROUP_ID)
        assert await pinned_for("数一数盘子") is None

        # 会话快过期时固定：过期从固定的那一刻重新算起，隔一会儿办的事仍用它。
        now = time.time
        monkeypatch.setattr(time, "time", lambda: now() + 119 * 60)
        await switch("strong")
        monkeypatch.setattr(time, "time", lambda: now() + 121 * 60)
        assert await pinned_for("数一数筷子") == "strong"

        app.config_manager.update_secret("admin_user_ids", [])
        assert await pinned_for("数一数勺子") is None
        app.config_manager.update_secret("admin_user_ids", [f"qq:{ADMIN_ID}"])

        # agent 路由里的模型都没有密钥时，照样列得出此刻能固定的。
        await switch("default")
        app.config_manager.update_secret("ai.providers", {"south": {"api_key": "<SOUTH_API_KEY>"}})
        shown = await switch()
        assert "keyless" in shown and "strong" not in shown
    finally:
        await app.scheduler.shutdown_async()


async def _outcome(context: PluginContext, args: str) -> tuple[str, str]:
    """在群里发一条 /agent 命令，返回结局和回复的文字。"""

    event = {"user_id": ADMIN_ID, "group_id": GROUP_ID}
    reply = await agent_main.handle(PluginRequest(command="agent", args=args, event=event), context)
    return reply.command_outcome.state, text_segments_text(reply)


async def test_a_model_cannot_be_pinned_while_sessions_are_switched_off(tmp_path):
    context = agent_context(tmp_path, catalog=_catalog(), agent_config={"session_idle_minutes": 0})
    assert (await _outcome(context, "model strong"))[0] == "error"
    assert not (tmp_path / "sessions").exists()


async def test_undo_takes_back_the_latest_turns_of_the_session(context):
    """/agent undo 默认撤一轮，超过现有轮数就全撤；会话用过的服务跟着留下的轮次走，固定的模型不变。"""

    store = agent_main.get_runtime(context).sessions
    base  = await store.new_session(CHAT)
    for number in range(4):
        turn = {**_session_turn(f"t{number}", "一件事"), "plugins": [f"service{number}"]}
        await store.append(CHAT, base, turn, max_turns=8)
    await store.pin_model(CHAT, "strong", idle_seconds=60)

    for args in ("undo 0", "undo -1", "undo 一轮", "undo 1 2"):
        assert (await _outcome(context, args))[0] == "error"
    for args, undone, left in (("undo", 1, 3), ("undo 2", 2, 1), ("undo 9", 1, 0)):
        state, reply = await _outcome(context, args)
        session = await store.load(CHAT, idle_seconds=60)
        assert state == "completed" and f"{undone} 轮" in reply and f"{left} 轮" in reply
        # 撤空等于从头开始，回复里说明。
        assert ("/agent new" in reply) is (left == 0)
        assert [turn["task_id"] for turn in session.turns] == [f"t{n}" for n in range(left)]
        assert session.plugins == [f"service{n}" for n in range(left)]
        assert session.model == "strong"
    assert (await _outcome(context, "undo"))[0] == "error"


async def test_undoing_a_compacted_turn_also_takes_back_the_turns_it_absorbed(context):
    """压缩过的一轮撤掉以后，被它接替的几轮没有消息可接：一并撤掉，下一件事从头开始。"""

    store = agent_main.get_runtime(context).sessions
    first = await _saved_session(store, "t0")
    await store.append(CHAT, first, _session_turn("t1", "看完网页"), max_turns=8, absorbs=True)

    state, reply = await _outcome(context, "undo")

    assert state == "completed" and "2 轮" in reply and "0 轮" in reply
    assert await store.load(CHAT, idle_seconds=60) is None


async def test_undo_waits_only_for_the_initiators_own_task(context):
    runtime = agent_main.get_runtime(context)
    await _saved_session(runtime.sessions, "t0")
    mine   = AgentTask("run001", CHAT, "画一张图", "chat")
    theirs = AgentTask("run002", ChatRef(MEMBER_ID, GROUP_ID), "查一篇文章", "chat")

    runtime.running = {task.task_id: task for task in (mine, theirs)}
    assert (await _outcome(context, "undo"))[0] == "error"
    assert await runtime.sessions.load(CHAT, idle_seconds=60) is not None

    del runtime.running[mine.task_id]
    assert (await _outcome(context, "undo"))[0] == "completed"


async def test_a_due_schedule_without_a_free_slot_says_so_where_it_was_made(tmp_path):
    """定时任务到点时名额满了：这次不办，在排它的会话里说一声，群里 @ 他。"""

    context = agent_context(
        tmp_path,
        user_id      = MEMBER_ID,
        group_id     = GROUP_ID,
        is_admin     = False,
        unattended   = True,
        agent_config = {"max_member_tasks": 0},
    )
    payload = {
        "id"          : "s1",
        "task"        : "查新文章",
        "scheduled_at": time.time(),
        "data"        : {
            "kind"         : "task",
            "request_texts": ["每周一帮我查新文章"],
            "chain"        : "",
            "depth"        : 0,
            "on_time"      : True,
        },
    }
    assert await agent_main.run_schedule(payload, context) is None
    (action,) = context.actions
    mention, *_rest = message_parts(action)
    assert action.target.target_id == str(GROUP_ID)
    assert (mention["type"], mention["data"]["user_id"]) == ("mention", str(MEMBER_ID))


async def test_overview_says_which_group_a_schedule_will_run_in(tmp_path):
    """“小青”页用的概览里，群里排的定时任务带着到点在哪个群办，私聊里排的没有。"""

    def entry(schedule_id: str, group: dict | None) -> dict:
        return {
            "id"         : schedule_id,
            "task"       : "查新文章",
            "next_run_at": time.time() + 3600,
            "data"       : {"repeat": "once"},
            "group"      : group,
        }

    async def entries() -> list[dict]:
        there = {"channel_id": "qq", "group_id": str(GROUP_ID), "user_id": str(ADMIN_ID)}
        return [entry("s1", None), entry("s2", there)]

    context = agent_context(tmp_path, user_schedules=SimpleNamespace(entries=entries))
    private, grouped = (await agent_main.overview({}, context))["schedules"]
    assert private["where"] == "" and str(GROUP_ID) in grouped["where"]


async def test_an_admin_has_her_change_a_secret_and_only_the_path_stays_on_record(
    temp_app_root, monkeypatch
):
    """Bot 管理员当面在私聊里让她改密钥：发行的 ``/set_secret`` 由 agent 代为执行，密钥文件里的值换了；
    她留下的记录和回复里配置路径还在、值没有了。排成定时任务到点（没人在场）时不执行，也不记成待批准项。"""

    path, value = "plugins.signin.token", '"slow amber kettle 42"'
    app = configured_app(
        temp_app_root,
        plugins = {"xiaoqing_agent": {"enabled": True}},
        secrets = {"admin_user_ids": [f"qq:{ADMIN_ID}"], "plugins": {"signin": {"token": "unset"}}},
    )
    try:
        # agent 的人设卡读聊天的配置，聊天也装上
        for name in ("bot_core", "xiaoqing_memory", "xiaoqing_chat", "xiaoqing_agent"):
            await load_shipped_plugin(app, name)
        change = ai_response(
            "", [tool_call("xiaoqing_command", {"commands": [f"/set_secret {path} {value}"]})]
        )
        # 第一次写入先拿到这个服务的说明，第二次才执行。
        model = script_model(app, monkeypatch, [change, change, ai_response(f"换成 {value} 了")])
        reply = await say(app, f"/agent run 把 {path} 改成 {value}", ADMIN_ID)

        assert not model.script and "slow amber kettle" not in reply
        assert app.config_manager.snapshot().secrets["plugins"]["signin"]["token"] == value[1:-1]
        data   = temp_app_root / "data"
        stored = "".join(
            item.read_text(encoding="utf-8", errors="replace")
            for item in data.rglob("*")
            if item.is_file()
        )
        assert f"/set_secret {path}" in stored and "slow amber kettle" not in stored

        held = await run_unattended_schedule(
            app, monkeypatch, ADMIN_ID, [f"/set_secret {path} bold copper lantern 7"]
        )
        assert held == []
        assert app.config_manager.snapshot().secrets["plugins"]["signin"]["token"] == value[1:-1]
    finally:
        await app.scheduler.shutdown_async()
