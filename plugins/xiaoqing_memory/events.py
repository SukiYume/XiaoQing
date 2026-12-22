"""第 1 层：只追加的原始记录。每个范围按月一个 JSONL 文件，读取时容忍损坏的行。

读取走内存缓存（按范围懒加载）；检索直接顺序扫描，不建索引。一个范围一把线程锁，追加在锁内
完成文件写入和缓存更新。已写下的记录只在隐去指定内容时改写（``redact``），整月文件原子替换。
"""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from core.sdk.address import is_group_scope
from core.shared.atomic_store import atomic_write_text, keyed_path_lock
from core.shared.text import redact

from .model import DAY, GLOBAL, Event, actor_id
from .text import clip, plain_fields

MAX_EVENT_TEXT = 2000
MAX_KEY_CHARS  = 160


def month_of(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m")


def clean_event(raw: Mapping[str, Any], scope: str, now: float) -> dict[str, Any] | None:
    """调用方给的一条事件（类型和来源已由调用方的写入权限查过）：文字为空时返回 ``None``。"""

    text = clip(raw.get("text"), MAX_EVENT_TEXT)
    if not text:
        return None
    ts = raw.get("ts") or now
    if not 0 < ts <= now + 300:
        ts = now
    actor_raw             = raw.get("actor") or {}
    actor: dict[str, Any] = {"role": actor_raw.get("role", "")}
    user_id               = actor_id(scope, actor_raw.get("user_id"))
    if user_id:
        # 群聊里用户自己的话按全局的人记，同一个人在不同通道说的话合在一起
        if is_group_scope(scope) and raw["origin"] == "user" and actor_raw.get("person_id"):
            user_id = actor_id(GLOBAL, actor_raw["person_id"]) or user_id
        actor["user_id"]   = actor_raw["user_id"]
        actor["person_id"] = user_id
    name = clip(actor_raw.get("name"), 32)
    if name:
        actor["name"] = name
    return {
        "ts"    : ts,
        "scope" : scope,
        "kind"  : raw["kind"],
        "actor" : actor,
        "origin": raw["origin"],
        "text"  : text,
        "refs"  : plain_fields(raw.get("refs") or {}),
        "key"   : raw.get("key", "")[:MAX_KEY_CHARS],
    }


class _ScopeLog:
    __slots__ = ("events", "keys", "by_seq")

    def __init__(self) -> None:
        self.events: list[Event]      = []
        self.keys: dict[str, int]     = {}
        self.by_seq: dict[int, Event] = {}

    def add(self, event: Event) -> None:
        self.events.append(event)
        self.by_seq[event.seq] = event
        if event.key:
            self.keys[event.key] = event.seq


class EventLog:
    def __init__(self, root: Path) -> None:
        self.root                        = root
        self._logs: dict[str, _ScopeLog] = {}

    # ── 内部 ──

    def _lock(self, scope: str) -> AbstractContextManager[None]:
        return keyed_path_lock(self._dir(scope))

    def _dir(self, scope: str) -> Path:
        return self.root / scope

    def _files(self, scope: str) -> list[Path]:
        directory = self._dir(scope)
        if not directory.is_dir():
            return []
        return sorted(path for path in directory.glob("*.jsonl") if path.is_file())

    def _load_locked(self, scope: str) -> _ScopeLog:
        log = self._logs.get(scope)
        if log is not None:
            return log
        log = _ScopeLog()
        for path in self._files(scope):
            with path.open(encoding="utf-8", errors="replace") as lines:
                for line in lines:
                    try:
                        event = Event(**json.loads(line))
                    except ValueError:
                        continue
                    if event.seq not in log.by_seq:
                        log.add(event)
        log.events.sort(key=lambda event: event.seq)
        self._logs[scope] = log
        return log

    @staticmethod
    def _append_lines(path: Path, lines: list[str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        prefix = ""
        if path.exists() and path.stat().st_size > 0:
            with path.open("rb") as handle:
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    # 上次写到一半的末行：先补一个换行，坏行读取时会被跳过。
                    prefix = "\n"
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(prefix + "".join(line + "\n" for line in lines))
            handle.flush()
            os.fsync(handle.fileno())

    # ── 读取 ──

    def events(self, scope: str) -> list[Event]:
        with self._lock(scope):
            return list(self._load_locked(scope).events)

    def after(self, scope: str, seq: int) -> list[Event]:
        with self._lock(scope):
            return [event for event in self._load_locked(scope).events if event.seq > seq]

    def get(self, scope: str, seq: int) -> Event | None:
        with self._lock(scope):
            return self._load_locked(scope).by_seq.get(seq)

    def by_key(self, scope: str, key: str) -> Event | None:
        with self._lock(scope):
            log = self._load_locked(scope)
            seq = log.keys.get(key)
            return log.by_seq.get(seq) if seq is not None else None

    def scopes(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(path.name for path in self.root.iterdir() if path.is_dir())

    # ── 写入 ──

    def append(
        self, scope: str, items: Iterable[dict[str, Any]], *, start_seq: int
    ) -> tuple[list[Event | None], int]:
        """按顺序追加；幂等键已存在的条目返回 ``None``。返回（每条的结果，下一个可用编号）。"""

        results     : list[Event | None]    = []
        by_file     : dict[Path, list[str]] = {}
        pending_keys: set[str]              = set()
        with self._lock(scope):
            log      = self._load_locked(scope)
            next_seq = max(start_seq, (log.events[-1].seq + 1) if log.events else 1)
            for item in items:
                key = item["key"]
                if key and (key in log.keys or key in pending_keys):
                    results.append(None)
                    continue
                event = Event(seq=next_seq, **item)
                next_seq += 1
                by_file.setdefault(self._dir(scope) / f"{month_of(event.ts)}.jsonl", []).append(
                    json.dumps(event.to_json(), ensure_ascii=False)
                )
                if key:
                    pending_keys.add(key)
                results.append(event)
            try:
                for path, lines in by_file.items():
                    self._append_lines(path, lines)
            except OSError:
                # 部分月份或末行可能已落盘，下次在锁内按文件恢复索引。
                self._logs.pop(scope, None)
                raise
            for event_result in results:
                if event_result is not None:
                    log.add(event_result)
        return results, next_seq

    def redact(self, scope: str, secrets: Sequence[str]) -> int:
        """把这个范围的事件里出现的 ``secrets`` 隐去（文字和附加字段），返回改写的条数。

        有改动的月份文件整份重写：先写同目录的临时文件再替换。
        """

        with self._lock(scope):
            log    = self._load_locked(scope)
            events = [
                replace(event, text=redact(event.text, secrets), refs=redact(event.refs, secrets))
                for event in log.events
            ]
            changed = {
                new.seq: new for old, new in zip(log.events, events, strict=True) if new != old
            }
            try:
                for month in {month_of(event.ts) for event in changed.values()}:
                    lines = [
                        json.dumps(event.to_json(), ensure_ascii=False) + "\n"
                        for event in events
                        if month_of(event.ts) == month
                    ]
                    atomic_write_text(self._dir(scope) / f"{month}.jsonl", "".join(lines))
            except OSError:
                # 可能只换掉了一部分月份，下次在锁内按文件恢复索引。
                self._logs.pop(scope, None)
                raise
            log.events = events
            log.by_seq.update(changed)
        return len(changed)

    def forget(self, scope: str) -> None:
        with self._lock(scope):
            self._logs.pop(scope, None)
            directory = self._dir(scope)
            if directory.is_dir():
                shutil.rmtree(directory)
            self._logs[scope] = _ScopeLog()

    def prune(self, scope: str, *, keep_days: int, now: float) -> set[int]:
        """删掉整月都早于保留期的文件，返回被删事件的编号。"""

        cutoff            = now - keep_days * DAY
        removed: set[int] = set()
        with self._lock(scope):
            for path in self._files(scope):
                month = path.stem
                year, number = (int(part) for part in month.split("-"))
                month_end = datetime(year + number // 12, number % 12 + 1, 1, tzinfo=UTC)
                if month_end.timestamp() > cutoff:
                    continue
                log  = self._load_locked(scope)
                gone = {event.seq for event in log.events if month_of(event.ts) == month}
                try:
                    path.unlink()
                except OSError:
                    continue
                removed |= gone
                log.events = [event for event in log.events if event.seq not in gone]
                for seq in gone:
                    event = log.by_seq.pop(seq, None)
                    if event is not None and event.key:
                        log.keys.pop(event.key, None)
        return removed
