"""
消息处理工具

提供消息解析功能。
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from core.sdk.address import PeerId, channel_name
from core.shared.constants import DEFAULT_COMMAND_PREFIX

if TYPE_CHECKING:
    from core.sdk.session import Session

_MEDIA_SEGMENT_TYPES = frozenset({"image", "sticker", "audio", "file", "emoji"})
# 图片有独立内容；提及旁的内置表情仍可视为简单招呼。
_PICTURE_SEGMENT_TYPES = frozenset({"image"})


@dataclass(frozen=True, slots=True, kw_only=True)
class PluginRequest:
    """消息钩子的输入。Core 负责解析命令与身份，event 保留消息段和扩展字段。"""

    event         : dict[str, Any] = field(default_factory=dict)
    command       : str            = ""
    args          : str            = ""
    text          : str            = ""
    active_session: Session | None = None

    @property
    def user_id(self) -> PeerId | None:
        return cast(PeerId | None, self.event.get("user_id"))

    @property
    def group_id(self) -> PeerId | None:
        return cast(PeerId | None, self.event.get("group_id"))

    @property
    def message_id(self) -> PeerId | None:
        return cast(PeerId | None, self.event.get("message_id"))

    @property
    def session(self) -> Session:
        if self.active_session is None:
            raise RuntimeError("当前消息没有活动会话")
        return self.active_session


def require_plugin_segments(result: object) -> list[dict[str, Any]]:
    """验证插件输出，并保留原消息段列表携带的投递回执。"""
    if not isinstance(result, list) or not all(
        isinstance(item, dict)
        and isinstance(item.get("type"), str)
        and item["type"]
        and isinstance(item.get("data"), dict)
        for item in result
    ):
        raise TypeError("消息钩子必须返回消息段列表")
    return result


def validate_message_segments(message: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for index, item in enumerate(message):
        if not isinstance(item, Mapping):
            raise ValueError(f"message segment {index} must be an object")
        raw_type = item.get("type")
        if type(raw_type) is not str or not raw_type.strip():
            raise ValueError(f"message segment {index} has no valid type")
        if "data" in item:
            raw_data = item["data"]
            if not isinstance(raw_data, Mapping):
                raise ValueError(f"message segment {index} data must be an object")
        else:
            raw_data = {}
        segment         = dict(item)
        segment["type"] = raw_type.strip()
        segment["data"] = dict(raw_data)
        normalized.append(segment)
    return normalized


@dataclass(frozen=True)
class MessageScan:
    text       : str
    has_media  : bool
    is_at_me   : bool
    has_picture: bool = False


def iter_message_segments(event_or_message: Any) -> tuple[dict[str, Any], ...]:
    message = (
        event_or_message.get("message") if isinstance(event_or_message, dict) else event_or_message
    )
    if not isinstance(message, list):
        return ()
    return tuple(item for item in message if isinstance(item, dict))


def scan_message(message: Any, *, self_id: str = "") -> MessageScan:
    if isinstance(message, str):
        return MessageScan(text=message, has_media=False, is_at_me=False)

    text_parts: list[str] = []
    has_media             = False
    has_picture           = False
    is_at_me              = False

    for item in iter_message_segments(message):
        segment_type = item.get("type")
        raw_data     = item.get("data", {})
        data         = raw_data if isinstance(raw_data, Mapping) else {}

        if segment_type == "text":
            text_parts.append(str(data.get("text", "")))
            continue

        if segment_type in _MEDIA_SEGMENT_TYPES:
            has_media   = True
            has_picture = (
                has_picture
                or segment_type in _PICTURE_SEGMENT_TYPES
                or (segment_type == "sticker" and data.get("format") == "animated")
            )
            continue

        if segment_type == "mention" and self_id:
            target = data.get("user_id")
            if target is not None and str(target) == self_id:
                is_at_me = True

    return MessageScan(
        text="".join(text_parts), has_media=has_media, is_at_me=is_at_me, has_picture=has_picture
    )


def extract_text(message: Any) -> str:
    """从消息中提取纯文本"""
    return scan_message(message).text


def sender_display_name(sender: Any) -> str:
    """返回通道提供的发送者显示名。"""
    name = sender.get("name") if isinstance(sender, Mapping) else None
    return name.strip() if isinstance(name, str) else ""


def contains_bot_name(text: str, bot_name: str) -> bool:
    if not text or not bot_name:
        return False
    return bot_name.lower() in text.lower()


def has_at_mention(event_or_message: Any, *, self_id: str = "") -> bool:
    message = (
        event_or_message.get("message") if isinstance(event_or_message, dict) else event_or_message
    )
    return scan_message(message, self_id=self_id).is_at_me


def configured_command_prefixes(config: Mapping[str, Any]) -> tuple[str, ...]:
    """配置里的命令前缀；没配时是 ``/``。配置层保证配了就是非空列表、每项非空。"""

    return tuple(config.get("command_prefixes") or (DEFAULT_COMMAND_PREFIX,))


def compile_bot_name_pattern(bot_name: str) -> re.Pattern[str] | None:
    if not bot_name:
        return None
    return re.compile(rf"^{re.escape(bot_name)}[\s,，.。!！?？]*", re.IGNORECASE)


def strip_message_prefix(
    text: str,
    *,
    bot_name: str                            = "",
    prefixes: tuple[str, ...] | None         = None,
    bot_name_pattern: re.Pattern[str] | None = None,
) -> str:
    stripped = text.strip()
    prefixes = prefixes or ()

    pattern = bot_name_pattern or compile_bot_name_pattern(bot_name)
    if pattern:
        stripped = pattern.sub("", stripped)

    for prefix in prefixes:
        if stripped.startswith(prefix):
            return stripped[len(prefix) :].strip()

    return stripped.strip()


_URL_ONLY_PATTERN = re.compile(r"^https?://\S+$")


def is_clean_text_url_only(clean_text: str) -> bool:
    if not clean_text:
        return False
    return _URL_ONLY_PATTERN.fullmatch(clean_text.strip()) is not None


@dataclass(frozen=True)
class TextCommandContext:
    clean_text        : str
    is_at_me          : bool
    has_bot_name      : bool
    has_command_prefix: bool  # text.startswith(any configured command prefix)
    has_prefix        : bool  # has_command_prefix OR has_bot_name OR is_at_me
    is_only_bot_name  : bool
    is_url_only       : bool


def parse_text_command_context(
    text: str,
    event: dict[str, Any],
    *,
    bot_name: str                            = "",
    prefixes: tuple[str, ...] | None         = None,
    self_id: str                             = "",
    bot_name_pattern: re.Pattern[str] | None = None,
    message_scan: MessageScan | None         = None,
) -> TextCommandContext:
    prefixes = prefixes or ()
    message_scan = message_scan or scan_message(event.get("message"), self_id=self_id)
    is_at_me   = message_scan.is_at_me
    clean_text = strip_message_prefix(
        text, bot_name=bot_name, prefixes=prefixes, bot_name_pattern=bot_name_pattern
    )
    has_bot_name       = contains_bot_name(text, bot_name)
    has_command_prefix = any(text.startswith(p) for p in prefixes)
    has_prefix         = has_command_prefix or has_bot_name or is_at_me
    # "@bot" or the bare name alone is a call; with a picture attached it is a message about the picture.
    is_only_bot_name = not message_scan.has_picture and (
        (text.strip() == bot_name) or (is_at_me and not clean_text)
    )
    is_url_only = is_clean_text_url_only(clean_text)
    return TextCommandContext(
        clean_text         = clean_text,
        is_at_me           = is_at_me,
        has_bot_name       = has_bot_name,
        has_command_prefix = has_command_prefix,
        has_prefix         = has_prefix,
        is_only_bot_name   = is_only_bot_name,
        is_url_only        = is_url_only,
    )


# 排队超过这么久的登记不再算“还在等”：通道丢弃的事件不会来注销。
_WAITING_TTL_SECONDS = 60.0
_MAX_PER_SENDER      = 20
_MAX_SENDERS         = 2048
# 交给插件的字段：够判断是不是接着说的聊天消息，不带鉴权和传输层信息。
_EXPOSED_KEYS = ("message_id", "message", "raw_message", "time")

_Sender = tuple[str, str, str]


def _sender_of(event: dict[str, Any]) -> tuple[_Sender, str] | None:
    """消息事件的（会话, 发送者）和消息 ID；其他事件不登记。"""

    if event.get("post_type") != "message":
        return None
    user_id, message_id = event.get("user_id"), event.get("message_id")
    if user_id is None or message_id is None or isinstance(message_id, bool):
        return None
    return (channel_name(), str(event.get("group_id") or ""), str(user_id)), str(message_id)


@dataclass
class InboundBacklog:
    """入站通道与事件处理入口共用的登记表；只在事件循环线程里读写。"""

    clock   : Callable[[], float] = time.monotonic
    _waiting: dict[_Sender, dict[str, tuple[float, dict[str, Any]]]] = field(default_factory=dict)
    # 两个通道可能各送来一份同一条消息：已经开始处理的不再登记成“还在等”。
    _started: dict[tuple[_Sender, str], float] = field(default_factory=dict)

    def arrived(self, event: dict[str, Any]) -> None:
        """通道把事件放进队列时调用。"""

        located = _sender_of(event)
        if located is None:
            return
        sender, message_id = located
        now = self.clock()
        self._prune(now)
        if (sender, message_id) in self._started:
            return
        if sender not in self._waiting and len(self._waiting) >= _MAX_SENDERS:
            return
        waiting = self._waiting.setdefault(sender, {})
        if message_id in waiting or len(waiting) >= _MAX_PER_SENDER:
            return
        waiting[message_id] = (now, {key: event[key] for key in _EXPOSED_KEYS if key in event})

    def started(self, event: dict[str, Any]) -> None:
        """事件开始处理时调用：它不再算排队中的消息。"""

        located = _sender_of(event)
        if located is None:
            return
        sender, message_id = located
        self._started[(sender, message_id)] = self.clock()
        waiting                             = self._waiting.get(sender)
        if waiting is not None:
            waiting.pop(message_id, None)
            if not waiting:
                del self._waiting[sender]

    def waiting(
        self, user_id: Any, group_id: Any, channel_id: str | None = None
    ) -> tuple[dict[str, Any], ...]:
        """这位发送者在这个会话里排着、还没开始处理的消息，按到达顺序。"""

        if user_id is None:
            return ()
        now     = self.clock()
        waiting = self._waiting.get(
            (channel_name(channel_id), str(group_id or ""), str(user_id)), {}
        )
        return tuple(
            dict(event) for at, event in waiting.values() if now - at < _WAITING_TTL_SECONDS
        )

    def _prune(self, now: float) -> None:
        for key in [key for key, at in self._started.items() if now - at >= _WAITING_TTL_SECONDS]:
            del self._started[key]
        for sender in list(self._waiting):
            waiting = self._waiting[sender]
            for message_id in [
                message_id
                for message_id, (at, _event) in waiting.items()
                if now - at >= _WAITING_TTL_SECONDS
            ]:
                del waiting[message_id]
            if not waiting:
                del self._waiting[sender]


__all__ = [
    "MessageScan",
    "PluginRequest",
    "TextCommandContext",
    "contains_bot_name",
    "extract_text",
    "has_at_mention",
    "iter_message_segments",
    "is_clean_text_url_only",
    "compile_bot_name_pattern",
    "scan_message",
    "sender_display_name",
    "strip_message_prefix",
    "parse_text_command_context",
    "validate_message_segments",
]
