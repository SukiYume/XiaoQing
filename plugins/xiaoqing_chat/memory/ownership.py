"""身份认领时在同一事务里转移私聊历史、记忆队列和会话状态。"""

from __future__ import annotations

import threading
import time
from copy import deepcopy
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from core.sdk.interfaces import OwnerMigration
from core.shared.atomic_store import AtomicJsonStore, keyed_path_lock

from ..expression.bw_jargon_store import JargonRecord
from ..life.proactive_state import MAX_SHARED_LIFE_IDS, ProactiveRecord
from ..runtime_state import ChatRuntimeState
from ..store_base import get_profile_generation, profile_generation_path
from .client import event_key, message_event, outbox_for
from .memory import (
    MAX_CACHED_MESSAGES_PER_CHAT,
    StoredMessage,
    _serialize_message,
    history_order_key,
)

LocalIds = dict[tuple[str, str], str]


def _history(plan: OwnerMigration, root: Path, state: ChatRuntimeState, ids: LocalIds) -> int:
    source, target = plan.source_scope, plan.target_scope
    store  = state.memory_store
    scopes = (target, source)
    with store._sync_lock:
        locks = [store._write_locks.setdefault(scope, threading.Lock()) for scope in sorted(scopes)]
    for lock in locks:
        plan.locks.enter_context(lock)
    plan.locks.enter_context(store._sync_lock)
    box = outbox_for(root)
    plan.locks.enter_context(box._lock)
    data  = deepcopy(box._load())
    count = len(store.get(source)) + int(source in data["chats"])
    if not count or not plan.merge:
        return count

    generations = {scope: get_profile_generation(root, scope) for scope in scopes}
    entries     = {scope: box._entry(scope, generations[scope]) for scope in scopes}
    rows        = [(scope, m) for scope in scopes for m in store.get(scope)]
    rows.sort(key=lambda row: history_order_key(row[1]))
    last = max(
        (
            int(m.local_id[1:])
            for _, m in rows
            if m.local_id.startswith("m") and m.local_id[1:].isdecimal()
        ),
        default=0,
    )
    history: list[StoredMessage] = []
    pushed : list[str]           = []
    generation                   = str(time.time_ns())
    for index, (scope, old) in enumerate(rows, last + 1):
        new = replace(old, local_id=f"m{index}")
        history.append(new)
        ids[scope, old.local_id] = new.local_id
        if event_key(old) in entries[scope].get("pushed", []):
            pushed.append(event_key(new))
    overflow = [event for entry in entries.values() for event in entry.get("events", [])]
    for message in history[:-MAX_CACHED_MESSAGES_PER_CHAT]:
        key = event_key(message)
        if key not in pushed and (event := message_event(message, key, message.name)):
            overflow.append(event)
    data["chats"].pop(source, None)
    data["chats"][target] = {
        "generation": generation,
        "pushed"    : pushed,
        "events"    : overflow,
        "ops"       : [op for entry in entries.values() for op in entry.get("ops", [])],
        "at"        : time.time(),
    }
    plan.json(box._store.path, data, backup=True)
    for scope in scopes:
        plan.stage(profile_generation_path(root, scope), generation.encode())
    for suffix in (".json", ".json.bak"):
        plan.stage(root / (source + suffix), None)
    if history:
        plan.json(
            root / (target + ".json"),
            [_serialize_message(m) for m in history[-MAX_CACHED_MESSAGES_PER_CHAT:]],
            backup=True,
        )

    def refresh() -> None:
        box._data    = data
        box._unsaved = False
        for scope in scopes:
            store._messages.pop(scope, None)
            store._dirty.discard(scope)
            store._tombstones.discard(scope)
            store._generations[scope] = store._generations.get(scope, 0) + 1
            state.clear_transient_chat_state(scope)

    plan.after.append(refresh)
    return count


def _combine(a: ProactiveRecord, b: ProactiveRecord) -> ProactiveRecord:
    day    = max(a.day, b.day)
    rhythm = a.rhythm or b.rhythm
    if a.rhythm and b.rhythm:
        rhythm = tuple(
            tuple(x + y for x, y in zip(left, right, strict=True))
            for left, right in zip(a.rhythm, b.rhythm, strict=True)
        )
    return ProactiveRecord(
        day             = day,
        count           = a.count_on(day) + b.count_on(day),
        rhythm          = rhythm,
        last_ts         = max(a.last_ts, b.last_ts),
        last_attempt_ts = max(a.last_attempt_ts, b.last_attempt_ts),
        recent_offers   = tuple(
            sorted((*a.recent_offers, *b.recent_offers), key=lambda row: row[2])[-20:]
        ),
        shared_life_ids=tuple(dict.fromkeys(a.shared_life_ids + b.shared_life_ids))[
            -MAX_SHARED_LIFE_IDS:
        ],
        pending_spoken = tuple(dict.fromkeys(a.pending_spoken + b.pending_spoken)),
        sending        = a.sending + b.sending,
        settled        = a.settled + b.settled,
    )


def _life(plan: OwnerMigration, root: Path, state: ChatRuntimeState, ids: LocalIds) -> int:
    source, target = plan.source_scope, plan.target_scope
    store = state.proactive_state
    plan.locks.enter_context(store._lock)
    records = store._load_locked()
    count   = int(source in records)
    if plan.merge:
        if source in records:
            records         = records.copy()
            records[target] = _combine(records.get(target, ProactiveRecord()), records.pop(source))
            plan.json(
                root / "proactive_state.json",
                {key: asdict(row) for key, row in records.items()},
                backup=True,
            )
        plan.after.append(lambda: store._owner_merged_locked(source, target, records))
    log = state.push_log
    plan.locks.enter_context(log._lock)
    rows = log._load_locked().copy()
    count += len(rows.get(source, []))
    if plan.merge and (source in rows or (ids and target in rows)):
        combined = [
            replace(p, local_id=ids.get((scope, p.local_id), p.local_id))
            for scope in (target, source)
            for p in rows.pop(scope, [])
        ]
        rows[target] = sorted(combined, key=lambda p: p.ts)
        plan.json(
            root / "push_log.json",
            {key: [asdict(p) for p in pushes] for key, pushes in rows.items()},
            backup=True,
        )
        plan.after.append(lambda: setattr(log, "_rows", rows))
    path = root / "watch_requests.json"
    plan.locks.enter_context(keyed_path_lock(path))
    table: dict[str, list[dict[str, Any]]] = AtomicJsonStore(path).read_shared({})
    requests = [p for people in table.values() for p in people if p.get("chat_id") == source]
    if plan.merge and requests:
        for person in requests:
            person["chat_id"] = target
        plan.json(path, table, backup=True)
    return count + len(requests)


def _learner(plan: OwnerMigration, root: Path, state: ChatRuntimeState) -> int:
    source, target = plan.source_scope, plan.target_scope
    count = 0
    for name in ("expressions", "jargon"):
        path = root / f"{name}.json"
        plan.locks.enter_context(keyed_path_lock(path))
        rows: list[dict[str, Any]] = AtomicJsonStore(path).read_shared([])
        if name == "expressions":
            changed = [row for row in rows if row.get("chat_id") == source]
            count += len(changed)
            if plan.merge and changed:
                for row in changed:
                    row["chat_id"] = target
                plan.json(path, rows, backup=True)
            continue

        jargon                          = state.bw_jargon_store
        merged: dict[str, JargonRecord] = {}
        changed_count                   = 0
        for row in rows:
            record = jargon._parse(row)
            if record is None:
                continue
            counts = jargon._count_map(record.chat_id_counts)
            if record.scope_chat_id == source or source in counts:
                changed_count += 1
                if record.scope_chat_id == source:
                    record.scope_chat_id = target
                if source in counts:
                    counts[target]        = counts.get(target, 0) + counts.pop(source)
                    record.chat_id_counts = jargon._count_pairs(counts)
            key         = jargon._key(record)
            merged[key] = jargon._merge_record(merged.get(key), None, record)
        count += changed_count
        if plan.merge and changed_count:
            plan.json(path, [asdict(record) for record in merged.values()], backup=True)
    tracker = state.bw_tracker_store
    plan.locks.enter_context(tracker._lock)
    path = root / "reflect_trackers.json"
    plan.locks.enter_context(keyed_path_lock(path))
    queues: dict[str, list[dict[str, Any]]] = AtomicJsonStore(path).read_shared({})
    if source in queues:
        count += len(queues[source])
        if plan.merge:
            queues.setdefault(target, []).extend(
                dict(item, operator_chat_id=target) for item in queues.pop(source)
            )
            plan.json(path, queues, backup=True)
            plan.after.append(lambda: setattr(tracker, "_cache", None))
    path = root / "message_recorder.json"
    plan.locks.enter_context(keyed_path_lock(path))
    times = state.bw_recorder._last_times().copy()
    if source in times:
        count += 1
        if plan.merge:
            times[target] = max(times.get(target, 0), times.pop(source))
            plan.json(path, {"last_extraction_time": times}, backup=True)
            plan.after.append(state.bw_recorder._drop_cache)
    return count


def _stickers(plan: OwnerMigration, path: Path) -> int:
    """只在副账号私聊里收来的表情，绑定后归主账号的私聊使用。"""

    plan.locks.enter_context(keyed_path_lock(path))
    index: dict[str, Any] = AtomicJsonStore(path).read_shared({})
    rows                  = [
        row
        for row in index.get("entries", {}).values()
        if plan.source_scope in row.get("source_chat_ids", [])
    ]
    if plan.merge and rows:
        for row in rows:
            scopes                 = {plan.target_scope, *row["source_chat_ids"]}
            row["source_chat_ids"] = sorted(scopes - {plan.source_scope})
        plan.json(path, index, backup=True)
    return len(rows)


def migrate(plan: OwnerMigration, root: Path, state: ChatRuntimeState) -> int:
    ids: LocalIds = {}
    for scope in (plan.source_scope, plan.target_scope):
        plan.locks.enter_context(keyed_path_lock(profile_generation_path(root, scope)))
    return (
        _history(plan, root, state, ids)
        + _life(plan, root / "life", state, ids)
        + _learner(plan, root / "bw_learner", state)
        + _stickers(plan, root / "media" / "library" / "index.json")
    )
