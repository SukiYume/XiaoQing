"""arXiv 摘要和管理器策略。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import tests.helpers.codex_test_support as _fixture_support
from plugins.codex import manager as codex_manager
from tests.helpers.codex_test_support import (
    CallbackStreamingProcess,
    DeliveryTarget,
    FakeContext,
    FakeRunner,
    PluginCapabilities,
    PluginPrincipal,
    PluginSettingsSnapshot,
    arxiv_addon,
    codex_arxiv_summary,
    codex_main,
    install_fake_manager,
    valid_arxiv_summary,
    wait_manager_idle,
    wait_until,
)
from tests.helpers.companion_test_support import CompanionHarness, absent_companion

reset_codex_manager = _fixture_support.reset_codex_manager


@pytest.mark.asyncio
async def test_arxiv_summary_validates_date_links_and_canonicalizes_pdf_urls(
    tmp_path: Path,
) -> None:
    context   = FakeContext(tmp_path)
    canonical = "https://arxiv.org/abs/2605.16917"
    runner = FakeRunner(result_text=valid_arxiv_summary("2026-05-19", canonical))
    manager = install_fake_manager(context, runner)
    addon   = arxiv_addon(manager)

    bad_date = await addon.enqueue_or_replay(
        date     = "2026-02-30",
        links    = [canonical],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    bad_link = await addon.enqueue_or_replay(
        date     = "2026-05-19",
        links    = ["https://example.com/2605.16917"],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    too_many = await addon.enqueue_or_replay(
        date     = "2026-05-19",
        links    = [canonical] * (codex_arxiv_summary.MAX_ARXIV_LINKS + 1),
        user_id  = 1,
        group_id = 2,
        context  = context,
    )

    assert "YYYY-MM-DD" in bad_date
    assert "仅支持 arxiv.org" in bad_link
    assert "最多接受" in too_many
    assert manager.sessions == {}

    queued = await addon.enqueue_or_replay(
        date     = "2026-05-19",
        links    = ["http://arxiv.org/pdf/2605.16917v3.pdf?download=1"],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    await wait_manager_idle(manager)

    assert "已投递" in queued
    assert canonical in runner.calls[-1][1]
    assert "v3.pdf" not in runner.calls[-1][1]


@pytest.mark.asyncio
async def test_arxiv_summary_public_entrypoint_uses_addon(tmp_path: Path):
    context           = FakeContext(tmp_path)
    context.principal = PluginPrincipal(
        kind             = "scheduled_system",
        delivery_targets = (DeliveryTarget("group", 2),),
    )
    context.capabilities = PluginCapabilities(is_system=True)
    runner = FakeRunner(
        result_text=valid_arxiv_summary(
            "2026-05-19",
            "https://arxiv.org/abs/2605.16917",
            "entrypoint summary",
        )
    )
    manager = install_fake_manager(context, runner)

    result = await codex_arxiv_summary.enqueue_or_replay_arxiv_summary(
        context,
        date     = "2026-05-19",
        links    = ["https://arxiv.org/abs/2605.16917"],
        user_id  = 1,
        group_id = 2,
    )
    await wait_manager_idle(manager)

    assert "已投递" in result
    assert len(runner.calls) == 2
    assert "entrypoint summary" in str(context.actions)


@pytest.mark.asyncio
async def test_system_arxiv_summary_fans_out_once_and_never_uses_old_session_owner(
    tmp_path: Path,
):
    targets = (DeliveryTarget("group", 11), DeliveryTarget("group", 22))
    context = FakeContext(tmp_path)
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
    assert [action["params"].get("group_id") for action in context.actions] == [11, 22]
    assert all(action["action"] == "send_group_msg" for action in context.actions)

    context.actions.clear()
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
    assert [action["params"].get("group_id") for action in context.actions] == [44, 55]

    context.actions.clear()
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
    assert context.actions == []


@pytest.mark.asyncio
async def test_same_date_replays_only_when_canonical_link_set_matches(
    tmp_path: Path,
) -> None:
    context     = FakeContext(tmp_path)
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

    context.actions.clear()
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
    context.actions.clear()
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
    assert "updated listing summary" in str(context.actions)


@pytest.mark.asyncio
async def test_arxiv_summary_public_entrypoint_rejects_wrong_context(
    tmp_path: Path,
):
    # 谁能触发由 Core 按 /codex 的声明在发出能力时决定；这里只检查调用落在 Codex 自己的上下文里。
    context = FakeContext(tmp_path)
    context.principal = PluginPrincipal(kind="user", user_id=1, is_private=True)
    context.capabilities = PluginCapabilities(is_bot_admin=True)
    context.plugin_name = "arxiv_filter"
    with pytest.raises(PermissionError, match="Codex-scoped"):
        await codex_arxiv_summary.enqueue_or_replay_arxiv_summary(
            context,
            date     = "2026-05-19",
            links    = ["https://arxiv.org/abs/2605.16917"],
            user_id  = 1,
            group_id = 2,
        )


@pytest.mark.asyncio
async def test_codex_main_exports_only_the_fixed_arxiv_summary_entrypoint(tmp_path: Path):
    # 调用方没有带收件目标时，结果发给服务参数里的群。
    link    = "https://arxiv.org/abs/2607.00001"
    context = FakeContext(tmp_path)
    runner = FakeRunner(result_text=valid_arxiv_summary("2026-07-11", link))
    manager = install_fake_manager(context, runner)

    result = await codex_main.enqueue_arxiv_summary_service("2026-07-11", [link], 1, 2, context)
    await wait_manager_idle(manager)

    assert "已投递" in result
    assert link in runner.calls[-1][1]
    assert [action["params"].get("group_id") for action in context.actions] == [2]


@pytest.mark.asyncio
async def test_codex_shutdown_without_manager_does_not_construct_one(tmp_path: Path):
    import plugins.codex.manager as manager_module

    context = FakeContext(tmp_path)

    await codex_main.shutdown(context)

    assert manager_module._MANAGER is None
    # 构造 manager 会在插件数据目录里建立会话状态文件。
    assert not context.data_dir.exists()


@pytest.mark.asyncio
async def test_codex_manager_is_singleton_and_rejects_context_replacement(tmp_path: Path):
    import plugins.codex.manager as manager_module

    context = FakeContext(tmp_path)
    first, second = await asyncio.gather(
        manager_module.get_manager(context),
        manager_module.get_manager(context),
    )
    assert first is second

    other = FakeContext(tmp_path / "other")
    with pytest.raises(RuntimeError, match="different data directory"):
        await manager_module.get_manager(other)

    first.shutting_down = True
    with pytest.raises(RuntimeError, match="shutting down"):
        await manager_module.get_manager(context)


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
async def test_codex_get_manager_reads_settings_inside_publication_lock(tmp_path: Path):
    import plugins.codex.manager as manager_module
    from core.config import ConfigSnapshot

    default_cwd = tmp_path / "default-cwd"
    old         = ConfigSnapshot(
        config={
            "plugins": {
                "codex": {
                    "default_cwd"      : str(default_cwd),
                    "allowed_cwd_roots": [str(tmp_path)],
                    "max_parallel_jobs": 1,
                    "sandbox"          : "workspace-write",
                }
            }
        },
        secrets  = {},
        revision = 1,
    )
    new = ConfigSnapshot(
        config={
            "plugins": {
                "codex": {
                    "default_cwd"      : str(default_cwd),
                    "allowed_cwd_roots": [str(tmp_path)],
                    "max_parallel_jobs": 2,
                    "sandbox"          : "read-only",
                }
            }
        },
        secrets  = {},
        revision = 2,
    )
    current          = {"snapshot": old}
    reads: list[int] = []

    def read_settings() -> PluginSettingsSnapshot:
        snapshot = current["snapshot"]
        reads.append(snapshot.revision)
        return PluginSettingsSnapshot(
            config   = snapshot.config,
            secrets  = snapshot.secrets,
            revision = snapshot.revision,
        )

    context = SimpleNamespace(
        data_dir              = tmp_path / "plugin-data",
        get_settings_snapshot = read_settings,
    )
    manager        = await manager_module.get_manager(context)
    singleton_lock = manager_module._MANAGER_LOCK.get()
    await singleton_lock.acquire()
    waiting = asyncio.create_task(manager_module.get_manager(context))
    try:
        await asyncio.sleep(0)
        reads_while_locked  = list(reads)
        current["snapshot"] = new
    finally:
        singleton_lock.release()

    assert await waiting is manager
    assert reads_while_locked == [1]
    assert reads == [1, 2]
    assert manager.settings_revision == 2
    assert manager.config.max_parallel_jobs == 2
    assert manager.config.sandbox == "read-only"


@pytest.mark.asyncio
async def test_codex_parallel_limit_resize_preserves_outstanding_permits(tmp_path: Path):
    from dataclasses import replace

    context = FakeContext(tmp_path, max_parallel_jobs=2)
    manager = install_fake_manager(context, FakeRunner())
    limiter = manager.global_sem
    await limiter.acquire()
    await limiter.acquire()

    await manager.reconfigure(
        context,
        replace(manager.config, max_parallel_jobs=1),
    )
    waiter = asyncio.create_task(limiter.acquire())
    try:
        limiter.release()
        await asyncio.sleep(0)
        assert waiter.done() is False

        limiter.release()
        assert await asyncio.wait_for(waiter, timeout=1) is True
    finally:
        if waiter.done() and not waiter.cancelled() and waiter.exception() is None:
            limiter.release()
        elif not waiter.done():
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


@pytest.mark.asyncio
async def test_codex_manager_rejects_late_stale_settings_revision(tmp_path: Path):
    from dataclasses import replace

    context = FakeContext(tmp_path, max_parallel_jobs=1)
    manager    = install_fake_manager(context, FakeRunner())
    old_config = manager.config
    new_config = replace(
        old_config,
        sandbox         = "read-only",
        approval_policy = "on-request",
    )

    assert (
        await manager.reconfigure(
            context,
            new_config,
            settings_revision=2,
        )
        is True
    )
    assert (
        await manager.reconfigure(
            context,
            old_config,
            settings_revision=1,
        )
        is False
    )

    assert manager.settings_revision == 2
    assert manager.config is new_config
    assert manager.config.sandbox == "read-only"
    assert manager.config.approval_policy == "on-request"


@pytest.mark.asyncio
async def test_queued_codex_job_refreshes_public_policy_without_new_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    import plugins.codex.manager as manager_module
    from core.app import XiaoQingApp

    calls: list[dict[str, Any]] = []
    first_started               = asyncio.Event()
    release_first               = asyncio.Event()

    async def spawn(*args: Any, **_kwargs: Any) -> CallbackStreamingProcess:
        """进程边界：不真起 codex，按真实命令行记录这次执行用的策略，并回一段完成的事件流。"""
        argv = list(args)

        async def exchange(payload: bytes) -> tuple[bytes, bytes]:
            prompt = payload.decode("utf-8").split("\n", 1)[0]
            label  = "active" if prompt == "block active" else "waiting"
            job    = manager.running[label]
            assert job.execution_config is not None
            calls.append(
                {
                    "prompt"           : prompt,
                    "sandbox"          : argv[argv.index("--sandbox") + 1],
                    "approval_policy"  : argv[argv.index("-c") + 1],
                    "allowed_cwd_roots": job.execution_config.allowed_cwd_roots,
                }
            )
            if label == "active":
                first_started.set()
                await release_first.wait()
            events = (
                {"type": "thread.started", "thread_id": "thread-policy-refresh"},
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": f"done: {prompt}"},
                },
            )
            return b"".join(json.dumps(event).encode("utf-8") + b"\n" for event in events), b""

        return CallbackStreamingProcess(exchange)

    root       = tmp_path / "app"
    config_dir = root / "config"
    plugin_dir = root / "plugins" / "codex"
    data_dir   = plugin_dir / "data"
    config_dir.mkdir(parents=True)
    data_dir.mkdir(parents=True)
    default_cwd  = root / "default-cwd"
    config_path  = config_dir / "config.json"
    secrets_path = config_dir / "secrets.json"

    def write_config(*, sandbox: str, approval_policy: str, allowed_root: Path) -> None:
        config_path.write_text(
            json.dumps(
                {
                    "bot_name"             : "test-bot",
                    "command_prefixes"     : ["/"],
                    "enable_ws_client"     : False,
                    "enable_inbound_server": False,
                    "enable_plugin_watcher": False,
                    "timezone"             : "Asia/Shanghai",
                    "default_group_ids"    : [],
                    "plugins"              : {
                        "codex": {
                            "default_cwd"      : str(default_cwd),
                            "allowed_cwd_roots": [str(allowed_root)],
                            "max_parallel_jobs": 1,
                            "sandbox"          : sandbox,
                            "approval_policy"  : approval_policy,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

    write_config(
        sandbox         = "workspace-write",
        approval_policy = "never",
        allowed_root    = tmp_path,
    )
    secrets_path.write_text("{}", encoding="utf-8")
    monkeypatch.setattr("core.app.setup_logging", lambda *_args, **_kwargs: SimpleNamespace())
    app     = XiaoQingApp(root)
    context = app._build_plugin_context("codex", plugin_dir, data_dir, {})
    assert callable(context.get_settings_snapshot)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)

    manager      = await manager_module.get_manager(context)
    first_runner = manager.runner
    limiter      = manager.global_sem
    await manager.create_session("active", None, user_id=1, group_id=None)
    await manager.create_session("waiting", None, user_id=1, group_id=None)
    await manager.enqueue(
        "active",
        "block active",
        user_id  = 1,
        group_id = None,
        context  = context,
        metadata = {"suppress_delivery": True},
    )
    await first_started.wait()

    original_settings_reader = context.settings_reader
    waiting_worker_refreshed = asyncio.Event()

    def track_waiting_worker_refresh():
        assert original_settings_reader is not None
        settings = original_settings_reader()
        waiting_worker_refreshed.set()
        return settings

    context.settings_reader = track_waiting_worker_refresh
    await manager.enqueue(
        "waiting",
        "queued after reload",
        user_id  = 1,
        group_id = None,
        context  = context,
        metadata = {"suppress_delivery": True},
    )
    await waiting_worker_refreshed.wait()

    write_config(
        sandbox         = "read-only",
        approval_policy = "on-request",
        allowed_root    = default_cwd,
    )
    app.config_manager.reload()
    # Deliberately do not call get_manager again: the queue must refresh from
    # the scoped settings reader when it advances on its own.  The raw
    # ConfigManager is intentionally unavailable to plugins.
    release_first.set()
    await wait_manager_idle(manager)

    assert [call["prompt"] for call in calls] == ["block active", "queued after reload"]
    assert calls[0]["sandbox"] == "workspace-write"
    assert calls[0]["approval_policy"] == "approval_policy='never'"
    assert calls[1]["sandbox"] == "read-only"
    assert calls[1]["approval_policy"] == "approval_policy='on-request'"
    assert calls[1]["allowed_cwd_roots"] == (str(default_cwd),)
    assert manager.runner is not first_runner
    assert manager.global_sem is limiter
    assert manager.config.sandbox == "read-only"
    app.scheduler.shutdown()


@pytest.mark.asyncio
async def test_codex_limit_shrink_requeues_old_limit_permit_before_start(tmp_path: Path):
    from core.config import ConfigSnapshot

    context = FakeContext(tmp_path, max_parallel_jobs=2)
    runner       = FakeRunner()
    manager      = install_fake_manager(context, runner)
    old_snapshot = ConfigSnapshot(
        config   = context.config,
        secrets  = {},
        revision = 1,
    )
    old_plugin_config = dict(context.config["plugins"]["codex"])
    new_snapshot      = ConfigSnapshot(
        config={
            "plugins": {
                "codex": {
                    **old_plugin_config,
                    "max_parallel_jobs": 1,
                    "sandbox"          : "read-only",
                }
            }
        },
        secrets  = {},
        revision = 2,
    )
    reads            = 0
    shrink_published = asyncio.Event()

    def read_settings() -> PluginSettingsSnapshot:
        nonlocal reads
        reads += 1
        snapshot = new_snapshot if reads >= 4 else old_snapshot
        if reads == 4:
            shrink_published.set()
        return PluginSettingsSnapshot(
            config   = snapshot.config,
            secrets  = snapshot.secrets,
            revision = snapshot.revision,
        )

    context.get_settings_snapshot = read_settings
    await manager.create_session("active", None, user_id=1, group_id=None)
    await manager.create_session("waiting", None, user_id=1, group_id=None)

    await manager.enqueue(
        "active",
        "block",
        user_id  = 1,
        group_id = None,
        context  = context,
        metadata = {"suppress_delivery": True},
    )
    await wait_until(lambda: runner.started == ["active"])
    await manager.enqueue(
        "waiting",
        "after shrink",
        user_id  = 1,
        group_id = None,
        context  = context,
        metadata = {"suppress_delivery": True},
    )
    await shrink_published.wait()
    await asyncio.sleep(0)

    assert manager.config.max_parallel_jobs == 1
    assert manager.config.sandbox == "read-only"
    assert runner.started == ["active"]

    runner.release.set()
    await wait_manager_idle(manager)

    assert runner.started == ["active", "waiting"]
    assert reads >= 5


@pytest.mark.asyncio
async def test_arxiv_summary_replays_existing_success_without_rerun(tmp_path: Path):
    context = FakeContext(tmp_path)
    runner  = FakeRunner(
        result_text=valid_arxiv_summary(
            "2026-05-19",
            "https://arxiv.org/abs/2605.16917",
            "cached summary",
        )
    )
    manager = install_fake_manager(context, runner)

    await arxiv_addon(manager).enqueue_or_replay(
        date     = "2026-05-19",
        links    = ["https://arxiv.org/abs/2605.16917"],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    await wait_manager_idle(manager)
    context.actions.clear()

    result = await arxiv_addon(manager).enqueue_or_replay(
        date     = "2026-05-19",
        links    = ["https://arxiv.org/abs/2605.16917"],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )

    assert "已重发" in result
    assert len(runner.calls) == 2
    sent_text = str(context.actions)
    assert "[codex:astro-ph #2] 完成" in sent_text
    assert "cached summary" in sent_text


@pytest.mark.asyncio
async def test_finished_summary_is_offered_to_the_ledger_of_every_chat_it_went_to(
    tmp_path: Path,
) -> None:
    """群里收到的摘要进这个群的账本，私聊收到的进那个人的；同一天只递一次，失败的不递。"""

    targets = (DeliveryTarget("group", 11), DeliveryTarget("private", 33))
    harness = CompanionHarness(tmp_path / "companion", "g11", "u33")
    context = FakeContext(tmp_path)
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

    assert len(context.actions) == 2, "摘要照常发到两个会话"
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


@pytest.mark.asyncio
@pytest.mark.parametrize("plugin_absent", [False, True])
async def test_jobs_without_an_offer_or_without_companion_deliver_as_before(
    tmp_path: Path, plugin_absent: bool
) -> None:
    harness              = CompanionHarness(tmp_path / "companion", "g2")
    context              = FakeContext(tmp_path)
    context.capabilities = PluginCapabilities(
        companion=absent_companion("codex") if plugin_absent else harness.service("codex")
    )
    runner = FakeRunner(
        result_text=valid_arxiv_summary(
            "2026-07-11", "https://arxiv.org/abs/2607.00001", "摘要正文"
        )
    )
    manager = install_fake_manager(context, runner)

    await manager.create_session("review", None, user_id=1, group_id=2)
    await manager.enqueue("review", "检查测试", user_id=1, group_id=2, context=context)
    await arxiv_addon(manager).enqueue_or_replay(
        date     = "2026-07-11",
        links    = ["https://arxiv.org/abs/2607.00001"],
        user_id  = 1,
        group_id = 2,
        context  = context,
    )
    await wait_manager_idle(manager)

    assert "摘要正文" in str(context.actions)
    titles = [offer["title"] for offer in harness.inbox("g2")]
    assert titles == ([] if plugin_absent else ["2026-07-11 的 arXiv 论文摘要"]), (
        "普通任务的结果只发回会话，不进账本"
    )
