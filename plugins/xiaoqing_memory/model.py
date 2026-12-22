"""三层记录的数据结构：事件、笔记、页面，以及它们和 JSON 之间的转换。

存储里的记录都是本插件写的，读回来直接取字段。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import Any

from core.sdk.address import parse_owner_id, parse_scope, peer_text, scoped_owner

GLOBAL = "global"

# 用法，按从松到紧排：话题词合并、笔记换说法时取更紧的那个。
USAGES = ("normal", "tone", "avoid")
DAY    = 86400.0

SELF_KINDS = ("self.state", "self.plan", "self.promise", "self.story")
# 每条笔记文字的上限；往事和网上经历可以长一点。
TEXT_LIMITS        = {"self.story": 60, "episode": 120, "self.diary": 300, "world.learning": 160}
DEFAULT_TEXT_LIMIT = 80
QUOTE_LIMIT        = 120

# 页面的小节和字数上限。
PERSON_SECTIONS = ("stable", "work", "recent", "between_us", "errands", "avoid")
GROUP_SECTIONS  = ("about", "work", "topics", "jokes", "recent")
SELF_SECTIONS   = ("doing", "interests", "stories")
PAGE_LIMITS     = {"person": 900, "group": 1100, "self": 800}
# 各种页面的小节按重要程度排：取用时排在前面的先占预算，页面超出字数上限时从排在后面的删起。
PRIORITY = {
    "person": ("avoid", "errands", "stable", "work", "between_us", "recent"),
    "group" : ("about", "work", "jokes", "topics", "recent"),
    "self"  : SELF_SECTIONS,
}
# 自我页“最近在做的”只放这么多天以内说的事。
DOING_DAYS = 3
# 没办完的办事任务只在提出后的这么多天里写在页面上；过后只留办事记录。
OPEN_TASK_DAYS = 7
SECTION_TITLES = {
    "stable"    : "稳定的事",
    "work"      : "在做的事",
    "recent"    : "最近在忙",
    "between_us": "和你之间",
    "errands"   : "办事",
    "avoid"     : "别主动提",
    "about"     : "这个群",
    "topics"    : "常聊的",
    "jokes"     : "群里的梗",
    "doing"     : "最近在做的",
    "interests" : "这阵子的兴趣",
    "stories"   : "讲过的往事",
}


def actor_id(scope: str, value: Any) -> int | str:
    """按事件所在通道还原参与者，缺失和无效身份使用既有空值 0。"""
    if value is None or value == "" or value == 0:
        return 0
    try:
        if scope == GLOBAL:
            return scoped_owner(*parse_owner_id(value))
        channel, kind, target = parse_scope(scope)
        if kind == "private":
            return scoped_owner(channel, target)
        return scoped_owner(channel, peer_text(value))
    except (TypeError, ValueError):
        return 0


def supported(
    note_ids: Sequence[str], notes: Mapping[str, Note], now: float, section: str = ""
) -> bool:
    """逐条检查页面引用的依据与当前小节的时效。"""

    for key in note_ids:
        note = notes.get(key)
        if note is None or not note.is_active(now):
            return False
        if note.kind == "work.task" and (
            note.data["status"] not in ("unfinished", "blocked", "needs_user")
            or section not in ("", "between_us")
            or now - note.said_at() > OPEN_TASK_DAYS * DAY
        ):
            return False
        if 0 < note.ends_at() <= now:
            return False
        if section == "avoid" and note.usage != "avoid":
            return False
        if section == "doing" and now - note.said_at() > DOING_DAYS * DAY:
            return False
    return bool(note_ids)


def text_limit(kind: str) -> int:
    return TEXT_LIMITS.get(kind, DEFAULT_TEXT_LIMIT)


def new_note_id(seed: str = "") -> str:
    """稳定 ID（办事记录和外部条目按来源键生成，重复提交得到同一个 ID）或随机 ID。"""

    if seed:
        return "n" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:9]
    return "n" + uuid.uuid4().hex[:9]


def page_kind(subject: str) -> str:
    return subject.partition(":")[0]


# ───────────────────────────── 事件 ─────────────────────────────


@dataclass(frozen=True, slots=True)
class Event:
    seq   : int
    ts    : float
    scope : str
    kind  : str
    actor : dict[str, Any]
    origin: str
    text  : str
    refs  : dict[str, Any] = field(default_factory=dict)
    key   : str = ""

    @property
    def user_id(self) -> int | str:
        person: int | str = self.actor.get("person_id", 0)
        return person

    @property
    def role(self) -> str:
        role: str = self.actor["role"]
        return role

    @property
    def name(self) -> str:
        name: str = self.actor.get("name", "")
        return name

    @property
    def speaker_text(self) -> str:
        """能归给说话人的原文。办事经过还包含工具输出和助手回复，只取发起人原话。"""

        if self.kind == "task":
            return str(self.refs.get("request") or "")
        return self.text

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


# ───────────────────────────── 笔记 ─────────────────────────────


@dataclass(frozen=True, slots=True)
class Note:
    id     : str
    kind   : str
    scope  : str
    subject: str
    text   : str
    data   : dict[str, Any] = field(default_factory=dict)
    # user、self、web、tool、derived
    origin: str = "user"
    # stated、reported、verified、hypothesis
    confidence : str                        = "stated"
    usage      : str                        = "normal"
    sources    : tuple[dict[str, Any], ...] = ()
    quote      : str                        = ""
    created_at : float                      = 0.0
    observed_at: float                      = 0.0
    expires_at : float                      = 0.0
    # active、superseded、done、dropped、retracted
    status      : str   = "active"
    supersedes  : str   = ""
    last_used_at: float = 0.0
    use_count   : int   = 0
    verified_at : float = 0.0

    def is_active(self, now: float) -> bool:
        return self.status == "active" and (not self.expires_at or self.expires_at > now)

    def ends_at(self) -> float:
        """这件事写着的日子结束的时刻（行程、活动、截止日期、约好的时间）；没有时为 0。"""

        ends_at: float = self.data.get("ends_at", 0.0)
        return ends_at

    def said_at(self) -> float:
        """这件事是什么时候说的（夜间整理写下的笔记，写入时间晚于原话）。"""

        return self.observed_at or self.created_at

    def source_origins(self) -> set[str]:
        """这条笔记的来源链上出现过的来源种类（含它自己）。"""

        return {self.origin, *(source["origin"] for source in self.sources if source.get("origin"))}

    def with_changes(self, **changes: Any) -> Note:
        return replace(self, **changes)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Note:
        return cls(
            id           = raw["id"],
            kind         = raw["kind"],
            scope        = raw["scope"],
            subject      = raw["subject"],
            text         = raw["text"],
            data         = raw["data"],
            origin       = raw["origin"],
            confidence   = raw["confidence"],
            usage        = raw["usage"],
            sources      = tuple(raw["sources"]),
            quote        = raw["quote"],
            created_at   = raw["created_at"],
            observed_at  = raw["observed_at"],
            expires_at   = raw["expires_at"],
            status       = raw["status"],
            supersedes   = raw["supersedes"],
            last_used_at = raw["last_used_at"],
            use_count    = raw["use_count"],
            verified_at  = raw["verified_at"],
        )


# ───────────────────────────── 页面 ─────────────────────────────


@dataclass(frozen=True, slots=True)
class PageLine:
    text    : str
    note_ids: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        return {"text": self.text, "note_ids": list(self.note_ids)}

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> PageLine:
        return cls(raw["text"], tuple(raw["note_ids"]))


@dataclass(frozen=True, slots=True)
class Page:
    subject       : str
    scope         : str
    names         : tuple[str, ...] = ()
    brief         : str             = ""
    brief_note_ids: tuple[str, ...] = ()
    sections      : dict[str, tuple[PageLine, ...]] = field(default_factory=dict)
    version       : int   = 0
    updated_at    : float = 0.0
    prompt_version: int   = 0

    def lines(self) -> list[tuple[str, int, PageLine]]:
        return [
            (section, index, line)
            for section, items in self.sections.items()
            for index, line in enumerate(items)
        ]

    def char_count(self) -> int:
        return len(self.brief) + sum(len(line.text) for _, _, line in self.lines())

    def note_ids(self) -> set[str]:
        found = set(self.brief_note_ids)
        for _, _, line in self.lines():
            found.update(line.note_ids)
        return found

    def without_notes(self, note_ids: Collection[str]) -> Page | None:
        """去掉引用了这些笔记的行和简介（它们是照这些笔记写的）；一点不剩时返回 ``None``。"""

        gone = set(note_ids)
        if gone.isdisjoint(self.note_ids()):
            return self
        sections = {
            name: tuple(line for line in items if gone.isdisjoint(line.note_ids))
            for name, items in self.sections.items()
        }
        keep_brief = bool(self.brief) and gone.isdisjoint(self.brief_note_ids)
        if not any(sections.values()) and not keep_brief:
            return None
        return replace(
            self,
            sections       = sections,
            brief          = self.brief if keep_brief else "",
            brief_note_ids = self.brief_note_ids if keep_brief else (),
            prompt_version = 0,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "subject"       : self.subject,
            "scope"         : self.scope,
            "names"         : list(self.names),
            "brief"         : self.brief,
            "brief_note_ids": list(self.brief_note_ids),
            "sections"      : {
                name: [line.to_json() for line in items] for name, items in self.sections.items()
            },
            "version"       : self.version,
            "updated_at"    : self.updated_at,
            "prompt_version": self.prompt_version,
        }

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Page:
        return cls(
            subject        = raw["subject"],
            scope          = raw["scope"],
            names          = tuple(raw["names"]),
            brief          = raw["brief"],
            brief_note_ids = tuple(raw["brief_note_ids"]),
            sections       = {
                name: tuple(PageLine.from_json(line) for line in lines)
                for name, lines in raw["sections"].items()
            },
            version        = raw["version"],
            updated_at     = raw["updated_at"],
            prompt_version = raw["prompt_version"],
        )
