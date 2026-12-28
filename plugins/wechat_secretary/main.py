"""远端只接收镜像。分诊和 QQ 投递由 Core 签发的定时任务推进，机主在 QQ 私聊里用 ``/wx`` 查询和处理。"""

import asyncio
import json
from datetime import datetime
from typing import Any

from core.sdk.address import scoped_owner
from core.sdk.delivery import ScheduledDelivery
from core.sdk.interfaces import COMMAND_RUNNER_EVENT_KEY, PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.sdk.public_errors import command_error
from core.sdk.router import resolve_context_subcommand

from .mirror import TIERS, Mirror
from .secretary import Secretary, one_line
from .transport import LINK, start_server

USAGE = (
    "用法 /wx recent [会话]、/wx search <关键词> [@会话]、/wx drafts、/wx chats、"
    "/wx tier <会话> <all|mention|mute>、/wx status、/wx run <编号>、/wx drop <编号>、/wx help"
)
HELP_TEXT = """微信秘书命令（仅限机主 QQ 私聊）

查看与检索（支持让小青 Agent 代查）：
/wx recent — 最近活跃会话（每会话最新一条）
/wx recent <会话> — 查看该会话最近 15 条对话
/wx search <关键词> [@会话] — 搜索消息正文
/wx drafts（或 /wx pending）— 查看未办完的草稿和编号
/wx chats — 查看最近会话与当前分诊档位
/wx status — 查看本机连接、同步进度与草稿数

管理与执行（须机主本人发送）：
/wx tier <会话> <all|mention|mute> — 修改会话分诊档位
/wx run <编号> — 批准执行草稿里的本机修改任务
/wx drop <编号> — 忽略一份待处理草稿

分诊档位：
all — 每条来信都分诊（私聊默认）
mention — 仅 @ 我或引用我时分诊（群聊默认）
mute — 只归档不分诊（公众号与系统号默认）"""
_TIER_NOTES = {
    "all"    : "每条来信都分诊",
    "mention": "只分诊 @ 我和引用我的消息",
    "mute"   : "只归档，不分诊",
}
_STATES = {
    "new"      : "等待分诊",
    "prepare"  : "等待本机预办",
    "preparing": "本机预办中",
    "pending"  : "待处理",
    "running"  : "本机修改中",
}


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


# ───────────────────────────── 查询 ─────────────────────────────


def _clock(timestamp: int, context: PluginContextProtocol) -> str:
    return datetime.fromtimestamp(timestamp, context.timezone()).strftime("%m-%d %H:%M")


def _speaker(row: dict[str, Any]) -> str:
    """谁说的。私聊里对方就是会话本身，返回空串，由调用方决定要不要写名字。"""

    if row["mine"]:
        return "我"
    return one_line(row["sender_name"], 20) if row["chat"].endswith("@chatroom") else ""


def _body(row: dict[str, Any], limit: int) -> str:
    text = one_line(row["text"], limit) or "[空消息]"
    if row["quote"]:
        text += f"（引用「{one_line(row['quote'], 40)}」）"
    return f"（已撤回）{text}" if row["revoked"] else text


async def _pick(mirror: Mirror, name: str) -> tuple[dict[str, Any] | None, str]:
    """按名称或标识找一个会话，名称完全相同的优先。没找到或找到多个时返回提示。"""

    key   = name.casefold()
    chats = await asyncio.to_thread(mirror.chats)
    found = [row for row in chats if key in (row["name"].casefold(), row["chat"].casefold())]
    found = found or [row for row in chats if key in row["name"].casefold()]
    if len(found) == 1:
        return found[0], ""
    if not found:
        return None, f"没有找到会话「{one_line(name, 40)}」。"
    options = "\n".join(f"{one_line(row['name'], 24)}（{row['chat']}）" for row in found[:10])
    return None, f"有 {len(found)} 个会话匹配，请写完整名称或括号里的标识：\n{options}"


async def _recent(mirror: Mirror, name: str, context: PluginContextProtocol) -> Segments:
    if name:
        chat, problem = await _pick(mirror, name)
        if chat is None:
            return command_error(problem)
        title = one_line(chat["name"], 24)
        lines = [
            f"{_clock(row['time'], context)} {_speaker(row) or title}：{_body(row, 200)}"
            for row in await asyncio.to_thread(mirror.recent, chat["chat"])
        ]
        return segments(f"{title} [{mirror.tier(chat['chat'])}]\n\n" + "\n".join(lines))

    blocks = []
    for row in await asyncio.to_thread(mirror.chats):
        tier = mirror.tier(row["chat"])
        if tier == "mute":
            continue
        who = _speaker(row)
        blocks.append(
            f"{_clock(row['time'], context)} · {one_line(row['name'], 24)} [{tier}]\n"
            f"{who + '：' if who else ''}{_body(row, 60)}"
        )
        if len(blocks) == 10:
            break
    return segments("\n\n".join(blocks) or "还没有同步到微信消息。")


async def _search(mirror: Mirror, args: str, context: PluginContextProtocol) -> Segments:
    keyword, sep, name = args.rpartition(" @")
    chat = ""
    if sep and keyword.strip():
        if not name.strip():
            return command_error("用法 /wx search <关键词> [@会话]")
        found, problem = await _pick(mirror, name.strip())
        if found is None:
            return command_error(problem)
        chat = found["chat"]
    else:
        keyword = args
    # 一两个字的检索要扫描全部正文，放到线程里执行，不占用事件循环。
    blocks = []
    for row in await asyncio.to_thread(mirror.search, keyword.strip(), chat=chat):
        kind = "群" if row["chat"].endswith("@chatroom") else "私聊"
        who  = " · ".join(filter(None, (one_line(row["name"], 24), _speaker(row))))
        blocks.append(f"{_clock(row['time'], context)} · [{kind}] {who}\n{_body(row, 120)}")
    return segments("\n\n".join(blocks) or "没有匹配的微信消息。")


def _drafts(secretary: Secretary, context: PluginContextProtocol) -> Segments:
    total, rows = secretary.unfinished()
    if not rows:
        return segments("没有待处理的草稿。")
    head   = f"没办完的草稿 {total} 份" + (f"（最近 {len(rows)} 份）" if total > len(rows) else "")
    blocks = [head]
    for row in rows:
        who   = " · ".join(filter(None, (one_line(row["name"], 24), _speaker(row))))
        entry = (
            f"#{row['id']} · {_clock(row['time'], context)} · {who}\n"
            f"[{_STATES[row['state']]}] {one_line(row['summary'], 80) or _body(row, 80)}"
        )
        if row["state"] == "pending" and row["job"]:
            path = one_line(json.loads(row["job"])["path"], 80)
            sent = row["delivery"] in ("sent", "unknown")
            entry += f"\n修改 {path} " + (
                f"待批准 /wx run {row['id']}" if sent else "的卡片还没送达"
            )
        blocks.append(entry)
    blocks.append("忽略草稿：/wx drop <编号>")
    return segments("\n\n".join(blocks))


async def _chats(mirror: Mirror, context: PluginContextProtocol) -> Segments:
    rows = await asyncio.to_thread(mirror.chats)
    if not rows:
        return segments("还没有同步到微信消息。")
    lines = [
        f"[{mirror.tier(row['chat'])}] {one_line(row['name'], 24)} · {_clock(row['time'], context)}"
        for row in rows[:20]
    ]
    notes = "\n".join(f"{tier}：{note}" for tier, note in _TIER_NOTES.items())
    return segments("\n".join(lines) + f"\n\n档位说明：\n{notes}\n改档位：/wx tier <会话> <档位>")


def _status(secretary: Secretary, context: PluginContextProtocol) -> Segments:
    link, cursor = secretary.link, secretary.mirror.cursor()
    if not link.online:
        lines = ["本机离线", f"已同步 {cursor} 条"]
    elif link.total is None:
        lines = ["本机已连接", f"已同步 {cursor} 条，等本机报告进度"]
    else:
        progress = "已追平" if cursor >= link.total else f"还差 {link.total - cursor} 条"
        if not link.imported:
            progress += "，本机还在导入历史"
        lines = ["本机已连接", f"已同步 {cursor} / {link.total} 条，{progress}"]
    latest = secretary.mirror.latest()
    lines.append(f"最新消息 {_clock(latest, context)}" if latest else "还没有同步到微信消息")
    return segments("\n".join([*lines, secretary.status()]))


# ───────────────────────────── 命令 ─────────────────────────────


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
    args   = args.strip()
    mirror = secretary.mirror
    if action == "help":
        return segments(HELP_TEXT)
    if action == "status" or not request.args.strip():
        return _status(secretary, context)
    if action == "recent":
        return await _recent(mirror, args, context)
    if action == "search" and args:
        return await _search(mirror, args, context)
    if action == "drafts":
        return _drafts(secretary, context)
    if action == "chats":
        return await _chats(mirror, context)

    if action in ("tier", "run", "drop") and (
        request.event.get(COMMAND_RUNNER_EVENT_KEY) or user.unattended
    ):
        return command_error("请机主直接在 QQ 私聊操作。")
    if action == "tier":
        name, _, tier = args.rpartition(" ")
        if not name.strip() or tier.lower() not in TIERS:
            return command_error("用法 /wx tier <会话> <all|mention|mute>")
        chat, problem = await _pick(mirror, name.strip())
        if chat is None:
            return command_error(problem)
        secretary.set_tier(chat["chat"], tier.lower())
        return segments(
            f"「{one_line(chat['name'], 24)}」改为 {tier.lower()}，{_TIER_NOTES[tier.lower()]}。"
        )
    if action in ("run", "drop") and args.isdecimal() and len(args) <= 18:
        if action == "run":
            return secretary.approve(int(args))
        return segments(secretary.drop(int(args)))
    return command_error(USAGE)
