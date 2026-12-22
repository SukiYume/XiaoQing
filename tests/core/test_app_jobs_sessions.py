"""插件与用户计划任务及其会话。"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from core.app import XiaoQingApp
from core.runtime.user_schedules import CATCH_UP_DELAY_SECONDS, UserScheduleBook, UserScheduleLimits
from core.sdk.delivery import (
    ActionCollector,
    DeliveryReceipt,
    DeliverySegments,
    current_action_sink,
)
from tests.helpers.app_test_support import (
    attach_test_channel,
    configured_app,
    load_test_plugin,
    load_text_command_plugin,
    plugin_context_for,
    run_user_schedule,
    user_principal,
)
from tests.helpers.assertions import (
    message_action,
    message_event,
    message_parts,
    public_error_reply,
    text_segments_text,
)
from tests.helpers.asyncio_tools import BlockingConcurrencyProbe, wait_until
from tests.helpers.plugin_manager_test_support import PROBE, shipped_service, write_plugin

pytestmark = pytest.mark.unit


def _trusted_sender(app: XiaoQingApp) -> AsyncMock:
    """记录调度层交给通道的标准动作，一律确认送达。"""

    send = AsyncMock(return_value=True)
    app.channel_manager.adapters["qq"].send_action = send
    return send


# 计划任务的处理函数：什么也不做；清单里声明的 ``handler`` 指向它。
SCHEDULED_SOURCE = """
async def scheduled(context):
    return []
"""

# 对外发出的消息交给它观察：记下动作、上下文和来源插件。
OBSERVER_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def observe(payload, context):
    PROBE.log("observed").append((payload["action"], context, payload["source_plugin"]))
    return []
"""


# 计划任务到期时记下 Core 交给插件的主体，再按 ``PROBE.script("scheduled", ...)`` 预设的结果行事：
# 异常实例就抛出，其他值原样返回。
SCHEDULE_RECORDER_SOURCE = """
from core.sdk.delivery import ScheduledBroadcastError, scheduled_broadcast
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    PROBE.log("principals").append(context.principal)
    outcome = PROBE.next_result("scheduled")
    if outcome == "report":
        raise ScheduledBroadcastError from ValueError("failed")
    if isinstance(outcome, BaseException):
        raise outcome
    return await scheduled_broadcast(context, outcome or [])
"""


@pytest.fixture
async def start_app(temp_app_root: Path):
    """按给出的配置启动应用；插件要先写进 ``temp_app_root``，用例结束时停掉应用。"""

    started: list[XiaoQingApp] = []

    async def start(**config) -> XiaoQingApp:
        app = configured_app(temp_app_root, **config)
        started.append(app)
        await app.start()
        return app

    yield start
    for app in started:
        await app.stop()


def _scheduled_job_ids(app: XiaoQingApp) -> list[str]:
    return sorted(job.id for job in app.scheduler.ensure_started().get_jobs())


@pytest.fixture
def start_job(temp_app_root: Path, start_app):
    """启动装着计划任务 ``poll`` 的应用，返回应用、通道的发送替身和调度器登记的那条任务。

    ``entry`` 是清单里这条计划任务的其他字段（``delivery``、``group_ids``）；到期执行就是
    ``await job.func()``。
    """

    async def start(
        source: str = SCHEDULE_RECORDER_SOURCE,
        *,
        config: dict | None   = None,
        manifest: dict | None = None,
        **entry,
    ):
        _write_scheduled_plugin(temp_app_root, source, [{"id": "poll", **entry}], manifest)
        app = await start_app(**(config or {}))
        (job,) = app.scheduler.ensure_started().get_jobs()
        return app, _trusted_sender(app), job

    return start


def _write_scheduled_plugin(
    root: Path, source: str, schedule: list[dict], manifest: dict | None = None
) -> None:
    """写一个插件 ``test_plugin``，任务默认交给 ``scheduled``；每年才到一次点，测试期间不会自己跑。"""

    yearly = {"handler": "scheduled", "cron": {"month": 1, "day": 1}}
    write_plugin(
        SimpleNamespace(plugins_dir=root / "plugins"),
        "test_plugin",
        source,
        schedule=[{**yearly, **entry} for entry in schedule],
        **(manifest or {}),
    )


# 自行向 ``context.default_groups()`` 逐个发送、不返回结果的计划任务。
SELF_DELIVERING_SOURCE = """
from tests.helpers.assertions import message_action, message_event, message_parts
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    PROBE.log("principals").append(context.principal)
    for group_id in context.default_groups():
        await context.send_action(
            message_action("scheduled", group_id=group_id)
        )
    return []
"""


@pytest.mark.parametrize(
    ("manifest_groups", "expected_groups"),
    [(["qq:101", "qq:202"], ["101", "202"]), (None, ["303"]), ([], [])],
)
async def test_app_run_job_exposes_core_resolved_groups_to_self_delivering_plugins(
    start_job, manifest_groups: list[str] | None, expected_groups: list[str]
):
    """自行确认投递结果的插件也只能使用 Core 解析后的调度目标。"""

    entry = {} if manifest_groups is None else {"group_ids": manifest_groups}
    _app, send, job = await start_job(
        SELF_DELIVERING_SOURCE, config={"default_group_ids": [303]}, **entry
    )

    await job.func()

    sent_groups = [call.args[0].target.group_id for call in send.await_args_list]
    assert sent_groups == expected_groups

    assert [
        target.group_id for target in PROBE.log("principals")[0].delivery_targets
    ] == expected_groups


async def test_invalid_schedule_override_skips_the_run(start_job):
    plugins = {"test_plugin": {"schedules": {"poll": {"group_ids": "123"}}}}
    _app, _send, job = await start_job(config={"plugins": plugins}, group_ids=["qq:101"])

    await job.func()

    # 处理函数没有被执行，也没有为这次运行签发过主体
    assert PROBE.log("principals") == []


# 静默计划任务：尝试主动发送，并返回一段不该被投递的文字。
SILENT_SCHEDULE_SOURCE = """
from tests.helpers.assertions import message_action, message_event, message_parts
from core.sdk.delivery import ScheduledDelivery
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    PROBE.log("principals").append(context.principal)
    PROBE.log("active_send").append(
        await context.send_action(
            message_action("scheduled", group_id=123)
        )
    )
    return [ScheduledDelivery.private(42, [{"type": "text", "data": {"text": "must stay silent"}}])]
"""


async def test_silent_schedule_runs_without_any_delivery_capability(start_job):
    _app, send, job = await start_job(
        SILENT_SCHEDULE_SOURCE, config={"default_group_ids": [123]}, delivery="silent"
    )

    await job.func()

    (principal,) = PROBE.log("principals")
    assert principal.schedule_delivery == "silent"
    assert principal.delivery_targets == ()
    assert PROBE.log("active_send") == [False]
    send.assert_not_awaited()


# 定向计划任务：主动发送三条，再把三份定向结果交回 Core。
TARGETED_SCHEDULE_SOURCE = """
from tests.helpers.assertions import message_action, message_event, message_parts
from core.sdk.delivery import ScheduledDelivery
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    for action in (
        message_action("scheduled", group_id=101),
        message_action("scheduled", group_id=999),
        message_action("scheduled", user_id=42),
    ):
        PROBE.log("active_outcomes").append(await context.send_action(action))
    return [
        ScheduledDelivery.group(101, [{"type": "text", "data": {"text": "allowed group"}}]),
        ScheduledDelivery.group(999, [{"type": "text", "data": {"text": "blocked group"}}]),
        ScheduledDelivery.private(42, [{"type": "text", "data": {"text": "allowed private"}}]),
    ]
"""


async def test_targeted_schedule_validates_returned_and_active_targets(start_job):
    _app, send, job = await start_job(
        TARGETED_SCHEDULE_SOURCE, delivery="targeted", group_ids=["qq:101"]
    )

    await job.func()

    assert PROBE.log("active_outcomes") == [True, False, True]
    actions = [call.args[0] for call in send.await_args_list]
    assert [(action.kind, action.target.group_id, action.target.user_id) for action in actions] == [
        ("send_message", "101", None),
        ("send_message", None, "42"),
        ("send_message", "101", None),
        ("send_message", None, "42"),
    ]


# 回话计划任务：主动发送两条，再把发回两个请求所在会话的回话交给 Core。
REPLY_SCHEDULE_SOURCE = """
from tests.helpers.assertions import message_action, message_event, message_parts
from core.sdk.delivery import ScheduledDelivery
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    for action in (
        message_action("scheduled", group_id=999),
        message_action("scheduled", user_id=42),
    ):
        PROBE.log("active_outcomes").append(await context.send_action(action))
    return [
        ScheduledDelivery.group(999, [{"type": "text", "data": {"text": "asking group"}}]),
        ScheduledDelivery.private(42, [{"type": "text", "data": {"text": "asking friend"}}], reply_owner="qq:42"),
    ]
"""


async def test_reply_schedule_sends_back_to_any_asking_chat_and_only_through_core(start_job):
    _app, send, job = await start_job(
        REPLY_SCHEDULE_SOURCE, config={"default_group_ids": [101]}, delivery="reply"
    )

    await job.func()

    # 主动发送一律拒绝；交回的回话不受目标群限制，群里请的回到那个群，私聊请的回私聊。
    assert PROBE.log("active_outcomes") == [False, False]
    actions = [call.args[0] for call in send.await_args_list]
    assert [(action.kind, action.target.group_id, action.target.user_id) for action in actions] == [
        ("send_message", "999", None),
        ("send_message", None, "42"),
    ]


# 定向计划任务按 ``PROBE.script("scheduled", 名字列表)`` 交出带发前确认和结算的私聊消息（插件入口里的
# confirm / settle，按名字由 Core 调用）：refused 确认时拒绝，broken 确认时抛错，sent 和 later 确认通过、
# 交回一份票据。关闭时记一笔，再停 ``PROBE.slots["shutdown_seconds"]`` 秒（默认不停）。
CONFIRMED_SCHEDULE_SOURCE = """
import asyncio

from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import DeliveryTarget
from tests.helpers.plugin_manager_test_support import PROBE

RECIPIENTS = {"refused": 41, "broken": 42, "sent": 43, "later": 44}


def message(name):
    return ScheduledDelivery(
        DeliveryTarget("private", RECIPIENTS[name]),
        ({"type": "text", "data": {"text": name}},),
        confirm = "confirm",
        settle  = "settle",
        payload = {"name": name},
    )


async def scheduled(context):
    return [message(name) for name in PROBE.next_result("scheduled")]


async def confirm(payload, context):
    PROBE.log("confirmed").append(payload["name"])
    if payload["name"] == "broken":
        raise RuntimeError("confirm blew up")
    return {"ticket": payload["name"]} if payload["name"] != "refused" else False


async def settle(payload, delivered, message_ids, ticket, context):
    PROBE.log("settled").append((payload["name"], delivered, ticket))


async def shutdown(context):
    PROBE.log("shutdown").append(True)
    await asyncio.sleep(PROBE.slots.get("shutdown_seconds", 0))
"""


@pytest.mark.parametrize("fail_at", [1, 2, None], ids=["first", "middle", "persistent"])
async def test_receipt_storage_failure_releases_each_lease_and_continues(
    start_job, monkeypatch, fail_at
):
    PROBE.script("scheduled", ["refused", "broken", "sent"])
    app, send, job = await start_job(CONFIRMED_SCHEDULE_SOURCE, delivery="targeted")
    receipts = app.scheduled_settlements.root
    replace  = os.replace
    begun    = 0

    # 写不进新的回执文件：发送前登记回执时磁盘已满
    def unreliable(source, target):
        nonlocal begun
        if Path(target).is_relative_to(receipts) and not Path(target).exists():
            begun += 1
            if fail_at is None or begun == fail_at:
                raise OSError("full")
        replace(source, target)

    monkeypatch.setattr(os, "replace", unreliable)
    await job.func()
    assert begun == 3
    assert send.await_count == int(fail_at is not None)
    assert [(name, delivered) for name, delivered, _ in PROBE.log("settled")] == [
        ("refused", False),
        ("broken", False),
        ("sent", fail_at is not None),
    ]


async def test_targeted_schedule_sends_only_confirmed_messages_and_settles_each_once(start_job):
    """每条在交给传输之前过一遍插件的确认：返回假或抛错的不发、按未投递结算（没有票据），接着发下一条；
    发出的按传输结果结算一次，确认交回的票据原样交给结算。"""

    PROBE.script("scheduled", ["refused", "broken", "sent"])
    _app, send, job = await start_job(CONFIRMED_SCHEDULE_SOURCE, delivery="targeted")

    await job.func()

    assert [call.args[0].target.user_id for call in send.await_args_list] == ["43"]
    assert PROBE.log("confirmed") == ["refused", "broken", "sent"]
    assert PROBE.log("settled") == [
        ("refused", False, None),
        ("broken", False, None),
        ("sent", True, {"ticket": "sent"}),
    ]


@pytest.mark.parametrize("outcome", [True, False, None])
async def test_pending_receipt_is_settled_after_next_start(start_app, start_job, outcome):
    """插件关闭期间才知道发送结果：回执先落盘，下次启动用持久化票据结算。"""

    PROBE.script("scheduled", ["sent"])
    app, _send, job = await start_job(CONFIRMED_SCHEDULE_SOURCE, delivery="targeted")
    PROBE.slots["shutdown_seconds"] = 0.05
    unloading: list[asyncio.Task]   = []

    async def transport(_action):
        unloading.append(asyncio.create_task(app.plugin_manager.unload_plugin("test_plugin")))
        await wait_until(lambda: bool(PROBE.log("shutdown")))
        return outcome

    app.channel_manager.adapters["qq"].send_action = transport
    await job.func()
    await asyncio.gather(*unloading)

    receipts = app.scheduled_settlements.root / "test_plugin"
    assert PROBE.log("settled") == []
    assert list(receipts.glob("*.json"))
    await start_app()
    assert PROBE.log("settled") == [("sent", outcome, {"ticket": "sent"})]
    assert not list(receipts.glob("*.json"))


async def test_messages_of_an_unloaded_plugin_are_not_sent(start_job):
    """插件在一批消息中途卸载：确认不了的后几条不再发出。"""

    PROBE.script("scheduled", ["sent", "later"])
    app, _send, job = await start_job(CONFIRMED_SCHEDULE_SOURCE, delivery="targeted")
    sent: list[str] = []

    async def transport(action):
        sent.append(action.segments[0].data["text"])
        await app.plugin_manager.unload_plugin("test_plugin")
        return True

    app.channel_manager.adapters["qq"].send_action = transport
    await job.func()

    assert sent == PROBE.log("confirmed") == ["sent"]


async def test_app_scheduled_delivery_receipt_rolls_back_on_partial_group_failure(start_job):
    committed   = Mock()
    rolled_back = Mock()
    receipt = DeliveryReceipt(commit=committed, rollback=rolled_back, unknown=rolled_back)
    PROBE.script(
        "scheduled",
        DeliverySegments([{"type": "text", "data": {"text": "scheduled result"}}], receipt),
    )
    _app, send, job = await start_job(group_ids=["qq:123", "qq:456"])
    send.side_effect = [True, False]

    await job.func()

    assert receipt.resolved is True

    committed.assert_not_called()
    rolled_back.assert_called_once_with()


# 到期时交给测试放进 ``PROBE.slots["probe"]`` 的并发探针执行。
BLOCKING_SCHEDULE_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def scheduled(context):
    return await PROBE.slots["probe"].run(context)
"""


async def test_app_run_job_uses_plugin_sequential_gate(start_job):
    """定时任务和消息处理共用清单声明的执行门：串行插件同一时刻只跑一个。"""
    entered              = asyncio.Event()
    release              = asyncio.Event()
    probe                = BlockingConcurrencyProbe(entered, release)
    PROBE.slots["probe"] = probe
    _app, _send, job = await start_job(
        BLOCKING_SCHEDULE_SOURCE, manifest={"concurrency": "sequential"}
    )

    first = asyncio.create_task(job.func())
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = asyncio.create_task(job.func())
    await asyncio.sleep(0)
    assert probe.maximum_active == 1

    release.set()
    await asyncio.gather(first, second)
    assert probe.maximum_active == 1


async def test_send_action_resolves_declared_observer_for_external_plugin_text(app):
    attach_test_channel(app)
    _trusted_sender(app)
    observed = PROBE.log("observed")
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        OBSERVER_SOURCE,
        services=[shipped_service("core.observe_outgoing_action", "observe")],
    )

    action = message_action("地震播报", group_id=123)
    action.source_plugin = "earthquake"

    await app.send_action(action)

    assert len(observed) == 1
    observed_action, context, source_plugin = observed[0]
    assert observed_action == {**action.model_dump(), "result_message_id": None}
    assert source_plugin == "earthquake"
    assert context.plugin_name == "xiaoqing_chat"
    assert context.current_user_id is None
    assert context.current_group_id == "123"
    assert context.principal.kind == "lifecycle"
    assert context.principal.group_id is None


@pytest.mark.parametrize(
    "outcome", [None, ValueError("failed"), asyncio.CancelledError(), "report"]
)
async def test_broadcast_sends_only_requested_error_replies(start_job, outcome):
    PROBE.script("scheduled", outcome)
    _app, send, job = await start_job(group_ids=["qq:123"])
    await job.func()
    assert len(PROBE.log("principals")) == 1
    if outcome == "report":
        send.assert_awaited_once()
        action = send.await_args.args[0]
        assert action.target.group_id == "123"
        assert (
            public_error_reply(text_segments_text(message_parts(action)))["type_name"]
            == "ValueError"
        )
    else:
        send.assert_not_awaited()


async def test_a_missing_schedule_handler_stops_the_start(temp_app_root):
    """任何一条任务的处理函数缺失就不启动，合格的那条也没有排上。"""

    schedule = [{"id": "valid"}, {"id": "missing", "handler": "absent"}]
    _write_scheduled_plugin(temp_app_root, SCHEDULED_SOURCE, schedule)
    app = XiaoQingApp(temp_app_root)
    try:
        with pytest.raises(ValueError, match="missing or not callable"):
            await app.start()
        assert _scheduled_job_ids(app) == []
    finally:
        await app.stop()


@pytest.mark.parametrize("outer_sink", [False, True])
async def test_inbound_event_returns_reply_and_restores_outer_sender(app, outer_sink: bool):
    app.channel_manager.accepting = True
    await load_text_command_plugin(app)
    sink  = ActionCollector("other") if outer_sink else None
    token = current_action_sink.set(sink)
    try:
        actions = await app.channel_manager.receive(
            message_event({"user_id": 12345, "message": "/echo"}), inline=True
        )
        assert current_action_sink.get() is sink
    finally:
        current_action_sink.reset(token)
    [action] = actions
    assert action.kind == "send_message" and action.target.user_id == "12345"
    if sink is not None:
        assert sink.actions == []


# ──────────────────── 用户自己的定时任务 ────────────────────

OWNER, OTHER = 860001, 860002

# 假的 agent：到点时记下 Core 交来的这一条和签发的主体。
SCHEDULE_AGENT_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def run_schedule(payload, context):
    PROBE.log("runs").append((payload, context.principal))
    return {"task_id": "t1"}
"""


async def _schedule_agent(app: XiaoQingApp) -> None:
    await load_test_plugin(
        app,
        "xiaoqing_agent",
        SCHEDULE_AGENT_SOURCE,
        capabilities = ["user_schedules"],
        services     = [shipped_service("agent.run_schedule", "run_schedule")],
    )


def _schedules_of(app: XiaoQingApp, user_id: int, group_id: int | None = None):
    """这个人在私聊（或群里）的 agent 上下文里拿到的定时任务能力。"""

    return plugin_context_for(
        app,
        "xiaoqing_agent",
        principal             = user_principal(app, user_id, group_id),
        manifest_capabilities = frozenset({"user_schedules"}),
    ).capabilities.user_schedules


async def test_user_schedules_belong_to_their_owner_and_the_chat_they_were_made_in(start_app):
    """建、列、删都只针对本人，别人看不到也删不了；群里只有他在这个群里排的，私聊里是他的全部。"""

    app = await start_app()
    await _schedule_agent(app)
    mine, others = _schedules_of(app, OWNER), _schedules_of(app, OTHER)
    entry = await mine.create({"at": time.time() + 3600}, "查一下新文章", {"kind": "task"})
    assert [item["id"] for item in await mine.entries()] == [entry["id"]]
    assert f"user.{entry['id']}" in _scheduled_job_ids(app)
    assert await others.entries() == []
    assert await others.cancel(entry["id"]) is False

    here, elsewhere = (_schedules_of(app, OWNER, group_id=group) for group in (20002, 20003))
    reminder = await here.create({"at": time.time() + 3600}, "提醒交报告", {"kind": "task"})
    assert [item["id"] for item in await here.entries()] == [reminder["id"]]
    assert await elsewhere.entries() == []
    assert await _schedules_of(app, OTHER, group_id=20002).entries() == []
    assert {item["id"] for item in await mine.entries()} == {entry["id"], reminder["id"]}
    # 私聊里排的事在群里既看不到也删不掉；别的群里也删不掉这个群的。
    assert await here.cancel(entry["id"]) is False
    assert await elsewhere.cancel(reminder["id"]) is False
    assert await here.cancel(reminder["id"]) is True
    assert await mine.cancel(entry["id"]) is True
    assert await mine.entries() == []
    assert not {f"user.{entry['id']}", f"user.{reminder['id']}"} & set(_scheduled_job_ids(app))


async def test_user_schedule_survives_restart_and_fires_with_the_owners_current_rights(start_app):
    """排的时候是 Bot 管理员；重启后照样排上，到点时按现在的配置签发无人值守的私聊主体。"""

    admins = {"admin_user_ids": [f"qq:{OWNER}"]}
    app = await start_app(secrets=admins)
    await _schedule_agent(app)
    created = await _schedules_of(app, OWNER).create(
        {"at": time.time() + 3600}, "看看作业跑完没有", {"kind": "wake", "note": "接着看"}
    )
    await app.stop()

    restarted = await start_app(secrets=admins)
    assert restarted.identity_service.is_admin(OWNER)
    # 到点前撤掉了他的 Bot 管理员：签发的主体照现在的配置算。
    restarted.identity_service.load_admins({"admin_user_ids": []})
    await run_user_schedule(restarted, created["id"])

    ((payload, principal),) = PROBE.log("runs")
    assert (payload["id"], payload["task"], payload["data"]) == (
        created["id"],
        "看看作业跑完没有",
        {"kind": "wake", "note": "接着看"},
    )
    assert (principal.kind, principal.user_id, principal.group_id) == ("user", str(OWNER), None)
    assert principal.unattended and principal.is_private and not principal.is_bot_admin
    # 只跑一次的跑过就删。
    assert restarted.user_schedules.entries(f"qq:{OWNER}") == []

    # 群里排的到点回到那个群：签发他在这个群里的无人值守主体。
    reminder = await _schedules_of(restarted, OWNER, group_id=20002).create(
        {"at": time.time() + 3600}, "提醒交报告", {"kind": "task"}
    )
    await run_user_schedule(restarted, reminder["id"])
    _payload, in_group = PROBE.log("runs")[-1]
    assert (in_group.user_id, in_group.group_id) == (str(OWNER), "20002")
    assert in_group.unattended and not in_group.is_private


def test_missed_runs_catch_up_once_within_the_window(tmp_path):
    book = UserScheduleBook(tmp_path / "user_schedules.json")
    limits = UserScheduleLimits(catch_up_hours=12)
    now  = 1_800_000_000.0
    zone = "Asia/Shanghai"
    once = book.create(
        f"qq:{OWNER}", {"at": now + 3600}, "一次", {}, now=now, limits=limits, timezone=zone
    )
    daily = book.create(
        f"qq:{OWNER}",
        {"cron": {"hour": 9, "minute": 0}},
        "每天",
        {},
        now      = now,
        limits   = limits,
        timezone = zone,
    )
    # 停机错过了那一次，恢复时还在时限之内：恢复后补跑，还没到点的照原时刻。
    back = once["next_run_at"] + 7200
    plan = dict(book.plan(now=back, limits=limits, timezone=zone))
    assert plan == {once["id"]: back + CATCH_UP_DELAY_SECONDS, daily["id"]: daily["next_run_at"]}
    # 晚跑的一次交给 agent 时带着本该跑的时刻，重复的那条接着排到下一次。
    late = daily["next_run_at"] + 3600
    run = book.begin_run(daily["id"], now=late, limits=limits, timezone=zone)
    assert run is not None and run["scheduled_at"] == daily["next_run_at"]
    assert run["next_run_at"] > late
    # 错过太久的不补：一次性的删掉，重复的改到下一次。
    far = late + 3 * 86400
    plan = dict(book.plan(now=far, limits=limits, timezone=zone))
    assert once["id"] not in plan and plan[daily["id"]] > far
    assert [item["id"] for item in book.entries(f"qq:{OWNER}")] == [daily["id"]]


def test_user_schedule_limits_bound_counts_intervals_and_daily_runs(tmp_path):
    book = UserScheduleBook(tmp_path / "user_schedules.json")
    limits = UserScheduleLimits(max_per_user=2, min_interval_minutes=10, max_runs_per_day=1)
    now  = 1_800_000_000.0
    zone = "Asia/Shanghai"

    def create(trigger, owner=OWNER):
        return book.create(f"qq:{owner}", trigger, "事", {}, now=now, limits=limits, timezone=zone)

    for trigger in (
        {"at": now + 60},
        {"cron": {"minute": "*/5"}},
        {"cron": {"second": 0}},
        {"at": True},
        {"every": 5},
    ):
        with pytest.raises(ValueError):
            create(trigger)
    first = create({"at": now + 600})
    create({"cron": {"hour": 9, "minute": 30}})
    with pytest.raises(ValueError, match="每人至多"):
        create({"at": now + 7200})
    create({"at": now + 7200}, owner=OTHER)
    # 所有人合计每天一次：用完以后重复的那条跳过这一次、下一次照常；一次性的原样留着，重排时补跑。
    assert book.begin_run(first["id"], now=now + 600, limits=limits, timezone=zone)["ran"]
    (other,) = book.entries(f"qq:{OTHER}")
    repeating = book.entries(f"qq:{OWNER}")[0]
    skipped = book.begin_run(repeating["id"], now=now + 7200, limits=limits, timezone=zone)
    assert not skipped["ran"] and skipped["next_run_at"] > now + 7200
    kept = book.begin_run(other["id"], now=now + 7200, limits=limits, timezone=zone)
    assert not kept["ran"] and kept["next_run_at"] == kept["scheduled_at"]
    assert book.entries(f"qq:{OTHER}") == [other]


async def test_isolated_runs_keep_user_schedules_out_of_the_scheduler(start_app):
    app = await start_app(enable_plugin_schedules=False)
    await _schedule_agent(app)
    entry = await _schedules_of(app, OWNER).create({"at": time.time() + 3600}, "事", {})
    assert f"user.{entry['id']}" not in _scheduled_job_ids(app)
    await app.stop()
    restarted = await start_app(enable_plugin_schedules=False)
    assert f"user.{entry['id']}" not in _scheduled_job_ids(restarted)


async def test_a_due_run_is_caught_up_on_schedule_startup(start_app):
    """到点时 agent 不在：这一条原样留着；下次启动重排日程表时按补跑规则补上。"""

    app = await start_app()
    await _schedule_agent(app)
    entry = await _schedules_of(app, OWNER).create({"at": time.time() + 3600}, "事", {})
    await app.plugin_manager.unload_plugin("xiaoqing_agent")
    late = SimpleNamespace(time=lambda: entry["next_run_at"] + 120)
    with patch("core.app.scheduling.time", late):
        await run_user_schedule(app, entry["id"])
        assert PROBE.log("runs") == []
        assert app.user_schedules.entries(f"qq:{OWNER}") == [entry]
        await app.stop()
        restarted = await start_app()
    job       = restarted.scheduler.ensure_started().get_job(f"user.{entry['id']}")
    caught_up = entry["next_run_at"] + 120 + CATCH_UP_DELAY_SECONDS
    assert job.next_run_time.timestamp() == pytest.approx(caught_up, abs=1e-3)
