"""arXiv 摘要和管理器策略。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import tests.helpers.codex_test_support as _fixture_support
from core.interfaces import (
    DeliveryTarget,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
)
from plugins.codex import main as codex_main
from plugins.codex import manager as codex_manager
from tests.helpers.codex_test_support import (
    FakeRunner,
    arxiv_addon,
    codex_context,
    install_fake_manager,
    valid_arxiv_summary,
    wait_manager_idle,
)
from tests.helpers.companion_test_support import CompanionHarness

reset_codex_manager = _fixture_support.reset_codex_manager


@pytest.mark.asyncio
async def test_system_arxiv_summary_fans_out_once_and_never_uses_old_session_owner(
    tmp_path: Path,
):
    targets = (DeliveryTarget("group", 11), DeliveryTarget("group", 22))
    context = codex_context(tmp_path)
    context.principal = PluginPrincipal(kind="scheduled_system", delivery_targets=targets)
    context.capabilities = PluginCapabilities(is_system=True)
    runner = FakeRunner(
        result_text=valid_arxiv_summary(
            "2026-07-11",
            "https://arxiv.org/abs/2607.00001",
            "fanout summary",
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
    assert [
        action["params"].get("group_id") for (action,), _ in context.send_action.await_args_list
    ] == [11, 22]
    assert all(
        action["action"] == "send_group_msg" for (action,), _ in context.send_action.await_args_list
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
    assert [
        action["params"].get("group_id") for (action,), _ in context.send_action.await_args_list
    ] == [44, 55]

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


@pytest.mark.asyncio
async def test_same_date_replays_only_when_canonical_link_set_matches(
    tmp_path: Path,
) -> None:
    context     = codex_context(tmp_path)
    first_link  = "https://arxiv.org/abs/2608.00001"
    second_link = "https://arxiv.org/abs/2608.00002"
    runner      = FakeRunner(
        result_text=valid_arxiv_summary(
            "2026-08-06",
            first_link,
            "first listing summary",
        )
    )
    manager = install_fake_manager(context, runner)

    await arxiv_addon(manager).enqueue_or_replay(
        date     = "2026-08-06",
        links    = [first_link],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    await wait_manager_idle(manager)
    assert len(runner.calls) == 2  # 初始化 + 第一份摘要

    context.send_action.reset_mock()
    replay = await arxiv_addon(manager).enqueue_or_replay(
        date     = "2026-08-06",
        links    = ["http://arxiv.org/pdf/2608.00001v3.pdf?download=1"],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    assert "已重发" in replay
    assert len(runner.calls) == 2

    runner.result_text = valid_arxiv_summary(
        "2026-08-06",
        second_link,
        "updated listing summary",
    )
    context.send_action.reset_mock()
    updated = await arxiv_addon(manager).enqueue_or_replay(
        date     = "2026-08-06",
        links    = [second_link],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    await wait_manager_idle(manager)

    assert "已投递" in updated
    assert len(runner.calls) == 3
    assert second_link in runner.calls[-1][1]
    assert first_link not in runner.calls[-1][1]
    assert "updated listing summary" in str(context.send_action.await_args_list)


@pytest.mark.asyncio
async def test_arxiv_summary_public_entrypoint_rejects_wrong_context(
    tmp_path: Path,
):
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


@pytest.mark.asyncio
async def test_cached_codex_manager_reads_live_private_override_rotation_and_deletion(
    tmp_path: Path,
):
    import plugins.codex.manager as manager_module
    from core.config import ConfigManager

    default_cwd  = tmp_path / "default-cwd"
    config_path  = tmp_path / "config.json"
    secrets_path = tmp_path / "secrets.json"
    config_path.write_text(
        json.dumps(
            {
                "plugins": {
                    "codex": {
                        "default_cwd"      : str(default_cwd),
                        "allowed_cwd_roots": [str(tmp_path)],
                        "max_parallel_jobs": 1,
                        "approval_policy"  : "never",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    secrets_path.write_text(
        json.dumps(
            {
                "plugins": {
                    "codex": {
                        "max_parallel_jobs": 2,
                        "approval_policy"  : "on-request",
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    source         = ConfigManager(config_path, secrets_path)
    stale_snapshot = source.snapshot()

    def read_settings() -> PluginSettingsSnapshot:
        snapshot = source.snapshot()
        return PluginSettingsSnapshot(
            config         = snapshot.config,
            secrets        = snapshot.secrets,
            revision       = snapshot.revision,
            config_status  = snapshot.config_status.value,
            secrets_status = snapshot.secrets_status.value,
        )

    context = SimpleNamespace(
        data_dir              = tmp_path / "plugin-data",
        config                = stale_snapshot.config,
        secrets               = stale_snapshot.secrets,
        get_settings_snapshot = read_settings,
        get_secret            = lambda _path: (_ for _ in ()).throw(
            AssertionError("paired Codex settings must not use field reads")
        ),
    )

    manager      = await manager_module.get_manager(context)
    first_runner = manager.runner
    limiter      = manager.global_sem
    assert manager.config.approval_policy == "on-request"
    assert manager.config.max_parallel_jobs == 2

    source.set_plugin_secret("codex", "approval_policy", "on-failure")
    source.set_plugin_secret("codex", "max_parallel_jobs", 3)
    assert await manager_module.get_manager(context) is manager
    assert manager.runner is not first_runner
    assert manager.global_sem is limiter
    assert manager.config.approval_policy == "on-failure"
    assert manager.config.max_parallel_jobs == 3

    assert source.delete_plugin_secret("codex", "approval_policy") is True
    assert source.delete_plugin_secret("codex", "max_parallel_jobs") is True
    assert await manager_module.get_manager(context) is manager
    assert manager.config.approval_policy == "never"
    assert manager.config.max_parallel_jobs == 1
    assert stale_snapshot.secrets["plugins"]["codex"]["approval_policy"] == "on-request"


@pytest.mark.asyncio
async def test_finished_summary_is_offered_to_the_ledger_of_every_chat_it_went_to(
    tmp_path: Path,
) -> None:
    """群里收到的摘要进这个群的账本，私聊收到的进那个人的；同一天只递一次，失败的不递。"""

    targets = (DeliveryTarget("group", 11), DeliveryTarget("private", 33))
    harness = CompanionHarness(tmp_path / "companion", "g11", "u33")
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
    for scope in ("g11", "u33"):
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
    assert [len(harness.inbox(scope)) for scope in ("g11", "u33")] == [1, 1]
