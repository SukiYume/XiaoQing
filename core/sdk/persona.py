"""读取人设卡，按用途取出人设文字和作息时段。

人设只写在人设卡（默认文件是 ``core/persona.md``）里。标题末尾的〔…〕标记
决定一节交给谁：不带标记的是人物事实，聊天、办事和生活插件都用；
〔聊天〕只给聊天回复，〔办事〕只给 agent，
〔心境〕下的每一条是一种随机心境，〔作息〕下的每一条是一个作息时段。

每条作息写成“日子 时段 在做什么（忙/睡/闲）”，例如 ``周一至周五 08:00-11:50 上课（忙）``。
前面的条目优先；跨午夜的时段写在开始那天。
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from core.sdk.plugin_base import resolve_bot_name
from core.shared.constants import BUNDLED_PERSONA_FILE

SCOPE_CHAT    = "聊天"
SCOPE_AGENT   = "办事"
SCOPE_MOODS   = "心境"
SCOPE_ROUTINE = "作息"
_SCOPES       = frozenset({SCOPE_CHAT, SCOPE_AGENT, SCOPE_MOODS, SCOPE_ROUTINE})
# 这些小节按条目取用，不作为正文交给模型。
_LIST_SCOPES = frozenset({SCOPE_MOODS, SCOPE_ROUTINE})

_HEADING_RE = re.compile(r"^##\s+(.+?)\s*$")
_TAG_RE     = re.compile(r"〔([^〕]*)〕")
_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_BULLET_RE  = re.compile(r"^\s*[-*]\s+(.+?)\s*$")
_NAME_SLOT  = "{{name}}"

Availability = Literal["free", "busy", "asleep"]

_WEEKDAY_CHARS = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
_DAY_ALIASES   = {
    "每天" : frozenset(range(7)),
    "天天" : frozenset(range(7)),
    "工作日": frozenset(range(5)),
    "周末" : frozenset({5, 6}),
}
_AVAILABILITY: dict[str, Availability] = {"忙": "busy", "睡": "asleep", "闲": "free"}
_LINE_RE                               = re.compile(
    r"^(?P<days>\S+)\s+(?P<start>\d{1,2}:\d{2})\s*[-~～–—至到]\s*(?P<end>\d{1,2}:\d{2})\s+"
    r"(?P<activity>.+?)\s*(?:[（(](?P<tag>[忙睡闲])[)）])?\s*$"
)
_RANGE_RE = re.compile(
    r"^(?:周|星期)?([一二三四五六日天])(?:至|到|-|~|～)(?:周|星期)?([一二三四五六日天])$"
)
_LIST_RE = re.compile(
    r"^(?:周|星期)?[一二三四五六日天](?:[、,，/](?:周|星期)?[一二三四五六日天])*$"
)


# ──────────────────── 作息 ────────────────────


@dataclass(frozen=True, slots=True)
class RoutineSlot:
    """一个作息时段，``start`` 和 ``end`` 是当天的第几分钟。"""

    days        : frozenset[int]
    start       : int
    end         : int
    activity    : str
    availability: Availability

    def covers(self, moment: datetime) -> bool:
        minute = moment.hour * 60 + moment.minute
        today  = moment.weekday()
        if self.start < self.end:
            return today in self.days and self.start <= minute < self.end
        return (today in self.days and minute >= self.start) or (
            (today - 1) % 7 in self.days and minute < self.end
        )


def _parse_days(spec: str) -> frozenset[int]:
    if spec in _DAY_ALIASES:
        return _DAY_ALIASES[spec]
    if match := _RANGE_RE.match(spec):
        first, last = _WEEKDAY_CHARS[match.group(1)], _WEEKDAY_CHARS[match.group(2)]
        span = (last - first) % 7
        return frozenset((first + offset) % 7 for offset in range(span + 1))
    if _LIST_RE.match(spec):
        return frozenset(_WEEKDAY_CHARS[char] for char in spec if char in _WEEKDAY_CHARS)
    raise ValueError(f"作息条目的日子看不懂：{spec}")


def parse_clock(value: str) -> int:
    """``HH:MM`` 转成当天的第几分钟（``24:00`` 算一天的末尾）。"""

    hours, minutes = (int(part) for part in value.split(":"))
    if hours > 24 or minutes > 59 or (hours == 24 and minutes):
        raise ValueError(f"作息条目的时间不对：{value}")
    return hours * 60 + minutes


def _parse_slot(line: str) -> RoutineSlot:
    match = _LINE_RE.match(line.strip())
    if match is None:
        raise ValueError(f"作息条目要写成“日子 开始-结束 在做什么（忙/睡/闲）”：{line}")
    start, end = parse_clock(match.group("start")), parse_clock(match.group("end"))
    if start == end:
        raise ValueError(f"作息条目的开始和结束不能相同：{line}")
    return RoutineSlot(
        days         = _parse_days(match.group("days")),
        start        = start,
        end          = end % (24 * 60),
        activity     = match.group("activity").strip(),
        availability = _AVAILABILITY.get(match.group("tag") or "", "free"),
    )


# ──────────────────── 人设卡 ────────────────────


@dataclass(frozen=True, slots=True)
class PersonaSection:
    title : str
    scopes: frozenset[str]
    body  : str


@dataclass(frozen=True, slots=True)
class PersonaCard:
    """解析好的人设卡；按用途取文字时把 ``{{name}}`` 换成当前名字。"""

    sections: tuple[PersonaSection, ...]
    moods   : tuple[str, ...]
    routine : tuple[str, ...]
    slots   : tuple[RoutineSlot, ...]

    @classmethod
    def parse(cls, text: str) -> PersonaCard:
        sections: list[PersonaSection] = []
        title, scopes, lines = "", frozenset[str](), list[str]()

        def flush() -> None:
            body = "\n".join(lines).strip()
            if body:
                sections.append(PersonaSection(title, scopes, body))

        def bullets(scope: str) -> tuple[str, ...]:
            return tuple(
                match.group(1)
                for section in sections
                if scope in section.scopes
                for match in map(_BULLET_RE.match, section.body.splitlines())
                if match
            )

        for line in _COMMENT_RE.sub("", text).splitlines():
            heading = _HEADING_RE.match(line)
            if heading is None:
                lines.append(line)
                continue
            flush()
            raw     = heading.group(1)
            scopes  = frozenset(tag.strip() for tag in _TAG_RE.findall(raw))
            title   = _TAG_RE.sub("", raw).strip()
            lines   = []
            unknown = scopes - _SCOPES
            if unknown:
                raise ValueError(
                    f"人设卡「{title}」的标记不认识：{'、'.join(sorted(unknown))}；"
                    f"可用的有 {'、'.join(sorted(_SCOPES))}"
                )
        flush()
        if not sections:
            raise ValueError("人设卡是空的")
        routine = bullets(SCOPE_ROUTINE)
        return cls(tuple(sections), bullets(SCOPE_MOODS), routine, tuple(map(_parse_slot, routine)))

    @classmethod
    def load(cls, path: Path) -> PersonaCard:
        return cls.parse(path.read_text(encoding="utf-8"))

    @classmethod
    def configured(cls, config: Mapping[str, Any]) -> PersonaCard:
        """部署配置 ``persona_file`` 指定的人设卡，没写时用自带的。"""

        return cls.load(Path(config.get("persona_file") or BUNDLED_PERSONA_FILE))

    def facts(self, bot_name: object) -> str:
        """人物事实：名字加上不带标记的各节。"""

        name = resolve_bot_name(bot_name)
        body = self._render(lambda section: not section.scopes, name)
        return f"你的名字是{name}。\n\n{body}".strip()

    def scoped(self, scope: str, bot_name: object) -> str:
        """带某个标记的各节，比如聊天时的说话方式和示例。"""

        return self._render(lambda section: scope in section.scopes, resolve_bot_name(bot_name))

    def for_agent(self, bot_name: object) -> str:
        """agent 帮忙办事时用的人设：人物事实加上〔办事〕各节。"""

        parts = (self.facts(bot_name), self.scoped(SCOPE_AGENT, bot_name))
        return "\n\n".join(part for part in parts if part)

    def slot_at(self, moment: datetime) -> RoutineSlot | None:
        """此刻命中的第一条作息；自由时间和没写作息时为 None。"""

        return next((slot for slot in self.slots if slot.covers(moment)), None)

    def _render(self, wanted: Callable[[PersonaSection], bool], name: str) -> str:
        blocks: list[str] = []
        for section in self.sections:
            if section.scopes & _LIST_SCOPES or not wanted(section):
                continue
            if not section.title:
                blocks.append(section.body)
                continue
            title = section.title.rstrip()
            label = title if ("：" in title or ":" in title) else f"{title}："
            blocks.append(f"{label}\n{section.body}")
        return "\n\n".join(blocks).replace(_NAME_SLOT, name)
