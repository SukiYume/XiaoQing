"""插件与用户计划任务及其会话。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import pytest_asyncio

from core.app import XiaoQingApp
from core.delivery import DeliveryReceipt, DeliverySegments, current_action_sink
from core.onebot import OneBotActionOutcomeUnknown
from core.user_schedules import CATCH_UP_DELAY_SECONDS, UserScheduleBook, UserScheduleLimits
from tests.helpers.app_test_support import (
    load_test_plugin,
    load_text_command_plugin,
    plugin_context_for,
    service_declaration,
    set_app_config,
    user_principal,
)
from tests.helpers.assertions import public_error_reply, text_segments_text
from tests.helpers.asyncio_tools import BlockingConcurrencyProbe, wait_until
from tests.helpers.plugin_manager_test_support import (
    _isolate_process_global_plugin_import_state as _isolate_process_global_plugin_import_state,
)
from tests.helpers.plugin_probe import PROBE

pytestmark = pytest.mark.unit


def _trusted_sender(app: XiaoQingApp, *, results=True) -> AsyncMock:
    """在 OneBot 发送器边界放一个已连接、可信的假 WebSocket 连接，返回它的 ``send_action``。

    插件上下文发送时若没有已连接的 WS，会先等待 WS 最多 2 秒再退到 HTTP；放一个已连接的 WS
    让发送立刻到达边界。

    ``results`` 为单个值时每次都返回它；为列表时按顺序逐次返回。
    """

    send = (
        AsyncMock(side_effect=list(results))
        if isinstance(results, list)
        else AsyncMock(return_value=results)
    )
    app.ws_client = SimpleNamespace(
        credentials_trusted = True,
        connected           = lambda: True,
        send_action         = send,
    )
    return send


# 计划任务的处理函数：什么也不做；清单里声明的 ``handler`` 指向它。
SCHEDULED_SOURCE = """
async def scheduled(context):
    return []
"""

# 计划任务到期时记下 Core 交给插件的上下文里的投递目标。

# 对外发出的消息交给它观察：记下动作、上下文和来源插件。
OBSERVER_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def observe(payload, context):
    PROBE.log("observed").append((payload["action"], context, payload["source_plugin"]))
    return []
"""


# 计划任务到期时记下 Core 交给插件的主体，再按 ``PROBE.script("scheduled", ...)`` 预设的结果行事：
# 异常实例就抛出，其他值原样返回。
SCHEDULE_RECORDER_SOURCE = """
from core.delivery import ScheduledBroadcastError, scheduled_broadcast
from tests.helpers.plugin_probe import PROBE

async def scheduled(context):
    PROBE.log("principals").append(context.principal)
    outcome = PROBE.next_result("scheduled")
    if outcome == "report":
        raise ScheduledBroadcastError from ValueError("failed")
    if isinstance(outcome, BaseException):
        raise outcome
    return await scheduled_broadcast(context, outcome or [])
"""


@pytest_asyncio.fixture
async def scheduler_app(temp_app_root: Path):
    """真实应用（调度器需要运行中的事件循环）；用例结束时关掉调度器。"""

    app = XiaoQingApp(temp_app_root)
    yield app
    app.scheduler.shutdown()


def _scheduled_job_ids(app: XiaoQingApp) -> list[str]:
    assert app.scheduler.scheduler is not None
    return sorted(job.id for job in app.scheduler.scheduler.get_jobs())


async def _scheduled_job(
    app: XiaoQingApp,
    source: str = SCHEDULE_RECORDER_SOURCE,
    *,
    manifest: dict | None = None,
    **entry,
):
    """装入带一条计划任务 ``poll`` 的真实插件 ``test_plugin``，返回调度器登记的那条任务。

    ``entry`` 是清单里这条计划任务的其他字段（``delivery``、``group_ids``）；到期执行就是
    ``await job.func()``，走的正是 Core 登记的 ``_run_job``。
    """

    await load_test_plugin(
        app,
        "test_plugin",
        source,
        schedule=[{"id": "poll", "handler": "scheduled", "cron": {"minute": "*"}, **entry}],
        **(manifest or {}),
    )
    app._reschedule()
    assert app.scheduler.scheduler is not None
    (job,) = app.scheduler.scheduler.get_jobs()
    return job


# 自行向 ``context.default_groups()`` 逐个发送、不返回结果的计划任务。
SELF_DELIVERING_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def scheduled(context):
    PROBE.log("principals").append(context.principal)
    for group_id in context.default_groups():
        await context.send_action(
            {"action": "send_group_msg", "params": {"group_id": group_id, "message": []}}
        )
    return []
"""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("manifest_groups", "expected_groups"),
    [
        ([101, 202], [101, 202]),
        (None, [303]),
        ([], []),
    ],
)
async def test_app_run_job_exposes_core_resolved_groups_to_self_delivering_plugins(
    scheduler_app: XiaoQingApp,
    manifest_groups: list[int] | None,
    expected_groups: list[int],
) -> None:
    """自行确认投递结果的插件也只能使用 Core 解析后的调度目标。"""

    app = scheduler_app
    set_app_config(app, default_group_ids=[303])
    send  = _trusted_sender(app)
    entry = {} if manifest_groups is None else {"group_ids": manifest_groups}
    job   = await _scheduled_job(app, SELF_DELIVERING_SOURCE, **entry)

    await job.func()

    sent_groups = [call.args[0]["params"]["group_id"] for call in send.await_args_list]
    assert sent_groups == expected_groups

    assert [
        target.group_id for target in PROBE.log("principals")[0].delivery_targets
    ] == expected_groups


@pytest.mark.asyncio
async def test_invalid_schedule_override_skips_the_run(scheduler_app: XiaoQingApp) -> None:
    app = scheduler_app
    set_app_config(app, plugins={"test_plugin": {"schedules": {"poll": {"group_ids": "123"}}}})
    job = await _scheduled_job(app, group_ids=[101])

    await job.func()

    # 处理函数没有被执行，也没有为这次运行签发过主体
    assert PROBE.log("principals") == []


@pytest.mark.asyncio
async def test_app_run_job_rejects_invalid_group_ids_before_plugin_execution(
    scheduler_app: XiaoQingApp,
):
    app = scheduler_app
    set_app_config(app, default_group_ids=[123, "invalid"])
    job = await _scheduled_job(app)

    await job.func()

    assert PROBE.log("principals") == []


# 静默计划任务：尝试主动发送，并返回一段不该被投递的文字。
SILENT_SCHEDULE_SOURCE = """
from core.delivery import ScheduledDelivery
from tests.helpers.plugin_probe import PROBE

async def scheduled(context):
    PROBE.log("principals").append(context.principal)
    PROBE.log("active_send").append(
        await context.send_action(
            {"action": "send_group_msg", "params": {"group_id": 123, "message": []}}
        )
    )
    return [ScheduledDelivery.private(42, [{"type": "text", "data": {"text": "must stay silent"}}])]
"""


@pytest.mark.asyncio
async def test_silent_schedule_runs_without_any_delivery_capability(scheduler_app: XiaoQingApp):
    app = scheduler_app
    set_app_config(app, default_group_ids=[123, "invalid"])
    send = _trusted_sender(app)
    job = await _scheduled_job(app, SILENT_SCHEDULE_SOURCE, delivery="silent")

    await job.func()

    (principal,) = PROBE.log("principals")
    assert principal.schedule_delivery == "silent"
    assert principal.delivery_targets == ()
    assert PROBE.log("active_send") == [False]
    send.assert_not_awaited()


# 定向计划任务：主动发送三条，再把三份定向结果交回 Core。
TARGETED_SCHEDULE_SOURCE = """
from core.delivery import ScheduledDelivery
from tests.helpers.plugin_probe import PROBE

async def scheduled(context):
    for action in (
        {"action": "send_group_msg", "params": {"group_id": 101, "message": []}},
        {"action": "send_group_msg", "params": {"group_id": 999, "message": []}},
        {"action": "send_private_msg", "params": {"user_id": 42, "message": []}},
    ):
        PROBE.log("active_outcomes").append(await context.send_action(action))
    return [
        ScheduledDelivery.group(101, [{"type": "text", "data": {"text": "allowed group"}}]),
        ScheduledDelivery.group(999, [{"type": "text", "data": {"text": "blocked group"}}]),
        ScheduledDelivery.private(42, [{"type": "text", "data": {"text": "allowed private"}}]),
    ]
"""


@pytest.mark.asyncio
async def test_targeted_schedule_validates_returned_and_active_targets(scheduler_app: XiaoQingApp):
    app  = scheduler_app
    send = _trusted_sender(app)
    job = await _scheduled_job(app, TARGETED_SCHEDULE_SOURCE, delivery="targeted", group_ids=[101])

    await job.func()

    assert PROBE.log("active_outcomes") == [True, False, True]
    actions = [call.args[0] for call in send.await_args_list]
    assert [
        (action["action"], action["params"].get("group_id"), action["params"].get("user_id"))
        for action in actions
    ] == [
        ("send_group_msg", 101, None),
        ("send_private_msg", None, 42),
        ("send_group_msg", 101, None),
        ("send_private_msg", None, 42),
    ]


# 回话计划任务：主动发送两条，再把发回两个请求所在会话的回话交给 Core。
REPLY_SCHEDULE_SOURCE = """
from core.delivery import ScheduledDelivery
from tests.helpers.plugin_probe import PROBE

async def scheduled(context):
    for action in (
        {"action": "send_group_msg", "params": {"group_id": 999, "message": []}},
        {"action": "send_private_msg", "params": {"user_id": 42, "message": []}},
    ):
        PROBE.log("active_outcomes").append(await context.send_action(action))
    return [
        ScheduledDelivery.group(999, [{"type": "text", "data": {"text": "asking group"}}]),
        ScheduledDelivery.private(42, [{"type": "text", "data": {"text": "asking friend"}}]),
    ]
"""


@pytest.mark.asyncio
async def test_reply_schedule_sends_back_to_any_asking_chat_and_only_through_core(
    scheduler_app: XiaoQingApp,
):
    app = scheduler_app
    set_app_config(app, default_group_ids=[101])
    send = _trusted_sender(app)
    job = await _scheduled_job(app, REPLY_SCHEDULE_SOURCE, delivery="reply")

    await job.func()

    # 主动发送一律拒绝；交回的回话不受目标群限制，群里请的回到那个群，私聊请的回私聊。
    assert PROBE.log("active_outcomes") == [False, False]
    actions = [call.args[0] for call in send.await_args_list]
    assert [
        (action["action"], action["params"].get("group_id"), action["params"].get("user_id"))
        for action in actions
    ] == [("send_group_msg", 999, None), ("send_private_msg", None, 42)]


# 定向计划任务交出三条带发前确认和结算的私聊消息（插件入口里的 confirm / settle，按名字由 Core 调用）：
# 一条确认时拒绝，一条确认时抛错，一条确认通过、交回一份写着哪一代确认的票据。确认和结算都记下自己是
# 哪一代（GENERATION）。关闭时记一笔，再停 ``PROBE.slots["shutdown_seconds"]`` 秒（默认不停）。
CONFIRMED_SCHEDULE_SOURCE = """
import asyncio

from core.delivery import ScheduledDelivery
from core.interfaces import DeliveryTarget
from tests.helpers.plugin_probe import PROBE

GENERATION = "{generation}"


def message(user_id, name):
    return ScheduledDelivery(
        DeliveryTarget("private", user_id),
        ({{"type": "text", "data": {{"text": name}}}},),
        confirm = "confirm",
        settle  = "settle",
        payload = {{"name": name}},
    )


async def scheduled(context):
    return [message(41, "refused"), message(42, "broken"), message(43, "sent")]


async def confirm(payload, context):
    PROBE.log("confirmed").append((GENERATION, payload["name"]))
    if payload["name"] == "broken":
        raise RuntimeError("confirm blew up")
    return {{"confirmed_by": GENERATION}} if payload["name"] == "sent" else False


async def settle(payload, delivered, message_ids, ticket, context):
    PROBE.log("settled").append((GENERATION, payload["name"], delivered, ticket))


async def shutdown(context):
    PROBE.log("shutdown").append(GENERATION)
    await asyncio.sleep(PROBE.slots.get("shutdown_seconds", 0))
"""


@pytest.mark.asyncio
async def test_targeted_schedule_sends_only_confirmed_messages_and_settles_each_once(
    scheduler_app: XiaoQingApp,
):
    """每条在交给传输之前过一遍插件的确认：返回假或抛错的不发、按未投递结算（没有票据），接着发下一条；
    发出的按传输结果结算一次，确认交回的票据原样交给结算。"""

    app  = scheduler_app
    send = _trusted_sender(app)
    job  = await _scheduled_job(
        app, CONFIRMED_SCHEDULE_SOURCE.format(generation="v1"), delivery="targeted"
    )

    await job.func()

    assert [call.args[0]["params"]["user_id"] for call in send.await_args_list] == [43]
    assert PROBE.log("confirmed") == [("v1", "refused"), ("v1", "broken"), ("v1", "sent")]
    assert PROBE.log("settled") == [
        ("v1", "refused", False, None),
        ("v1", "broken", False, None),
        ("v1", "sent", True, {"confirmed_by": "v1"}),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [True, False, None])
async def test_pending_receipt_is_settled_after_next_start(scheduler_app: XiaoQingApp, outcome):
    """停机时暂存已发出的消息回执，下次启动用持久化票据结算。"""

    app = scheduler_app
    await load_test_plugin(app, "test_plugin", CONFIRMED_SCHEDULE_SOURCE.format(generation="v1"))
    loaded = app.plugin_manager.get("test_plugin")
    assert loaded is not None
    (sent,) = [m for m in await loaded.module.scheduled(None) if m.payload["name"] == "sent"]
    PROBE.slots["shutdown_seconds"] = 0.05  # 旧一代关闭时停一会儿，空档留在那里
    changing: list[asyncio.Task]    = []

    async def transport(_action):
        """模拟 OneBot 在插件关闭期间返回发送结果。"""

        changing.append(asyncio.create_task(app.plugin_manager.unload_plugin("test_plugin")))
        await wait_until(lambda: bool(PROBE.log("shutdown")))
        if outcome is None:
            raise OneBotActionOutcomeUnknown("no response")
        return outcome

    app.ws_client = SimpleNamespace(
        credentials_trusted=True, connected=lambda: True, send_action=transport
    )
    principal = app.identity_service.issue(kind="scheduled_system", schedule_delivery="targeted")

    await app._deliver_schedule_result([sent], "test_plugin", principal, "req")
    await asyncio.gather(*changing)

    assert PROBE.log("settled") == []
    assert list((app.scheduled_settlements.root / "test_plugin").glob("*.json"))
    restarted = XiaoQingApp(app.root)
    await restarted.start()
    await restarted.stop()
    assert PROBE.log("settled") == [("v1", "sent", outcome, {"confirmed_by": "v1"})]
    assert not list((app.scheduled_settlements.root / "test_plugin").glob("*.json"))


@pytest.mark.asyncio
async def test_messages_of_an_unloaded_plugin_are_not_sent(scheduler_app: XiaoQingApp):
    """当前插件不可用时，发送前的确认阻止投递。"""

    app  = scheduler_app
    send = _trusted_sender(app)
    await load_test_plugin(app, "test_plugin", CONFIRMED_SCHEDULE_SOURCE.format(generation="v1"))
    loaded = app.plugin_manager.get("test_plugin")
    assert loaded is not None
    handed_over = await loaded.module.scheduled(None)
    await app.plugin_manager.unload_plugin("test_plugin")
    principal = app.identity_service.issue(kind="scheduled_system", schedule_delivery="targeted")

    await app._deliver_schedule_result(handed_over, "test_plugin", principal, "req")

    send.assert_not_awaited()
    assert PROBE.log("confirmed") == []


@pytest.mark.asyncio
async def test_app_scheduled_delivery_receipt_rolls_back_on_partial_group_failure(
    scheduler_app: XiaoQingApp,
):
    app         = scheduler_app
    committed   = Mock()
    rolled_back = Mock()
    receipt     = DeliveryReceipt(
        expected_actions = 1,
        commit           = committed,
        rollback         = rolled_back,
        unknown          = rolled_back,
    )
    PROBE.script(
        "scheduled",
        DeliverySegments([{"type": "text", "data": {"text": "scheduled result"}}], receipt),
    )
    _trusted_sender(app, results=[True, False])
    job = await _scheduled_job(app, group_ids=[123, 456])

    await job.func()

    assert receipt.resolved is True

    committed.assert_not_called()
    rolled_back.assert_called_once_with()


# 到期时交给测试放进 ``PROBE.slots["probe"]`` 的并发探针执行。
BLOCKING_SCHEDULE_SOURCE = """
from tests.helpers.plugin_probe import PROBE

async def scheduled(context):
    return await PROBE.slots["probe"].run(context)
"""


@pytest.mark.asyncio
async def test_app_run_job_uses_plugin_sequential_gate(scheduler_app: XiaoQingApp):
    """Scheduled calls share the same manifest gate as message handlers."""
    app                  = scheduler_app
    entered              = asyncio.Event()
    release              = asyncio.Event()
    probe                = BlockingConcurrencyProbe(entered, release)
    PROBE.slots["probe"] = probe
    job                  = await _scheduled_job(
        app, BLOCKING_SCHEDULE_SOURCE, manifest={"concurrency": "sequential"}
    )

    first = asyncio.create_task(job.func())
    await asyncio.wait_for(entered.wait(), timeout=5)
    second = asyncio.create_task(job.func())
    await asyncio.sleep(0)
    assert probe.maximum_active == 1

    release.set()
    await asyncio.gather(first, second)
    assert probe.maximum_active == 1


@pytest.mark.asyncio
async def test_send_action_resolves_declared_observer_for_external_plugin_text(
    temp_app_root: Path,
):
    app = XiaoQingApp(temp_app_root)
    _trusted_sender(app)
    observed = PROBE.log("observed")
    await load_test_plugin(
        app,
        "xiaoqing_chat",
        OBSERVER_SOURCE,
        services=[service_declaration("core.observe_outgoing_action", "observe", ("core",))],
    )

    action = {
        "action": "send_group_msg",
        "params": {
            "group_id": 123,
            "message" : [{"type": "text", "data": {"text": "地震播报"}}],
        },
        "_source_plugin": "earthquake",
    }

    await app._send_action(action)

    assert len(observed) == 1
    observed_action, context, source_plugin = observed[0]
    assert observed_action == action
    assert source_plugin == "earthquake"
    assert context.plugin_name == "xiaoqing_chat"
    assert context.current_user_id is None
    assert context.current_group_id == 123
    assert context.principal.kind == "lifecycle"
    assert context.principal.group_id is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome", [None, ValueError("failed"), asyncio.CancelledError(), "report"]
)
async def test_broadcast_sends_only_requested_error_replies(scheduler_app: XiaoQingApp, outcome):
    send = _trusted_sender(scheduler_app)
    PROBE.script("scheduled", outcome)
    job = await _scheduled_job(scheduler_app, group_ids=[123])
    await job.func()
    assert len(PROBE.log("principals")) == 1
    if outcome == "report":
        send.assert_awaited_once()
        action = send.await_args.args[0]
        assert action["params"]["group_id"] == 123
        assert (
            public_error_reply(text_segments_text(action["params"]["message"]))["type_name"]
            == "ValueError"
        )
    else:
        send.assert_not_awaited()


@pytest.mark.asyncio
async def test_app_reschedule_rejects_missing_handler_before_replacement(
    scheduler_app: XiaoQingApp,
):
    """任何一条任务的处理函数缺失就整体不替换：旧任务还在，合格的那条也没有加进去。"""

    app = scheduler_app
    await load_test_plugin(
        app,
        "test_plugin",
        SCHEDULED_SOURCE,
        schedule=[
            {"id": "valid", "handler": "scheduled", "cron": {"minute": "*"}},
            {"id": "missing", "handler": "absent", "cron": {"minute": "*"}},
        ],
    )
    with pytest.raises(ValueError, match="missing or not callable"):
        app._reschedule()

    assert _scheduled_job_ids(app) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outer_sink", [False, True])
async def test_inbound_event_returns_reply_and_restores_outer_sender(
    temp_app_root: Path, outer_sink: bool
):
    app = XiaoQingApp(temp_app_root)
    await load_text_command_plugin(app)
    sink  = AsyncMock() if outer_sink else None
    token = current_action_sink.set(sink)
    try:
        actions = await app._handle_inbound_event(
            {
                "post_type"   : "message",
                "message_type": "private",
                "user_id"     : 12345,
                "message"     : "/echo",
            }
        )
        assert current_action_sink.get() is sink
    finally:
        current_action_sink.reset(token)
    [action] = actions
    assert action["action"] == "send_private_msg" and action["params"]["user_id"] == 12345
    if sink is not None:
        sink.assert_not_awaited()


# ──────────────────── 用户自己的定时任务 ────────────────────

OWNER, OTHER = 860001, 860002

# 假的 agent：到点时记下 Core 交来的这一条和签发的主体。
SCHEDULE_AGENT_SOURCE = """
from tests.helpers.plugin_probe import PROBE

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
        services     = [service_declaration("agent.run_schedule", "run_schedule", ("core",))],
    )


def _schedules_of(app: XiaoQingApp, user_id: int, group_id: int | None = None):
    """这个人在私聊（或群里）的 agent 上下文里拿到的定时任务能力。"""

    return plugin_context_for(
        app,
        "xiaoqing_agent",
        user_id               = user_id,
        group_id              = group_id,
        principal             = user_principal(app, user_id, group_id),
        manifest_capabilities = frozenset({"user_schedules"}),
    ).capabilities.user_schedules


@pytest.mark.asyncio
async def test_user_schedules_belong_to_their_owner_in_private_chat(scheduler_app: XiaoQingApp):
    """只在私聊里签发；建、列、删都只针对本人，别人看不到也删不了。"""

    app = scheduler_app
    await _schedule_agent(app)
    mine, others = _schedules_of(app, OWNER), _schedules_of(app, OTHER)
    assert _schedules_of(app, OWNER, group_id=20002) is None
    entry = await mine.create({"at": time.time() + 3600}, "查一下新文章", {"kind": "task"})
    assert [item["id"] for item in await mine.entries()] == [entry["id"]]
    assert f"user.{entry['id']}" in _scheduled_job_ids(app)
    assert await others.entries() == []
    assert await others.cancel(entry["id"]) is False
    assert await mine.cancel(entry["id"]) is True
    assert await mine.entries() == [] and f"user.{entry['id']}" not in _scheduled_job_ids(app)


@pytest.mark.asyncio
async def test_user_schedule_survives_restart_and_fires_with_the_owners_current_rights(
    temp_app_root: Path,
):
    """排的时候是 Bot 管理员；重启后照样排上，到点时按现在的配置签发无人值守的私聊主体。"""

    app = XiaoQingApp(temp_app_root)
    app.identity_service.load_admins({"admin_user_ids": [OWNER]})
    await _schedule_agent(app)
    created = await _schedules_of(app, OWNER).create(
        {"at": time.time() + 3600}, "看看作业跑完没有", {"kind": "wake", "note": "接着看"}
    )
    await app.plugin_manager.unload_plugin("xiaoqing_agent")
    app.scheduler.shutdown()

    restarted = XiaoQingApp(temp_app_root)
    try:
        await _schedule_agent(restarted)
        restarted._reschedule()
        assert restarted.scheduler.scheduler is not None
        job = restarted.scheduler.scheduler.get_job(f"user.{created['id']}")
        assert job is not None
        # 到点前撤掉了他的 Bot 管理员：签发的主体照现在的配置算。
        restarted.identity_service.load_admins({"admin_user_ids": []})
        await job.func()
    finally:
        restarted.scheduler.shutdown()

    ((payload, principal),) = PROBE.log("runs")
    assert (payload["id"], payload["task"], payload["data"]) == (
        created["id"],
        "看看作业跑完没有",
        {"kind": "wake", "note": "接着看"},
    )
    assert (principal.kind, principal.user_id, principal.group_id) == ("user", OWNER, None)
    assert principal.unattended and principal.is_private and not principal.is_bot_admin
    # 只跑一次的跑过就删。
    assert restarted.user_schedules.entries(OWNER) == []


def test_missed_runs_catch_up_once_within_the_window(tmp_path: Path):
    book = UserScheduleBook(tmp_path / "user_schedules.json")
    limits = UserScheduleLimits(catch_up_hours=12)
    now  = 1_800_000_000.0
    zone = "Asia/Shanghai"
    once = book.create(OWNER, {"at": now + 3600}, "一次", {}, now=now, limits=limits, timezone=zone)
    daily = book.create(
        OWNER, {"cron": {"hour": 9, "minute": 0}}, "每天", {}, now=now, limits=limits, timezone=zone
    )
    # 停机错过了那一次，恢复时还在时限之内：恢复后补跑，还没到点的照原时刻。
    back = once["next_run_at"] + 7200
    plan = dict(book.plan(now=back, limits=limits, timezone=zone))
    assert plan == {
        once["id"] : back + CATCH_UP_DELAY_SECONDS,
        daily["id"]: daily["next_run_at"],
    }
    # 晚跑的一次交给 agent 时带着本该跑的时刻，重复的那条接着排到下一次。
    late = daily["next_run_at"] + 3600
    run = book.begin_run(daily["id"], now=late, limits=limits, timezone=zone)
    assert run is not None and run["scheduled_at"] == daily["next_run_at"]
    assert run["next_run_at"] > late
    # 错过太久的不补：一次性的删掉，重复的改到下一次。
    far = late + 3 * 86400
    plan = dict(book.plan(now=far, limits=limits, timezone=zone))
    assert once["id"] not in plan and plan[daily["id"]] > far
    assert [item["id"] for item in book.entries(OWNER)] == [daily["id"]]


def test_user_schedule_limits_bound_counts_intervals_and_daily_runs(tmp_path: Path):
    book = UserScheduleBook(tmp_path / "user_schedules.json")
    limits = UserScheduleLimits(max_per_user=2, min_interval_minutes=10, max_runs_per_day=1)
    now  = 1_800_000_000.0
    zone = "Asia/Shanghai"

    def create(trigger, owner=OWNER):
        return book.create(owner, trigger, "事", {}, now=now, limits=limits, timezone=zone)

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
    (other,) = book.entries(OTHER)
    repeating = book.entries(OWNER)[0]
    skipped = book.begin_run(repeating["id"], now=now + 7200, limits=limits, timezone=zone)
    assert not skipped["ran"] and skipped["next_run_at"] > now + 7200
    kept = book.begin_run(other["id"], now=now + 7200, limits=limits, timezone=zone)
    assert not kept["ran"] and kept["next_run_at"] == kept["scheduled_at"]
    assert book.entries(OTHER) == [other]


@pytest.mark.asyncio
async def test_isolated_runs_keep_user_schedules_out_of_the_scheduler(scheduler_app: XiaoQingApp):
    app = scheduler_app
    set_app_config(app, enable_plugin_schedules=False)
    await _schedule_agent(app)
    entry = await _schedules_of(app, OWNER).create({"at": time.time() + 3600}, "事", {})
    app._reschedule()
    assert f"user.{entry['id']}" not in _scheduled_job_ids(app)


@pytest.mark.asyncio
async def test_a_due_run_is_caught_up_on_schedule_startup(
    scheduler_app: XiaoQingApp,
):
    """到点时 agent 不在：这一条原样留着；跑定时任务的插件重新加载时日程表重排，按补跑规则补上。"""

    app = scheduler_app
    await _schedule_agent(app)
    entry = await _schedules_of(app, OWNER).create({"at": time.time() + 3600}, "事", {})
    await app.plugin_manager.unload_plugin("xiaoqing_agent")
    late = SimpleNamespace(time=lambda: entry["next_run_at"] + 120)
    with patch("core.app_scheduling.time", late):
        await app._run_user_schedule(entry["id"])
        assert PROBE.log("runs") == []
        assert app.user_schedules.entries(OWNER) == [entry]
        await _schedule_agent(app)
        app._reschedule()
    assert app.scheduler.scheduler is not None
    job       = app.scheduler.scheduler.get_job(f"user.{entry['id']}")
    caught_up = entry["next_run_at"] + 120 + CATCH_UP_DELAY_SECONDS
    assert job.next_run_time.timestamp() == pytest.approx(caught_up, abs=1e-3)
