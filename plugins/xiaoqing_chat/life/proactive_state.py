"""主动消息的会话配额、认领状态、待补报素材及已开启账本的活动时段。"""

from __future__ import annotations

import threading
from collections.abc import Collection, Iterable, Sequence
from dataclasses import asdict, dataclass, replace

from ..store_base import StoreBase, coerce_finite_float, coerce_int

_FILE               = ("life", "proactive_state.json")
MAX_SHARED_LIFE_IDS = 20
RHYTHM_DAYS         = 7  # 节律表的行：星期，周一为 0
RHYTHM_HOURS        = 24  # 节律表的列：当地时间的小时
# 同一会话被高优素材唤醒后，这么久内再来的唤醒不再记（秒）
WAKE_DEBOUNCE_SECONDS = 300.0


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
    pending_spoken : tuple[str, ...] = ()  # 已送达、账本尚未确认的素材 ID
    # 节律：rhythm[星期][小时] 是这个会话里别人在那个时段发的消息条数；没记过时为空。
    rhythm: tuple[tuple[int, ...], ...] = ()
    # 占私聊预算、确认过还没结算的消息（Outgoing.key, 确认的时刻）
    sending: tuple[tuple[str, float], ...] = ()
    settled: tuple[tuple[str, float], ...] = ()

    def count_on(self, day: str) -> int:
        return self.count if self.day == day else 0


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


def _pending_ids(item: dict[str, object]) -> tuple[str, ...]:
    ids = item.get("pending_spoken")
    if isinstance(ids, list):
        return tuple(dict.fromkeys(v for v in ids if isinstance(v, str)))
    # 旧记录的第三列是已说出的 (素材编号, 标题)。重复报送达不会重复消费账本素材。
    legacy = item.get("spoken_offers")
    return tuple(
        dict.fromkeys(
            offer[0]
            for row in (legacy if isinstance(legacy, list) else ())
            if isinstance(row, list) and len(row) == 3 and isinstance(row[2], list)
            for offer in row[2]
            if isinstance(offer, list) and len(offer) == 2 and isinstance(offer[0], str)
        )
    )


class ProactiveStateStore(StoreBase):
    def __init__(self) -> None:
        super().__init__()
        self._lock                                       = threading.Lock()
        self._records: dict[str, ProactiveRecord] | None = None
        # 内存里有还没落盘的改动：节律、正要发的消息，或者上次没写成的
        self._dirty = False
        # 账本开着、要记节律的会话键
        self._rhythm_keys: frozenset[str] = frozenset()
        self._switches: dict[str, int]    = {}
        # 高优唤醒：会话键 → 上次记下唤醒的时刻；唤醒了还没检查的；正在检查的
        self._woken_at: dict[str, float] = {}
        self._woken: set[str]            = set()
        self._checking: set[str]         = set()

    def _drop_cache(self) -> None:
        with self._lock:
            self._records = None

    def _load_locked(self) -> dict[str, ProactiveRecord]:
        if self._records is None:
            raw                                 = self._load_shared(*_FILE)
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
                        pending_spoken = _pending_ids(item),
                        rhythm         = _rhythm(item.get("rhythm")),
                        sending        = _sending(item.get("sending")),
                        settled        = _sending(item.get("settled")),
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

    def reserve(
        self,
        chat_id: str,
        key: str,
        *,
        now: float,
        day: str,
        limit: int,
        cooldown: float | None = None,
    ) -> bool:
        """确认前占用当天预算，重叠的定时回调共享同一份剩余次数。"""

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id, ProactiveRecord())
            sending = current.sending
            if cooldown is not None and (sending or now - current.last_ts < cooldown):
                return False
            if current.count_on(day) + len(sending) >= limit:
                return False
            records[chat_id] = replace(current, sending=(*sending, (key, now)))
            self._save_locked()
            if self._dirty:
                raise OSError("could not persist the delivery reservation")
            return True

    def release(self, chat_id: str, key: str) -> None:
        """消息 ``key`` 结算了，不再占预算；没占过（不占预算的消息、会话已经被重置）时什么也不改。"""

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id)
            if current and any(row[0] == key for row in current.sending):
                records[chat_id] = replace(
                    current, sending=tuple(row for row in current.sending if row[0] != key)
                )
                self._dirty = True
            if self._dirty:
                self._save_locked()
                if self._dirty:
                    raise OSError("could not persist the released reservation")

    def record(
        self,
        chat_id: str,
        *,
        ts: float,
        day: str,
        shared_life_ids: Sequence[str]    = (),
        offers: Sequence[tuple[str, str]] = (),
        delivery_key: str                 = "",
    ) -> None:
        """按回执幂等记录主动消息和需要补报的素材。"""

        with self._lock:
            records = self._load_locked()
            current = records.get(chat_id, ProactiveRecord())
            if delivery_key and any(key == delivery_key for key, _ in current.settled):
                if self._dirty:
                    self._save_locked()
                    if self._dirty:
                        raise OSError("could not persist delivery accounting")
                return
            settled = tuple(row for row in current.settled if ts - row[1] < 30 * 86400)
            shared  = tuple(dict.fromkeys([*current.shared_life_ids, *shared_life_ids]))[
                -MAX_SHARED_LIFE_IDS:
            ]
            records[chat_id] = replace(
                current,
                settled         = (*settled, (delivery_key, ts)) if delivery_key else settled,
                sending         = tuple(row for row in current.sending if row[0] != delivery_key),
                last_ts         = ts,
                day             = day,
                count           = current.count_on(day) + 1,
                shared_life_ids = shared,
                pending_spoken  = tuple(
                    dict.fromkeys((*current.pending_spoken, *(key for key, _ in offers)))
                ),
            )
            self._save_locked()
            if delivery_key and self._dirty:
                raise OSError("could not persist delivery accounting")

    def acknowledge_offers(self, chat_id: str, ids: Collection[str]) -> None:
        with self._lock:
            records = self._load_locked()
            if current := records.get(chat_id):
                pending = tuple(key for key in current.pending_spoken if key not in ids)
                if pending != current.pending_spoken:
                    records[chat_id] = replace(current, pending_spoken=pending)
                    self._save_locked()

    def count_rhythm(self, chat_ids: Iterable[str]) -> None:
        """之后只给这些会话键记节律（账本开着的）；每次定时检查重设。"""

        with self._lock:
            self._rhythm_keys = frozenset(chat_ids)

    def switch_revision(self, chat_id: str) -> int:
        with self._lock:
            return self._switches.get(chat_id, 0)

    def count_rhythm_for(self, chat_id: str, on: bool) -> None:
        """一本账刚开关：这个会话键马上开始（``on``）或停止记节律；停止时已记下的节律留着。"""

        with self._lock:
            self._switches[chat_id] = self._switches.get(chat_id, 0) + 1
            keys                    = self._rhythm_keys
            self._rhythm_keys       = keys | {chat_id} if on else keys - {chat_id}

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

    def wake(self, chat_id: str, *, now: float) -> bool:
        """账本刚收下这个会话的一条高优素材：记下它等高优检查（只改内存）；``WAKE_DEBOUNCE_SECONDS`` 内记过、
        或正在检查时不再记。返回记没记。"""

        with self._lock:
            last = self._woken_at.get(chat_id)
            if chat_id in self._checking or (
                last is not None and now - last < WAKE_DEBOUNCE_SECONDS
            ):
                return False
            self._woken_at[chat_id] = now
            self._woken.add(chat_id)
            return True

    def take_woken(self) -> frozenset[str]:
        """取走唤醒了、还没检查的会话键。"""

        with self._lock:
            woken = frozenset(self._woken)
            self._woken.clear()
            return woken

    def begin_check(self, chat_id: str) -> bool:
        """开始检查这个会话；它已经在另一次检查里时返回 False，这次不看。"""

        with self._lock:
            if chat_id in self._checking:
                return False
            self._checking.add(chat_id)
            return True

    def end_check(self, chat_id: str) -> None:
        with self._lock:
            self._checking.discard(chat_id)

    def forget(self, chat_id: str) -> None:
        """清空会话，备份同步清除；更早的备份可能仍留有该会话的记录。"""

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
