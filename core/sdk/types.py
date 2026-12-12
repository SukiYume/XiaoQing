"""平台无关的事件和动作，以及插件使用的字典接口。"""

from __future__ import annotations

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from core.sdk.address import ChatType, PeerId, channel_name, peer_text
from core.sdk.delivery import DeliveryReceipt
from core.sdk.interfaces import DeliveryTarget


class CanonicalSegment(BaseModel):
    type: str = Field(min_length=1)
    data: dict[str, Any] = Field(default_factory=dict)


class Sender(BaseModel):
    user_id: PeerId
    name   : str                                            = ""
    role   : Literal["member", "admin", "owner", "unknown"] = "unknown"


class CanonicalEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel_id    : str
    platform      : str
    event_type    : str = "message"
    chat_type     : ChatType
    user_id       : PeerId
    group_id      : PeerId | None = None
    self_id       : PeerId | None = None
    message_id    : PeerId | None = None
    timestamp     : float | None  = None
    sender        : Sender | None = None
    segments      : list[CanonicalSegment] = Field(default_factory=list, max_length=4096)
    raw_text      : str = ""
    source        : str = ""
    platform_extra: dict[str, Any] = Field(default_factory=dict)

    direct_replies: bool = Field(default=False, exclude=True)

    @model_validator(mode="after")
    def normalize_event(self) -> Self:
        channel_name(self.channel_id)
        if (self.group_id is None) != (self.chat_type == "private"):
            raise ValueError("chat_type and group_id disagree")
        self.user_id = peer_text(self.user_id)
        if self.sender:
            self.sender.user_id = peer_text(self.sender.user_id)
        if self.self_id is not None:
            self.self_id = peer_text(self.self_id)
        if self.group_id is not None:
            self.group_id = peer_text(self.group_id)

        if self.raw_text and not self.segments:
            self.segments = [CanonicalSegment(type="text", data={"text": self.raw_text})]
        elif not self.raw_text:
            self.raw_text = "".join(
                text
                for part in self.segments
                if part.type == "text" and isinstance(text := part.data.get("text"), str)
            )
        return self

    def plugin_event(self) -> dict[str, Any]:
        sender = self.sender.model_dump() if self.sender else {}
        return {
            "channel_id"    : self.channel_id,
            "platform"      : self.platform,
            "post_type"     : self.event_type,
            "message_type"  : self.chat_type,
            "user_id"       : self.user_id,
            "group_id"      : self.group_id,
            "self_id"       : self.self_id,
            "message_id"    : self.message_id,
            "time"          : self.timestamp,
            "sender"        : sender,
            "message"       : [s.model_dump() for s in self.segments],
            "raw_message"   : self.raw_text,
            "platform_extra": self.platform_extra,
            "_source"       : self.source,
            "direct_replies": self.direct_replies,
        }


class CanonicalAction(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)
    channel_id   : str = Field(default_factory=channel_name)
    kind         : Literal["send_message", "upload_file", "recall_message"]
    target       : DeliveryTarget | None = None
    segments     : list[CanonicalSegment] = Field(default_factory=list)
    file_path    : str           = ""
    file_name    : str           = ""
    message_id   : PeerId | None = None
    sensitive    : bool          = False
    bypass_sink  : bool = Field(default=False, exclude=True)
    source_plugin: str = ""
    receipt      : DeliveryReceipt | None = Field(default=None, exclude=True)

    @field_validator("channel_id")
    @classmethod
    def check_channel(cls, value: str) -> str:
        return channel_name(value)

    @model_validator(mode="after")
    def check_target(self) -> Self:
        if self.kind in {"upload_file", "send_message"} and self.target is None:
            raise ValueError("delivery requires a target")
        if self.target and self.target.channel_id != self.channel_id:
            raise ValueError("action and target channels disagree")
        return self

    result_message_id: PeerId | None = Field(default=None, exclude=True)

    def record_message_id(self, value: Any) -> None:
        if value not in (None, ""):
            self.result_message_id = value
            if self.receipt:
                self.receipt.add_message_id(value)
