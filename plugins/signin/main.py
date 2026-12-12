"""影视飓风签到的命令路由与定时入口。"""

from core.sdk.delivery import (
    ScheduledBroadcastError,
    ScheduledDelivery,
    command_result,
    scheduled_broadcast,
)
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.shared.text import bounded_external_text

from . import yingshi

_HELP_ALIASES    = {"help", "帮助", "?"}
_YINGSHI_ALIASES = {"yingshi", "yingshijufeng", "y"}
_HELP_TEXT       = (
    "📝 影视飓风远端签到\n"
    "• /signin yingshi\n"
    "  立即签到（简写：/signin y）\n"
    "• /signin help\n"
    "凭据：plugins.signin.yingshijufeng"
)


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """分派帮助和影视飓风签到命令。"""

    # 和 Core 一样只按空白分词：引号包着的平台名或 ``--`` 不是 Core 解析到的子命令。
    words = request.args.split()
    if not words:
        return command_result(_HELP_TEXT)

    target = words[0].casefold()
    if target in _HELP_ALIASES:
        if len(words) != 1:
            return command_result("❌ 用法: /signin help", "error")
        return segments(_HELP_TEXT)
    if target in _YINGSHI_ALIASES:
        if len(words) != 1:
            return command_result("❌ 用法: /signin yingshi", "error")
        return await yingshi.yingshi_sign(context)
    visible_target = bounded_external_text(target, max_chars=32, default="未知")
    return command_result(f"❓ 未知平台: {visible_target}\n\n{_HELP_TEXT}", "error")


async def scheduled_yingshi(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    """执行每日签到，为本次配置的每个群生成一条投递。"""

    try:
        message = await yingshi.yingshi_sign(context)
    except Exception as exc:
        raise ScheduledBroadcastError from exc
    return await scheduled_broadcast(context, message)
