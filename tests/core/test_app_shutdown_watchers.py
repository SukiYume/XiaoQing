"""应用停机时插件和定时任务的收尾期限。"""

from __future__ import annotations

import asyncio

from tests.helpers.app_test_support import load_test_plugin
from tests.helpers.plugin_manager_test_support import PROBE

# 关闭钩子记下插件名，再等放行（模块名是 ``plugins.<插件名>.main``）。
STUCK_SHUTDOWN_SOURCE = """
from tests.helpers.plugin_manager_test_support import PROBE

async def shutdown(context):
    PROBE.log("shutdowns").append(__name__.split(".")[1])
    await PROBE.slots["release"].wait()
"""


async def test_plugins_share_one_shutdown_budget(app):
    """第一个插件耗尽全局期限后，其余插件不再等待，停机照样返回并报告没有收尾的插件。"""

    app.plugin_manager.configure_execution({"drain_timeout_seconds": 0.5})
    PROBE.slots["release"] = asyncio.Event()
    for name in ("first", "second"):
        await load_test_plugin(app, name, STUCK_SHUTDOWN_SOURCE)

    await asyncio.wait_for(app.stop(), timeout=10)

    assert PROBE.log("shutdowns") == ["first"]
    assert any("first" in error for error in app.shutdown_errors)
    assert app.plugin_manager.list_plugins() == ["first", "second"]
