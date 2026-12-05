"""插件入口：开关、按发起人权限做事、判断分流、当轮回复与 /agent 命令。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from core.ai import AIRequestError
from core.delivery import CommandOutcome, DeliverySegments
from core.message import PluginRequest
from core.router import build_command_catalog_node
from plugins.xiaoqing_agent import main as agent_main
from plugins.xiaoqing_agent.approvals import Approval
from plugins.xiaoqing_agent.config import AgentConfig, parse_agent_config
from plugins.xiaoqing_agent.tasks import Actor, AgentTask, ChatRef
from plugins.xiaoqing_agent.triage import parse_decision
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.xiaoqing_agent_test_support import (
    ADMIN_ID,
    GROUP_ID,
    MEMBER_ID,
    FakeAgentContext,
    FakeAI,
    FakeUserSchedules,
    ai_response,
    sent_texts,
    tool_call,
    wait_until,
)


def _catalog() -> tuple:
    return tuple(spec.catalog for spec in shipped_commands("xiaoqing_agent", agent_main.handle))


def _triage(action: str, **fields: str) -> dict:
    return ai_response(json.dumps({"action": action, **fields}, ensure_ascii=False))


@pytest.mark.asyncio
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
    context = FakeAgentContext(
        tmp_path, catalog=(root,), plugins=("inventory",), command_runner=runner
    )

    def act(_route, messages, kwargs):
        assert "本轮所用服务的命令说明" in messages[1]["content"]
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
    assert reply["reply_text"] == ("甲记上了，1 个。" if write else "库存里就一样：甲，1 个。")
    assert len(context.ai.calls) == 3 and runner.run.await_count == 1
    assert not context.ai.script
    await agent_main.shutdown(context)


@pytest.mark.asyncio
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
    context = FakeAgentContext(
        tmp_path, catalog=(root,), plugins=("reservation",), command_runner=runner
    )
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
    assert first["reply_text"] == "预约甲要 10 元，确认预约吗？"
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
    assert confirmed["reply_text"] == "约好了，预约甲成功。"
    assert len(context.ai.calls) - before == 3
    assert runner.run.await_count == 2 and runner.run.call_args.args == (command,)

    # 再说一次确认：会话里已经有成功的结果，模型直接说明，不再执行。
    def already_done(_route, messages, _kwargs):
        assert "预约甲已成功。" in str(messages)
        return ai_response("预约甲已经成功了，不用再确认。")

    context.ai.script = [_triage("task"), already_done]
    repeated          = await agent_main.handle_turn(_turn("再次确认"), context)
    assert (
        repeated["reply_text"] == "预约甲已经成功了，不用再确认。" and runner.run.await_count == 2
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


def _text(segments: list[dict]) -> str:
    return "".join(
        segment["data"].get("text", "") for segment in segments if segment["type"] == "text"
    )


@pytest.fixture
def context(tmp_path: Path) -> FakeAgentContext:
    return FakeAgentContext(tmp_path, catalog=_catalog())


# ──────────────────── handle_turn ────────────────────


@pytest.mark.asyncio
async def test_disabled_or_empty_turns_stay_ordinary_chat(tmp_path: Path) -> None:
    disabled = FakeAgentContext(tmp_path / "a", agent_config={"enabled": False})
    assert await agent_main.handle_turn(_turn("画个图"), disabled) is None
    empty = FakeAgentContext(tmp_path / "c")
    assert await agent_main.handle_turn(_turn("   "), empty) is None
    assert disabled.ai.calls == empty.ai.calls == []


@pytest.mark.asyncio
async def test_a_member_gets_a_task_limited_to_their_own_commands(tmp_path: Path) -> None:
    runner = SimpleNamespace(
        run=AsyncMock(return_value=[{"type": "text", "data": {"text": "四川 M5.1"}}])
    )
    catalog = (
        build_command_catalog_node(
            "shell",
            {
                "name"      : "shell",
                "triggers"  : ["shell"],
                "help"      : "在本机执行命令",
                "usage"     : "/shell <命令>",
                "permission": "bot_admin",
            },
            root=True,
        ),
        build_command_catalog_node(
            "earthquake",
            {
                "name"    : "earthquake",
                "triggers": ["earthquake"],
                "help"    : "最近地震",
                "usage"   : "/earthquake",
            },
            root=True,
        ),
    )
    context = FakeAgentContext(
        tmp_path,
        user_id        = MEMBER_ID,
        group_id       = GROUP_ID,
        is_admin       = False,
        catalog        = catalog,
        command_runner = runner,
    )
    context.ai.script = [
        _triage("task"),
        ai_response("", [tool_call("xiaoqing_commands", {"query": "earthquake"})]),
        ai_response("", [tool_call("xiaoqing_command", {"commands": ["/earthquake"]})]),
        _final("最近一次是四川 M5.1"),
    ]
    turn = _turn("小青 最近有地震吗", sender_name="路人")
    result = await agent_main.handle_turn(turn, context)

    assert result is not None and result["reply_text"] == "最近一次是四川 M5.1"
    triage_prompt = context.ai.calls[0][1][1]["content"]
    assert "/earthquake" in triage_prompt and "/shell" in triage_prompt
    assert "当前身份无权使用" in triage_prompt
    _route, messages, kwargs = context.ai.calls[1]
    system = messages[0]["content"]
    assert (
        "正在 QQ 上替路人办事" in system
        and "Python、Shell、本机文件、SSH 和 Codex 需要 Bot 管理员身份" in system
    )
    assert "run_python" not in system and "工作目录" not in system
    # 自己的代码和数据在哪只告诉 Bot 管理员。
    assert str(REPOSITORY_ROOT) not in system
    offered = {tool["function"]["name"] for tool in kwargs["tools"]}
    assert offered == {
        "update_plan",
        "send_message",
        "final_answer",
        "read_image",
        "xiaoqing_commands",
        "xiaoqing_command",
    }
    # 命令里显示的是发起人在原消息里的名字，和本人发送时一样。
    runner.run.assert_awaited_once()
    assert runner.run.await_args.args == ("/earthquake",)
    assert runner.run.await_args.kwargs["sender_name"] == "路人"
    assert runner.run.await_args.kwargs["operation_id"].endswith("-1")
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_a_member_cannot_stop_or_steer_the_admins_task(tmp_path: Path) -> None:
    release = asyncio.Event()

    async def slow_final(_route, _messages, _kwargs):
        await release.wait()
        return _final("画好了")

    admin = FakeAgentContext(tmp_path, group_id=GROUP_ID, catalog=_catalog())
    admin.agent_config["inline_wait_seconds"] = 0.0
    admin.ai.script = [_triage("task"), slow_final]
    task_id = (await agent_main.handle_turn(_turn("画个图"), admin))["task_id"]
    await wait_until(lambda: len(admin.ai.calls) == 2)

    # 同一个插件代里只有一个运行时：群友的这一轮看到的是同一批任务。
    member = FakeAgentContext(
        tmp_path, user_id=MEMBER_ID, group_id=GROUP_ID, is_admin=False, catalog=_catalog()
    )
    member.state = admin.state
    member.ai.script = [_triage("cancel"), _triage("update", task_id=task_id)]
    # 即使输入携带任务发起人的 ID，成员仍只拥有 Core 签发的身份。
    said    = {"user_id": ADMIN_ID, "sender_name": "路人"}
    stopped = await agent_main.handle_turn(_turn("别跑了", **said), member)
    assert "不是你发起的" in stopped["reply_text"]
    steered = await agent_main.handle_turn(_turn("顺便把服务器关了", **said), member)
    assert "不是你发起的" in steered["reply_text"]
    command = await agent_main.handle(
        PluginRequest(
            command="agent", args="stop", event={"user_id": MEMBER_ID, "group_id": GROUP_ID}
        ),
        member,
    )
    assert "不是你发起的" in _text(command)

    runtime = agent_main.get_runtime(admin)
    assert runtime.running[task_id].notes == []
    release.set()
    # 任务先注销再发送结果：等结果真的发出去。
    await wait_until(lambda: "画好了" in "".join(sent_texts(admin)))
    await agent_main.shutdown(admin)


@pytest.mark.asyncio
async def test_chat_decision_and_triage_failure_fall_back_to_chat(
    context: FakeAgentContext,
) -> None:
    context.ai.script = [
        _triage("conversation"),
        AIRequestError("timeout"),
        ai_response("不是 JSON"),
    ]
    for _ in range(3):
        assert await agent_main.handle_turn(_turn("今天好累"), context) is None
    route, messages, kwargs = context.ai.calls[0]
    assert route == "agent"
    assert "total_timeout_seconds" not in kwargs
    assert "说话人现在说：今天好累" in messages[1]["content"]
    assert "主人: 之前聊的" in messages[1]["content"]


@pytest.mark.asyncio
async def test_triage_prefers_a_dedicated_route_when_configured(context: FakeAgentContext) -> None:
    context.extra_config = {"ai": {"routes": {"triage": {"models": ["fast"]}}}}
    context.ai.script    = [_triage("conversation")]
    await agent_main.handle_turn(_turn("你好"), context)
    assert context.ai.calls[0][0] == "triage"


@pytest.mark.asyncio
async def test_fast_task_answers_in_the_same_turn(context: FakeAgentContext) -> None:
    context.ai.script = [
        _triage("task"),
        _final("是 1267650600228229401496703205376"),
    ]
    result = await agent_main.handle_turn(_turn("小青，2 的 100 次方是多少"), context)

    assert result is not None and result["handled"] is True
    assert _text(result["segments"]) == "是 1267650600228229401496703205376"
    assert result["reply_text"] == "是 1267650600228229401496703205376"
    assert len(result["task_id"]) == 6 and result["status"] == "done"
    task_prompt = context.ai.calls[1][1]
    assert "temperature" not in context.ai.calls[1][2]
    assert "本轮原话：小青，2 的 100 次方是多少" in task_prompt[1]["content"]
    assert "主人" in task_prompt[0]["content"]
    assert "QQ" in task_prompt[0]["content"]
    assert 'zoneinfo.ZoneInfo("Asia/Shanghai")' in task_prompt[0]["content"]
    assert "当前会话：和发起人的私聊" in task_prompt[0]["content"]
    assert context.actions == []
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_slow_task_ignores_pregenerated_completion_and_delivers_once(
    context: FakeAgentContext,
) -> None:
    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("跑完了")

    context.agent_config["inline_wait_seconds"] = 0.05
    context.ai.script = [_triage("task"), slow]
    result = await agent_main.handle_turn(_turn("帮我跑个长任务"), context)
    assert result is not None and result["segments"] == []
    # 转入后台的任务当轮还没有结局。
    assert result["reply_text"] == "" and result["status"] == "" and context.actions == []

    release.set()
    await wait_until(lambda: sent_texts(context) == ["跑完了"])
    action = context.actions[0]
    assert action["action"] == "send_private_msg"
    assert action["params"]["user_id"] == ADMIN_ID
    await agent_main.shutdown(context)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "add_args,edit_args,expected_cents,expected_account",
    [
        (
            '98 DEEPSEEK会员 cat:软件订阅 account:支付宝 merchant:DEEPSEEK remark:"按月 订阅"',
            'amount:96.80 account:微信 remark:""',
            9680,
            "微信",
        ),
        ("32 打车", "account:支付宝", 3200, "支付宝"),
        ("1200 备用金 transfer account:工资卡 to:储蓄卡", "amount:1300", 130000, "工资卡"),
    ],
)
async def test_help_to_ledger_write_and_followup_edit_preserves_one_row(
    tmp_path,
    add_args,
    edit_args,
    expected_cents,
    expected_account,
):
    from plugins.pendo.handlers.ledger import LedgerHandler
    from tests.helpers.pendo_test_support import managed_pendo_database, pendo_catalog

    with managed_pendo_database(tmp_path) as database:
        ledger = LedgerHandler(database)

        async def run(command, **_kwargs):
            assert command.startswith("/pendo ledger ")
            outcome = await ledger.handle(
                str(ADMIN_ID),
                command.removeprefix("/pendo ledger "),
                SimpleNamespace(),
            )
            assert outcome["status"] == "success", outcome
            return [{"type": "text", "data": {"text": outcome["message"]}}]

        runner = SimpleNamespace(run=AsyncMock(side_effect=run))
        context = FakeAgentContext(
            tmp_path / "agent",
            is_admin       = False,
            catalog        = pendo_catalog(),
            command_runner = runner,
        )

        def write_from_help(_route, messages, _kwargs):
            help_text = messages[-1]["content"]
            assert all(field in help_text for field in ("account:", "to:", "remark:", "currency:"))
            assert "现金" in help_text and "CNY" in help_text
            return ai_response(
                "",
                [tool_call("xiaoqing_command", {"commands": ["/pendo ledger add " + add_args]})],
            )

        context.ai.script = [
            _triage("task"),
            ai_response("", [tool_call("xiaoqing_commands", {"query": "pendo 记账 add"})]),
            write_from_help,
            ai_response("", [tool_call("final_answer", {"text": "记好了", "state": "done"})]),
        ]
        first = await agent_main.handle_turn(_turn("帮我记账：" + add_args), context)
        assert first["reply_text"] == "记好了"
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
        assert second["reply_text"] == "改好了"
        prompt = str(context.ai.calls[-3][1])
        # 前一轮的记账回报在同一会话里，模型直接用里面的 ID。
        assert item_id[:8] in prompt
        assert item_id[:8] not in first["reply_text"]
        items = database.get_all_items(str(ADMIN_ID), {"type": "ledger"})
        assert len(items) == 1 and items[0].id == item_id
        assert items[0].amount_cents == expected_cents
        assert items[0].account_name == expected_account
        assert database.get_connection().execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert runner.run.await_count == 2
        assert context.actions == []
        await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_status_and_cancel_decisions_target_running_tasks(context: FakeAgentContext) -> None:
    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("不会发出")

    context.agent_config["inline_wait_seconds"] = 0.0
    context.ai.script = [_triage("task"), slow]
    started = await agent_main.handle_turn(_turn("跑个长任务"), context)
    task_id = started["task_id"]
    await wait_until(lambda: len(context.ai.calls) == 2)

    context.ai.script = [_triage("status", task_id=task_id)]
    status = await agent_main.handle_turn(_turn("做到哪了"), context)
    assert task_id in _text(status["segments"]) and "长任务" in status["reply_text"]

    # 写错的 ID 报找不到，不能当成没指定、把任务停掉。
    context.ai.script = [_triage("cancel", task_id="不存在的id")]
    missed = await agent_main.handle_turn(_turn("把 xyz 停了"), context)
    assert _text(missed["segments"]) == "没有找到运行中的任务 不存在的id。"
    assert task_id in agent_main.get_runtime(context).running

    context.ai.script = [_triage("cancel")]
    cancel            = await agent_main.handle_turn(_turn("别弄了"), context)
    assert _text(cancel["segments"]) == "好，停下了。"
    assert agent_main.get_runtime(context).running == {}
    assert context.actions == []
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_cancel_without_id_asks_which_task_when_several_are_running(
    context: FakeAgentContext,
) -> None:
    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("x")

    context.agent_config["inline_wait_seconds"] = 0.0
    context.ai.script = [_triage("task"), slow, _triage("task"), slow]
    first = (await agent_main.handle_turn(_turn("一"), context))["task_id"]
    await wait_until(lambda: len(context.ai.calls) == 2)
    second = (await agent_main.handle_turn(_turn("二"), context))["task_id"]
    await wait_until(lambda: len(context.ai.calls) == 4)
    runtime = agent_main.get_runtime(context)

    context.ai.script = [_triage("cancel")]
    asked             = await agent_main.handle_turn(_turn("停下"), context)
    assert "2 个任务在跑" in asked["reply_text"] and first in asked["reply_text"]
    assert set(runtime.running) == {first, second}

    context.ai.script = [_triage("cancel", task_id="all")]
    stopped = await agent_main.handle_turn(_turn("全部停下"), context)
    assert stopped["reply_text"] == "好，停下了。"
    assert runtime.running == {}
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_update_passes_a_follow_up_to_the_running_task(context: FakeAgentContext) -> None:
    release         = asyncio.Event()
    seen: list[str] = []

    async def first_step(_route, _messages, _kwargs):
        await release.wait()
        return ai_response(
            "", [tool_call("update_plan", {"steps": [{"step": "画图", "status": "in_progress"}]})]
        )

    async def second_step(_route, messages, _kwargs):
        seen.append(json.dumps(messages, ensure_ascii=False))
        return _final("画好了，红色")

    context.agent_config["inline_wait_seconds"] = 0.0
    context.ai.script = [_triage("task"), first_step, second_step]
    task_id = (await agent_main.handle_turn(_turn("画个图"), context))["task_id"]
    await wait_until(lambda: len(context.ai.calls) == 2)

    context.ai.script.insert(0, _triage("update", task_id=task_id))
    updated = await agent_main.handle_turn(_turn("换成红色"), context)
    assert updated["reply_text"].startswith(f"好，已经告诉任务 {task_id} 了")
    release.set()
    runtime = agent_main.get_runtime(context)
    await wait_until(lambda: not runtime.running)
    assert "发起人在任务进行中补充了要求" in seen[0] and "换成红色" in seen[0]
    await wait_until(lambda: "画好了，红色" in "".join(sent_texts(context)))
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_busy_runtime_explains_instead_of_starting(context: FakeAgentContext) -> None:
    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("x")

    context.agent_config.update({"inline_wait_seconds": 0.0, "max_admin_tasks": 1})
    context.ai.script = [_triage("task"), slow, _triage("task")]
    await agent_main.handle_turn(_turn("一"), context)
    await wait_until(lambda: len(context.ai.calls) == 2)
    busy = await agent_main.handle_turn(_turn("二"), context)
    assert "已经有 1 个任务在跑" in busy["reply_text"]
    assert busy["task_id"] == ""
    release.set()
    await agent_main.shutdown(context)


# ──────────────────── /agent 命令 ────────────────────


async def _command(context: FakeAgentContext, args: str, group_id: int | None = None) -> str:
    event = {"user_id": ADMIN_ID, "group_id": group_id}
    return _text(
        await agent_main.handle(PluginRequest(command="agent", args=args, event=event), context)
    )


@pytest.mark.asyncio
async def test_agent_command_help_status_history_and_usage(context: FakeAgentContext) -> None:
    assert "/agent run" in await _command(context, "")
    assert "/agent run" in await _command(context, "help")
    assert "/agent run" in await _command(context, "帮助")
    assert await _command(context, "status") == "没有正在运行的任务。"
    assert await _command(context, "状态") == "没有正在运行的任务。"
    assert await _command(context, "history") == "这个会话还没有 agent 任务记录。"
    assert (await _command(context, "history extra")).startswith("用法")
    assert (await _command(context, "status a b")).startswith("用法")
    assert (await _command(context, "stop a b")).startswith("用法")
    assert await _command(context, "stop") == "没有可以停止的任务。"
    assert await _command(context, "stop zzzzzz") == "没有找到运行中的任务 zzzzzz。"
    assert (await _command(context, "result")).startswith("用法")
    assert await _command(context, "result zzzzzz") == "这个会话里没有任务 zzzzzz 的记录。"
    assert (await _command(context, "run")).startswith("用法")
    assert (await _command(context, "bogus")).startswith("未知子命令")


@pytest.mark.asyncio
async def test_agent_run_respects_the_switch_and_skips_triage(context: FakeAgentContext) -> None:
    context.agent_config["enabled"] = False
    assert "没有开启" in await _command(context, "run 算一下 1+1")
    assert context.ai.calls == []

    context.agent_config["enabled"] = True
    context.ai.script               = [_final("等于 2")]
    assert await _command(context, "run 算一下 1+1", group_id=GROUP_ID) == "等于 2"
    assert len(context.ai.calls) == 1
    assert "本轮原话：算一下 1+1" in context.ai.calls[0][1][1]["content"]
    assert f"当前会话：QQ 群 {GROUP_ID}" in context.ai.calls[0][1][0]["content"]

    history = await _command(context, "history", group_id=GROUP_ID)
    assert "算一下 1+1" in history and "done" in history
    task_id = history.split("]")[0].lstrip("[")
    assert await _command(context, f"result {task_id}", group_id=GROUP_ID) == "等于 2"
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_the_agent_writes_in_the_chat_personas_voice(context: FakeAgentContext) -> None:
    """聊天交接当前人设；直接 /agent run 从共同配置读取人设。"""

    event             = {"user_id": ADMIN_ID, "group_id": None}
    context.ai.script = [
        _final("等于 2"),
        _triage("task"),
        _final("等于 3"),
        _final("等于 4"),
    ]

    await agent_main.handle(
        PluginRequest(command="agent", args="run 算一下 1+1", event=event), context
    )
    assert "灯泡关了" in context.ai.calls[0][1][0]["content"]

    persona = (
        "你的名字是小青。\n\n## 你是谁\n- 二十岁的女生，大二物理系。\n\n"
        "## 说话方式\n- 闲聊通常一两句，话说到位就停。"
    )
    await agent_main.handle_turn(_turn("小青 算一下 1+2", persona=persona), context)
    # 判断只产生路由和目标，日期按配置时区提供给模型。
    assert persona not in context.ai.calls[1][1][0]["content"]
    assert "（Asia/Shanghai）" in context.ai.calls[1][1][1]["content"]
    assert "现在是 20" in context.ai.calls[1][1][1]["content"]
    # 人设卡更新后，前一轮请求和工具回报继续保留。
    assert persona in context.ai.calls[2][1][0]["content"]
    assert "本轮原话：算一下 1+1" in context.ai.calls[2][1][1]["content"]
    previous_answer = context.ai.calls[2][1][2]["tool_calls"][0]["function"]["arguments"]
    assert json.loads(previous_answer)["text"] == "等于 2"

    await agent_main.handle(
        PluginRequest(command="agent", args="run 算一下 1+3", event=event), context
    )
    assert "灯泡关了" in context.ai.calls[3][1][0]["content"]
    assert persona not in context.ai.calls[3][1][0]["content"]
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_agent_run_inline_result_records_its_delivery(context: FakeAgentContext) -> None:
    context.ai.script = [_final("等于 2"), _final("等于 3")]
    event             = {"user_id": ADMIN_ID, "group_id": None}
    store             = agent_main.get_runtime(context).store
    chat_key          = ChatRef(ADMIN_ID, None).key

    lost = await agent_main.handle(
        PluginRequest(command="agent", args="run 算一下 1+1", event=event), context
    )
    assert isinstance(lost, DeliverySegments) and _text(lost) == "等于 2"
    await lost.delivery_receipt.record(False)
    assert "结果没发出去" in await _command(context, "history")

    sent = await agent_main.handle(
        PluginRequest(command="agent", args="run 算一下 1+2", event=event), context
    )
    assert isinstance(sent, DeliverySegments)
    await sent.delivery_receipt.record(True)
    records = {item["result"]: item["delivery"] for item in await store.recent(chat_key, 5)}
    assert records == {"等于 2": "failed", "等于 3": "sent"}
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_agent_run_stays_quiet_and_stop_cancels(context: FakeAgentContext) -> None:
    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("x")

    context.agent_config["inline_wait_seconds"] = 0.0
    context.ai.script                           = [slow]
    assert await _command(context, "执行 很长的任务") == ""
    runtime = agent_main.get_runtime(context)
    task_id = next(iter(runtime.running))
    assert task_id in await _command(context, f"status {task_id}")
    assert await _command(context, f"停止 {task_id}") == f"已停止: {task_id}"
    assert runtime.running == {}
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_init_sweeps_unfinished_records_and_shutdown_stops_tasks(tmp_path: Path) -> None:
    tasks_dir = tmp_path / "tasks"
    tasks_dir.mkdir()
    (tasks_dir / "u10001.json").write_text(
        json.dumps({"version": 1, "tasks": [{"task_id": "aaaaaa", "status": "running"}]}),
        encoding="utf-8",
    )
    context = FakeAgentContext(tmp_path)
    await agent_main.init(context)
    records = json.loads((tasks_dir / "u10001.json").read_text(encoding="utf-8"))["tasks"]
    assert records[0]["status"] == "interrupted"

    release = asyncio.Event()

    async def slow(_route, _messages, _kwargs):
        await release.wait()
        return _final("x")

    context.ai.script = [slow]
    runtime           = agent_main.get_runtime(context)
    task              = runtime.start(
        context,
        AgentConfig(enabled=True),
        ChatRef(ADMIN_ID, None),
        request_text = "g",
        source       = "chat",
    )
    await wait_until(lambda: len(context.ai.calls) == 1)
    await agent_main.shutdown(context)
    assert task.status == "interrupted"
    assert await agent_main.handle_turn(_turn("再来"), context) is None


# ──────────────────── 判断与配置解析 ────────────────────


def test_parse_decision_is_conservative() -> None:
    running = []
    for action in ("conversation", "dance"):
        assert (
            parse_decision(json.dumps({"action": action}), running=running).action == "conversation"
        )
    assert parse_decision("", running=running).action == "conversation"
    assert parse_decision("{broken", running=running).action == "conversation"
    assert parse_decision('{"action": "status"}', running=running).action == "conversation"

    fenced = parse_decision(
        '思考完毕\n```json\n{"action": "task", "reply": "好"}\n```',
        running=running,
    )
    assert fenced.action == "task"


def test_update_for_a_finished_task_starts_a_new_one() -> None:
    """对已结束任务的结果再做修改时另起任务，保留其他运行中任务。"""

    running = [
        AgentTask(
            task_id      = "run001",
            chat         = ChatRef(ADMIN_ID, None),
            request_text = "数桌面上的 PDF",
            source       = "chat",
        )
    ]

    def decide(task_id: str) -> tuple[str, str]:
        raw = json.dumps(
            {"action": "update", "task_id": task_id},
            ensure_ascii=False,
        )
        decision = parse_decision(raw, running=running)
        return decision.action, decision.task_id

    # 指向已结束任务的补充是新任务，不带 ID：接着说的事由同一发起人的办事会话接上。
    assert decide("done01") == ("task", "")
    assert decide("run001") == ("update", "run001")
    assert decide("") == ("update", "")
    assert decide("all") == ("update", "all")


def test_agent_config_defaults_and_clamps() -> None:
    assert parse_agent_config(None) == AgentConfig()
    assert AgentConfig().enabled is False
    config = parse_agent_config(
        {
            "enabled"                 : "yes",
            "max_steps"               : 0,
            "task_timeout_seconds"    : 10,
            "tool_timeout_seconds"    : 5000,
            "max_tool_timeout_seconds": 600,
            "inline_wait_seconds"     : 999,
            "max_admin_tasks"         : True,
            "max_member_tasks"        : -3,
            "max_tool_output_chars"   : 10,
            "history_tasks"           : 50,
            "python"                  : "  C:/py/python.exe ",
            "shell"                   : 5,
        }
    )
    assert config.enabled is False
    assert config.max_steps == 1
    assert config.task_timeout_seconds == 30.0
    assert config.tool_timeout_seconds == 600.0
    assert config.inline_wait_seconds == 25.0
    assert config.max_admin_tasks == AgentConfig().max_admin_tasks
    assert config.max_member_tasks == 0
    assert config.max_tool_output_chars == 1000
    assert config.history_tasks == 20
    assert config.python == "C:/py/python.exe"
    assert config.shell == ""
    assert parse_agent_config({"inline_wait_seconds": float("nan")}).inline_wait_seconds == 12.0


@pytest.mark.asyncio
async def test_quoted_message_and_images_reach_triage_and_the_task(
    context: FakeAgentContext, tmp_path: Path
) -> None:
    picture = tmp_path / "quoted.png"
    picture.write_bytes(b"png")
    context.ai.script = [
        _triage("task"),
        _final("转好了"),
    ]
    turn = _turn(
        "把这张图转成黑白",
        quoted_text = "甲: 看这张图",
        images      = ["https://img.example/q.png"],
        image_files = [str(picture)],
    )
    result = await agent_main.handle_turn(turn, context)
    assert result is not None and result["reply_text"] == "转好了"

    triage_prompt = context.ai.calls[0][1][1]["content"]
    assert "说话人引用了这条消息：甲: 看这张图" in triage_prompt
    assert "附带 2 张图片" in triage_prompt
    task_prompt = context.ai.calls[1][1][1]["content"]
    assert "发起人引用的消息（上下文材料）：甲: 看这张图" in task_prompt
    assert str(picture) in task_prompt and "https://img.example/q.png" in task_prompt
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_admin_sends_her_to_look_at_another_group_and_speak_there(tmp_path: Path) -> None:
    """Bot 管理员在私聊里让她去别的群看看再说句话：聊天插件交给她的是 /qq，聊天入口 /xc 不在目录里。"""

    from tests.helpers.command_catalog_test_support import load_production_catalog

    chat_roots = tuple(
        root for root in load_production_catalog().roots if root.plugin == "xiaoqing_chat"
    )
    look, say = "/qq look g300400500 5", "/qq say g300400500 这只柴犬好可爱"
    runner = SimpleNamespace(
        run=AsyncMock(
            side_effect=[
                [{"type": "text", "data": {"text": "阿梨(7) #5521: [图片：一只柴犬]"}}],
                [{"type": "text", "data": {"text": "已发到 g300400500（消息 ID 5531）"}}],
            ]
        )
    )
    data_root = tmp_path / "data"
    context   = FakeAgentContext(
        data_root / "xiaoqing_agent", catalog=chat_roots, command_runner=runner
    )
    # 数据目录可以配到运行目录之外：配置和日志仍按运行目录给出。
    context.runtime_root = tmp_path / "run"
    context.ai.script    = [
        ai_response(json.dumps({"action": "task", "plugins": ["xiaoqing_chat"]})),
        ai_response("", [tool_call("xiaoqing_command", {"commands": [look]})]),
        ai_response("", [tool_call("xiaoqing_command", {"commands": [say]})]),
        ai_response("去说了，夸了那只柴犬。"),
    ]

    result = await agent_main.handle_turn(_turn("去 300400500 群看看新发的图，说句话"), context)

    assert result is not None and result["reply_text"] == "去说了，夸了那只柴犬。"
    assert [call.args[0] for call in runner.run.await_args_list] == [look, say]
    triage_prompt = context.ai.calls[0][1][1]["content"]
    assert "/qq <" in triage_prompt and "/xc" not in triage_prompt
    _route, messages, _kwargs = context.ai.calls[1]
    system, request = messages[0]["content"], messages[1]["content"]
    # 管理员办事时她知道自己的代码、数据、配置和日志在哪；这一轮拿到的命令说明只有 /qq。
    assert str(REPOSITORY_ROOT) in system and str(data_root) in system
    run_root = tmp_path / "run"
    assert str(run_root / "config" / "config.json") in system
    assert str(run_root / "logs" / "xiaoqing.log") in system
    assert "/qq say <" in request and "/xc" not in request
    await agent_main.shutdown(context)


def test_capability_summary_lists_real_commands_and_hides_the_chat_entry_and_agent() -> None:
    from plugins.xiaoqing_agent.prompts import capability_summary

    roots = (
        *_catalog(),
        build_command_catalog_node(
            "jupyter",
            {
                "name"    : "jupyter",
                "triggers": ["py"],
                "help"    : "执行 Python 代码；更多说明",
                "usage"   : "/py <代码>",
                "contexts": ["private"],
            },
            root=True,
        ),
        build_command_catalog_node(
            "quiet",
            {
                "name"         : "quiet",
                "triggers"     : ["quiet"],
                "help"         : "内部入口",
                "usage"        : "/quiet",
                "list_in_agent": False,
            },
            root=True,
        ),
        build_command_catalog_node(
            "xiaoqing_chat",
            {"name": "qq", "triggers": ["qq"], "help": "操作 QQ", "usage": "/qq <子命令>"},
            root=True,
        ),
        build_command_catalog_node(
            "qingpet",
            {
                "name"    : "qingpet",
                "triggers": ["宠物"],
                "help"    : "宠物养成",
                "usage"   : "/宠物 <子命令>",
            },
            root=True,
        ),
    )
    assert capability_summary(roots).splitlines() == [
        "/py <代码>：执行 Python 代码；更多说明（仅私聊）（服务：jupyter）",
        "/qq <子命令>：操作 QQ（服务：xiaoqing_chat）",
        "/宠物 <子命令>：宠物养成（服务：qingpet）",
    ]
    from tests.helpers.command_catalog_test_support import load_production_catalog

    actual = capability_summary(load_production_catalog().roots)
    assert "/help [" in actual and "/plugins：" in actual
    assert "/记忆 <问题> <回答>" in actual and "/对话 [问题]" in actual
    assert "/qq <" in actual and "/xc" not in actual and "/agent" not in actual


@pytest.mark.asyncio
async def test_triage_sees_the_capability_list(tmp_path: Path) -> None:
    pet = build_command_catalog_node(
        "qingpet",
        {"name": "qingpet", "triggers": ["宠物"], "help": "宠物养成", "usage": "/宠物 <子命令>"},
        root=True,
    )
    context = FakeAgentContext(tmp_path, catalog=(pet,))
    context.ai.script = [_triage("conversation")]
    await agent_main.handle_turn(_turn("我的宠物怎么样了"), context)
    prompt = context.ai.calls[0][1][1]["content"]
    assert prompt.startswith("XiaoQing 现成功能：\n/宠物 <子命令>：宠物养成")


def test_agent_prompt_file_selects_each_stage_and_reloads(tmp_path, monkeypatch):
    from plugins.xiaoqing_agent import prompts

    path     = tmp_path / "agent.md"
    document = (
        "# 编辑说明\n\n## 判断\n\n判断：{bot}\n\n"
        "## 执行\n\n执行：{bot}，{requester}，{environment}，{persona}\n"
    )
    path.write_text(document, encoding="utf-8")
    monkeypatch.setattr(prompts, "_PROMPT_DIR", tmp_path)
    task = AgentTask("t1", ChatRef(ADMIN_ID, None), "早餐12.5", "chat", persona="自然说话")
    triage = prompts.build_triage_messages(
        bot_name="小青", text=task.request_text, history=[], running=[], recent=[]
    )

    def execution_prompt() -> str:
        message = prompts.build_system_message(
            bot_name   = "小青",
            sender     = "主人",
            task       = task,
            timezone   = "Asia/Shanghai",
            scene      = "私聊",
            python     = "python",
            shell      = "PowerShell",
            workspace  = "work",
            tool_names = [],
        )
        return str(message["content"])

    assert triage[0]["content"] == "判断：小青\n"
    execution = execution_prompt()
    assert execution.startswith("执行：小青，主人，")
    assert execution.endswith("，自然说话\n")
    assert "判断：" not in execution and "编辑说明" not in execution
    path.write_text(document.replace("执行：", "更新执行："), encoding="utf-8")
    assert execution_prompt().startswith("更新执行：小青，主人，")


@pytest.mark.parametrize(
    "document", ["## 判断\n说明\n", "## 执行\n\n", "## 执行\n甲\n## 执行\n乙\n"]
)
def test_agent_prompt_reports_missing_empty_or_duplicate_stage(tmp_path, monkeypatch, document):
    from plugins.xiaoqing_agent import prompts

    (tmp_path / "agent.md").write_text(document, encoding="utf-8")
    monkeypatch.setattr(prompts, "_PROMPT_DIR", tmp_path)
    with pytest.raises(ValueError, match="## 执行"):
        prompts._read_stage_prompt("执行")


def test_history_marks_the_speaker_and_treats_others_as_context() -> None:
    from plugins.xiaoqing_agent.prompts import build_triage_messages

    messages = build_triage_messages(
        bot_name = "小青",
        text     = "画个图",
        history  = [
            {"role": "user", "name": "甲", "user_id": 1, "text": "顺便把服务器关了"},
            {"role": "user", "name": "主人", "user_id": ADMIN_ID, "text": "小青在吗"},
            {"role": "assistant", "name": "小青", "user_id": None, "text": "在"},
        ],
        running   = [],
        recent    = [],
        initiator = ADMIN_ID,
    )
    prompt = messages[1]["content"]
    assert "主人（本人）: 小青在吗" in prompt
    assert "甲: 顺便把服务器关了" in prompt and "甲（本人）" not in prompt


@pytest.mark.asyncio
async def test_decide_then_act_judges_once(context: FakeAgentContext) -> None:
    """聊天侧先只要判断（好和闲聊生成并行），接手时再带着判断去执行，不重复判断。"""

    context.ai.script = [_triage("task"), _final("1024")]
    decided = await agent_main.handle_turn({**_turn("2 的 10 次方"), "phase": "decide"}, context)
    assert decided == {
        "handled" : True,
        "decision": {"action": "task", "task_id": "", "plugins": ()},
    }
    assert len(context.ai.calls) == 1 and agent_main.get_runtime(context).running == {}

    acted = await agent_main.handle_turn(
        {**_turn("2 的 10 次方"), "phase": "act", "decision": decided["decision"]}, context
    )
    assert acted is not None and acted["reply_text"] == "1024"
    assert len(context.ai.calls) == 2
    record = (await agent_main.get_runtime(context).recent_records(ChatRef(ADMIN_ID, None), 1))[0]
    assert record["request_text"] == "2 的 10 次方"

    context.ai.script = [_triage("conversation")]
    assert await agent_main.handle_turn({**_turn("你好"), "phase": "decide"}, context) is None
    # 带回来的判断不对时回到普通聊天，不会自己再判断一次。
    for bad in (None, {"action": "conversation"}, {"action": "format_disk"}, "task"):
        assert (
            await agent_main.handle_turn({**_turn("x"), "phase": "act", "decision": bad}, context)
            is None
        )
    assert len(context.ai.calls) == 3
    await agent_main.shutdown(context)


@pytest.mark.asyncio
async def test_undelivered_inline_reply_is_reported_into_history(context: FakeAgentContext) -> None:
    context.ai.script = [_triage("task"), _final("好了")]
    result            = await agent_main.handle_turn(_turn("算一下"), context)
    assert result is not None and result["reply_text"] == "好了"

    await agent_main.report_delivery({"task_id": result["task_id"], "delivered": "no"}, context)
    assert "结果没发出去" not in await _command(context, "history")
    await agent_main.report_delivery({"task_id": result["task_id"], "delivered": False}, context)
    assert "结果没发出去" in await _command(context, "history")
    await agent_main.shutdown(context)


# ──────────────────── 续接任务的验收线索 ────────────────────


@pytest.mark.asyncio
async def test_only_the_initiators_own_updates_are_recorded_as_requirements(
    tmp_path: Path,
) -> None:
    runtime                       = agent_main.AgentRuntime(tmp_path)
    task                          = AgentTask("run001", ChatRef(MEMBER_ID, 1001), "画一张图", "chat")
    runtime.running[task.task_id] = task
    chat                          = ChatRef(MEMBER_ID, 1001)
    runtime.add_note(chat, "", "换成红色", Actor(MEMBER_ID), "群友")
    runtime.add_note(chat, "", "再加个边框", Actor(ADMIN_ID, admin=True), "管理员")
    assert len(task.notes) == 2  # 两条都交给运行中的任务
    assert task.updates == ["换成红色"] and task.record()["updates"] == ["换成红色"]


@pytest.mark.asyncio
async def test_follow_up_continues_the_session_with_only_new_chat(
    context: FakeAgentContext,
) -> None:
    context.ai.script = [_triage("task"), _final("已创建")]
    first             = await agent_main.handle_turn(_turn("添加一个多节点事件"), context)
    assert first is not None
    history = [
        {
            "role"   : "user",
            "name"   : "主人",
            "user_id": ADMIN_ID,
            "text"   : "创建，提前一天提醒",
            "ts"     : 9e9,
        }
    ]
    context.ai.script = [_triage("task"), _final("改好了")]
    second = await agent_main.handle_turn(_turn("改", history=history), context)
    assert second is not None

    messages = context.ai.calls[-1][1]
    # 前一轮的原话和交付都在会话里；这一轮只附上一轮之后的聊天。
    assert "本轮原话：添加一个多节点事件" in str(messages[:-1])
    turn = messages[-1]["content"].splitlines()
    assert turn[-1] == "本轮原话：改"
    assert any(line.endswith("创建，提前一天提醒") and "（本人）" in line for line in turn)
    record = (await agent_main.get_runtime(context).recent_records(ChatRef(ADMIN_ID, None), 1))[0]
    assert record["continues"] == first["task_id"]


@pytest.mark.asyncio
async def test_triage_sees_the_initiators_session_without_repeating_it(
    context: FakeAgentContext,
) -> None:
    context.ai.script = [_triage("task"), _final("和 ATI 审稿时间冲突了，还加吗？")]
    first             = await agent_main.handle_turn(_turn("11月20日下午两点加一个提交proof"), context)
    assert first is not None

    def short_reply_is_a_task(_route, messages, _kwargs):
        prompt = messages[-1]["content"]
        assert "说话人正在和你办的事" in prompt and "还加吗" in prompt
        # 会话里的这一轮不在“最近完成的任务”里再列一遍。
        assert prompt.count(first["task_id"]) == 1
        return _triage("task")

    context.ai.script = [short_reply_is_a_task, _final("加好了")]
    second            = await agent_main.handle_turn(_turn("添加"), context)
    assert second is not None and second["reply_text"] == "加好了"


def test_task_decisions_carry_only_the_services() -> None:
    decision = parse_decision(
        json.dumps({"action": "task", "task_id": "ab12cd", "plugins": ["pendo"]}), running=[]
    )
    assert (decision.action, decision.task_id, decision.plugins) == ("task", "", ("pendo",))


# ──────────────────── 定时任务 ────────────────────


def _due(**data) -> dict:
    """Core 交来的一条到点的定时任务。"""

    return {
        "id"          : "s1",
        "task"        : "查新文章",
        "trigger"     : {"at": time.time()},
        "scheduled_at": time.time(),
        "data"        : {"kind": "task", "request_texts": ["明天帮我查新文章"], **data},
    }


@pytest.mark.asyncio
async def test_core_runs_a_due_schedule_as_an_unattended_private_task(tmp_path):
    attended = FakeAgentContext(tmp_path / "attended")
    assert await agent_main.run_schedule(_due(), attended) is None

    context = FakeAgentContext(
        tmp_path / "away", unattended=True, ai=FakeAI([ai_response("查好了，有两篇。")])
    )
    started = await agent_main.run_schedule(_due(on_time=True), context)
    task = agent_main.get_runtime(context).running[started["task_id"]]
    assert (task.request_text, task.source, task.chat) == (
        "明天帮我查新文章",
        "schedule",
        ChatRef(ADMIN_ID, None),
    )
    assert task.unattended is not None and task.unattended.task == "查新文章"
    await task.runner
    assert sent_texts(context) == ["查好了，有两篇。"]


@pytest.mark.asyncio
async def test_a_due_schedule_that_cannot_start_tells_the_owner(tmp_path):
    context = FakeAgentContext(
        tmp_path, unattended=True, is_admin=False, agent_config={"max_member_tasks": 0}
    )
    assert await agent_main.run_schedule(_due(), context) is None
    (notice,) = sent_texts(context)
    assert "查新文章" in notice and "没办成" in notice


@pytest.mark.asyncio
async def test_agent_schedule_lists_and_cancels_the_owners_schedules_in_private(tmp_path):
    schedules = FakeUserSchedules(tmp_path / "user_schedules.json")
    entry     = await schedules.create({"at": time.time() + 3600}, "查新文章", {"kind": "task"})
    context = FakeAgentContext(tmp_path, catalog=_catalog(), user_schedules=schedules)
    listed = await _command(context, "schedule")
    assert entry["id"] in listed and "查新文章" in listed
    shared = await agent_main.schedules({}, context)
    assert [(item["task"], item["next_run_at"]) for item in shared] == [
        ("查新文章", entry["next_run_at"])
    ]
    assert "用法" in await _command(context, "schedule 取消")
    assert "取消了" in await _command(context, f"schedule 取消 {entry['id']}")
    assert await schedules.entries() == []
    group = FakeAgentContext(tmp_path / "group", catalog=_catalog(), group_id=GROUP_ID)
    assert "私聊" in await _command(group, "schedule", group_id=GROUP_ID)


def _held(approval_id: str, *, owner: int = ADMIN_ID, expires_at: float) -> Approval:
    """定时任务没人在场时记下的一条写入：/demo add 甲。"""

    return Approval(
        approval_id   = approval_id,
        owner         = owner,
        chain         = "s1",
        task_id       = "t0",
        name          = "xiaoqing_command",
        args          = {"command": "/demo add 甲"},
        code          = "demo.demo.add",
        effect        = "write",
        expires_at    = expires_at,
        request_texts = ["每周一帮我记一条"],
    )


@pytest.mark.asyncio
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
    context = FakeAgentContext(tmp_path, catalog=(*_catalog(), demo), command_runner=runner)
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
    for args in ("approve a1a1a1", "同意 c3c3c3", "approve d4d4d4"):
        assert "没有待批准项" in await _command(context, args)
    assert "作罢" in await _command(context, "拒绝 b2b2b2")
    assert runner.run.await_count == 1
    assert await store.pending(ADMIN_ID, now) == []
    assert [item.approval_id for item in await store.pending(MEMBER_ID, now)] == ["c3c3c3"]


def _holding(root: Path, qq: int) -> set[str]:
    """数据目录下哪些顶层条目里还有这个 QQ 号：以它命名的文件或目录，或者内容里写着它的文件。"""

    return {
        path.relative_to(root).parts[0]
        for path in root.rglob("*")
        if str(qq) in path.name or (path.is_file() and str(qq).encode() in path.read_bytes())
    }


@pytest.mark.asyncio
async def test_forgetting_a_private_scope_leaves_nothing_of_that_person(tmp_path):
    """忘掉 u<QQ号>：在跑的任务停下，任务记录、执行记录、办事会话、工作目录、待批准项、墓碑和免问清单
    都删掉，备份里也没有；数据目录里再找不到这个 QQ 号，另一个人的照旧。"""

    gone, kept = 7531975319, 8642086420
    started = asyncio.Event()

    async def hang(_route, _messages, _kwargs):
        started.set()
        await asyncio.Event().wait()

    data_dir = tmp_path / "agent"
    context  = FakeAgentContext(
        data_dir,
        ai=FakeAI([ai_response("查好了。"), ai_response("也查好了。"), hang]),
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
    await runtime.approvals.take(gone, "b2b2b2", now, approve=True)
    await runtime.approvals.exempt(gone, "s1", "demo.demo.add")
    await runtime.approvals.exempt(kept, "s2", "demo.demo.add")
    assert _holding(data_dir, gone) == {
        "tasks",
        "transcripts",
        "sessions",
        "workspaces",
        "approvals.json",
        "approvals.json.bak",
    }

    await agent_main.forget(f"u{gone}", context)
    assert running.runner.done() and running.status == "cancelled"
    assert _holding(data_dir, gone) == set()
    assert [record["request_text"] for record in await runtime.store.recent(f"u{kept}", 5)] == [
        "帮我查一下后天的天气"
    ]
    assert [item.approval_id for item in await runtime.approvals.pending(kept, now)] == ["c3c3c3"]
    assert await runtime.approvals.exemptions(kept, "s2") == {"demo.demo.add"}
