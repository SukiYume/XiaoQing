"""角色自己的一天：每天早上安排几件生活小事，到点之后她才“经历过”；她手头的事跟着这些小事往下走。

她的一天从凌晨 5 点算到次日凌晨 5 点（``core.sdk.persona.life_day``）。小事按人设卡和当天带浮动的
作息（``PersonaCard.day_plan``）生成：模型只说每件事落在当天时间表的哪一段，具体钟点在那一段里抽，
并避开留着的那些天用过的钟点，所以每天的钟点都不一样。除了一句话，每件还带一句细节（她说起这件事或被追问时照着说）、可以带一种
心境（人设卡〔心境〕里的一条，之后一阵她就是这个心境），也可以动到一件手头的事并写下动完停在哪。
回复时只交给模型已经过了时间点的那几件，所以她不会提前知道下午发生什么；同一天里各会话看到的是
同一份。被问到昨天、前几天时，再把那几天的小事和她当时说过的近况交给模型。

手头的事（在追的番、在读的书、拖着没办的事）起点写在人设卡〔手头〕里，之后的进展存在
``life/pursuits.json``：每天安排新的一天之前，把之前各天动过的并进去；此刻的进展是它再加上今天已经
发生的那几件。安排今天时只把今天轮到去碰的那一两件（按日期抽，多数日子一件或没有）连同上回记下的
那句话交给模型，其余的今天不动；留着的每一天发生过的事也都交给模型，今天的事不和它们重样。
模型写回来的小事再和留着的每一天逐句比一遍：有一长串字和哪天写过的连着一样（``_ECHO_CHARS``），
就把撞上的那几件连同撞的是哪句交回去请它换掉，重写一次。

小事只是人物的日常创作，不涉及真实群友，也不带需要兑现的承诺。
"""

from __future__ import annotations

import asyncio
import random
import re
import threading
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from typing import Any

from core.sdk.ai import AIError
from core.sdk.persona import (
    DAY_MINUTES,
    DAY_START_HOUR,
    PersonaCard,
    clock_text,
    day_key,
    day_minute,
    life_day,
    parse_clock,
)
from core.shared.constants import WEEKDAY_NAMES

from ..llm.gateway import LLMCallConfig, chat_completions, parse_first_json_object
from ..store_base import StoreBase
from .schedule import local_datetime
from .self_timeline import SelfEntry

_KEEP_DAYS          = 14
_MIN_EVENTS         = 2
_MAX_EVENTS         = 7
_MAX_EVENT_CHARS    = 30
_MAX_DETAIL_CHARS   = 50
MAX_PURSUITS        = 8
_MAX_NAME_CHARS     = 12
_MAX_PROGRESS_CHARS = 40
# 时间表里一段自由时间最长这么多分钟，再长就切开：钟点在所选那段里抽，段太长饭点会落到离谱的时候。
_MAX_FREE_SPAN = 90
# 短于这么多分钟的段不列进时间表。
_MIN_SPAN = 15
# 今天的一件事和前些天哪句话连着这么多字一样，就算写重了。
_ECHO_CHARS = 9
# 一天里轮到去碰几件手头的事：0、1、2 件各自的权重。
_DUE_WEIGHTS = (0.4, 0.45, 0.15)
# 比较两件手头的事的名字时不看的标点和空白。
_NAME_NOISE_RE = re.compile(r"[\W_]+")
# 一件小事存进当天文件的字段；钟点另存成 ``at``。
_STORED = ("text", "detail", "mood", "pursuit", "progress", "over")
# 对方在问过去的事时才交出前几天的生活。
_PAST_REFERENCE_RE = re.compile(
    r"昨天|昨晚|前天|前晚|上周|上礼拜|上星期|那天|前几天|这几天|最近|上次|周末|之前|这周"
)
_generation_lock = asyncio.Lock()
# 生成失败后隔一阵再试，模型不可用时不会每条消息都去试一次。
_RETRY_AFTER_FAILURE_SECONDS    = 1800.0
_last_failure: dict[str, float] = {}

_SYSTEM = f"""你在为一个聊天角色安排她“今天”会经历的几件生活小事，让她聊天和睡前写日记时有自己的生活可说。只输出一个 JSON 对象。
- 写 3 到 5 件，落在今天时间表的不同段里：忙的那几段里发生的就是手头那件事里的插曲。另外午饭和晚饭各写一件吃了什么（在哪吃、吃的哪样，平常就好），不算在这几件里，放在时间表里吃饭的那段；时间表里没有那顿饭时放进钟点合适的那段。
- 都是普通、具体、可信、合乎她身份和兴趣的日常。几件事来自她生活的不同方面：课上和实验里的事，食堂、宿舍和路上的事，室友同学说的话做的事，社团的事，在追的番、在玩的游戏、在听的歌，家里发来的消息和照片。除了两顿饭，一天里同一方面最多一件。
- 其中一两件是她会想跟朋友说一句的：好笑的、倒霉的、意外的，或者让她高兴的。这样的事让她这一阵有了“心境”里的哪一种，就用 mood 写那一条的序号；平平常常的事不写 mood。
- 不写大事件、生病受伤、恋爱和金钱纠纷；不写和网上群友的互动；不引入有名有姓的新人物，身边的人用泛称；不写天气（真实天气她会自己看到）。
- 不写需要之后兑现的承诺。不和前些天重样：那些天有过的同一类事、同一道菜、同一种出错，今天换成别的；同一门课讲到了后面的内容。
- “今天会碰到的手头的事”是她断断续续在做、在追、在拖的事里今天轮到的那一两件（没列就是今天都不碰），各自停在上次的地方。每件写进今天的一件小事：从它上次停的地方接着，写这一回碰它时出的那点事（上回记过的那句已经用过了），用 pursuit 写它的序号，progress 写这回之后停在哪（第几集、第几页、哪一关、做到哪一步，具体到下次能接着写）；这件事到此了结时再写 "over": true。她新惦记上、会挂在心上好些天的一件事，pursuit 直接写它的名字（{_MAX_NAME_CHARS} 字以内），progress 写现在到哪了。
- 每件一句话，省略主语，不超过 {_MAX_EVENT_CHARS} 字。每件再写一句 detail：这件事里只有当事人说得出的具体细节，是哪一样东西、怎么回事、结果怎样。她跟人说起这件事时讲的就是它，别人顺口问“然后呢”“哪门课的”也照它答。不超过 {_MAX_DETAIL_CHARS} 字。
- slot 写这件事发生在今天时间表的第几段。
格式：{{"events":[{{"slot":2,"text":"……","detail":"……","mood":3}},{{"slot":6,"text":"……","detail":"……","pursuit":1,"progress":"……"}}]}}"""

_ONLINE_LIFE_RULE = "\n- 她上网刷到的具体视频、帖子和热点另有真实记录，这里不写具体的视频或帖子。"


@dataclass(frozen=True)
class DayEvent:
    # 从这一天 0 点起的第几分钟；过了午夜、还没到凌晨 5 点的事接着往上数。
    minute: int
    text  : str
    # 这件事的具体细节。
    detail: str = ""
    # 这件事带出的心境（人设卡〔心境〕里的一条）。
    mood: str = ""
    # 这件事动到的那件手头的事、动完停在哪、是不是到此了结。
    pursuit : str  = ""
    progress: str  = ""
    over    : bool = False

    @property
    def clock(self) -> str:
        return clock_text(self.minute)


@dataclass(frozen=True)
class DayRecord:
    day   : str
    events: tuple[DayEvent, ...]

    def happened(self, moment: datetime) -> tuple[DayEvent, ...]:
        """到 ``moment`` 为止已经发生的事：这一天过完了就是全部。"""

        minute = day_minute(date.fromisoformat(self.day), moment)
        return tuple(event for event in self.events if event.minute <= minute)


@dataclass(frozen=True)
class Pursuit:
    """她手头的一件事：现在停在哪、上次动它是哪天（人设卡里带来的起点没有日子）。"""

    name    : str
    progress: str
    moved   : str = ""


def advance(
    pursuits: Sequence[Pursuit], record: DayRecord, moment: datetime
) -> tuple[Pursuit, ...]:
    """把 ``record`` 那天到 ``moment`` 为止动过的事并进清单：停到新的地方，了结的去掉，新惦记上的加在后面
    （满 ``MAX_PURSUITS`` 件就不加）。"""

    items = {pursuit.name: pursuit for pursuit in pursuits}
    for event in record.happened(moment):
        if not event.pursuit:
            continue
        if event.over:
            items.pop(event.pursuit, None)
        elif event.pursuit in items or len(items) < MAX_PURSUITS:
            items[event.pursuit] = Pursuit(event.pursuit, event.progress, record.day)
    return tuple(items.values())


class DailyLifeStore(StoreBase):
    """每天一个文件，保留最近两周；手头的事单独一个文件。"""

    def __init__(self) -> None:
        super().__init__()
        self._lock                               = threading.Lock()
        self._cache: dict[str, DayRecord | None] = {}
        # 存下的手头的事（``life/pursuits.json`` 的内容）；None 是还没读，空字典是还没存过。
        self._folded: dict[str, Any] | None = None

    def _drop_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._folded = None

    def get(self, day: str) -> DayRecord | None:
        with self._lock:
            if day not in self._cache:
                raw = self._load_json_from_path_parts("life", "days", f"{day}.json", default={})
                events = tuple(
                    DayEvent(_day_minute(row["at"]), **{key: row[key] for key in _STORED})
                    for row in (raw["events"] if raw else ())
                )
                # 没有文件或没有小事的记录等于今天还没安排。
                self._cache[day] = DayRecord(day=day, events=events) if events else None
            return self._cache[day]

    def save(self, record: DayRecord, *, now: datetime) -> None:
        with self._lock:
            self._write_json_parts(
                "life",
                "days",
                f"{record.day}.json",
                data={
                    "day"   : record.day,
                    "events": [
                        {"at": event.clock, **{key: getattr(event, key) for key in _STORED}}
                        for event in record.events
                    ],
                },
            )
            self._cache[record.day] = record
            folder                  = self._resolve_path("life", "days")
            cutoff = day_key(now - timedelta(days=_KEEP_DAYS))
            for path in folder.glob("*.json") if folder is not None and folder.is_dir() else ():
                if path.stem < cutoff:
                    path.unlink(missing_ok=True)
                    self._cache.pop(path.stem, None)

    def pursuits(self, seed: Sequence[tuple[str, str]], moment: datetime) -> tuple[Pursuit, ...]:
        """她手头的事此刻的进展：存下的清单（还没存过时是人设卡〔手头〕里的起点 ``seed``），加上之后各天到
        此刻为止动过的。"""

        with self._lock:
            if self._folded is None:
                self._folded = self._load_json_from_path_parts("life", "pursuits.json", default={})
            folded = self._folded
        through                    = folded["through"] if folded else ""
        items: tuple[Pursuit, ...] = (
            tuple(Pursuit(**row) for row in folded["items"])
            if folded
            else tuple(Pursuit(name, progress) for name, progress in seed)
        )
        days = [self.get(day_key(moment)), *recent_days(self, moment, count=_KEEP_DAYS)]
        for record in reversed(days):
            if record is not None and record.day > through:
                items = advance(items, record, moment)
        return items

    def fold_pursuits(
        self, seed: Sequence[tuple[str, str]], moment: datetime
    ) -> tuple[Pursuit, ...]:
        """新的一天还没安排时，把昨天为止动过的并进清单存下来；返回并好的清单。"""

        items  = self.pursuits(seed, moment)
        folded = {
            "through": day_key(moment - timedelta(days=1)),
            "items"  : [asdict(pursuit) for pursuit in items],
        }
        with self._lock:
            self._write_json_parts("life", "pursuits.json", data=folded)
            self._folded = folded
        return items


def _day_minute(clock: str) -> int:
    """存着的 ``HH:MM`` 是这一天的第几分钟：凌晨 5 点前的钟点属于后半夜，接在 24 点后面。"""

    minute = parse_clock(clock)
    return minute + DAY_MINUTES if minute < DAY_START_HOUR * 60 else minute


def day_segments(card: PersonaCard, day: date) -> list[tuple[int, int, str]]:
    """她 ``day`` 这一天醒着的各段（起、止、在做什么），事件落在哪一段由模型选：作息时段照原样，
    自由时间按 ``_MAX_FREE_SPAN`` 切开，太短的段不列。"""

    segments: list[tuple[int, int, str]] = []
    for span in card.day_plan(day):
        if span.slot is None:
            pieces = max(1, round((span.end - span.start) / _MAX_FREE_SPAN))
            step   = (span.end - span.start) / pieces
            segments.extend(
                (
                    round(span.start + index * step),
                    round(span.start + (index + 1) * step),
                    "自己的时间",
                )
                for index in range(pieces)
            )
        elif span.slot.availability != "asleep":
            segments.append((span.start, span.end, span.slot.activity))
    return [segment for segment in segments if segment[1] - segment[0] >= _MIN_SPAN]


def build_messages(
    *,
    persona: str,
    moods: Sequence[str],
    moment: datetime,
    segments: Sequence[tuple[int, int, str]],
    due: Sequence[Pursuit],
    earlier: Sequence[DayRecord | None],
    online_life: bool,
) -> list[dict[str, str]]:
    """``due`` 是今天轮到去碰的手头的事（``due_today``），``earlier`` 是留着的前些天的记录（新的在前）：
    今天的事不和它们重样。"""

    today = life_day(moment)
    past  = [record for record in earlier if record is not None]
    lines = [
        f"今天：{today.isoformat()}（周{WEEKDAY_NAMES[today.weekday()]}）",
        "今天的时间表：",
        *(
            f"{number}. {clock_text(start)}-{clock_text(end)} {doing}"
            for number, (start, end, doing) in enumerate(segments, 1)
        ),
    ]
    if due:
        lines.append("今天会碰到的手头的事（各自停在哪）：")
    for number, pursuit in enumerate(due, 1):
        # 上回动它时记下的那句话一起给：这一回换个说法
        said = next(
            (
                event.text
                for record in past
                for event in reversed(record.events)
                if event.pursuit == pursuit.name
            ),
            "",
        )
        lines.append(
            f"{number}. {pursuit.name}：{pursuit.progress}"
            + (f"（上回记的是「{said}」）" if said else "")
        )
    lines.append("前些天发生过的事：" + ("" if past else "（没有记录）"))
    for record in reversed(past):
        day = date.fromisoformat(record.day)
        lines.append(
            f"- {day:%m-%d} 周{WEEKDAY_NAMES[day.weekday()]}："
            + "；".join(event.text for event in record.events)
        )
    lines.append("心境：" + ("" if moods else "（没有）"))
    lines.extend(f"{number}. {mood}" for number, mood in enumerate(moods, 1))
    return [
        {
            "role"   : "system",
            "content": f"{persona}\n\n{_SYSTEM}{_ONLINE_LIFE_RULE if online_life else ''}",
        },
        {"role": "user", "content": "\n".join(lines)},
    ]


def due_today(pursuits: Sequence[Pursuit], today: date) -> list[Pursuit]:
    """今天轮到去碰的手头的事：多数日子一件，有时两件或一件也没有，昨天刚动过的不轮。按日期抽，
    同一天抽出来的不变。"""

    rng = random.Random(f"{today.isoformat()} pursuits")
    yesterday = (today - timedelta(days=1)).isoformat()
    rested = [pursuit for pursuit in pursuits if pursuit.moved != yesterday]
    count  = rng.choices(range(len(_DUE_WEIGHTS)), _DUE_WEIGHTS)[0]
    return rng.sample(rested, min(count, len(rested)))


def _clean(value: Any, limit: int) -> str:
    """模型写的一小段字：空白并成一个空格、截到 ``limit`` 字，句尾的句号不要（这些话会接进列表和括号里）。"""

    return " ".join(str(value or "").split())[:limit].rstrip("。")


def _picked(value: Any, count: int) -> int | None:
    """模型写的序号（从 1 数）换成下标；不是整数或不在范围内时为 None。"""

    return value - 1 if type(value) is int and 1 <= value <= count else None


def _plan_events(
    raw: Any,
    *,
    day: str,
    segments: Sequence[tuple[int, int, str]],
    moods: Sequence[str],
    due: Sequence[Pursuit],
    pursuits: Sequence[Pursuit],
    earlier: Sequence[DayRecord | None],
) -> tuple[DayEvent, ...]:
    """把模型安排的小事整理成当天的记录：钟点在所选那一段里抽（同一天同一份安排抽出来的不变），避开
    留着的前些天（``earlier``）和今天已经用过的钟点；心境和今天轮到的手头的事（``due``）的序号换成原文；
    写成名字的并到清单 ``pursuits`` 里叫法相近的那件上，没有相近的就是新惦记上的一件。"""

    rng = random.Random(f"{day} events")
    taken = {event.minute for record in earlier if record for event in record.events}
    events: list[DayEvent] = []
    for item in raw if isinstance(raw, list) else ():
        if not isinstance(item, dict):
            continue
        segment = _picked(item.get("slot"), len(segments))
        text    = _clean(item.get("text"), _MAX_EVENT_CHARS)
        if segment is None or not text:
            continue
        mood    = _picked(item.get("mood"), len(moods))
        named   = item.get("pursuit")
        touched = _picked(named, len(due))
        if touched is not None:
            name = due[touched].name
        else:
            name = _clean(named, _MAX_NAME_CHARS) if isinstance(named, str) else ""
            name = next((p.name for p in pursuits if _akin(name, p.name)), name)
        progress = _clean(item.get("progress"), _MAX_PROGRESS_CHARS)
        over     = item.get("over") is True
        moved    = bool(name and (progress or over))
        span     = range(*segments[segment][:2])
        minute   = rng.choice([at for at in span if at not in taken] or span)
        taken.add(minute)
        events.append(
            DayEvent(
                minute   = minute,
                text     = text,
                detail   = _clean(item.get("detail"), _MAX_DETAIL_CHARS),
                mood     = moods[mood] if mood is not None else "",
                pursuit  = name if moved else "",
                progress = progress if moved else "",
                over     = over and moved,
            )
        )
    events.sort(key=lambda event: event.minute)
    return tuple(events[:_MAX_EVENTS])


def _sharing(text: str, others: Sequence[str], width: int) -> str | None:
    """``others`` 里和 ``text`` 有 ``width`` 个字连着一样的那一句；没有时为 None。"""

    return next(
        (
            other
            for start in range(len(text) - width + 1)
            for other in others
            if text[start : start + width] in other
        ),
        None,
    )


def _akin(name: str, other: str) -> bool:
    """两个名字是不是同一件事的不同叫法：去掉标点后有四个字连着一样，短于四个字的整个在另一个里面。"""

    name, other = (_NAME_NOISE_RE.sub("", text) for text in (name, other))
    width = min(4, len(name), len(other))
    return width > 0 and _sharing(name, (other,), width) is not None


def _echoes(
    events: Sequence[DayEvent], earlier: Sequence[DayRecord | None], due: Sequence[Pursuit]
) -> list[tuple[DayEvent, str]]:
    """今天的小事里和前些天写重了的：有 ``_ECHO_CHARS`` 个字和那几天的某句话（或它的细节）连着一样。
    返回 (这件事, 撞上的那句)；今天轮到的手头的事（``due``）本来就是接着上回往下写，不算。"""

    told = [
        line
        for record in earlier
        for event in (record.events if record is not None else ())
        for line in (event.text, event.detail)
    ]
    continued = {pursuit.name for pursuit in due}
    matches   = (
        (event, _sharing(f"{event.text}\n{event.detail}", told, _ECHO_CHARS))
        for event in events
        if event.pursuit not in continued
    )
    return [(event, line) for event, line in matches if line is not None]


async def _ask(
    messages: list[dict[str, str]], secrets: dict[str, Any], llm: LLMCallConfig, **shape: Any
) -> tuple[str, tuple[DayEvent, ...]]:
    """问一次模型：返回它的原话，和照 ``shape``（``_plan_events`` 的参数）整理好的小事。"""

    raw = await chat_completions(
        route="reasoning", secrets=secrets, messages=messages, **llm.as_kwargs()
    )
    return raw, _plan_events((parse_first_json_object(raw) or {}).get("events"), **shape)


async def ensure_today(
    *,
    store: DailyLifeStore,
    card: PersonaCard,
    persona: str,
    moment: datetime,
    secrets: dict[str, Any],
    llm: LLMCallConfig,
    online_life: bool,
) -> DayRecord | None:
    """``moment`` 所在这一天的小事还没安排时生成一次；已经有了直接返回。生成失败时这一天就没有小事。"""

    day = day_key(moment)
    if (record := await asyncio.to_thread(store.get, day)) is not None:
        return record
    if secrets.get("_ai") is None:
        return None
    if moment.timestamp() - _last_failure.get(day, 0.0) < _RETRY_AFTER_FAILURE_SECONDS:
        return None
    async with _generation_lock:
        if (record := await asyncio.to_thread(store.get, day)) is not None:
            return record
        pursuits = await asyncio.to_thread(store.fold_pursuits, card.pursuits, moment)
        earlier = await asyncio.to_thread(recent_days, store, moment, count=_KEEP_DAYS)
        segments = day_segments(card, life_day(moment))
        due      = due_today(pursuits, life_day(moment))
        messages = build_messages(
            persona     = persona,
            moods       = card.moods,
            moment      = moment,
            segments    = segments,
            due         = due,
            earlier     = earlier,
            online_life = online_life,
        )
        shape: dict[str, Any] = {
            "day"     : day,
            "segments": segments,
            "moods"   : card.moods,
            "due"     : due,
            "pursuits": pursuits,
            "earlier" : earlier,
        }
        try:
            raw, events = await _ask(messages, secrets, llm, **shape)
            # 和前些天写重了的几件交回去换掉，只重写这一次；重写的不成样子就用第一稿
            if echoed := _echoes(events, earlier, due):
                clashes = "\n".join(f"- 「{event.text}」：「{line}」" for event, line in echoed)
                messages += [
                    {"role": "assistant", "content": raw},
                    {
                        "role"   : "user",
                        "content": "下面这几件和前些天写过的撞了（冒号后面是撞上的那句）：\n"
                        f"{clashes}\n把这几件换成别的事重新写，其余几件原样保留，仍然只输出完整的 JSON 对象。",
                    },
                ]
                _raw, redone = await _ask(messages, secrets, llm, **shape)
                if len(redone) >= _MIN_EVENTS:
                    events = redone
        except AIError:
            _last_failure[day] = moment.timestamp()
            return None
        if len(events) < _MIN_EVENTS:
            _last_failure[day] = moment.timestamp()
            return None
        record = DayRecord(day=day, events=events)
        await asyncio.to_thread(store.save, record, now=moment)
        return record


_TODAY_HEADER = (
    "今天你身上已经发生的小事（你自己的生活。话题相关、或别人问你今天怎么样时自然提起，"
    "不用每次都说，也不要一次全讲；括号里是这件事的细节，说起它或被追问时照着说）："
)


def today_block(record: DayRecord | None, moment: datetime, *, header: str = _TODAY_HEADER) -> str:
    """今天已经过了时间点的小事和各自的细节；还没到点的不交出去。"""

    if record is None or record.day != day_key(moment):
        return ""
    happened = record.happened(moment)
    if not happened:
        return ""
    lines = "\n".join(
        f"- {event.clock} {event.text}" + (f"（{event.detail}）" if event.detail else "")
        for event in happened
    )
    return f"{header}\n{lines}"


_PURSUITS_HEADER = "你手头挂着的事（各自现在的进展；聊到时照这个说，不用主动提）："


def pursuits_block(pursuits: Sequence[Pursuit], *, header: str = _PURSUITS_HEADER) -> str:
    """她手头的事和各自此刻的进展。"""

    if not pursuits:
        return ""
    lines = "\n".join(f"- {pursuit.name}：{pursuit.progress}" for pursuit in pursuits)
    return f"{header}\n{lines}"


def current_mood(record: DayRecord | None, moment: datetime, *, lasts_seconds: float) -> str:
    """她此刻的心境：今天已经发生、带着心境的事里最近的那件留下的，过了 ``lasts_seconds`` 就淡了。"""

    if record is None or record.day != day_key(moment):
        return ""
    tagged = [event for event in record.happened(moment) if event.mood]
    if not tagged:
        return ""
    since = day_minute(date.fromisoformat(record.day), moment) - tagged[-1].minute
    return tagged[-1].mood if since * 60 <= lasts_seconds else ""


def refers_to_past(text: str) -> bool:
    return _PAST_REFERENCE_RE.search(text) is not None


def past_block(
    days: Sequence[DayRecord | None], entries: Sequence[SelfEntry], moment: datetime
) -> str:
    """前几天的生活：那几天的小事，加上她那几天说过的近况和打算。"""

    today                        = day_key(moment)
    by_day: dict[str, list[str]] = {}
    for record in days:
        if record is not None and record.day < today:
            by_day.setdefault(record.day, []).extend(event.text for event in record.events)
    for entry in entries:
        day = day_key(local_datetime(entry.ts))
        if day < today and entry.kind in {"state", "plan"} and entry.status != "dropped":
            prefix = "说打算" if entry.kind == "plan" else "说过"
            by_day.setdefault(day, []).append(f"{prefix}{entry.text}")
    if not by_day:
        return ""
    lines = []
    for day in sorted(by_day)[-3:]:
        moment_of_day = datetime.strptime(day, "%Y-%m-%d")
        label = f"{moment_of_day.month}月{moment_of_day.day}日（周{WEEKDAY_NAMES[moment_of_day.weekday()]}）"
        lines.append(f"- {label}：" + "；".join(dict.fromkeys(by_day[day])))
    return "前几天你的生活（对方问起或聊到时照这个说，记不清的部分就说记不清）：\n" + "\n".join(
        lines
    )


def recent_days(
    store: DailyLifeStore, moment: datetime, *, count: int = 3
) -> list[DayRecord | None]:
    return [store.get(day_key(moment - timedelta(days=offset))) for offset in range(1, count + 1)]
