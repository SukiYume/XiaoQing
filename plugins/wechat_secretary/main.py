"""远端只接收镜像。分诊和 QQ 投递由 Core 签发的定时任务推进。"""

import asyncio
from datetime import datetime

from core.sdk.address import scoped_owner
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.sdk.public_errors import command_error
from core.sdk.router import resolve_context_subcommand
from core.shared.text import bounded_external_text

from .mirror import Mirror
from .secretary import Secretary
from .transport import LINK, start_server


async def init(context: PluginContextProtocol) -> None:
    if context.get_config("enabled") is not True:
        return
    owner = str(context.get_secret("owner_qq") or "")
    token = context.get_secret("token")
    if not owner.isdecimal() or not isinstance(token, str) or not token.strip():
        raise ValueError("微信秘书需要机主 owner_qq 和两端一致的 token")
    state              = context.state
    state["mirror"]    = Mirror(context.data_dir / "wechat_mirror.sqlite3")
    state["runner"]    = await start_server(state["mirror"], token)
    state["secretary"] = Secretary(state["mirror"], state["runner"].app[LINK], owner)


async def shutdown(context: PluginContextProtocol) -> None:
    secretary = context.state.pop("secretary", None)
    runner    = context.state.pop("runner", None)
    mirror    = context.state.pop("mirror", None)
    try:
        # 先停后台任务，这时连接还在，本机能收到取消。
        if secretary:
            await secretary.background.close()
        if runner:
            await runner.cleanup()
    finally:
        if mirror:
            mirror.close()


async def scheduled(context: PluginContextProtocol) -> list[ScheduledDelivery]:
    if secretary := context.state.get("secretary"):
        await secretary.tick(context)
    return []


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    secretary: Secretary | None = context.state.get("secretary")
    if secretary is None:
        return command_error("微信秘书未启用。")
    user = context.principal
    if (
        not user.is_private
        or not user.is_bot_admin
        or user.channel_id != "qq"
        or user.person_id != scoped_owner("qq", secretary.owner)
    ):
        return command_error("仅限机主 QQ 私聊。")
    action, args = resolve_context_subcommand(context, "wechat_secretary.wx", request.args)
    args = args.strip()
    if action == "recent" or (action == "search" and args):
        # 一两个字的检索要扫描全部正文，放到线程里执行，不占用事件循环。
        lines = []
        for row in await asyncio.to_thread(secretary.mirror.search, args):
            when = datetime.fromtimestamp(row["time"], context.timezone()).strftime("%m-%d %H:%M")
            lines.append(
                bounded_external_text(
                    f"{when} {row['name']} · {row['sender_name']}  {row['text']}", max_chars=300
                )
            )
        return segments("\n".join(lines) or "没有匹配的微信消息。")

    if action == "status" or not request.args.strip():
        status = "已连接" if secretary.link.online else "离线"
        return segments(f"本机{status}，{secretary.status()}")
    if action in ("run", "drop") and args.isdecimal() and len(args) <= 18:
        if request.event.get(COMMAND_RUNNER_EVENT_KEY) or user.unattended:
            return command_error("请机主直接在 QQ 私聊操作。")
        if action == "run":
            return secretary.approve(int(args), context)
        return segments(secretary.drop(int(args)))
    return command_error(
        "用法 /wx search <关键词>、/wx recent、/wx status、/wx run <id>、/wx drop <id>"
    )
