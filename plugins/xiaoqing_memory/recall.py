"""``memory.recall``：取这一轮的常驻块。纯内存读取，不调模型，也不改任何记录。

- ``reply``：聊天回复。她自己的页面和近况、说话人的页面（含“在做的事”）和他说过、日子还没到的事、
  群页、与这句话字面相关的旧事、可以顺口接的到期的事（对方提过的话头，私聊里还有她答应对方、说好时间
  到了的事）；群聊里另给这段对话里另外几个人的简短页面（调用方在 ``others`` 里给出被提到的和刚说过话
  的人，按主账号标识找页面），以及这两三天的话题词（只有词，chat 转交 xiaoqing_life 当上网的方向）。
  自我页另按行给出（``self_lines``），每行带上它引用的网上生活条目的键：xiaoqing_life 这一轮已经
  把其中某一条的细节交给了聊天，聊天这一轮就不放这一行（只引用网上生活的行；一句话简介总是保留）。
- 页面没引用的笔记，只有页面上次重写之后才记下的才列为“刚记下”；重写时就有的是写页面时判断
  重复或不值得写的。时间一律按原话说出的时间（``observed_at``），迁移和夜间整理晚写入的不算新。
- ``task``：agent 开新办事会话。发起人的页面里办事偏好、在做的事、稳定的事和别主动提的事，他说过、
  日子还没到的事，以及在这里答应过他的事；群里办事时还有这个群大家一起在做的事（群页上只依据
  ``group.work`` 写的行；和别的事写在同一行的 ``group.work`` 笔记只给原文；以及之后刚记下的）。两种
  页面都不带简介；来源链里有网页文字的内容一律不给。
- ``proactive``：主动开口。她的近况和自我页、群页（群聊时带上这个群常聊的话题词），给了说话人时
  还有这个人的页面、日子还没到的事和到期的事。
- ``self``：只要她自己的近况，交给 agent 的当轮材料用。

结果里的 ``note_ids`` 是各块实际用到的笔记：调用方在带着这些内容的话真的发出去之后，用
``memory.record`` 的 ``use`` 操作给它们记一次使用；草稿没发出去就不记。

每块有字数预算，按顺序整行取舍：说话人一块先是简介和日子还没到的事，再按小节的重要程度
（``model.PRIORITY``，聊天和办事同一个顺序）排页面上的行，刚记下的按说的时间从新到旧排在最后，其中
他要求别主动提的和页面上别主动提的行排在一起；群页和相关旧事按与这句话的字面重合排，说话人自己
没写进页面的笔记也在相关旧事里找。她最近几条回复里说过的内容不再给（稳定的事、别主动提的和日子
还没到的事照给）。
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

from core.sdk.address import is_group_scope, is_private_scope

from . import topics as topics_mod
from .config import MemoryConfig
from .consolidate.pages import drop_dead_lines
from .model import DAY, GLOBAL, PRIORITY, SELF_KINDS, Note, Page, actor_id, supported
from .render import ago, brief_text, day_text, echoed, note_line, page_lines, speaker
from .scopes import (
    AGENT,
    SELF_SUBJECT,
    event_visible,
    group_subject,
    note_visible,
    person_subject,
    scope_user,
    visible_page,
    web_free,
)
from .store import MemoryStore
from .text import SAME_THING, clamped, clip, overlap, similarity, tokens

REVIEW_WINDOW_SECONDS = 48 * 3600.0
MAX_SURFACES          = 3
_MAX_SELF_ENTRIES     = 12
_MAX_HISTORY          = 20
_MIN_HIT_OVERLAP      = 2
_EVENT_HIT_DAYS       = 30
_RECENT_WINDOW        = 30
_MAX_OTHERS           = 3
_KIND_SHORT           = {kind: kind.split(".", 1)[1] for kind in SELF_KINDS}


@dataclass
class _Request:
    purpose     : str
    scope       : str
    speaker_id  : int | str
    speaker_name: str
    others      : list[tuple[int | str, str]]
    text        : str
    recent      : list[str]
    bot_recent  : list[str]
    past_days   : float
    followup    : float
    self_limit  : int


@dataclass
class _Picked:
    lines: list[str] = field(default_factory=list)
    notes: list[Note] = field(default_factory=list)
    refs : list[str] = field(default_factory=list)
    rows : list[dict[str, Any]] = field(default_factory=list)


_SELF_HEADER = "你这阵子的样子（你自己的事，整理自你之前说过和做过的）："


def life_keys(notes: Iterable[Note]) -> tuple[list[str], bool]:
    """（引用的网上生活条目在 xiaoqing_life 里的键, 是不是只引用了网上生活条目）。"""

    keys: list[str] = []
    only            = True
    for note in notes:
        source = note.sources[0] if note.sources else {}
        if source.get("type") == "external" and source.get("key"):
            keys.append(str(source["key"]))
        else:
            only = False
        if note.kind == "self.diary":
            keys.extend(str(key) for key in note.data.get("episodes", ()))
    return list(dict.fromkeys(keys)), only and bool(keys)


def parse_request(payload: Mapping[str, Any], scope: str) -> _Request:
    speaker    = payload.get("speaker") or {}
    purpose    = payload.get("purpose")
    speaker_id = actor_id(scope, speaker.get("user_id"))
    # 这段对话里的其他人按主账号标识算：同一个人只留最先给的那一次，说话人自己不算。
    others: dict[int | str, str] = {}
    for row in payload.get("others", ()):
        others.setdefault(actor_id(scope, row.get("user_id")), clip(row.get("name"), 32))
    for absent in (0, speaker_id):
        others.pop(absent, None)
    return _Request(
        purpose      = purpose if purpose in ("reply", "task", "proactive", "self") else "reply",
        scope        = scope,
        speaker_id   = speaker_id,
        speaker_name = clip(speaker.get("name"), 32),
        others       = list(others.items()),
        text         = clip(payload.get("text"), 600),
        recent       = [clip(line, 300) for line in payload.get("recent", ())[-_RECENT_WINDOW:]],
        bot_recent   = [clip(line, 300) for line in payload.get("bot_recent", ())[-8:]],
        past_days    = clamped(payload.get("past_days", 0.0), 0.0, 14.0),
        followup     = clamped(payload.get("followup_hours", 36.0), 0.0, 24.0 * 14) * 3600.0,
        self_limit   = int(clamped(payload.get("self_limit", 8), 0, _MAX_SELF_ENTRIES)),
    )


def _group_scopes(store: MemoryStore) -> list[str]:
    return [scope for scope in store.known_scopes() if is_group_scope(scope)]


def visible_notes(store: MemoryStore, scope: str) -> dict[str, Note]:
    """读取方在 ``scope`` 时能看到的全部笔记（含已结束的，用于判断页面行是否还有依据）。"""

    scopes = [scope, GLOBAL]
    if is_private_scope(scope):
        scopes += _group_scopes(store)
    return {
        note_id: note
        for note_id, note in store.notes_for(scopes).items()
        if note_visible(note, scope)
    }


def live_page(page: Page | None, notes: Mapping[str, Note], reader: str, now: float) -> Page | None:
    if page is None:
        return None
    shown = visible_page(page, notes, reader)
    if shown is None:
        return None
    return drop_dead_lines(shown, notes, now)


def person_pages(
    store: MemoryStore, scope: str, user_id: int | str, notes: Mapping[str, Note], now: float
) -> list[Page]:
    subject = person_subject(user_id)
    pages   = [store.page(scope, subject)]
    if is_private_scope(scope):
        pages += [store.page(group, subject) for group in _group_scopes(store)]
    return [page for item in pages if (page := live_page(item, notes, scope, now)) is not None]


def said_elsewhere(source_scope: str, reader_scope: str) -> str:
    """私聊里读到的群里的事：标出是在群里说的，原话里“在群里”这类范围才不会被当成对私聊也一样。"""

    if source_scope != reader_scope and is_group_scope(source_scope):
        return "在群里说的"
    return ""


def unwritten(store: MemoryStore, note: Note) -> bool:
    """页面上次重写之后才记下的笔记。

    重写时就有、却没写进页面的，是写页面时判断重复或不值得写的，不单独列出。
    """

    page = store.page(note.scope, note.subject)
    return page is None or note.created_at > page.updated_at


_PageRow = tuple[str, tuple[str, ...], str]


def _dated_said(note_ids: Sequence[str], notes: Mapping[str, Note]) -> float:
    """一行依据里写着日子的笔记（带日子的事、话头）最晚是什么时候说的；没有时为 0。"""

    return max(
        (
            notes[i].said_at()
            for i in note_ids
            if notes[i].kind == "person.loop" or notes[i].ends_at()
        ),
        default=0.0,
    )


def _pick_page_rows(
    rows: Iterable[_PageRow], notes: Mapping[str, Note], header: str, budget: int
) -> _Picked:
    """按预算整行取舍，随入选的文字登记它真正引用的笔记与页面。"""
    picked    = _Picked()
    remaining = budget - len(header)
    for text, note_ids, ref in rows:
        if len(text) + 1 > remaining or text in picked.lines:
            continue
        picked.lines.append(text)
        picked.notes.extend(notes[i] for i in note_ids if i in notes)
        picked.refs.append(ref)
        remaining -= len(text) + 1
    if picked.lines:
        picked.lines.insert(0, header)
    return picked


def _person_block(
    store: MemoryStore,
    cfg: MemoryConfig,
    req: _Request,
    notes: Mapping[str, Note],
    now: float,
    task: bool,
    zone: ZoneInfo,
) -> _Picked:
    if not req.speaker_id or cfg.speaker_budget <= 0:
        return _Picked()
    subject               = person_subject(req.speaker_id)
    pages                 = person_pages(store, req.scope, req.speaker_id, notes, now)
    rows : list[_PageRow] = []
    cited: set[str]       = set()
    # 跨范围阅读的姓名来自可见笔记。任务中的姓名也只取已核过来源的笔记。
    aliases = [
        name for page in pages if not task and page.scope == req.scope for name in page.names
    ]
    for page in pages:
        where = said_elsewhere(page.scope, req.scope)
        ref   = f"page:{page.scope}:{subject}"
        cited.update(page.note_ids())
        if not task and page.brief:
            rows.append(
                (brief_text(page, notes, now, cfg.stale_days), page.brief_note_ids, f"{ref}#brief")
            )
        for section, text, line in page_lines(
            page, notes, now=now, stale_days=cfg.stale_days, order=PRIORITY["person"], where=where
        ):
            if section in ("stable", "avoid") or not echoed(line.text, req.bot_recent):
                rows.append((text, line.note_ids, f"{ref}#{section}"))

    fresh : list[Note] = []
    coming: list[Note] = []
    kinds              = (
        {"person.pref", "person.work"} if task else {"person.fact", "person.pref", "person.work"}
    )
    for note in notes.values():
        if note.subject != subject:
            continue
        aliases.append(note.data.get("name", ""))
        if (
            note.kind in kinds
            and note.id not in cited
            and supported((note.id,), notes, now)
            and unwritten(store, note)
        ):
            fresh.append(note)
        elif note.kind == "person.loop" and note.is_active(now) and note.data["due_at"] > now:
            coming.append(note)
    for note in sorted(fresh, key=Note.said_at, reverse=True):
        # 他要求别主动提的事和页面上别主动提的行排在一起，其余刚记下的排在最后。
        rank = "avoid" if note.usage == "avoid" else "fresh"
        if rank == "avoid" or not echoed(note.text, req.bot_recent):
            text = note_line(note, now, cfg.stale_days, said_elsewhere(note.scope, req.scope))
            rows.append((f"- [刚记下] {text}", (note.id,), f"{note.id}#{rank}"))
    priority = {name: index for index, name in enumerate(("brief", *PRIORITY["person"], "fresh"))}
    rows.sort(key=lambda row: priority[row[2].rsplit("#", 1)[-1]])
    # 他说过、日子还没到的事紧跟简介：页面还没写进去或预算不够时也不漏掉。和写着日子的同一件事（页面上
    # 带日子的行、别处记的话头）以后说的为准：那几行说得更晚，这件就不列；这件说得更晚（改了时间、页面
    # 还没重写），就换掉那几行。不带日子的行、简介和别主动提的行不受影响
    upcoming: list[_PageRow] = []
    for note in sorted(coming, key=Note.said_at, reverse=True):
        same = [
            row
            for row in (*rows, *upcoming)
            if not row[2].endswith(("#brief", "#avoid"))
            and _dated_said(row[1], notes)
            and similarity(note.text, row[0]) >= SAME_THING
        ]
        if any(_dated_said(row[1], notes) >= note.said_at() for row in same):
            continue
        rows  = [row for row in rows if row not in same]
        where = said_elsewhere(note.scope, req.scope)
        text  = (
            f"{day_text(note.data['due_at'], zone)} {note_line(note, now, cfg.stale_days, where)}"
        )
        upcoming.append((f"- [接下来] {text}", (note.id,), f"{note.id}#upcoming"))
    upcoming.sort(key=lambda row: notes[row[1][0]].data["due_at"])
    at          = 1 if rows and rows[0][2].endswith("#brief") else 0
    rows[at:at] = upcoming
    names       = list(
        dict.fromkeys(
            name.strip() for name in aliases if name.strip() and name.strip() != req.speaker_name
        )
    )[:3]
    header = f"你记得的关于{req.speaker_name or '这个人'}的事"
    if names:
        header += f"（同一个人，也叫{'、'.join(names)}）"
    return _pick_page_rows(rows, notes, header + "：", cfg.speaker_budget)


def _group_block(
    store: MemoryStore,
    cfg: MemoryConfig,
    req: _Request,
    notes: Mapping[str, Note],
    now: float,
    task: bool,
) -> _Picked:
    if not is_group_scope(req.scope) or cfg.group_budget <= 0:
        return _Picked()
    header = "你记得的这个群大家一起在做的事：" if task else "这个群（你记得的）："
    kinds = {"group.work"} if task else {"group.fact", "group.work"}
    query = tokens(req.text)
    page = live_page(store.page(req.scope, group_subject(req.scope)), notes, req.scope, now)
    rows   : list[tuple[float, _PageRow]] = []
    singles: dict[str, str] = {}
    cited = page.note_ids() if page else set()
    if page:
        ref = f"page:{req.scope}:group"
        if not task and page.brief:
            rows.append(
                (
                    100.0,
                    (
                        brief_text(page, notes, now, cfg.stale_days),
                        page.brief_note_ids,
                        f"{ref}#brief",
                    ),
                )
            )
        for section, text, line in page_lines(
            page, notes, now=now, stale_days=cfg.stale_days, order=PRIORITY["group"]
        ):
            wanted = [i for i in line.note_ids if notes[i].kind in kinds]
            if len(wanted) != len(line.note_ids):
                # 办事时遇到同时写工作和闲聊的行，只交付工作笔记的原文。
                singles.update(dict.fromkeys(wanted, "- "))
            elif section != "recent" or not echoed(line.text, req.bot_recent):
                score = overlap(query, line.text) + (2.0 if section == "about" else 0.0)
                rows.append((score, (text, line.note_ids, f"{ref}#{section}")))
    for note in notes.values():
        if (
            note.scope == req.scope
            and note.kind in kinds
            and note.id not in cited
            and unwritten(store, note)
        ):
            singles[note.id] = "- [刚记下] "
    for note_id, lead in singles.items():
        note = notes[note_id]
        if note.is_active(now):
            text = lead + note_line(note, now, cfg.stale_days)
            rows.append((overlap(query, note.text) + 0.5, (text, (note.id,), note.id)))
    rows.sort(key=lambda item: -item[0])
    return _pick_page_rows((row for _, row in rows), notes, header, cfg.group_budget)


def _others_block(
    store: MemoryStore, cfg: MemoryConfig, req: _Request, notes: Mapping[str, Note], now: float
) -> _Picked:
    """这段对话里另外几个人在这个群的页面：先每人一句简介，再各人别主动提的事，再各人稳定的事。

    按给的先后取前 ``_MAX_OTHERS`` 个有页面的人。
    """

    if not is_group_scope(req.scope) or cfg.others_budget <= 0:
        return _Picked()
    tiers: dict[str, list[_PageRow]] = {"brief": [], "avoid": [], "stable": []}
    pages                            = [
        (name, page)
        for user_id, name in req.others
        if (
            page := live_page(store.page(req.scope, person_subject(user_id)), notes, req.scope, now)
        )
    ]
    for name, page in pages[:_MAX_OTHERS]:
        who = name or next(iter(page.names), "有人")
        ref = f"page:{req.scope}:{page.subject}"
        if page.brief:
            text = brief_text(page, notes, now, cfg.stale_days)
            tiers["brief"].append((f"- {who}：{text}", page.brief_note_ids, f"{ref}#brief"))
        for section, text, line in page_lines(
            page, notes, now=now, stale_days=cfg.stale_days, order=("avoid", "stable")
        ):
            row = (f"- {who}：{text.removeprefix('- ')}", line.note_ids, f"{ref}#{section}")
            tiers[section].append(row)
    rows   = [row for tier in tiers.values() for row in tier]
    header = "这段对话里另外几个人（你记得的）："
    return _pick_page_rows(rows, notes, header, cfg.others_budget)


def _hits_block(
    store: MemoryStore,
    cfg: MemoryConfig,
    req: _Request,
    notes: Mapping[str, Note],
    now: float,
    shown: set[str],
) -> _Picked:
    """按提及的人名和字面相关性挑选有来源的笔记与未整理事件，只渲染一次。"""
    query = req.text
    if not query or cfg.hits_budget <= 0:
        return _Picked()
    query_tokens = tokens(query)
    subject      = person_subject(req.speaker_id)
    mentioned    = {
        page.subject
        for page in store.pages(req.scope).values()
        if page.subject != subject
        and page.subject.startswith("person:")
        and any(len(name) >= 2 and name in query for name in page.names)
    }
    rows: list[tuple[float, _PageRow]] = []
    for note in notes.values():
        if note.id in shown or not note.is_active(now):
            continue
        if note.kind in SELF_KINDS or note.kind in {
            "person.loop",
            "work.task",
            "episode",
            "self.diary",
            "world.learning",
        }:
            continue
        name  = note.data.get("name", "")
        score = overlap(query_tokens, f"{name} {note.text}")
        if note.subject in mentioned or (len(name) >= 2 and name in query):
            score += 10
        if score >= _MIN_HIT_OVERLAP:
            prefix = f"{name}：" if name and note.kind.startswith("person") else ""
            where  = said_elsewhere(note.scope, req.scope)
            line   = f"- {prefix}{note_line(note, now, cfg.stale_days, where)}"
            rows.append((score, (line, (note.id,), note.id)))
    for event in store.events.after(req.scope, store.scope_state(req.scope)["watermark"]):
        if not event_visible(event, req.scope) or now - event.ts > _EVENT_HIT_DAYS * DAY:
            continue
        text = event.speaker_text
        if not text or any(text[:40] in line or line[:40] in text for line in req.recent if line):
            continue
        score = overlap(query_tokens, text)
        if score >= _MIN_HIT_OVERLAP + 1:
            line = f"- {ago(now - event.ts)}{speaker(event)}说过：{clip(text, 80)}"
            rows.append((score, (line, (), f"e{event.seq}")))

    rows.sort(key=lambda item: -item[0])
    header = "可能相关的旧事（只在接得上时用，对不上就当没看到）："
    wanted = (row for _, row in rows if not echoed(row[0], req.bot_recent))
    return _pick_page_rows(wanted, notes, header, cfg.hits_budget - 1)


def _self_page_block(
    store: MemoryStore, cfg: MemoryConfig, req: _Request, notes: Mapping[str, Note], now: float
) -> _Picked:
    picked = _Picked()
    page   = live_page(store.page(GLOBAL, SELF_SUBJECT), notes, req.scope, now)
    if page is None or cfg.self_budget <= 0:
        return picked
    rows: list[tuple[str, Sequence[str], bool]] = []
    if page.brief:
        rows.append((brief_text(page, notes, now, cfg.stale_days), page.brief_note_ids, False))
    for section, text, line in page_lines(
        page, notes, now=now, stale_days=cfg.stale_days, order=PRIORITY["self"]
    ):
        if section != "stories" and echoed(line.text, req.bot_recent):
            continue
        rows.append((text, line.note_ids, True))
    remaining = cfg.self_budget // 2 - len(_SELF_HEADER) - 1
    for text, note_ids, is_line in rows:
        if len(text) + 1 > remaining or text in picked.lines:
            continue
        remaining -= len(text) + 1
        cited = [notes[i] for i in note_ids if i in notes]
        keys, only_life = life_keys(cited)
        picked.lines.append(text)
        # 一句话简介概括的是整个人，不随某一条经历去掉。
        picked.rows.append({"text": text, "life_keys": keys, "life_only": only_life and is_line})
        if is_line:
            picked.notes.extend(cited)
            picked.refs.append(f"page:global:self#{text[:12]}")
    if picked.lines:
        picked.lines.insert(0, _SELF_HEADER)
    return picked


def self_entry(note: Note) -> dict[str, Any]:
    return {
        "id"         : note.id,
        "kind"       : _KIND_SHORT.get(note.kind, note.kind),
        "text"       : note.text,
        "ts"         : note.said_at(),
        "status"     : note.status,
        "counterpart": note.data.get("counterpart", ""),
    }


def self_entries(
    notes: Mapping[str, Note], now: float, limit: int
) -> tuple[list[Note], list[Note]]:
    """（仍然有效的近况、打算、承诺，讲过的往事），旧→新。"""

    active = sorted(
        (note for note in notes.values() if note.kind in SELF_KINDS and note.is_active(now)),
        key=Note.said_at,
    )
    current = [note for note in active if note.kind != "self.story"][-limit:] if limit else []
    stories = [note for note in active if note.kind == "self.story"][-limit:] if limit else []
    return current, stories


def self_history(notes: Mapping[str, Note], since: float) -> list[Note]:
    return sorted(
        (
            note
            for note in notes.values()
            if note.kind in SELF_KINDS and note.said_at() >= since and note.status != "retracted"
        ),
        key=Note.said_at,
    )[-_MAX_HISTORY:]


def loop_entry(note: Note) -> dict[str, Any]:
    """一件到期的事：对方提过的话头（``person.loop``），或她在私聊里答应对方的事（``self.promise``，
    ``promise`` 为真，对方是这个私聊的人）。"""

    promise = note.kind == "self.promise"
    return {
        "id"      : note.id,
        "title"   : note.text,
        "user_id" : scope_user(note.scope) if promise else note.data["person_id"],
        "due_at"  : note.data.get("due_at", 0.0),
        "surfaced": note.data.get("surfaced", 0),
        "promise" : promise,
        "scope"   : note.scope,
    }


def due_loop(
    notes: Mapping[str, Note], scope: str, user_id: int | str, followup: float, now: float
) -> dict[str, Any] | None:
    """说话人此刻可以接的一件事，以及接法：``ask`` 顺口问（或提起）、``review`` 对方在答。

    到期的事有两种，走同一条路：他提过的、时间点过了的事；以及在和他的私聊里她答应他、说好的时间
    到了的事（带 ``due_at`` 的 ``self.promise``）。答应的事提起过一次就不再给，也没有 ``review``：
    办没办完看她之后说的话。
    """

    if not user_id:
        return None
    review: Note | None = None
    due   : Note | None = None
    newest_ask = newest_due = float("-inf")
    for note in notes.values():
        if note.scope != scope or not note.is_active(now) or note.usage == "avoid":
            continue
        if note.kind == "person.loop" and note.subject == person_subject(user_id):
            asked = note.data.get("asked_at", 0)
            if (
                note.data.get("loop") == "asked"
                and 0 <= now - asked <= REVIEW_WINDOW_SECONDS
                and asked > newest_ask
            ):
                review, newest_ask = note, asked
        elif note.kind != "self.promise" or scope_user(scope) != user_id:
            continue
        when = note.data.get("due_at", 0)
        if (
            note.data.get("loop", "open") == "open"
            and note.data.get("surfaced", 0) < MAX_SURFACES
            and 0 <= now - when <= followup
            and when > newest_due
        ):
            due, newest_due = note, when
    if review is not None:
        return {**loop_entry(review), "mode": "review"}
    return {**loop_entry(due), "mode": "ask"} if due is not None else None


def _task_promises(notes: Mapping[str, Note], req: _Request, now: float) -> list[str]:
    lines = []
    for note in sorted(notes.values(), key=Note.said_at):
        if note.kind != "self.promise" or note.scope != req.scope or not note.is_active(now):
            continue
        who = note.data.get("counterpart", "")
        # 和聊天侧“你最近说过的关于自己的事”同一种写法。
        promised = f"答应{who}" if who else "答应过"
        lines.append(f"- {ago(now - note.said_at())}{promised}：{note.text}（还没办完）")
    return lines[-4:]


def recall(
    store: MemoryStore,
    cfg: MemoryConfig,
    payload: Mapping[str, Any],
    *,
    caller: str,
    scope: str,
    zone: ZoneInfo,
    now: float | None = None,
) -> dict[str, Any]:
    moment                     = time.time() if now is None else now
    req                        = parse_request(payload, scope)
    notes                      = visible_notes(store, scope)
    task                       = caller == AGENT or req.purpose == "task"
    blocks: dict[str, str]     = {}
    result: dict[str, Any]     = {"purpose": req.purpose, "blocks": blocks}
    picked: dict[str, _Picked] = {}
    if task:
        # 任务页面的每行都须由干净笔记支持，混合来源的简介整段省略。
        notes              = {key: note for key, note in notes.items() if web_free(note)}
        blocks["promises"] = "\n".join(_task_promises(notes, req, moment))
    else:
        current, stories = self_entries(notes, moment, req.self_limit)
        result["self_entries"] = [self_entry(note) for note in current]
        result["stories"]      = [self_entry(note) for note in stories]
        if req.purpose == "self":
            return result
        if req.past_days:
            result["self_history"] = [
                self_entry(note) for note in self_history(notes, moment - req.past_days * DAY)
            ]
        result["due"]  = due_loop(notes, scope, req.speaker_id, req.followup, moment)
        self_page      = _self_page_block(store, cfg, req, notes, moment)
        picked["self"] = self_page
        if self_page.rows:
            result["self_header"] = _SELF_HEADER
            result["self_lines"]  = self_page.rows
        if is_group_scope(scope):
            topics           = store.scope_state(scope).get("topics")
            result["topics"] = (
                topics_mod.heard(topics, moment)
                if req.purpose == "proactive"
                else topics_mod.fresh(topics, moment)
            )

    picked["speaker"] = _person_block(store, cfg, req, notes, moment, task, zone)
    picked["group"]   = _group_block(store, cfg, req, notes, moment, task)
    if not task and req.purpose == "reply":
        picked["others"] = _others_block(store, cfg, req, notes, moment)
        shown            = {note.id for block in picked.values() for note in block.notes}
        picked["hits"]   = _hits_block(store, cfg, req, notes, moment, shown)
    for name, block in picked.items():
        blocks[name] = "\n".join(block.lines)
    result["used"]     = list(dict.fromkeys(ref for block in picked.values() for ref in block.refs))
    result["note_ids"] = list(
        dict.fromkeys(note.id for block in picked.values() for note in block.notes)
    )
    return result
