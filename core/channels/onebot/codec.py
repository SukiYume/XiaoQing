"""OneBot v11 报文与标准事件、动作的互相转换。"""

import re
from collections.abc import Mapping
from typing import Annotated, Any, Literal, TypeGuard

from pydantic import BaseModel, Field

from core.sdk.message import validate_message_segments
from core.sdk.types import CanonicalAction, CanonicalEvent, CanonicalSegment, Sender

_CQ_INLINE = re.compile(r"\[CQ:(?:at,qq=(\d{1,20}|all)|face,id=(\d{1,20}))\]")

OneBotId = Annotated[int, Field(gt=0, lt=2**63)]


class OneBotMessage(BaseModel):
    """消息上报里用到的字段。``message_type`` 决定私聊还是群聊：私聊报文可能附带来源群号。"""

    message_type: Literal["private", "group"]
    user_id     : OneBotId
    group_id    : OneBotId | None                   = None
    self_id     : int | None                        = None
    message_id  : int | None                        = None
    time        : int | None                        = None
    message     : list[dict[str, Any]] | str | None = None
    raw_message : str | None                        = None
    sender      : dict[str, Any] | None             = None


def standard_segment(kind: str, data: Mapping[str, Any]) -> CanonicalSegment:
    data = dict(data)
    if kind == "at":
        user = data.pop("qq", None)
        data |= {"all": True} if user == "all" else {"user_id": user}
        kind = "mention"
    elif kind == "image" and data.get("sub_type") == "emoji":
        kind = "emoji"
    elif kind == "record":
        kind = "audio"
    elif kind == "reply" and "id" in data:
        data["message_id"] = data.pop("id")
    elif kind in {"face", "mface"}:
        data["format"] = "animated" if kind == "mface" else "builtin"
        kind           = "sticker"
    return CanonicalSegment(type=kind, data=data)


def onebot_segment(segment: CanonicalSegment) -> dict[str, Any]:
    kind, data = segment.type, dict(segment.data)
    if kind == "mention":
        user = data.get("user_id")
        if not data.get("all") and not re.fullmatch(r"[0-9]+", str(user)):
            return {"type": "text", "data": {"text": f"@{user}"}}
        kind, data = "at", {"qq": "all" if data.get("all") else user}
    elif kind == "reply" and "message_id" in data:
        data["id"] = str(data.pop("message_id"))
    elif kind == "sticker":
        kind = {"builtin": "face", "animated": "mface"}.get(data.pop("format", ""), "image")
        if kind == "face" and not re.fullmatch(r"[0-9]+", str(data.get("id"))):
            return {"type": "text", "data": {"text": str(data.get("id", ""))}}
    elif kind == "emoji":
        kind             = "image"
        data["sub_type"] = "emoji"
    elif kind == "audio":
        kind = "record"
    return {"type": kind, "data": data}


def decode_text(text: str) -> list[CanonicalSegment]:
    """把文本里的 @ 和表情 CQ 码拆成独立的段。"""

    segments = []
    start    = 0
    for match in _CQ_INLINE.finditer(text):
        if match.start() > start:
            segments.append(
                CanonicalSegment(type="text", data={"text": text[start : match.start()]})
            )
        user, face = match.groups()
        segments.append(
            standard_segment("at", {"qq": user}) if user else standard_segment("face", {"id": face})
        )
        start = match.end()
    if start < len(text) or not start:
        segments.append(CanonicalSegment(type="text", data={"text": text[start:]}))
    return segments


def decode_segments(
    message: list[dict[str, Any]] | str | None, raw_message: str | None
) -> list[CanonicalSegment]:
    """``message`` 是消息段列表或 CQ 码文本；为空时改用 ``raw_message``。"""

    content = message or (raw_message or "").strip()
    if isinstance(content, str):
        segments = decode_text(content) if content else []
    else:
        segments = []
        for item in validate_message_segments(content):
            kind, data = item["type"], item["data"]
            segments += (
                decode_text(str(data.get("text", "")))
                if kind == "text"
                else [standard_segment(kind, data)]
            )
    if not any(item.type == "mention" for item in segments):
        segments += [
            standard_segment("at", {"qq": match[1]})
            for match in _CQ_INLINE.finditer(raw_message or "")
            if match[1]
        ]
    return segments


def display_name(sender: Mapping[str, Any]) -> str:
    names = (sender.get(key) for key in ("card", "nickname", "name"))
    return next((name.strip() for name in names if isinstance(name, str) and name.strip()), "")


def decode_event(raw: Any, channel_id: str) -> CanonicalEvent | None:
    """校验一条上报，返回带通道地址的标准事件；心跳、通知等非消息上报返回 ``None``。"""

    if not isinstance(raw, dict) or not isinstance(raw.get("post_type"), str):
        raise ValueError("OneBot event must be an object with a post_type")
    if raw["post_type"] != "message":
        return None
    event = OneBotMessage.model_validate(raw)
    if event.message is None and not event.raw_message:
        raise ValueError("OneBot message event has no message or raw_message")
    sender = event.sender or {}
    role   = sender.get("role")
    return CanonicalEvent(
        channel_id = channel_id,
        platform   = "onebot",
        chat_type  = event.message_type,
        user_id    = event.user_id,
        group_id   = event.group_id if event.message_type == "group" else None,
        self_id    = event.self_id,
        message_id = event.message_id,
        timestamp  = event.time,
        sender     = Sender(
            user_id = event.user_id,
            name    = display_name(sender),
            role    = role
            if str(sender.get("user_id")) == str(event.user_id)
            and role in {"member", "owner", "admin"}
            else "unknown",
        ),
        segments = decode_segments(event.message, event.raw_message),
        raw_text = event.raw_message or "",
    )


def encode_action(action: CanonicalAction) -> tuple[str, dict[str, Any]]:
    """返回 OneBot 的动作名和参数。"""

    target                 = action.target
    params: dict[str, Any] = {}
    if target:
        params["user_id" if target.kind == "private" else "group_id"] = int(target.target_id)
    if action.kind == "recall_message":
        return "delete_msg", {**params, "message_id": action.message_id}
    assert target is not None  # 发消息和传文件的动作在构造时就要求有目标
    if action.kind == "upload_file":
        return f"upload_{target.kind}_file", {
            **params,
            "file": action.file_path,
            "name": action.file_name,
        }
    message = [onebot_segment(segment) for segment in action.segments]
    return f"send_{target.kind}_msg", {**params, "message": message}


def onebot_action_succeeded(response: object) -> TypeGuard[dict[str, Any]]:
    """OneBot 用 ok 状态和整数零回执码确认动作成功。"""
    return (
        isinstance(response, dict)
        and response.get("status") == "ok"
        and type(response.get("retcode")) is int
        and response["retcode"] == 0
    )
