"""整理第三步：对照原文核对页面上的行。

每晚抽几行还有没核对过的依据的行：取用次数多的、可信度低的、最久没核对的优先。把这一行、它引用的
原始记录和原话前面的几条聊天一起交给模型，判断原文是否支持这一行：

- 支持：依据的笔记记为核对过。
- 部分支持：行改成按原文改好的说法；只依据一条笔记时笔记也改成这个说法，下次重写页面不会再写回去。
- 不支持：删掉这一行，把还没核对过的依据撤回；核对过的笔记不因为后来的一次判断被撤回。

依据都核对过的行不再核对，同一行不会夜夜重核、被判定的随机性慢慢删掉。缺少聊天原文的笔记、网上经历
和工具记下的办事记录没有要核对的聊天原文，不参加核对。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any
from zoneinfo import ZoneInfo

from core.sdk.ai import first_json_object

from ..events import EventLog
from ..model import DEFAULT_TEXT_LIMIT, Event, Note, Page, PageLine
from ..text import clip, listing, squash
from .common import local_time

LINES_PER_CALL  = 4
_CONTEXT_BEFORE = 3

SYSTEM = """你是{bot}。下面是你记忆里的几行话，每行附着它依据的原始聊天记录（original），以及原话前面的几条聊天（before，帮你看懂原话在接什么、指的是什么）；每条记录前有说话的日期和星期，原话里的“明天”“两周后”按那条记录的时间推算。这些话每次说话前你都会看到，写错了会一直错下去，所以请对照原文逐行看：

- supported：原文支持这一行。
- partly：原文只支持一部分，或者说法走样了。在 rewrite 里给出按原文改好的一句（不超过 40 字）。
- unsupported：原文不支持这一行（张冠李戴、把玩笑当真、把别人的事安到这个人头上、凭空多出来的细节）。

只输出一个 JSON 对象：{{"results":[{{"line":"L1","verdict":"supported","rewrite":""}}]}}"""


@dataclass(frozen=True)
class Candidate:
    scope  : str
    subject: str
    section: str
    index  : int
    line   : PageLine
    notes  : tuple[Note, ...]
    events : tuple[Event, ...]
    context: tuple[Event, ...] = ()


def _priority(candidate: Candidate) -> tuple[float, ...]:
    uses = sum(note.use_count for note in candidate.notes)
    low  = any(note.confidence in ("hypothesis", "reported") for note in candidate.notes)
    verified = min((note.verified_at for note in candidate.notes), default=0.0)
    return (-uses, -float(low), verified)


def checked(note: Note) -> bool:
    """核对过，或者本来就是工具记下的事实。"""

    return bool(note.verified_at) or note.confidence == "verified"


def _context(events: EventLog, cited: Sequence[Event]) -> tuple[Event, ...]:
    """每条原话前面同一范围里的几条聊天，不含原话本身。"""

    cited_keys = {(event.scope, event.seq) for event in cited}
    nearby     = {
        (scope, seq)
        for scope, end in cited_keys
        for seq in range(max(1, end - _CONTEXT_BEFORE), end)
    }
    return tuple(
        event
        for scope, seq in sorted(nearby - cited_keys)
        if (event := events.get(scope, seq)) is not None
    )[-_CONTEXT_BEFORE * 2 :]


def candidates(
    pages: Iterable[Page], notes: Mapping[str, Note], events: EventLog, *, limit: int
) -> list[Candidate]:
    found = []
    for page in pages:
        for section, index, line in page.lines():
            cited = tuple(notes[key] for key in line.note_ids if key in notes)
            if len(cited) != len(line.note_ids) or all(checked(note) for note in cited):
                continue
            if any(
                note.scope != page.scope or (not note.quote and note.confidence == "hypothesis")
                for note in cited
            ):
                continue
            # 原文须来自本范围；多个依据引用的同一条原话只取一次。
            keys = dict.fromkeys(
                int(source.get("seq") or 0)
                for note in cited
                for source in note.sources
                if source.get("type") == "event"
                and (source.get("scope") or page.scope) == page.scope
            )
            evidence = tuple(
                event for seq in keys if (event := events.get(page.scope, seq)) is not None
            )
            if evidence:
                found.append(
                    Candidate(page.scope, page.subject, section, index, line, cited, evidence)
                )
    found.sort(key=_priority)
    return [replace(item, context=_context(events, item.events[:4])) for item in found[:limit]]


def build_messages(
    bot_name: str, batch: Sequence[Candidate], zone: ZoneInfo | None = None
) -> list[dict[str, str]]:
    def said(event: Event, limit: int) -> str:
        who  = event.name or ("你" if event.role == "assistant" else "有人")
        when = f"[{local_time(event.ts, zone)}] " if zone is not None else ""
        return f"{when}{who}：{clip(event.text, limit)}"

    rows = []
    for number, candidate in enumerate(batch, start=1):
        row: dict[str, Any] = {
            "line"    : f"L{number}",
            "text"    : candidate.line.text,
            "original": [said(event, 300) for event in candidate.events[:4]],
        }
        if candidate.context:
            row["before"] = [said(event, 160) for event in candidate.context]
        rows.append(row)
    return [
        {"role": "system", "content": SYSTEM.format(bot=bot_name)},
        {"role": "user", "content": json.dumps(rows, ensure_ascii=False)},
    ]


def parse(raw: str, batch: Sequence[Candidate]) -> list[tuple[Candidate, str, str]]:
    """返回（行，判断，改写）；判断只取 supported / partly / unsupported。"""

    data    = first_json_object(raw) or {}
    results = []
    by_name = {f"L{number}": candidate for number, candidate in enumerate(batch, start=1)}
    for item in listing(data.get("results")):
        if not isinstance(item, Mapping):
            continue
        line      = str(item.get("line") or "")
        candidate = by_name.get(line)
        verdict   = str(item.get("verdict") or "")
        if candidate is None or verdict not in ("supported", "partly", "unsupported"):
            continue
        # 单条笔记的说法也会改成这一句，所以不超过笔记文字的默认上限。
        rewrite = squash(item.get("rewrite"))[:DEFAULT_TEXT_LIMIT]
        if verdict == "partly" and not rewrite:
            continue
        del by_name[line]
        results.append((candidate, verdict, rewrite))
    return results


@dataclass
class Applied:
    page     : Page
    confirmed: set[str] = field(default_factory=set)
    retract  : set[str] = field(default_factory=set)
    corrected: dict[str, str] = field(default_factory=dict)


def apply_verdicts(page: Page, verdicts: Sequence[tuple[Candidate, str, str]]) -> Applied:
    """把判断落到页面上：核对通过的笔记、要撤回的笔记、按原文改了说法的笔记（笔记 ID → 新说法）。"""

    sections = {name: list(items) for name, items in page.sections.items()}
    applied  = Applied(page)
    # 从后往前删除，模型所见行号在当前批次里保持有效。
    for candidate, verdict, rewrite in sorted(
        verdicts, key=lambda item: item[0].index, reverse=True
    ):
        items = sections.get(candidate.section, [])
        index = candidate.index
        if (candidate.scope, candidate.subject) != (
            page.scope,
            page.subject,
        ) or not 0 <= index < len(items):
            continue
        if items[index] != candidate.line:
            continue
        if verdict == "unsupported":
            del items[index]
            # 已核对的笔记保留，只从这一页删去不受支持的说法。
            applied.retract.update(note.id for note in candidate.notes if not checked(note))
            continue
        applied.confirmed.update(candidate.line.note_ids)
        if verdict == "partly":
            items[index] = replace(candidate.line, text=rewrite)
            if len(candidate.notes) == 1:
                applied.corrected[candidate.notes[0].id] = rewrite
    applied.confirmed.difference_update(applied.retract)
    applied.page = replace(page, sections={key: tuple(items) for key, items in sections.items()})
    if page.note_ids() - applied.page.note_ids() - applied.retract:
        applied.page = replace(applied.page, prompt_version=0)
    return applied


def verdict_counts(verdicts: Sequence[tuple[Candidate, str, str]]) -> dict[str, Any]:
    counts = {"verify.lines": len(verdicts)}
    for _, verdict, _ in verdicts:
        counts[f"verify.{verdict}"] = counts.get(f"verify.{verdict}", 0) + 1
    return counts
