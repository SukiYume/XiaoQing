"""arXiv 摘要和管理器策略。"""

from __future__ import annotations

import pytest

import tests.helpers.codex_test_support as _fixture_support
from core.sdk.interfaces import (
    DeliveryTarget,
    PluginCapabilities,
    PluginPrincipal,
)
from plugins.codex import main as codex_main
from plugins.codex import manager as codex_manager
from tests.helpers import group_scope, private_scope
from tests.helpers.codex_test_support import (
    FakeRunner,
    arxiv_addon,
    codex_context,
    install_fake_manager,
    valid_arxiv_summary,
    wait_manager_idle,
)
from tests.helpers.codex_test_support import fake_codex_context as fake_codex_context
from tests.helpers.companion_test_support import CompanionHarness

reset_codex_manager = _fixture_support.reset_codex_manager


async def test_system_arxiv_summary_fans_out_once_and_never_uses_old_session_owner(tmp_path):
    targets = (DeliveryTarget("group", 11), DeliveryTarget("group", 22))
    context = codex_context(tmp_path)
    context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=targets)
    context.capabilities = PluginCapabilities(is_system=True)
    runner = FakeRunner(
        result_text=valid_arxiv_summary(
            "2026-07-11", "https://arxiv.org/abs/2607.00001", "fanout summary"
        )
    )
    manager = install_fake_manager(context, runner)
    await manager.create_session("astro-ph", None, user_id=999, group_id=333)
    manager.sessions["astro-ph"].thread_id = "existing-thread"

    result = await arxiv_addon(manager).enqueue_or_replay(
        date             = "2026-07-11",
        links            = ["https://arxiv.org/abs/2607.00001"],
        user_id          = None,
        group_id         = None,
        context          = context,
        delivery_targets = targets,
    )
    await wait_manager_idle(manager)

    assert "已投递" in result
    assert len(runner.calls) == 1
    assert [action.target.group_id for (action,), _ in context.send_action.await_args_list] == [
        "11",
        "22",
    ]
    assert all(
        (action.kind, action.target.kind) == ("send_message", "group")
        for (action,), _ in context.send_action.await_args_list
    )

    context.send_action.reset_mock()
    replay_targets = (DeliveryTarget("group", 44), DeliveryTarget("group", 55))
    replay         = await arxiv_addon(manager).enqueue_or_replay(
        date             = "2026-07-11",
        links            = ["https://arxiv.org/abs/2607.00001"],
        user_id          = None,
        group_id         = None,
        context          = context,
        delivery_targets = replay_targets,
    )
    assert "已重发" in replay
    assert len(runner.calls) == 1
    assert [action.target.group_id for (action,), _ in context.send_action.await_args_list] == [
        "44",
        "55",
    ]

    context.send_action.reset_mock()
    await arxiv_addon(manager).enqueue_or_replay(
        date             = "2026-07-12",
        links            = ["https://arxiv.org/abs/2607.00002"],
        user_id          = None,
        group_id         = None,
        context          = context,
        delivery_targets = (),
    )
    await wait_manager_idle(manager)
    assert len(runner.calls) == 2
    context.send_action.assert_not_awaited()


async def test_same_date_replays_only_when_canonical_link_set_matches(context):
    first_link  = "https://arxiv.org/abs/2608.00001"
    second_link = "https://arxiv.org/abs/2608.00002"
    runner      = FakeRunner(
        result_text=valid_arxiv_summary("2026-08-06", first_link, "first listing summary")
    )
    manager = install_fake_manager(context, runner)
    origin  = {
        "user_id"         : 1,
        "group_id"        : 2,
        "context"         : context,
        "delivery_targets": (DeliveryTarget("group", 2),),
    }

    await arxiv_addon(manager).enqueue_or_replay(date="2026-08-06", links=[first_link], **origin)
    await wait_manager_idle(manager)
    assert len(runner.calls) == 2  # 初始化 + 第一份摘要

    context.send_action.reset_mock()
    replay = await arxiv_addon(manager).enqueue_or_replay(
        date="2026-08-06", links=["http://arxiv.org/pdf/2608.00001v3.pdf?download=1"], **origin
    )
    assert "已重发" in replay
    assert len(runner.calls) == 2

    runner.result_text = valid_arxiv_summary("2026-08-06", second_link, "updated listing summary")
    context.send_action.reset_mock()
    updated = await arxiv_addon(manager).enqueue_or_replay(
        date="2026-08-06", links=[second_link], **origin
    )
    await wait_manager_idle(manager)

    assert "已投递" in updated
    assert len(runner.calls) == 3
    assert second_link in runner.calls[-1][1]
    assert first_link not in runner.calls[-1][1]
    assert "updated listing summary" in str(context.send_action.await_args_list)


async def test_arxiv_summary_public_entrypoint_rejects_wrong_context(tmp_path):
    # 谁能触发由 Core 按 /codex 的声明在发出能力时决定；这里只检查调用落在 Codex 自己的上下文里。
    from tests.helpers.settings_snapshot import plugin_test_context

    context = plugin_test_context(
        tmp_path,
        "arxiv_filter",
        principal=PluginPrincipal(kind="user", user_id=1, is_private=True),
        capabilities=PluginCapabilities(is_bot_admin=True),
    )
    with pytest.raises(PermissionError, match="Codex-scoped"):
        await codex_main.enqueue_arxiv_summary_service(
            {"date": "2026-05-19", "links": ["https://arxiv.org/abs/2605.16917"]}, context
        )


async def test_finished_summary_is_offered_to_the_ledger_of_every_chat_it_went_to(tmp_path):
    """群里收到的摘要进这个群的账本，私聊收到的进那个人的；同一天只递一次，失败的不递。"""

    targets = (DeliveryTarget("group", 11), DeliveryTarget("private", 33))
    harness = CompanionHarness(tmp_path / "companion", group_scope(11), private_scope(33))
    context = codex_context(tmp_path)
    context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=targets)
    context.capabilities = PluginCapabilities(is_system=True, companion=harness.service("codex"))
    runner = FakeRunner(
        result_text=valid_arxiv_summary("2026-07-11", "https://arxiv.org/abs/2607.00001", "脉冲星")
    )
    manager = install_fake_manager(context, runner)

    async def summarize(day: str, link: str) -> None:
        await arxiv_addon(manager).enqueue_or_replay(
            date             = day,
            links            = [link],
            user_id          = None,
            group_id         = None,
            context          = context,
            delivery_targets = targets,
        )
        await wait_manager_idle(manager)

    await summarize("2026-07-11", "https://arxiv.org/abs/2607.00001")

    assert context.send_action.await_count == 2, "摘要照常发到两个会话"
    for scope in (group_scope(11), private_scope(33)):
        (offer,) = harness.inbox(scope)
        assert (offer["source"], offer["kind"], offer["dedupe_key"]) == (
            "codex",
            "arxiv_daily_summary",
            "arxiv_daily_summary:2026-07-11",
        )
        assert offer["title"] == "2026-07-11 的 arXiv 论文摘要"
        assert offer["tags"] == ["arxiv", "astro-ph"]
        assert "脉冲星 第一段" in offer["detail"] and offer["due_at"] is None
        fresh = offer["expires_at"] - offer["offered_at"]
        assert fresh == pytest.approx(codex_manager.OFFER_FRESH_SECONDS, abs=1)

    # 同一天换了一批链接又写了一份：账本认得出是同一天的摘要
    await summarize("2026-07-11", "https://arxiv.org/abs/2607.00002")
    runner.exit_code = 1
    await summarize("2026-07-12", "https://arxiv.org/abs/2607.00003")
    assert [len(harness.inbox(scope)) for scope in (group_scope(11), private_scope(33))] == [1, 1]
