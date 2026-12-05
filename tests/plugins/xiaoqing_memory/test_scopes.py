"""核对聊天、生活和 Agent 读取与写入的范围。"""

from __future__ import annotations

import pytest

from plugins.xiaoqing_memory.model import Note
from plugins.xiaoqing_memory.scopes import (
    AGENT,
    CHAT,
    LIFE,
    Caller,
    ScopeError,
    may_append,
    may_change_note,
    may_write_note,
    note_scope_for,
    request_scope,
    web_free,
)


def _note(
    scope: str,
    *,
    kind: str       = "person.fact",
    subject: str    = "person:7",
    origin: str     = "user",
    confidence: str = "stated",
    note_id: str    = "n1",
) -> Note:
    return Note(
        id         = note_id,
        kind       = kind,
        scope      = scope,
        subject    = subject,
        text       = "t",
        origin     = origin,
        confidence = confidence,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caller", "kind", "principal", "requested", "expected"),
    [
        (CHAT, "user", "g1", "", "g1"),
        (CHAT, "user", "g1", "g1", "g1"),
        (CHAT, "user", "g1", "g2", ScopeError),
        (CHAT, "user", "u7", "global", ScopeError),
        (CHAT, "system", "", "g5", "g5"),
        (CHAT, "system", "", "global", ScopeError),
        (CHAT, "system", "", "bad", ScopeError),
        (AGENT, "user", "u7", "", "u7"),
        (AGENT, "user", "u7", "u8", ScopeError),
        (LIFE, "system", "", "", "global"),
        (LIFE, "user", "g1", "global", "global"),
        (LIFE, "system", "", "g1", ScopeError),
        ("shell", "user", "u7", "u7", ScopeError),
    ],
)
def test_request_scope_matrix(caller, kind, principal, requested, expected) -> None:
    who     = Caller(caller, kind, principal)
    payload = {"scope": requested}
    if expected is ScopeError:
        with pytest.raises(ScopeError):
            request_scope(payload, who)
    else:
        assert request_scope(payload, who) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caller", "event_kind", "allowed"),
    [
        (CHAT, "message", True),
        (CHAT, "task", False),
        (AGENT, "task", True),
        (AGENT, "message", False),
        (LIFE, "message", False),
        (LIFE, "task", False),
    ],
)
def test_event_writers(caller, event_kind, allowed) -> None:
    assert may_append(Caller(caller, "user", "u1"), event_kind) is allowed


@pytest.mark.unit
@pytest.mark.parametrize(
    ("caller", "kind", "allowed"),
    [
        (CHAT, "self.state", True),
        (CHAT, "self.promise", True),
        (CHAT, "person.loop", True),
        (CHAT, "person.fact", False),
        (CHAT, "episode", False),
        (AGENT, "person.pref", False),
        (AGENT, "self.state", False),
        (LIFE, "episode", True),
        (LIFE, "world.learning", True),
        (LIFE, "self.state", False),
    ],
)
def test_note_writers(caller, kind, allowed) -> None:
    assert may_write_note(Caller(caller, "system", ""), kind) is allowed


@pytest.mark.unit
def test_only_chat_self_state_said_in_a_group_goes_global_and_life_always_global() -> None:
    group, private = Caller(CHAT, "user", "g1"), Caller(CHAT, "user", "u7")
    assert note_scope_for(group, "self.state", "g1", "global") == "global"
    assert note_scope_for(group, "self.promise", "g1", "global") is None
    assert note_scope_for(private, "self.state", "u7", "global") is None, "私聊里说的留在私聊"
    assert note_scope_for(private, "person.loop", "u7", "g1") is None
    assert note_scope_for(private, "self.plan", "u7", None) == "u7"
    assert note_scope_for(Caller(LIFE, "system", ""), "episode", "global", "g1") == "global"


@pytest.mark.unit
def test_changes_limited_to_writable_kinds_in_scope() -> None:
    chat = Caller(CHAT, "user", "g1")
    assert may_change_note(chat, _note("g1", kind="person.loop"), "g1")
    assert not may_change_note(chat, _note("g2", kind="person.loop"), "g1")
    assert not may_change_note(chat, _note("g1", kind="person.fact"), "g1")
    assert may_change_note(chat, _note("global", kind="self.state", subject="self"), "g1")
    assert not may_change_note(Caller(AGENT, "user", "g1"), _note("g1", kind="person.loop"), "g1")


@pytest.mark.unit
def test_web_free_checks_the_whole_source_chain() -> None:
    clean   = _note("g1")
    derived = Note(
        id      = "d",
        kind    = "self.diary",
        scope   = "global",
        subject = "self",
        text    = "x",
        origin  = "derived",
        sources = ({"type": "external", "origin": "web"},),
    )
    assert web_free([clean])
    assert not web_free([clean, derived])
    assert not web_free([_note("global", origin="web")])
