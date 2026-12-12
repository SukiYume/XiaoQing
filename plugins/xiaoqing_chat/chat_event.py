"""从标准事件读取会话、发送者和对机器人的称呼信息。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.sdk.address import channel_name, format_scope, owner_scope, scoped_owner
from core.sdk.message import (
    extract_text,
    has_at_mention,
    iter_message_segments,
    sender_display_name,
)

# 本轮 @ 对象的展示文本，由 handlers 按用户标识写入事件，媒体合成与历史记录共用。
MENTION_LABELS_KEY = "_xc_mention_labels"
# 这一轮是 ``/xc 内容`` 这样的显式命令：一定回复，也不让出给后面的消息。
COMMAND_FORCED_EVENT_KEY = "_xc_command_forced"
EVERYONE_MENTION_ID      = "all"
EVERYONE_MENTION_LABEL   = "@全体成员"


def event_chat_id(event: dict[str, Any]) -> str:
    if is_private_event(event) and event.get("user_id") not in (None, ""):
        return owner_scope(scoped_owner(channel_name(event.get("channel_id")), event["user_id"]))
    return event_route(event)


def event_route(event: dict[str, Any]) -> str:
    """从标准事件提取统一会话 ID：群聊以 g 开头，私聊以 u 开头。"""
    group_id = event.get("group_id")
    user_id  = event.get("user_id")
    if group_id not in (None, ""):
        return format_scope(channel_name(event.get("channel_id")), "group", group_id)
    if user_id not in (None, ""):
        return format_scope(channel_name(event.get("channel_id")), "private", user_id)
    raise ValueError("missing chat identifier: expected group_id or user_id")


def event_sender_name(event: dict[str, Any]) -> str:
    """发送者显示名；没有名片和昵称时用“用户+用户标识”。"""
    name = sender_display_name(event.get("sender"))
    if name:
        return name
    user_id = event.get("user_id")
    return f"用户{user_id}" if user_id else "用户"


def event_plain_text(event: dict[str, Any]) -> str:
    """事件里的纯文本：消息段里的文字，没有时用 ``raw_message``。"""
    return (
        extract_text(event.get("message")).strip()
        or str(event.get("raw_message", "") or "").strip()
    )


def is_private_event(event: dict[str, Any]) -> bool:
    """判断事件是否来自私聊（没有群号；空群号和 ``event_chat_id`` 一样当作没有）。"""
    return event.get("group_id") in (None, "")


def is_bot_mentioned(event: dict[str, Any]) -> bool:
    """判断消息是否通过 @ 提及机器人。"""
    self_id = str(event.get("self_id", "") or "")
    return has_at_mention(event, self_id=self_id)


_NAME_CALL_PARTICLES = "呢吗嘛啊呀哈吧啦么哇诶欸喂"
_NAME_CALL_PUNCT     = "，,。.！!？?~～、：:… \t\n"
# 句中、句末的名字后面跟着这些，才是在叫她（“小青你”“小青，”“在吗小青”），不是更长的词（“小青蛙”）。
_AFTER_NAME = frozenset("你" + _NAME_CALL_PARTICLES + _NAME_CALL_PUNCT)


def is_called_by_name(text: str, bot_name: str) -> bool:
    """群里不 @ 也能叫她：句首称呼（“小青帮我看看”），或句中、句末带着称呼语气的名字。"""

    value = str(text or "").strip()
    name  = str(bot_name or "").strip()
    if not value or not name:
        return False
    if value.startswith(name):
        return True
    start = value.find(name)
    while start >= 0:
        after = value[start + len(name) : start + len(name) + 1]
        if not after or after in _AFTER_NAME:
            return True
        start = value.find(name, start + 1)
    return False


def is_bare_name_call(text: str, bot_name: str) -> bool:
    """只叫了她一声：空的 @（聊天记录里写成“@名字”），或者只有名字加语气、标点。"""

    value = str(text or "").strip(_NAME_CALL_PUNCT).removeprefix("@")
    if not value or not bot_name or not value.startswith(bot_name):
        return False
    return not value[len(bot_name) :].strip(_NAME_CALL_PUNCT + _NAME_CALL_PARTICLES)


def other_mentions(event: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    """按出现顺序返回 @ 的其他对象 ``(用户标识, 段内名字)``；@机器人自己不算。

    Core 提取正文时只保留文本段，@ 段会整段丢掉；不在这里取回，"@别人 喂"
    到了聊天里就只剩一句"喂"。
    """

    self_id                      = str(event.get("self_id", "") or "")
    found: list[tuple[str, str]] = []
    for segment in iter_message_segments(event):
        if str(segment.get("type", "") or "") != "mention":
            continue
        data   = segment.get("data", {}) or {}
        target = str("all" if data.get("all") else data.get("user_id", "") or "").strip()
        if not target or target == self_id:
            continue
        name = str(data.get("name", "") or "").strip().lstrip("@").strip()
        found.append((target, name))
    return tuple(found)


def mention_text_segments(event: dict[str, Any]) -> list[dict[str, Any]]:
    """把已命名的 @ 段换成文本段，其余片段原样保留顺序。"""

    labels   = event.get(MENTION_LABELS_KEY)
    segments = list(iter_message_segments(event))
    if not isinstance(labels, dict) or not labels:
        return segments
    rendered: list[dict[str, Any]] = []
    after_label                    = False
    for segment in segments:
        segment_type = str(segment.get("type", "") or "")
        data         = segment.get("data", {}) or {}
        target       = str("all" if data.get("all") else data.get("user_id", "") or "").strip()
        if segment_type == "mention" and target in labels:
            rendered.append({"type": "text", "data": {"text": f"{labels[target]} "}})
            after_label = True
            continue
        if after_label and segment_type == "text":
            # 在 @ 后面自带一个空格，标签已经补过，避免拼出两个。
            segment = {**segment, "data": {**data, "text": str(data.get("text", "")).lstrip()}}
        after_label = False
        rendered.append(segment)
    return rendered


def text_with_mentions(event: dict[str, Any]) -> str:
    """消息正文连同 @ 对象一起按原顺序拼出。"""

    return "".join(
        str((segment.get("data", {}) or {}).get("text", ""))
        for segment in mention_text_segments(event)
        if str(segment.get("type", "") or "") == "text"
    ).strip()


@dataclass(frozen=True)
class AttentionDecision:
    mentioned       : bool
    forced          : bool
    force_reason    : str  = ""
    direct_mentioned: bool = False
    reply_to_bot    : bool = False


async def decide_attention(
    *,
    event: dict[str, Any],
    state: Any,
    chat_id: str,
    is_private: bool,
    command_forced: bool,
    direct_mentioned: bool,
    enable_private_brain_chat: bool,
    called_by_name: bool = False,
) -> AttentionDecision:
    """私聊按配置选择直接回复路径；群里明确在跟她说话时走同一条直接回复路径。"""
    reply_to_bot = await is_reply_to_bot(event=event, state=state, chat_id=chat_id)
    addressed = command_forced or direct_mentioned or reply_to_bot or called_by_name
    if is_private:
        forced = addressed or not enable_private_brain_chat
        reason = "command" if command_forced else "private"
    else:
        forced = addressed
        reason = "command" if command_forced else "addressed"
    return AttentionDecision(
        mentioned        = addressed or is_private,
        forced           = forced,
        force_reason     = reason if forced else "",
        direct_mentioned = direct_mentioned,
        reply_to_bot     = reply_to_bot,
    )


async def is_reply_to_bot(*, event: dict[str, Any], state: Any, chat_id: str) -> bool:
    reply_ids = reply_message_ids(event)
    if not reply_ids:
        return False
    history = await state.memory_store.get_recent_async(chat_id, max_items=30)
    # 长回复拆成几条发出时，引用其中任何一条都算在跟小青说。
    return any(
        msg.role == "assistant"
        and msg.from_route(
            event_route(event) if event.get("user_id") or event.get("group_id") else chat_id
        )
        and any(str(mid) in reply_ids for mid in msg.remote_ids())
        for msg in history
    )


def reply_message_ids(event: dict[str, Any]) -> tuple[str, ...]:
    """事件里引用的消息 ID（按出现顺序，去重）；协议端可能写在 ``id`` 或 ``message_id`` 里。"""

    ids: dict[str, None] = {}
    for segment in iter_message_segments(event.get("message")):
        if str(segment.get("type", "") or "") != "reply":
            continue
        data   = segment.get("data", {}) or {}
        msg_id = data.get("id") or data.get("message_id")
        if msg_id not in (None, ""):
            ids[str(msg_id)] = None
    return tuple(ids)
