"""整理第二步：把一个对象的有效笔记并成页面。

模型拿到现有页面和这个对象的全部有效笔记，写出完整的新页面，每行引用笔记 ID。这里核对：引用的
笔记存在、属于这个对象、在页面所在范围可见；小节合法。校验不过时保留旧页面。

模型写的页面超出字数上限时由 ``fit_page`` 删行到放得下：从不重要的小节删起，同一小节里先删依据
最久没被说起的。

没有模型预算或调用失败时，新笔记按确定性规则追加到“最近”小节，等下一次成功重写时再合并，
新内容不依赖整理成功也能被取用；页面写满时不再追加，已经整理好的行不让位给没整理的笔记。
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from core.sdk.ai import first_json_object

from ..model import (
    DAY,
    DOING_DAYS,
    GLOBAL,
    GROUP_SECTIONS,
    PAGE_LIMITS,
    PERSON_SECTIONS,
    PRIORITY,
    SECTION_TITLES,
    SELF_KINDS,
    SELF_SECTIONS,
    Note,
    Page,
    PageLine,
    page_kind,
    supported,
)
from ..scopes import SELF_SUBJECT, note_visible
from ..text import clip, listing, mapping, squash
from .common import KEEP_SCOPE, PROMPT_VERSION, SPECIFIC_DATES

PAGE_NOTE_KINDS = {
    "person": frozenset({"person.fact", "person.pref", "person.work", "work.task"}),
    "group" : frozenset({"group.fact", "group.work"}),
    "self"  : frozenset({*SELF_KINDS, "episode", "self.diary", "world.learning"}),
}
SECTIONS         = {"person": PERSON_SECTIONS, "group": GROUP_SECTIONS, "self": SELF_SECTIONS}
FALLBACK_SECTION = {"person": "recent", "group": "recent", "self": "doing"}
# 每种页面的每个小节是做什么用的：写进提示词，让模型知道一行该放哪儿。
SECTION_USES = {
    "person": {
        "stable": "这个人比较长久的情况：身份、学校专业或工作、住在哪、家里的猫狗、爱好",
        "work": (
            "他手头在做的事：研究方向、在做的项目和做到了哪一步、常用的服务器和工具、一起做的人、"
            "要投的期刊和会议；下次帮他做事、聊到这些时你接得上，不用他再讲一遍"
        ),
        "recent"    : "他这阵子在忙的、有时间点的事",
        "between_us": "你们之间的约定、梗（叫法照他的原话写在引号里）、尚未办完的任务（work.task 只写在这一节），以及他对你说话方式的要求",
        "errands"   : "本人明确的长期习惯、纠正和注意事项。同类合成一行，保留适用条件，只写当前仍适用的说法",
        "avoid"     : "他本人明确要求避免主动提起的事",
    },
    "group": {
        "about" : "这个群是什么样的群、谁在里面",
        "work"  : "这个群大家一起在做的事和做到了哪一步",
        "topics": "大家常聊的话题",
        "jokes" : "群里的梗和约定；梗里的叫法、口头禅照群里的原话写在引号里，换个说法就接不上了",
        "recent": "群里最近几天的事",
    },
    "self": {
        "doing"    : f"最近{DOING_DAYS}天有进展的事",
        "interests": "你这阵子的兴趣、在网上常看的东西",
        "stories"  : "你讲过的自己以前的事",
    },
}
_MAX_INPUT_NOTES = 80
_SELF_DAYS       = 21

_PURPOSE = {
    "person": (
        "这一页是你对这个人的了解，每次和他说话前都会看一眼，所以要短。同一件事只留一行，"
        "说法变了就用新的，拿不准的写明拿不准。单次操作、插件规则和回执留在办事记录里。"
    ),
    "group": (
        "这一页是你对这个群的了解，每次在群里说话前都会看一眼，所以要短：这个群是什么样的、大家一起在做的事、"
        "大家常聊什么、群里的梗和约定、最近几天的事。同一件事只留一行；过时的事删掉。"
    ),
    "self": (
        "这一页是你对自己这阵子的了解，每次说话前都会看一眼，让你说的话前后一致，所以要短：最近在做什么、"
        "这阵子的兴趣、你讲过的自己以前的事（讲过就是你的经历，再被问到还是这个版本）。同一件事只留一行；"
        "已经过去的近况删掉。"
    ),
}

SYSTEM = """你是{bot}。{purpose}

下面给你现有的页面和全部相关笔记（每条有 id）。写出完整的新页面：每一行用你自己的话写，必须在 notes 里列出它依据的笔记 id；没有笔记依据的内容不要写。整页（简介加所有行）不超过 {limit} 字。
{specific_dates}（笔记的 date 是说这话的那天）。写着日子的事过了日子且没有后续进展就从近况移除。
笔记里的{keep_scope}

小节：
{sections}

只输出一个 JSON 对象：
{{"names":["这个人常用的称呼"],"brief":"一句话简介","brief_notes":["n..."],"sections":{{{example}}}}}"""


def subject_notes(
    notes: Mapping[str, Note],
    page_scope: str,
    subject: str,
    now: float,
    cited: Collection[str] = (),
) -> list[Note]:
    kind    = page_kind(subject)
    allowed = PAGE_NOTE_KINDS.get(kind, frozenset())
    found   = [
        note
        for note in notes.values()
        if note.subject == subject
        and note.kind in allowed
        and supported((note.id,), notes, now)
        and note_visible(note, page_scope)
        and (note.scope == page_scope or kind == "self")
    ]
    if kind == "self":
        # 自我页只看近三周说的经历和近况；讲过的往事一直算。
        found = [
            note
            for note in found
            if note.kind == "self.story" or now - note.said_at() < _SELF_DAYS * DAY
        ]
    found.sort(key=lambda note: (note.id in cited, note.observed_at), reverse=True)
    return sorted(found[:_MAX_INPUT_NOTES], key=lambda note: note.observed_at)


def _note_row(note: Note, zone: ZoneInfo) -> dict[str, Any]:
    row: dict[str, Any] = {
        "id"  : note.id,
        "kind": note.kind,
        "text": note.text,
        "date": datetime.fromtimestamp(note.said_at(), zone).strftime("%Y-%m-%d"),
    }
    if note.kind == "work.task":
        row["status"] = note.data["status"]
    if note.usage != "normal":
        row["usage"] = note.usage
    if note.confidence in ("hypothesis", "reported"):
        row["confidence"] = note.confidence
    if note.kind in ("episode", "world.learning", "self.diary"):
        row["from"] = "你上网的经历" if note.kind != "self.diary" else "你的日记"
    ends = note.ends_at()
    if ends:
        row["until"] = datetime.fromtimestamp(ends - 1, zone).strftime("%Y-%m-%d")
    return row


def _page_rows(page: Page | None) -> dict[str, Any]:
    if page is None:
        return {}
    return {
        "names"   : list(page.names),
        "brief"   : page.brief,
        "sections": {
            name: [{"text": line.text, "notes": list(line.note_ids)} for line in items]
            for name, items in page.sections.items()
        },
    }


def build_messages(
    *,
    bot_name: str,
    subject: str,
    page: Page | None,
    notes: Sequence[Note],
    zone: ZoneInfo,
    names: Sequence[str],
    today: str,
) -> list[dict[str, str]]:
    kind     = page_kind(subject)
    sections = SECTIONS[kind]
    system   = SYSTEM.format(
        bot            = bot_name,
        purpose        = _PURPOSE[kind],
        limit          = PAGE_LIMITS[kind],
        specific_dates = SPECIFIC_DATES,
        keep_scope     = KEEP_SCOPE,
        sections       = "\n".join(
            f"- {name}（{SECTION_TITLES[name]}）：{SECTION_USES[kind][name]}" for name in sections
        ),
        example=",".join(f'"{name}":[{{"text":"...","notes":["n..."]}}]' for name in sections[:2]),
    )
    who   = {"person": "这个人", "group": "这个群", "self": "你自己"}[kind]
    parts = [
        f"今天是 {today}",
        f"对象：{who}" + (f"（别人这样叫：{'、'.join(names)}）" if names else ""),
        "现有页面：" + json.dumps(_page_rows(page), ensure_ascii=False),
        "笔记：" + json.dumps([_note_row(note, zone) for note in notes], ensure_ascii=False),
    ]
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n\n".join(parts)}]


def fit_page(page: Page, notes: Mapping[str, Note]) -> Page:
    """页面超出字数上限时删行到放得下：按 ``PRIORITY`` 从排在后面的小节删起，同一小节里先删依据
    最久没被说起的。简介不动。"""

    kind   = page_kind(page.subject)
    excess = page.char_count() - PAGE_LIMITS[kind]
    if excess <= 0:
        return page
    sections = {name: list(items) for name, items in page.sections.items()}
    for name in reversed(PRIORITY[kind]):
        oldest_first = sorted(
            sections[name],
            key=lambda line: max(notes[note_id].observed_at for note_id in line.note_ids),
        )
        for line in oldest_first:
            if excess <= 0:
                break
            sections[name].remove(line)
            excess -= len(line.text)
    return replace(page, sections={name: tuple(items) for name, items in sections.items()})


def parse_page(
    raw: str, *, subject: str, scope: str, notes: Sequence[Note], old: Page | None, now: float
) -> tuple[Page | None, str]:
    """校验模型写的页面；不合格时返回（None, 原因），调用方保留旧页面。"""

    data = first_json_object(raw) or {}
    if not data:
        return None, "not_json"
    kind    = page_kind(subject)
    allowed = {note.id: note for note in notes}

    def cited(value: Any) -> tuple[str, ...] | None:
        ids = [str(item) for item in value] if isinstance(value, list) else []
        if not ids or any(note_id not in allowed for note_id in ids):
            return None
        return tuple(dict.fromkeys(ids))

    sections_raw                              = mapping(data.get("sections"))
    sections: dict[str, tuple[PageLine, ...]] = {}
    for name in SECTIONS[kind]:
        items = listing(sections_raw.get(name))
        lines = []
        for item in items:
            if not isinstance(item, dict):
                continue
            text = squash(item.get("text"))
            ids  = cited(item.get("notes"))
            if not text or ids is None:
                # 没有出处的行整页作废，不部分写入。
                return None, "uncited_line"
            if not supported(ids, allowed, now, name):
                return None, "unsupported_line"
            lines.append(PageLine(text=clip(text, 120), note_ids=ids))
        sections[name] = tuple(lines)
    unknown = set(sections_raw) - set(SECTIONS[kind])
    if unknown:
        return None, "unknown_section"
    brief     = squash(data.get("brief"))[:120]
    brief_ids = cited(data.get("brief_notes")) if brief else ()
    if brief and (not brief_ids or not supported(brief_ids, allowed, now, "brief")):
        return None, "uncited_brief"
    if kind == "self" and not brief:
        return None, "empty_brief"
    names = listing(data.get("names"))
    page  = fit_page(
        Page(
            subject        = subject,
            scope          = scope,
            names          = tuple(clip(name, 24) for name in names if str(name).strip())[:6],
            brief          = brief,
            brief_note_ids = brief_ids or (),
            sections       = sections,
            version        = (old.version if old else 0) + 1,
            updated_at     = now,
            prompt_version = PROMPT_VERSION,
        ),
        allowed,
    )
    if not page.lines() and not page.brief:
        return None, "empty"
    return page, ""


def append_fallback(
    page: Page | None, subject: str, scope: str, fresh: Sequence[Note], now: float
) -> Page | None:
    """按小节和剩余字数追加独立笔记，留待下次整理合并。"""

    if not fresh:
        return page
    kind = page_kind(subject)
    base = page or Page(subject=subject, scope=scope)
    cited    = {key for _, _, row in base.lines() for key in row.note_ids}
    sections = dict(base.sections)
    size     = base.char_count()
    for note in fresh:
        section = FALLBACK_SECTION[kind]
        if note.kind == "work.task":
            section = "between_us"
        elif kind == "person" and note.usage == "avoid":
            section = "avoid"
        elif note.kind == "self.story":
            section = "stories"
        if note.id in cited or not supported((note.id,), {note.id: note}, now, section):
            continue
        if size + len(note.text) > PAGE_LIMITS[kind]:
            continue
        sections[section] = (*sections.get(section, ()), PageLine(note.text, (note.id,)))
        size += len(note.text)
        cited.add(note.id)
    return replace(base, sections=sections, prompt_version=0) if sections != base.sections else page


def drop_dead_lines(page: Page, notes: Mapping[str, Note], now: float) -> Page | None:
    """每行的全部依据都要有效。去掉缺少依据的行和简介，整页空了返回 ``None``。"""

    sections = {
        name: tuple(line for line in items if supported(line.note_ids, notes, now, name))
        for name, items in page.sections.items()
    }
    brief_ok = bool(page.brief) and supported(page.brief_note_ids, notes, now, "brief")
    clean    = replace(
        page,
        sections       = sections,
        brief          = page.brief if brief_ok else "",
        brief_note_ids = page.brief_note_ids if brief_ok else (),
    )
    if clean != page:
        # 混写的句子整体去掉，仅按仍有效的笔记原文补回独立条目。
        old_rows  = {key for _, _, row in page.lines() for key in row.note_ids}
        kept_rows = {key for _, _, row in clean.lines() for key in row.note_ids}
        uncited   = (old_rows - kept_rows) | (set(page.brief_note_ids) - clean.note_ids())
        survivors = [
            notes[key]
            for key in sorted(uncited)
            if key in notes
            and notes[key].subject == page.subject
            and notes[key].kind in PAGE_NOTE_KINDS[page_kind(page.subject)]
            and note_visible(notes[key], page.scope)
        ]
        clean = replace(clean, prompt_version=0)
        clean = append_fallback(clean, page.subject, page.scope, survivors, now) or clean
    return clean if clean.brief or any(clean.sections.values()) else None


def pending_subjects(
    notes: Mapping[str, Note], pages: Mapping[str, Page], scope: str, now: float
) -> list[tuple[str, int]]:
    """要重写页面的对象，按待写笔记数从多到少：有新笔记还没写进页面，或者页面上的事写着的日子
    在上次重写之后过去了（要改成过去的事或删掉）。"""

    counts: dict[str, int] = {}
    cited                  = {subject: page.note_ids() for subject, page in pages.items()}
    changed                = {
        subject for subject, page in pages.items() if drop_dead_lines(page, notes, now) != page
    }
    for note in notes.values():
        if note.scope != scope or not supported((note.id,), notes, now):
            continue
        kind = page_kind(note.subject)
        if kind not in ("person", "group") or note.kind not in PAGE_NOTE_KINDS[kind]:
            continue
        page = pages.get(note.subject)
        if page and page.prompt_version >= PROMPT_VERSION and note.subject not in changed:
            if note.id in cited[note.subject] or note.created_at <= page.updated_at:
                continue
        counts[note.subject] = counts.get(note.subject, 0) + 1
    return sorted(counts.items(), key=lambda item: -item[1])


def self_pending(notes: Mapping[str, Note], page: Page | None, now: float) -> int:
    eligible = subject_notes(notes, GLOBAL, SELF_SUBJECT, now)
    if (
        page is None
        or not page.brief
        or page.prompt_version < PROMPT_VERSION
        or drop_dead_lines(page, notes, now) != page
    ):
        return len(eligible)
    return sum(note.created_at > page.updated_at for note in eligible)
