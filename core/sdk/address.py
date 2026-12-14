"""通道地址、持久化范围与所有者标识。"""

import base64
import binascii
import re
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal, NamedTuple

PeerId                                                   = int | str
ChatType                                                 = Literal["private", "group"]
_owner_resolver: ContextVar[Callable[[str], str] | None] = ContextVar(
    "owner_resolver", default=None
)
current_channel: ContextVar[str] = ContextVar("current_channel", default="")
_CHANNEL = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def channel_name(value: str | None = None) -> str:
    value = current_channel.get() if value is None else value
    if not isinstance(value, str) or not _CHANNEL.fullmatch(value):
        raise ValueError("invalid channel_id")
    return value


@contextmanager
def channel_context(channel_id: str) -> Iterator[None]:
    token = current_channel.set(channel_name(channel_id) if channel_id else "")
    try:
        yield
    finally:
        current_channel.reset(token)


def peer_text(value: PeerId) -> str:
    if type(value) not in (str, int):
        raise TypeError("peer id must be a string or integer")
    text = str(value)
    # 105 个 UTF-8 字节可在 Windows 的单个文件名中同时容纳通道、消息范围和回执 UUID。
    if (
        not text
        or len(text.encode("utf-8")) > 105
        or any(unicodedata.category(c) == "Cc" for c in text)
    ):
        raise ValueError("invalid peer id")
    return text


class ParsedScope(NamedTuple):
    channel_id: str
    kind      : ChatType
    target_id : str


def format_scope(channel_id: str, kind: ChatType, target_id: PeerId) -> str:
    channel = channel_name(channel_id or "")
    target  = peer_text(target_id)
    if kind not in ("private", "group"):
        raise ValueError("invalid scope kind")
    prefix = "g" if kind == "group" else "u"
    # 小写 Base32 在大小写不敏感的文件系统上同样可逆。通道长度消除分隔符歧义。
    encoded = base64.b32encode(target.encode()).decode().rstrip("=").lower()
    return f"{prefix}-{len(channel)}-{channel}-{encoded}"


def parse_scope(scope: str) -> ParsedScope:
    if not isinstance(scope, str) or not scope or scope[0] not in "gu":
        raise ValueError("invalid scope")
    kind: ChatType = "group" if scope[0] == "g" else "private"
    match          = re.fullmatch(r"[gu]-([1-9][0-9]?)-([a-z0-9_-]{3,225})", scope)
    if not match:
        raise ValueError("invalid scope")
    size, body = int(match[1]), match[2]
    channel, encoded = body[:size], body[size + 1 :]
    try:
        target = base64.b32decode(encoded.upper() + "=" * (-len(encoded) % 8)).decode()
    except (UnicodeError, binascii.Error) as exc:
        raise ValueError("invalid scope encoding") from exc
    if format_scope(channel, kind, target) != scope:
        raise ValueError("invalid scope encoding")
    return ParsedScope(channel, kind, target)


def is_group_scope(scope: str) -> bool:
    try:
        return parse_scope(scope).kind == "group"
    except ValueError:
        return False


def is_private_scope(scope: str) -> bool:
    try:
        return parse_scope(scope).kind == "private"
    except ValueError:
        return False


def format_owner_id(channel_id: str, user_id: PeerId) -> str:
    channel = channel_name(channel_id or "")
    target  = peer_text(user_id)
    return f"{channel}:{target}"


def owner_scope(owner_id: PeerId) -> str:
    channel, person = parse_owner_id(owner_id)
    return format_scope(channel, "private", person)


@contextmanager
def owner_context(resolve: Callable[[str], str]) -> Iterator[None]:
    token = _owner_resolver.set(resolve)
    try:
        yield
    finally:
        _owner_resolver.reset(token)


def scoped_owner(channel: str, person: PeerId) -> str:
    owner   = format_owner_id(channel, person)
    resolve = _owner_resolver.get()
    if resolve is not None:
        owner = resolve(owner)
    return owner


def current_scope(scope: str) -> str:
    """私聊范围换成这个人现在的主账号的范围，群聊范围不变。"""

    address = parse_scope(scope)
    if address.kind == "group":
        return scope
    return owner_scope(scoped_owner(address.channel_id, address.target_id))


def parse_owner_id(owner: PeerId) -> tuple[str, str]:
    if not isinstance(owner, str):
        raise ValueError("account must include a channel")
    channel, sep, target = owner.partition(":")
    if not sep:
        raise ValueError("invalid channel owner")
    return channel_name(channel), peer_text(target)
