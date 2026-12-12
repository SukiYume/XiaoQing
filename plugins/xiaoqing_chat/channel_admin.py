"""管理员私聊命令。地址和权限绑定当前通道，平台动作由适配器转换。"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from core.sdk.address import channel_name, format_scope, owner_scope, parse_scope, scoped_owner
from core.sdk.args import parse_int
from core.sdk.delivery import CommandOutcome, DeliverySegments, command_result, send_with_receipt
from core.sdk.plugin_base import build_action, segments, text
from core.sdk.router import format_command_catalog, resolve_context_command_invocation
from core.shared.log import LogEvent
from core.shared.text import bounded_external_text

from .chat_event import other_mentions
from .chat_history import image_parts, message_body, message_stamp, sender_label
from .chat_runtime import configured_bot_name, load_runtime, optional_capability
from .memory.memory import StoredMessage
from .runtime_state import bound_state
from .turn_delivery import spoken_line_receipt

log = logging.getLogger(__name__)

Reply   = list[dict[str, Any]]
Handler = Callable[[str, dict[str, Any], Any, str], Awaitable[Reply]]

_COMMAND_ROOT = "xiaoqing_chat.channel"
_MENTION_TEXT = re.compile(r"(?<![\w@])@([\w.-]+)(?=$|[\s,!?，。！？、])")
_DEFAULT_LOOK = 20
_MAX_LOOK     = 100
_MEMBER_LINES = 60
_NAME_CHARS   = 64
# 原始响应交回的字数上限：成员列表这类大响应用专门的子命令看。
_RESPONSE_CHARS = 6000
_ROLE_LABELS    = {"owner": "群主", "admin": "管理员"}


def _fail(message: str) -> Reply:
    """没办成的回报：agent 代为执行时据此知道这条命令没有完成。"""

    return DeliverySegments(segments(message), outcome=CommandOutcome("error"))


def _usage(usage: str) -> Reply:
    return _fail(f"❌ 用法: {usage}")


def _name(value: Any) -> str:
    """群名、昵称这类来自通道 的文字，去掉控制字符并限长。"""

    return bounded_external_text(value, max_chars=_NAME_CHARS, max_bytes=_NAME_CHARS * 4)


def _chat_target(token: str) -> tuple[str, str] | None:
    try:
        channel, kind, target = parse_scope(token)
    except ValueError:
        return None
    return (kind, target) if channel == channel_name() else None


async def _channel_data(context: Any, action: str, params: dict[str, Any]) -> tuple[Any, str]:
    request = optional_capability(context, "channel_actions")
    if request is None:
        return None, "当前通道未提供这项管理能力。"
    try:
        response = await request(action, params)
    except ValueError:
        return None, "动作或参数无效。"
    if response is None:
        return None, "通道暂时不可用或执行结果未知。"
    if response.get("error"):
        return None, _name(response["error"])
    return response.get("data"), ""


def _message_lines(message: StoredMessage) -> list[str]:
    """一条聊天记录：时间、说话人（账号）、消息 ID 和正文，后面跟着还在本机的图片文件。"""

    ident  = f" #{message.message_id}" if message.message_id is not None else ""
    sender = sender_label(message)
    lines  = [f"[{message_stamp(message)}] {sender}{ident}: {message_body(message) or '（空）'}"]
    lines.extend(
        f"  图片文件（发送者 {sender}{ident}）：{part['file_path']}"
        for part in image_parts(message)
    )
    return lines


def _chat_scope(kind: str, number: str) -> str:
    if kind == "group":
        return format_scope(channel_name(), "group", number)
    return owner_scope(scoped_owner(channel_name(), number))


def _render_history(chat_id: str, history: Sequence[StoredMessage], count: int) -> str:
    shown = history[-count:]
    lines = [f"{chat_id} 最近 {len(shown)} 条聊天记录（旧→新，本机共存 {len(history)} 条）："]
    for message in shown:
        lines.extend(_message_lines(message))
    return "\n".join(lines)


async def _look(rest: str, _event: dict[str, Any], context: Any, usage: str) -> Reply:
    words  = rest.split()
    target = _chat_target(words[0]) if words else None
    count = parse_int(words[1], minimum=1, maximum=_MAX_LOOK) if len(words) == 2 else _DEFAULT_LOOK
    if target is None or count is None or len(words) > 2:
        return _usage(usage)
    chat_id = _chat_scope(*target)
    history = await bound_state(context).memory_store.get_async(chat_id)
    if not history:
        return segments(f"{chat_id} 没有聊天记录。")
    # 逐张图片确认文件还在要碰磁盘，放到事件循环之外。
    return segments(await asyncio.to_thread(_render_history, chat_id, history, count))


# ──────────────────── 说 ────────────────────


def _with_mentions(content: str, leading: Sequence[str]) -> tuple[list[dict[str, Any]], str]:
    """群里要发出的消息段，以及记进聊天记录的文字（@ 写成 ``@账号``）。

    消息里的提及取自标准段，命令文字里的完整 @账号 同样支持。
    """

    message: list[dict[str, Any]] = [
        {"type": "mention", "data": {"all": True} if user == "all" else {"user_id": user}}
        for user in leading
    ]
    spoken = "".join(f"@{user} " for user in leading)
    for index, piece in enumerate(_MENTION_TEXT.split(content)):
        if index % 2:
            message.append(
                {"type": "mention", "data": {"all": True} if piece == "all" else {"user_id": piece}}
            )
            spoken += f"@{piece}"
        elif piece:
            # 文字里 @ 和后面的字之间有一个空格。
            lead = (
                " "
                if message and message[-1]["type"] == "mention" and not piece[0].isspace()
                else ""
            )
            message.append(text(lead + piece))
            spoken += piece
    return message, spoken


async def _say(rest: str, event: dict[str, Any], context: Any, usage: str) -> Reply:
    words = rest.strip().split(maxsplit=1)
    target  = _chat_target(words[0]) if words else None
    content = words[1].strip() if len(words) == 2 else ""
    if target is None or not content:
        return _usage(usage)
    kind, number = target
    chat_id = _chat_scope(kind, number)
    # 只有群里能 @ 人；私聊里内容照字面发出。
    message, spoken = (
        _with_mentions(content, [user for user, _name_in_segment in other_mentions(event)])
        if kind == "group"
        else ([text(content)], content)
    )
    action = build_action(
        message,
        user_id  = number if kind == "private" else None,
        group_id = number if kind == "group" else None,
    )
    if action is None:
        return _usage(usage)
    receipt = spoken_line_receipt(
        context,
        load_runtime(context),
        chat_id,
        spoken,
        route=format_scope(channel_name(), "group" if kind == "group" else "private", number),
    )
    sent = await send_with_receipt(context.send_action, action, receipt)
    log.info(LogEvent("channel.say", chat_id=chat_id, sent=sent, text=spoken))
    if sent is False:
        return _fail(f"没能发到 {chat_id}。")
    if sent is None:
        return command_result(
            f"已交给发送通道，{chat_id} 那边是否送达未确认；这句话已记进聊天记录。", "unknown"
        )
    ids   = "、".join(str(item) for item in receipt.message_ids)
    ident = f"（消息 ID {ids}）" if ids else ""
    return command_result(
        f"已以{configured_bot_name(context)}的身份发到 {chat_id}{ident}：{spoken}"
    )


# ──────────────────── 通道管理 ────────────────────


async def _groups(_rest: str, _event: dict[str, Any], context: Any, _usage_text: str) -> Reply:
    data, failure = await _channel_data(context, "groups", {})
    if failure:
        return _fail(failure)
    groups = [item for item in data or () if isinstance(item, dict) and item.get("group_id")]
    if not groups:
        return segments("现在没有加入任何群。")
    lines = [f"所在的群（{len(groups)} 个）："]
    for group in groups:
        members = group.get("member_count")
        size    = f"（{members} 人）" if isinstance(members, int) else ""
        lines.append(
            f"{_chat_scope('group', str(group['group_id']))} {_name(group.get('group_name')) or '（无群名）'}{size}"
        )
    return segments("\n".join(lines))


def _member_line(member: dict[str, Any]) -> str:
    card, nickname = _name(member.get("card")), _name(member.get("nickname"))
    shown = f"{card}（昵称 {nickname}）" if card and nickname and card != nickname else ""
    role  = _ROLE_LABELS.get(str(member.get("role") or ""), "")
    return f"{member.get('user_id')} {shown or card or nickname or '（无名字）'}" + (
        f" [{role}]" if role else ""
    )


async def _members(rest: str, _event: dict[str, Any], context: Any, usage: str) -> Reply:
    words = rest.strip().split(maxsplit=1)
    target = _chat_target(words[0]) if words else None
    if not target or target[0] != "group":
        return _usage(usage)
    group_id = target[1]
    keyword  = words[1].strip().casefold() if len(words) == 2 else ""
    data, failure = await _channel_data(context, "members", {"group_id": group_id})
    if failure:
        return _fail(failure)
    members = [item for item in data or () if isinstance(item, dict) and item.get("user_id")]
    if keyword:
        members = [
            member
            for member in members
            if any(
                keyword in str(member.get(field) or "").casefold()
                for field in ("card", "nickname", "user_id")
            )
        ]
    if not members:
        return segments(f"{words[0]} 里没有找到{'匹配的' if keyword else ''}成员。")
    # 群主和管理员排在前面，其余保持 通道给的顺序。
    members.sort(key=lambda member: str(member.get("role") or "") not in _ROLE_LABELS)
    lines = [f"{words[0]} 的成员（{'匹配 ' if keyword else '共 '}{len(members)} 人）："]
    lines.extend(_member_line(member) for member in members[:_MEMBER_LINES])
    if len(members) > _MEMBER_LINES:
        lines.append(f"只显示前 {_MEMBER_LINES} 人；加关键词可以缩小范围。")
    return segments("\n".join(lines))


async def _recall(rest: str, _event: dict[str, Any], context: Any, usage: str) -> Reply:
    token = rest.strip()
    if not token or any(ch.isspace() for ch in token):
        return _usage(usage)
    _data, failure = await _channel_data(context, "recall", {"message_id": token})
    if failure:
        return _fail(f"消息 {token} 没有撤回。{failure}")
    log.info(LogEvent("channel.recall", message_id=token))
    return command_result(f"已撤回消息 {token}。")


async def _call(rest: str, _event: dict[str, Any], context: Any, usage: str) -> Reply:
    words = rest.strip().split(maxsplit=1)
    action = words[0] if words else ""
    try:
        params = json.loads(words[1]) if len(words) == 2 else {}
    except ValueError:
        return _usage(usage)
    if not action or not isinstance(params, dict):
        return _usage(usage)
    result, failure = await _channel_data(context, "call." + action, params)
    log.info(LogEvent("channel.call", action=action, success=not failure))
    if failure:
        return _fail(f"{action} 没有成功。{failure}")
    body = json.dumps(result, ensure_ascii=False)
    if len(body) > _RESPONSE_CHARS:
        body = body[:_RESPONSE_CHARS] + f"…（共 {len(body)} 字符，已截断）"
    return command_result(f"{action} 成功，返回数据：\n{body}")


_HANDLERS: dict[str, Handler] = {
    "groups" : _groups,
    "members": _members,
    "look"   : _look,
    "say"    : _say,
    "recall" : _recall,
    "call"   : _call,
}


async def handle_channel(args: str, event: dict[str, Any], context: Any) -> Reply:
    """``/channel`` 入口：子命令的名称、别名和用法以 manifest 目录为准，这里只绑定处理函数。"""

    invocation = resolve_context_command_invocation(context, _COMMAND_ROOT, args)
    if invocation is None:
        return segments("完整命令目录暂不可用，请使用 /help channel")
    node    = invocation.chain[1] if len(invocation.chain) > 1 else None
    handler = _HANDLERS.get(node.name) if node is not None else None
    if node is None or handler is None:
        title = f"{configured_bot_name(context)}的通道管理 · 完整命令目录"
        return segments(format_command_catalog(invocation.root, title=title))
    return await handler(invocation.remainder_after(1), event, context, node.usage)
