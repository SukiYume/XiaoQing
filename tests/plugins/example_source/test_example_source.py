"""接入约定的示例来源插件：不改 companion、聊天和 agent，它递的话进对方的账本，它的 send 在没人在场时停下等主人点头，
忘掉一个人时它的数据也清掉。

经真实加载路径装入随仓库发行的 example_source（它默认不加载，测试里打开 ``enabled``）、xiaoqing_companion、
xiaoqing_agent 和 xiaoqing_chat；命令按真实身份经 Core 的命令路由执行，定时任务由 Core 到点交给真 agent，模型边界换成脚本。
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest

import tests.helpers.app_test_support as _fixture_support
from core.interfaces import ForgetOutcome
from plugins.xiaoqing_companion import ledger
from tests.helpers.app_test_support import (
    XiaoQingApp,
    detach_repository_plugin_modules,
    load_plugin_dir,
    load_shipped_plugin,
    set_app_config,
)
from tests.helpers.paths import REPOSITORY_ROOT
from tests.helpers.xiaoqing_agent_test_support import run_unattended_schedule

temp_app_root                               = _fixture_support.temp_app_root
_isolate_process_global_plugin_import_state = (
    _fixture_support._isolate_process_global_plugin_import_state
)

ME, FRIEND = 10001, 10002


async def _app(temp_app_root: Path) -> XiaoQingApp:
    """账本、agent（它的人设卡读聊天的配置，聊天也装上）和打开了的示例插件；对方的账本默认开着，
    agent 开着、不读记忆。"""

    app = XiaoQingApp(temp_app_root)
    set_app_config(
        app,
        enable_plugin_schedules = False,
        plugins                 = {
            "xiaoqing_companion": {"default_on": [f"u{FRIEND}"]},
            "xiaoqing_agent"    : {"enabled": True, "use_memory": False},
        },
    )
    await load_shipped_plugin(app, "xiaoqing_companion")
    await load_shipped_plugin(app, "xiaoqing_agent")
    await load_shipped_plugin(app, "xiaoqing_chat")
    plugin_dir = app.plugins_dir / "example_source"
    shutil.copytree(
        REPOSITORY_ROOT / "plugins" / "example_source",
        plugin_dir,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["enabled"] is False, "随仓库发行时不加载"
    (plugin_dir / "plugin.json").write_text(
        json.dumps({**manifest, "enabled": True}), encoding="utf-8"
    )
    detach_repository_plugin_modules(app.plugin_manager, "example_source")
    await load_plugin_dir(app.plugin_manager, plugin_dir)
    assert app.plugin_manager.get("example_source") is not None
    return app


async def _say(app: XiaoQingApp, text: str, user_id: int) -> str:
    reply = await app.dispatcher.run_command_text(
        text, user_id=user_id, group_id=None, request_id=None
    )
    return "".join(str(segment["data"].get("text", "")) for segment in reply)


def _inbox(app: XiaoQingApp, scope: str) -> list[dict]:
    directory = app.plugin_manager.build_context("xiaoqing_companion").data_dir / "ledgers"
    return list(ledger.read(directory, scope, time.time())["inbox"])


@pytest.mark.asyncio
async def test_a_relayed_note_reaches_the_ledger_and_is_forgotten_with_the_person(
    temp_app_root: Path,
) -> None:
    app = await _app(temp_app_root)
    try:
        assert "她会找机会跟他说" in await _say(app, f"/relay send {FRIEND} 明天组会改到十点", ME)
        (offer,) = _inbox(app, f"u{FRIEND}")
        assert (offer["source"], offer["kind"], offer["detail"]) == (
            "example_source",
            "relay.note",
            "明天组会改到十点",
        )
        assert "明天组会改到十点" in await _say(app, "/relay list", FRIEND)
        assert "账本没开" in await _say(app, f"/relay send {ME} 收到", FRIEND)
        assert "用法" in await _say(app, "/relay send 0123 你好", ME)

        # Core 忘掉这个人时（/xc 重置 走的就是这里），示例插件和账本里他的都清掉
        assert await app._forget_scope(f"u{FRIEND}") == ForgetOutcome()
        assert "还没有人托她带话" in await _say(app, "/relay list", FRIEND)
        assert _inbox(app, f"u{FRIEND}") == []
        assert "收到" in await _say(app, "/relay list", ME), "别人的不动"
    finally:
        await app.scheduler.shutdown_async()


@pytest.mark.asyncio
async def test_its_send_command_waits_for_the_owner_when_nobody_is_there(
    temp_app_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = await _app(temp_app_root)
    try:
        held = await run_unattended_schedule(
            app, monkeypatch, ME, ["/relay list", f"/relay send {FRIEND} 记得交报告"]
        )

        (approval,) = held
        assert (approval.args, approval.effect, approval.code) == (
            {"command": f"/relay send {FRIEND} 记得交报告"},
            "send",
            "example_source.relay.send",
        )
        assert _inbox(app, f"u{FRIEND}") == [], "没人在场时没有递出去"
    finally:
        await app.scheduler.shutdown_async()
