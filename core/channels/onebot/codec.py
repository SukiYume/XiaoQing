"""OneBot 文本与消息段的兼容转换。"""

import json
import re
from collections.abc import Mapping
from typing import Any, TypeGuard

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.sdk.delivery import DeliveryReceipt
from core.sdk.message import validate_message_segments
from core.sdk.types import CanonicalAction, CanonicalEvent, CanonicalSegment, Sender

ACTION_RESULT_MESSAGE_ID_KEY = "_result_message_id"
EVENT_SOURCE_KEY             = "_source"
_CQ_AT_RE                    = re.compile(r"\[CQ:at,qq=(\d{1,20}|all)\]")


_CQ_INLINE = re.compile(r"\[CQ:(?:at,qq=(\d{1,20}|all)|face,id=(\d{1,20}))\]")


def _normalize_segment_for_onebot(seg: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(seg, Mapping):
        raise TypeError("OneBot message segments must be mappings")
    raw_type = seg.get("type")
    if type(raw_type) is not str or not raw_type.strip():
        raise ValueError("OneBot message segment type must be a non-empty string")
    seg_type = raw_type.strip()
    raw_data = seg.get("data", {})
    if raw_data is None:
        raw_data = {}
    if not isinstance(raw_data, Mapping):
        raise TypeError("OneBot message segment data must be a mapping")
    data = dict(raw_data)
    if seg_type == "text":
        text = data.get("text", "")
        if text is None:
            text = ""
        if not isinstance(text, (str, int, float, bool)):
            raise TypeError("OneBot text segment content must be a scalar")
        data["text"] = str(text)
    if seg_type == "emoji":
        return {"type": "image", "data": {"sub_type": "emoji", **data}}
    return {**seg, "type": seg_type, "data": data}


def wire_action(action: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(action, dict):
        raise TypeError("OneBot action must be a mapping")
    action_name = action.get("action")
    if type(action_name) is not str or not action_name.strip():
        raise ValueError("OneBot action name must be a non-empty string")
    params = dict(action.get("params", {}) or {})
    for key in ("user_id", "group_id"):
        value = params.get(key)
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            params[key] = int(value)
    message = params.get("message")
    if isinstance(message, list):
        params["message"] = [_normalize_segment_for_onebot(segment) for segment in message]
    elif message is not None and not isinstance(message, str):
        raise TypeError("OneBot message must be text or a segment list")
    fields = {k: v for k, v in action.items() if k != "channel_id" and not k.startswith("_")}
    return {
        **fields,
        "action": action_name.strip(),
        **({"params": params} if "params" in action else {}),
    }


def parse_onebot_id(value: object) -> int | None:
    """统一解析入站事件与发送人资料中的 OneBot 身份号。"""
    if value is None:
        return None
    if isinstance(value, str) and len(value) <= 19 and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError("OneBot identity must be a positive 64-bit integer")
    return value


def normalize_inbound_message(event: dict[str, Any]) -> dict[str, Any]:
    """部分 OneBot 实现仅传 raw_message。缺失或空的 message 在入口统一转换为标准消息段；已有图片和提及等内容原样保留。"""
    normalized  = dict(event)
    message     = normalized.get("message")
    raw_message = normalized.get("raw_message")
    raw_text    = raw_message.strip() if isinstance(raw_message, str) else ""
    if raw_text and message in (None, "", []):
        normalized["message"] = [{"type": "text", "data": {"text": raw_text}}]
    return normalized


class OneBotEvent(BaseModel):
    model_config = ConfigDict(extra="allow")

    time        : int | None = Field(default=None, description="事件时间戳")
    self_id     : int | None = Field(default=None, description="机器人 QQ 号")
    post_type   : str | None = Field(default=None, description="事件类型")
    message_type: str | None                        = None
    sub_type    : str | None                        = None
    message_id  : int | None                        = None
    user_id     : int | None                        = None
    group_id    : int | None                        = None
    message     : list[dict[str, Any]] | str | None = None
    raw_message : str | None                        = None

    _validate_principal_id = field_validator("user_id", "group_id", mode="before")(parse_onebot_id)

    @field_validator("message", mode="before")
    @classmethod
    def _coerce_message(cls, v: Any) -> list[dict[str, Any]] | str | None:
        """处理 message 字段的各种格式，某些 OneBot 实现可能发送空字符串而非列表"""
        if v is None:
            return None
        if v == "":
            return ""
        if isinstance(v, str):
            # JSON segment arrays use the strict structured contract. Other
            # strings, including ordinary JSON-looking text, remain text.
            try:
                parsed = json.loads(v)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, list) and (
                not parsed or any(isinstance(item, dict) and "type" in item for item in parsed)
            ):
                return validate_message_segments(parsed)

            return [{"type": "text", "data": {"text": v}}]
        if isinstance(v, list):
            return validate_message_segments(v)
        raise ValueError("message must be text or a valid OneBot segment list")

    @model_validator(mode="after")
    def _fill_message_from_raw_message(self) -> "OneBotEvent":
        normalized = normalize_inbound_message(
            {"message": self.message, "raw_message": self.raw_message}
        )
        self.message = normalized["message"]
        return self


def standard_segment(segment: dict[str, Any]) -> CanonicalSegment:
    kind, data = segment["type"], dict(segment.get("data", {}))
    if kind == "at":
        kind, data = (
            "mention",
            {
                **{k: v for k, v in data.items() if k != "qq"},
                **({"all": True} if data.get("qq") == "all" else {"user_id": data.get("qq")}),
            },
        )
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
        data["id"] = data.pop("message_id")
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


def decode_segments(message: list[dict[str, Any]], raw_text: str) -> list[CanonicalSegment]:
    segments = []
    for item in message:
        if item["type"] != "text":
            segments.append(standard_segment(item))
            continue
        text  = str(item["data"].get("text", ""))
        start = 0
        for match in _CQ_INLINE.finditer(text):
            if match.start() > start:
                segments.append(
                    CanonicalSegment(type="text", data={"text": text[start : match.start()]})
                )
            if match[1]:
                segments.append(standard_segment({"type": "at", "data": {"qq": match[1]}}))
            else:
                segments.append(standard_segment({"type": "face", "data": {"id": match[2]}}))
            start = match.end()
        if start < len(text) or not start:
            segments.append(CanonicalSegment(type="text", data={"text": text[start:]}))
    if not any(item.type == "mention" for item in segments):
        segments.extend(
            standard_segment({"type": "at", "data": {"qq": value}})
            for value in _CQ_AT_RE.findall(raw_text)
        )
    return segments


def display_name(sender: Mapping[str, Any]) -> str:
    return next(
        (
            entry.strip()
            for key in ("card", "nickname", "name")
            if isinstance(entry := sender.get(key), str) and entry.strip()
        ),
        "",
    )


def decode_event(event: dict[str, Any], channel_id: str) -> CanonicalEvent | None:
    """校验入站协议，生成带通道地址的标准事件。"""
    event = OneBotEvent.model_validate(event).model_dump()
    if event.get("post_type") != "message" or event.get("user_id") is None:
        return None
    channel = channel_id
    group   = event.get("group_id")
    message = event.get("message") or event.get("raw_message") or []
    if isinstance(message, str):
        message = [{"type": "text", "data": {"text": message}}]
    sender = event["sender"] if isinstance(event.get("sender"), dict) else {}
    role   = str(sender.get("role", "unknown"))
    return CanonicalEvent(
        channel_id = channel,
        platform   = "onebot",
        event_type = "message",
        chat_type  = "private" if group is None else "group",
        user_id    = event["user_id"],
        group_id   = group,
        self_id    = event.get("self_id"),
        message_id = event.get("message_id"),
        timestamp  = event.get("time"),
        sender     = Sender(
            user_id = event["user_id"],
            name    = display_name(sender),
            role    = role
            if str(sender.get("user_id")) == str(event["user_id"])
            and role in {"member", "owner", "admin"}
            else "unknown",
        ),
        segments       = decode_segments(message, event.get("raw_message") or ""),
        source         = str(event.get("_source", "")),
        raw_text       = event.get("raw_message") or "",
        platform_extra = dict(event),
    )


def encode_action(action: CanonicalAction, *, handoff: bool = False) -> dict[str, Any]:
    target                 = action.target
    params: dict[str, Any] = {}
    if target:
        key         = "user_id" if target.kind == "private" else "group_id"
        params[key] = int(target.target_id)
    if action.kind == "send_message" and target:
        name              = f"send_{target.kind}_msg"
        params["message"] = [onebot_segment(s) for s in action.segments]
    elif action.kind == "upload_file" and target:
        name = f"upload_{target.kind}_file"
        params.update(file=action.file_path, name=action.file_name)
    elif action.kind == "recall_message":
        name                 = "delete_msg"
        params["message_id"] = action.message_id
    else:
        raise ValueError("unsupported action or missing target")
    wire: dict[str, Any] = {"action": name, "params": params}
    if handoff and action.receipt:
        wire["_delivery_receipt"] = action.receipt
    return wire


def onebot_action_succeeded(response: object) -> TypeGuard[dict[str, Any]]:
    """OneBot 用 ok 状态和整数零回执码确认动作成功。"""
    return (
        isinstance(response, dict)
        and response.get("status") == "ok"
        and type(response.get("retcode")) is int
        and response["retcode"] == 0
    )


async def resolve_action_handoff(action: dict[str, Any], *, delivered: bool | None) -> None:
    receipt = action.get("_delivery_receipt")
    if isinstance(receipt, DeliveryReceipt):
        await receipt.record(delivered)
