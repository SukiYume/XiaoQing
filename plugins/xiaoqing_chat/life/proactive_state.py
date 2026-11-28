"""主动开口的节奏记录：每个会话（群，或私聊里的一个人）上次开口的时间、当天次数、上次尝试的时间、
最近几次说了什么和说出的素材还在等有没有人接，以及这个会话里别人通常在星期几的几点说话（节律）。

开口时间、次数和说的话在投递确认或结果未知时写入，说出的素材只在投递确认后写入；尝试时间只在问过模型、
没有能发的草稿（她选择不说、本地检查或自检拦下，或者草稿说到的素材发前没认领成）时写入，起草没做完
（那次检查的时间用完被取消）的不算。
占私聊每天预算的消息确认过、正要发时记在这个会话的记录里（``reserve``，带确认的时刻），结算时去掉
（``release``）；它随记录落盘，插件热重载时关闭前写下，新的一代接着算。
节律只记账本开着的会话：每次定时检查按 xiaoqing_companion 列出的开着的账本重设记哪些
（``count_rhythm``）；有人开关一本账时 xiaoqing_companion 马上告诉聊天（``chat.ledger_switched`` →
``count_rhythm_for``），关上后不再记、已记下的留着；``/xc 重置``（``forget``）连同节律删掉，并停止
为这个会话计数，账本还开着的话下一次定时检查重新开始。配置里的 ``default_on`` 改了不会通知，下一次
定时检查按新的默认重设。每来一条别人的消息在内存里加一，防抖落盘（``flush``）。群的键是
``g<群号>``，私聊的键是 ``private:<QQ号>``（``record_key``）。

写盘没成时改动留在内存里、记着待落盘，防抖落盘和关闭时的 ``flush`` 再写；重置的写入没成时抛出。
"""

from __future__ import annotations

import threading
from collections.abc import Collection, Iterable, Sequence
from dataclasses import asdict, dataclass, replace

from ..store_base import StoreBase, coerce_finite_float, coerce_int

_FILE               = ("life", "proactive_state.json")
MAX_SHARED_LIFE_IDS = 20
MAX_RECENT_LINES    = 5
RECENT_LINE_CHARS   = 200
RHYTHM_DAYS         = 7  # 节律表的行：星期，周一为 0
RHYTHM_HOURS        = 24  # 节律表的列：当地时间的小时
# 确认过、没结算的一条最多占多久的私聊预算（秒）：比一次投递连同回执、等插件热重载回来都长得多；结算丢了
# （插件被卸载）时过了这么久不再占
SENDING_SECONDS = 600.0


def record_key(chat_id: str) -> str:
    """会话 ID（``g<群号>`` / ``u<QQ号>``）在节奏记录里的键：群照用，私聊是 ``private:<QQ号>``。"""

    return f"private:{chat_id[1:]}" if chat_id.startswith("u") else chat_id


@dataclass(frozen=True)
class ProactiveRecord:
    last_ts: float = 0.0
    day    : str   = ""
    count  : int   = 0
    # 上次问过模型、没有能发的草稿的那次检查的时间。
    last_attempt_ts: float = 0.0
    # 已经分享过的网上经历 ID（最近 20 个）；下次作为 exclude_ids 交给 xiaoqing_life。
    shared_life_ids: tuple[str, ...] = ()
    # 最近几次主动说的话（时间, 原话）：下次开口前给她看，连同之后有没有人接。
    recent: tuple[tuple[float, str], ...] = ()
    # 主动说出、还在等结局的素材（说出的时刻, ((xiaoqing_companion 的素材编号, 标题), ...)）；结局报回去
    # 之后去掉。不限条数：只有账本递来、说出去的素材才进来，报成了就出去。
    spoken_offers: tuple[tuple[float, tuple[tuple[str, str], ...]], ...] = ()
    # 节律：rhythm[星期][小时] 是这个会话里别人在那个时段发的消息条数；没记过时为空。
    rhythm: tuple[tuple[int, ...], ...] = ()
    # 占私聊预算、确认过还没结算的消息（Outgoing.key, 确认的时刻）
    sending: tuple[tuple[str, float], ...] = ()

    def count_on(self, day: str) -> int:
        return self.count if self.day == day else 0


def _recent(raw: object) -> tuple[tuple[float, str], ...]:
    rows: list[tuple[float, str]] = []
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[1], str):
            ts = coerce_finite_float(item[0], default=0.0, minimum=0.0)
            if ts > 0 and item[1]:
                rows.append((ts, item[1][:RECENT_LINE_CHARS]))
    return tuple(rows[-MAX_RECENT_LINES:])


def _spoken_offers(raw: object) -> tuple[tuple[float, tuple[tuple[str, str], ...]], ...]:
    rows: list[tuple[float, tuple[tuple[str, str], ...]]] = []
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, (list, tuple)) and len(item) == 2 and isinstance(item[1], list):
            ts = coerce_finite_float(item[0], default=0.0, minimum=0.0)
            offers = tuple(
                (offer[0], offer[1])
                for offer in item[1]
                if isinstance(offer, list)
                and len(offer) == 2
                and all(isinstance(part, str) for part in offer)
            )
            if ts > 0 and offers:
                rows.append((ts, offers))
    return tuple(rows)


def _sending(raw: object) -> tuple[tuple[str, float], ...]:
    rows: list[tuple[str, float]] = []
    for item in raw if isinstance(raw, list) else ():
        if isinstance(item, list) and len(item) == 2 and isinstance(item[0], str):
            at = coerce_finite_float(item[1], default=0.0, minimum=0.0)
            if at > 0:
                rows.append((item[0], at))
    return tuple(rows)


def _rhythm(raw: object) -> tuple[tuple[int, ...], ...]:
    """读回的节律表；形状不是 7×24 时当作没记过。"""

    if not (
        isinstance(raw, list)
        and len(raw) == RHYTHM_DAYS
        and all(isinstance(row, list) and len(row) == RHYTHM_HOURS for row in raw)
    ):
        return ()
    return tuple(tuple(coerce_int(cell, default=0, minimum=0) for cell in row) for row in raw)


class ProactiveStateStore(StoreBase):
    def __init__(self) -> None:
        super().__init__()
        self._lock                                       = threading.Lock()
        self._records: dict[str, ProactiveRecord] | None = None
        # 内存里有还没落盘的改动：节律、正要发的消息，或者上次没写成的
        self._dirty = False
        # 账本开着、要记节律的会话键
        self._rhythm_keys: frozenset[str] = frozenset()

    def _drop_cache(self) -> None:
        with self._lock:
            self._records = None

    def _load_locked(self) -> dict[str, ProactiveRecord]:
        if self._records is None:
            raw = self._load_json_from_path_parts(*_FILE, default={})
            records: dict[str, ProactiveRecord] = {}
            for chat_id, item in (raw if isinstance(raw, dict) else {}).items():
                if isinstance(item, dict):
                    records[str(chat_id)] = ProactiveRecord(
                        last_ts=coerce_finite_float(item.get("last_ts"), default=0.0, minimum=0.0),
                        day=str(item.get("day") or ""),
                        count=coerce_int(item.get("count"), default=0, minimum=0),
                        last_attempt_ts=coerce_finite_float(
                            item.get("last_attempt_ts"), default=0.0, minimum=0.0
                        ),
                        shared_life_ids=tuple(
                            str(v)
                            for v in (item.get("shared_life_ids") or [])
                            if isinstance(v, str)
                        )[-MAX_SHARED_LIFE_IDS:],
                        recent        = _recent(item.get("recent")),
                        spoken_offers = _spoken_offers(item.get("spoken_offers")),
                        rhythm        = _rhythm(item.get("rhythm")),
                        sending       = _sending(item.get("sending")),
                    )
            self._records = records
        return self._records

    def get(self, chat_id: str) -> ProactiveRecord:
        with self._lock:
            return self._load_locked().get(chat_id, ProactiveRecord())

    def record_attempt(self, chat_id: str, *, ts: float) -> None:
        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id, ProactiveRecord())
            records[chat_id] = replace(current, last_attempt_ts=ts)
            self._save_locked()

    def reserve(self, chat_id: str, key: str, *, now: float, day: str, limit: int) -> bool:
        """占私聊预算的消息 ``key`` 在 ``now`` 确认过了、正要发：占这个会话 ``day`` 这天的一次预算，返回占没占到。

        今天已经说过的次数，加上确认过、还没结算的（``SENDING_SECONDS`` 秒内确认的），少于 ``limit`` 才占得到：
        两个定时任务同一轮给同一个人各交出一条时，只有先确认的那条占得到最后一次。只改内存、记着待落盘，
        随下一次写入或关闭时的 ``flush`` 写下。
        """

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id, ProactiveRecord())
            sending = tuple(row for row in current.sending if now - row[1] < SENDING_SECONDS)
            if current.count_on(day) + len(sending) >= limit:
                return False
            records[chat_id] = replace(current, sending=(*sending, (key, now)))
            self._dirty = True
            return True

    def release(self, chat_id: str, key: str) -> None:
        """消息 ``key`` 结算了，不再占预算；没占过（不占预算的消息、会话已经被重置）时什么也不改。"""

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id)
            if current is None or all(row[0] != key for row in current.sending):
                return
            records[chat_id] = replace(
                current, sending=tuple(row for row in current.sending if row[0] != key)
            )
            self._dirty = True

    def record(
        self,
        chat_id: str,
        *,
        ts: float,
        day: str,
        shared_life_ids: Sequence[str]    = (),
        text: str                         = "",
        offers: Sequence[tuple[str, str]] = (),
    ) -> None:
        """记一次发出的主动开口（投递确认或结果未知）；``offers`` 是确认说出的素材（编号, 标题），之后等结局。"""

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id, ProactiveRecord())
            shared  = tuple(dict.fromkeys([*current.shared_life_ids, *shared_life_ids]))[
                -MAX_SHARED_LIFE_IDS:
            ]
            records[chat_id] = replace(
                current,
                last_ts         = ts,
                day             = day,
                count           = current.count_on(day) + 1,
                shared_life_ids = shared,
                recent          = (
                    (*current.recent, (ts, text[:RECENT_LINE_CHARS]))[-MAX_RECENT_LINES:]
                    if text
                    else current.recent
                ),
                spoken_offers=(
                    (*current.spoken_offers, (ts, tuple(offers)))
                    if offers
                    else current.spoken_offers
                ),
            )
            self._save_locked()

    def settle_offers(self, chat_id: str, spoken_at: Collection[float]) -> None:
        """这几次（按说出的时刻）说出的素材有了结局，不再等；会话在等结局期间被重置、已经没有记录的什么也不写。"""

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id)
            if current is None:
                return
            waiting = tuple(row for row in current.spoken_offers if row[0] not in spoken_at)
            records[chat_id] = replace(current, spoken_offers=waiting)
            self._save_locked()

    def count_rhythm(self, chat_ids: Iterable[str]) -> None:
        """之后只给这些会话键记节律（账本开着的）；每次定时检查重设。"""

        with self._lock:
            self._rhythm_keys = frozenset(chat_ids)

    def count_rhythm_for(self, chat_id: str, on: bool) -> None:
        """一本账刚开关：这个会话键马上开始（``on``）或停止记节律；停止时已记下的节律留着。"""

        with self._lock:
            keys              = self._rhythm_keys
            self._rhythm_keys = keys | {chat_id} if on else keys - {chat_id}

    def note_message(self, chat_id: str, *, weekday: int, hour: int) -> bool:
        """别人在这个会话里说了一句：节律表里这一格加一（只改内存）；返回记没记，账本关着的不记。"""

        with self._lock:
            if chat_id not in self._rhythm_keys:
                return False
            records = self._load_locked()
            current = records.get(chat_id, ProactiveRecord())
            table   = [list(row) for row in current.rhythm] or [
                [0] * RHYTHM_HOURS for _ in range(RHYTHM_DAYS)
            ]
            table[weekday][hour] += 1
            records[chat_id] = replace(current, rhythm=tuple(tuple(row) for row in table))
            self._dirty = True
            return True

    def forget(self, chat_id: str) -> None:
        """重置这个会话：它的开口记录、说过的话、等结局的素材、正要发的和节律整条删掉，也不再为它记节律
        （账本还开着的话，下一次定时检查的 ``count_rhythm`` 重新加上）。

        这个会话没有记录时也整份写回，备份写成同一份：更早一次写入可能把它留在了上一代的 ``.bak`` 里。
        写不成时抛出 ``OSError``，重试时再写一遍。
        """

        with self._lock:
            self._load_locked().pop(chat_id, None)
            self._rhythm_keys = self._rhythm_keys - {chat_id}
            self._save_locked(scrub_backup=True)

    def flush(self) -> None:
        """把内存里还没落盘的改动写下去（防抖落盘和关闭时调用）。"""

        with self._lock:
            if self._dirty:
                self._save_locked()

    def _save_locked(self, *, scrub_backup: bool = False) -> None:
        """整份写回；没写成时记着待落盘。``scrub_backup`` 的写入没成时抛出（见 ``StoreBase._save_json``）。"""

        self._dirty = not self._save_json_to_path_parts(
            *_FILE,
            data         = {key: asdict(value) for key, value in (self._records or {}).items()},
            scrub_backup = scrub_backup,
        )
