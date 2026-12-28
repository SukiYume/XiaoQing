"""范围与调用方规则：哪条记录在哪里可见，哪个插件能写什么、读什么。全插件只在这里判断。

范围是 ``global``、``群聊范围``、``私聊范围``。可见性只有四条：

1. ``global`` 的记录都可见；
2. 记录的范围等于读取方所在范围时可见；
3. 读取方在 X 的私聊，记录在某个群、是关于 X 本人、出自 X 自己的原话：可见。他在群里公开说过的事，
   可以带进和他本人的私聊；
4. 其余不可见。私聊里的事不进群，一个群的事不进另一个群。

调用方名字和主体由 Core 写进上下文（``context.caller``、``context.principal``），
调用方自己填的同名字段在 Core 那里就被覆盖了。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from core.sdk.address import (
    current_scope,
    is_group_scope,
    is_private_scope,
    parse_scope,
    scoped_owner,
)

from .model import GLOBAL, SELF_KINDS, Event, Note, Page, PageLine

CHAT  = "xiaoqing_chat"
AGENT = "xiaoqing_agent"
LIFE  = "xiaoqing_life"
# 只看页面（/companion status 和“小青”页）：只能以用户主体看他自己所在范围的页面。
COMPANION = "xiaoqing_companion"


# 各调用方能追加的事件类型和来源、能新增或修改的笔记类型。
EVENT_WRITERS: dict[str, frozenset[str]] = {
    CHAT : frozenset({"message"}),
    AGENT: frozenset({"task"}),
}
EVENT_ORIGINS: dict[str, frozenset[str]] = {
    CHAT : frozenset({"user", "self", "tool"}),
    AGENT: frozenset({"tool"}),
}
NOTE_WRITERS: dict[str, frozenset[str]] = {
    CHAT: frozenset({*SELF_KINDS, "person.loop"}),
    LIFE: frozenset({"episode", "self.diary", "world.learning"}),
}
# 这几类关于她自己的笔记在群里说时可以记在 ``global``，各处都记得；私聊里说的留在这个私聊。
SHAREABLE_SELF = frozenset({"self.state", "self.plan", "self.story"})
# 在群里说、可以带进和本人私聊的笔记：本人原话产生的人物笔记和他提过的有时间点的事。
_PUBLIC_TO_PRIVATE_KINDS = frozenset({"person.fact", "person.pref", "person.work", "person.loop"})
_OWN_WORDS               = frozenset({"stated", "verified"})


def valid_scope(scope: Any) -> bool:
    return scope == GLOBAL or is_group_scope(scope) or is_private_scope(scope)


def scope_user(scope: str) -> int | str:
    """私聊返回主身份标识，其他范围返回 0。"""

    if not is_private_scope(scope):
        return 0
    channel, _, user = parse_scope(scope)
    return scoped_owner(channel, user)


def person_subject(user_id: int | str) -> str:
    return f"person:{user_id}"


def group_subject(scope: str) -> str:
    return f"group:{scope}"


SELF_SUBJECT = "self"


# ───────────────────────────── 可见性 ─────────────────────────────


def note_visible(note: Note, reader: str) -> bool:
    if note.scope in (GLOBAL, reader):
        return True
    user = scope_user(reader)
    return bool(
        user
        and is_group_scope(note.scope)
        and (
            note.data.get("person_id") == str(user)
            or parse_scope(note.scope).channel_id == parse_scope(reader).channel_id
        )
        and note.kind in _PUBLIC_TO_PRIVATE_KINDS
        and note.subject == person_subject(user)
        and note.origin == "user"
        and note.confidence in _OWN_WORDS
    )


def event_visible(event: Event, reader: str) -> bool:
    if event.scope == reader:
        return True
    user = scope_user(reader)
    return bool(
        user
        and is_group_scope(event.scope)
        and event.role == "user"
        and str(event.user_id) == str(user)
    )


def line_visible(line: PageLine, notes: Mapping[str, Note], reader: str) -> bool:
    """页面的一行只在它引用的笔记全都可见时可见。"""

    return all(
        note_id in notes and note_visible(notes[note_id], reader) for note_id in line.note_ids
    )


def visible_page(page: Page, notes: Mapping[str, Note], reader: str) -> Page | None:
    """按读取方逐行过滤页面；一行都不剩时返回 ``None``。简介只在整页可见时保留。"""

    if page.scope in (GLOBAL, reader):
        return page
    sections = {
        name: tuple(line for line in items if line_visible(line, notes, reader))
        for name, items in page.sections.items()
    }
    if not any(sections.values()):
        return None
    return replace(page, brief="", brief_note_ids=(), sections=sections)


def web_free(note: Note) -> bool:
    """来源链里没有网页文字。交给有命令执行能力的 agent 的内容必须满足。"""

    return "web" not in note.source_origins()


# ───────────────────────────── 调用方 ─────────────────────────────


@dataclass(frozen=True, slots=True)
class Caller:
    name : str
    kind : str
    scope: str

    @property
    def is_user(self) -> bool:
        return self.kind == "user"


class ScopeError(ValueError):
    """请求的范围不合法，或者不是这个调用方能用的范围。"""


def request_scope(payload: Mapping[str, Any], caller: Caller) -> str:
    """这次请求作用的范围。

    用户主体发起的调用，范围必须等于 Core 写入的主体范围（不填就用它）；系统主体（定时任务）按
    调用方声明的范围执行。life 只关于她自己，只能用 ``global``；页面读取方只接受用户主体。
    """

    requested = payload.get("scope") or ""
    if caller.name == LIFE:
        if requested not in ("", GLOBAL):
            raise ScopeError("life_global_only")
        return GLOBAL
    # 秘书的定时任务从机主配置解析 QQ 主账号，只获准调用 memory.recall。
    if caller.name == "wechat_secretary":
        speaker = payload.get("speaker")
        if (
            caller.kind != "scheduled_system"
            or not is_private_scope(requested)
            or parse_scope(requested).channel_id != "qq"
            or current_scope(requested) != requested
            or not isinstance(speaker, Mapping)
            or speaker.get("user_id") != scope_user(requested)
        ):
            raise ScopeError("bad_scope")
        return str(requested)
    if caller.name not in (CHAT, AGENT) and not (caller.name == COMPANION and caller.is_user):
        raise ScopeError("unknown_caller")
    if caller.is_user:
        if not valid_scope(caller.scope) or caller.scope == GLOBAL:
            raise ScopeError("bad_principal_scope")
        if requested and requested != caller.scope:
            raise ScopeError("scope_mismatch")
        return caller.scope
    if not valid_scope(requested) or requested == GLOBAL:
        raise ScopeError("bad_scope")
    return requested


def note_scope_for(caller: Caller, kind: str, request: str, wanted: Any) -> str | None:
    """一条新笔记落在哪个范围；不允许时返回 ``None``。

    chat 可以把她在群里说的近况、打算、往事记在 ``global``（各处都记得），其余都留在本范围：私聊里
    她说的话常带着对方的事，经她自己的记录也不能出现在别处。life 的一律在 ``global``。
    """

    target = str(wanted or request)
    if caller.name == LIFE:
        return GLOBAL
    if target == request:
        return request
    if (
        target == GLOBAL
        and caller.name == CHAT
        and kind in SHAREABLE_SELF
        and is_group_scope(request)
    ):
        return GLOBAL
    return None


def may_change_note(caller: Caller, note: Note, request: str) -> bool:
    """改动或结束一条已有笔记：类型是调用方能写的，且笔记在这次请求的范围里可见。"""

    if note.kind not in NOTE_WRITERS.get(caller.name, frozenset()):
        return False
    return note.scope == request or (note.scope == GLOBAL and caller.name in (CHAT, LIFE))
