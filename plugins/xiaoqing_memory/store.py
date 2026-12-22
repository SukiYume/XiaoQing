"""记忆插件的存储：事件日志、按范围的笔记与页面文件、状态文件（编号、代际、水位、预算、统计）。

笔记和页面按范围懒加载进内存，写入用 Core 的原子写入。调用方报上来的使用次数只改内存，
随定时检查和关闭时一起落盘。所有内存结构由一把可重入锁保护；跨步骤的整理另用按范围的异步锁。
"""

from __future__ import annotations

import copy
import json
import threading
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from core.sdk.address import is_group_scope
from core.sdk.interfaces import OwnerMigration
from core.sdk.plugin_base import load_json, write_json
from core.shared.lifecycle import AsyncKeyedLockPool
from core.shared.text import redact

from .events import EventLog, month_of
from .model import GLOBAL, Note, Page, PageLine
from .scopes import valid_scope

STATS_DAYS = 14


# 忘掉的笔记记这么久：只为挡住删除时正在进行的那一轮整理，模型调用不会拖过这个时间。
_FORGOTTEN_KEEP_SECONDS = 3600.0


def _scope_state() -> dict[str, Any]:
    return {
        "next_seq"     : 1,
        "generation"   : 0,
        "watermark"    : 0,
        "last_event_at": 0.0,
    }


class MemoryStore:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir                           = data_dir
        self.events                             = EventLog(data_dir / "events")
        self.locks                              = AsyncKeyedLockPool()
        self._lock                              = threading.RLock()
        self._notes: dict[str, dict[str, Note]] = {}
        self._pages: dict[str, dict[str, Page]] = {}
        self._dirty_notes: set[str]             = set()
        # 被忘掉的笔记（范围, ID）→ 忘掉的时刻。删除时正在进行的整理稍后才写回，靠它认出不该写回的。
        self._forgotten: dict[tuple[str, str], float] = {}
        self._state                                   = self._load_state()

    # ── 文件 ──

    def _state_path(self) -> Path:
        return self.data_dir / "state.json"

    def _notes_path(self, scope: str) -> Path:
        return self.data_dir / "notes" / f"{scope}.json"

    def _pages_path(self, scope: str) -> Path:
        return self.data_dir / "pages" / f"{scope}.json"

    def _write_state(self) -> None:
        write_json(self._state_path(), self._state)

    def _load_state(self) -> dict[str, Any]:
        raw: dict[str, Any] = load_json(self._state_path(), {})
        return {
            "scopes": raw.get("scopes", {}),
            "budget": raw.get("budget", {}),
            "stats" : raw.get("stats", {}),
            "verify": raw.get("verify", {}),
        }

    # ── 状态 ──

    def scope_state(self, scope: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._state["scopes"].get(scope) or _scope_state())

    def update_scope(self, scope: str, **changes: Any) -> None:
        with self._lock:
            current = self._state["scopes"].setdefault(scope, _scope_state())
            current.update(changes)
            self._write_state()

    def generation(self, scope: str) -> int:
        return int(self.scope_state(scope)["generation"])

    def known_scopes(self) -> list[str]:
        with self._lock:
            found = set(self._state["scopes"])
        found.update(self.events.scopes())
        for folder in ("notes", "pages"):
            directory = self.data_dir / folder
            if directory.is_dir():
                found.update(path.stem for path in directory.glob("*.json"))
        return sorted(scope for scope in found if valid_scope(scope))

    def reserve_calls(self, day: str, limit: int, *, force: bool = False) -> bool:
        """先占一次模型调用的预算并落盘再调用；失败不退还。``force`` 只记账不拦。"""

        with self._lock:
            budget = self._state["budget"]
            if budget.get("day") != day:
                budget.clear()
                budget.update({"day": day, "used": 0})
            if not force and budget["used"] >= limit:
                return False
            budget["used"] += 1
            self._write_state()
            return True

    def calls_used(self, day: str) -> int:
        with self._lock:
            budget = self._state["budget"]
            return budget["used"] if budget.get("day") == day else 0

    def bump(self, day: str, counters: Mapping[str, int | float], *, save: bool = False) -> None:
        with self._lock:
            stats = self._state["stats"]
            today = stats.setdefault(day, {})
            for name, value in counters.items():
                if value:
                    today[name] = today.get(name, 0) + value
            for old in sorted(stats)[:-STATS_DAYS]:
                stats.pop(old, None)
            if save:
                self._write_state()

    def stats(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {day: dict(values) for day, values in self._state["stats"].items()}

    def last_verified_day(self) -> str:
        with self._lock:
            last_day: str = self._state["verify"].get("last_day", "")
            return last_day

    def mark_verified(self, day: str) -> None:
        with self._lock:
            self._state["verify"]["last_day"] = day
            self._write_state()

    # ── 笔记 ──

    def _notes_locked(self, scope: str) -> dict[str, Note]:
        notes = self._notes.get(scope)
        if notes is None:
            rows: list[dict[str, Any]] = load_json(self._notes_path(scope), [])
            notes                      = {row["id"]: Note.from_json(row) for row in rows}
            self._notes[scope]         = notes
        return notes

    def _write_notes(self, scope: str, notes: Mapping[str, Note]) -> None:
        write_json(self._notes_path(scope), [note.to_json() for note in notes.values()])
        self._dirty_notes.discard(scope)

    def notes(self, scope: str) -> dict[str, Note]:
        with self._lock:
            return dict(self._notes_locked(scope))

    def note(self, scope: str, note_id: str) -> Note | None:
        with self._lock:
            return self._notes_locked(scope).get(note_id)

    def find_note(self, note_id: str) -> Note | None:
        for scope in self.known_scopes():
            note = self.note(scope, note_id)
            if note is not None:
                return note
        return None

    def notes_for(self, scopes: Iterable[str]) -> dict[str, Note]:
        merged: dict[str, Note] = {}
        with self._lock:
            for scope in dict.fromkeys(scopes):
                merged.update(self._notes_locked(scope))
        return merged

    def put_notes(self, scope: str, notes: Iterable[Note]) -> None:
        """写入笔记。出自已被忘掉的内容的不写（见 ``_from_forgotten_locked``）。"""

        with self._lock:
            current = self._notes_locked(scope).copy()
            changed = False
            for note in notes:
                if note.scope != scope:
                    raise ValueError("note scope mismatch")
                if self._from_forgotten_locked(scope, note):
                    continue
                if note.subject.startswith("person:"):
                    note = note.with_changes(
                        data={**note.data, "person_id": note.subject.removeprefix("person:")}
                    )
                current[note.id] = note
                changed          = True
            if changed:
                self._write_notes(scope, current)
                self._notes[scope] = current

    def put_consolidated(self, scope: str, notes: Iterable[Note], *, generation: int) -> bool:
        """整理把笔记写回；范围在这期间被清空（代际变了）时一条都不写，返回 ``False``。"""

        with self._lock:
            if self.generation(scope) != generation:
                return False
            self.put_notes(scope, notes)
            return True

    def _from_forgotten_locked(self, scope: str, note: Note) -> bool:
        """这条笔记出自已被忘掉的内容，不该写入。

        删除时可能有整理正等着模型返回，也可能有还没整理的旧消息；它们稍后写下的东西是照删除
        之前的内容来的。三种情况：笔记自己被忘掉了；它要替换的那条被忘掉了（改口时换了新 ID）；
        它说的是一个被忘掉的人，依据是忘掉之前说的话。
        """

        if (scope, note.id) in self._forgotten:
            return True
        if note.supersedes and (scope, note.supersedes) in self._forgotten:
            return True
        cutoff = (
            self._state["scopes"].get(scope, {}).get("forgotten_subjects", {}).get(note.subject)
        )
        return bool(cutoff) and note.said_at() <= cutoff

    def forget_notes(self, scope: str, ids: Iterable[str]) -> int:
        """忘掉这些笔记：删除，页面上照它们写的行和简介一起去掉；之后也不会被写回。"""

        with self._lock:
            wanted  = list(ids)
            removed = self.remove_notes(scope, wanted)
            self._mark_forgotten_locked(scope, wanted)
            self.scrub_pages(scope, wanted)
            return removed

    def forget_subject(self, scope: str, subject: str) -> int:
        """忘掉一个人：删掉关于他的笔记和他的页面，别的页面上引用这些笔记的行一起去掉。

        记下这一刻：依据早于它的、关于他的笔记之后不再写入（正在进行的整理、还没整理的旧消息）。
        他之后再说的话照常记。
        """

        with self._lock:
            ids = [
                note.id for note in self._notes_locked(scope).values() if note.subject == subject
            ]
            removed = self.forget_notes(scope, ids)
            self.drop_pages(scope, [subject])
            state = self._state["scopes"].setdefault(scope, _scope_state())
            state.setdefault("forgotten_subjects", {})[subject] = time.time()
            self._write_state()
            return removed

    def _mark_forgotten_locked(self, scope: str, ids: Iterable[str]) -> None:
        now    = time.time()
        cutoff = now - _FORGOTTEN_KEEP_SECONDS
        for key in [key for key, at in self._forgotten.items() if at < cutoff]:
            del self._forgotten[key]
        for note_id in ids:
            self._forgotten[(scope, note_id)] = now

    def remove_notes(self, scope: str, ids: Iterable[str]) -> int:
        with self._lock:
            current = self._notes_locked(scope)
            removed = [note_id for note_id in ids if current.pop(note_id, None) is not None]
            if removed:
                self._write_notes(scope, current)
            return len(removed)

    def mark_used(self, notes: Iterable[Note], now: float) -> None:
        """取用进常驻块的笔记记一次使用；只改内存，随下一次落盘保存。"""

        with self._lock:
            for note in notes:
                current = self._notes_locked(note.scope)
                if note.id in current:
                    old              = current[note.id]
                    current[note.id] = old.with_changes(
                        last_used_at=now, use_count=old.use_count + 1
                    )
                    self._dirty_notes.add(note.scope)

    def flush(self) -> None:
        with self._lock:
            for scope in list(self._dirty_notes):
                self._write_notes(scope, self._notes[scope])
            self._write_state()

    # ── 页面 ──

    def _pages_locked(self, scope: str) -> dict[str, Page]:
        pages = self._pages.get(scope)
        if pages is None:
            rows: dict[str, dict[str, Any]] = load_json(self._pages_path(scope), {})
            pages = {subject: Page.from_json(row) for subject, row in rows.items()}
            self._pages[scope] = pages
        return pages

    def _write_pages(self, scope: str, pages: Mapping[str, Page]) -> None:
        write_json(
            self._pages_path(scope), {subject: page.to_json() for subject, page in pages.items()}
        )

    def pages(self, scope: str) -> dict[str, Page]:
        with self._lock:
            return dict(self._pages_locked(scope))

    def page(self, scope: str, subject: str) -> Page | None:
        with self._lock:
            return self._pages_locked(scope).get(subject)

    def put_page(self, page: Page) -> Page | None:
        """写入页面，返回实际写下的那一份。

        引用了已被忘掉的笔记的行和简介先去掉（页面是照删除之前的笔记写的）；一点不剩时不写，
        返回 ``None``。
        """

        with self._lock:
            forgotten = {
                note_id for (scope, note_id) in self._forgotten if scope in (page.scope, GLOBAL)
            }
            gone = forgotten & page.note_ids()
            kept = page.without_notes(gone) if gone else page
            if kept is None:
                return None
            pages               = self._pages_locked(kept.scope)
            pages[kept.subject] = kept
            self._write_pages(kept.scope, pages)
            return kept

    def drop_pages(self, scope: str, subjects: Iterable[str]) -> None:
        """删掉这些对象的页面。"""

        with self._lock:
            pages   = self._pages_locked(scope)
            removed = [subject for subject in subjects if pages.pop(subject, None) is not None]
            if removed:
                self._write_pages(scope, pages)

    def scrub_pages(self, scope: str, note_ids: Collection[str]) -> None:
        """这些笔记删掉了：这个范围的页面上引用它们的行和简介一起去掉，空了的页面删除。"""

        with self._lock:
            pages   = self._pages_locked(scope)
            changed = False
            for subject, page in list(pages.items()):
                kept = page.without_notes(note_ids)
                if kept is page:
                    continue
                changed = True
                if kept is None:
                    del pages[subject]
                else:
                    pages[subject] = kept
            if changed:
                self._write_pages(scope, pages)

    # ── 隐去 ──

    def redact(self, scope: str, secrets: Sequence[str]) -> int:
        """把这个范围里已经存下的 ``secrets`` 隐去：事件、笔记的文字、摘录和附加字段、页面的简介和各行。
        返回改写的记录数。"""

        with self._lock:
            count = self.events.redact(scope, secrets)
            notes = []
            for note in self._notes_locked(scope).values():
                hidden = note.with_changes(
                    text  = redact(note.text, secrets),
                    quote = redact(note.quote, secrets),
                    data  = redact(note.data, secrets),
                )
                if hidden != note:
                    notes.append(hidden)
            self.put_notes(scope, notes)
            pages: dict[str, Page] = {}
            for subject, page in self._pages_locked(scope).items():
                shown = replace(
                    page,
                    brief    = redact(page.brief, secrets),
                    sections = {
                        name: tuple(
                            PageLine(redact(line.text, secrets), line.note_ids) for line in lines
                        )
                        for name, lines in page.sections.items()
                    },
                )
                if shown != page:
                    pages[subject] = shown
            if pages:
                self._pages_locked(scope).update(pages)
                self._write_pages(scope, self._pages_locked(scope))
            return count + len(notes) + len(pages)

    # ── 清空 ──

    def forget_scope(self, scope: str) -> int:
        """清空一个范围：代际加一，删掉事件、笔记和页面，以及从这里记进 ``global`` 的自我记录；
        ``global`` 的页面上照这些自我记录写的行和简介一起去掉。

        状态里这个范围的一项留着：清空时可能有整理正等着模型返回，它开始时记下了代际、提交前核对；
        删掉这一项代际会回到 0，第一次清空前开始的整理记下的也是 0，就会照常写回。
        """

        with self._lock:
            state = self._state["scopes"].setdefault(scope, _scope_state())
            state["generation"] += 1
            state["watermark"] = 0
            state["unparsed"]  = None
            # 整个范围清空后，旧消息已经都不在了，不必再记着谁被忘掉过。
            state["forgotten_subjects"] = {}
            state["last_event_at"]      = 0.0
            state["topics"]             = []
            self._mark_forgotten_locked(scope, list(self._notes_locked(scope)))
            self._notes[scope] = {}
            self._pages[scope] = {}
            # 取用次数还没落盘的也不再写：否则下次落盘会写出一个以这个范围命名的空笔记文件
            self._dirty_notes.discard(scope)
            for folder in ("notes", "pages"):
                (self.data_dir / folder / f"{scope}.json").unlink(missing_ok=True)
            shared = self._notes_locked(GLOBAL)
            gone   = [
                note_id
                for note_id, note in shared.items()
                if note.data.get("origin_scope") == scope
            ]
            for note_id in gone:
                del shared[note_id]
            self._write_notes(GLOBAL, shared)
            self._mark_forgotten_locked(GLOBAL, gone)
            self.scrub_pages(GLOBAL, gone)
            self._write_state()
            generation = state["generation"]
        self.events.forget(scope)
        return int(generation)

    def _merge_pages(
        self, scope: str, destination: str, alias_subject: str, primary_subject: str
    ) -> tuple[dict[str, dict[str, Any]], int]:
        pages = (
            {subject: page.to_json() for subject, page in self.pages(destination).items()}
            if scope != destination
            else {}
        )
        page_count = 0
        for subject, page in self.pages(scope).items():
            row = page.to_json()
            if subject == alias_subject:
                row["subject"] = primary_subject
            row["scope"] = destination
            other        = pages.get(row["subject"])
            if other:
                row["brief"] = "\n".join(
                    dict.fromkeys(filter(None, (other["brief"], row["brief"])))
                )
                for key in ("brief_note_ids", "names"):
                    row[key] = list(dict.fromkeys([*other[key], *row[key]]))
                for section, lines in other["sections"].items():
                    row["sections"][section] = [*lines, *row["sections"].get(section, [])]
            pages[row["subject"]] = row
            page_count += int(scope != destination or subject == alias_subject)
        return pages, page_count

    def migrate_owner(self, migration: OwnerMigration) -> int:
        migration.locks.enter_context(self._lock)
        source, target = migration.source_scope, migration.target_scope
        groups = [scope for scope in self.known_scopes() if is_group_scope(scope)]

        count             = 0
        changed: set[str] = set()
        state             = copy.deepcopy(self._state)
        alias_subject     = "person:" + migration.alias
        primary_subject   = "person:" + migration.primary
        for scope in [source, *groups]:
            private     = scope == source
            destination = target if private else scope
            old_events  = self.events.events(scope)
            new_events  = self.events.events(destination) if private else []
            next_seq    = max(
                [
                    self.scope_state(destination)["next_seq"],
                    *(event.seq + 1 for event in new_events),
                ]
            )
            keys        = {event.key for event in new_events}
            seqs        = {}
            rows        = [event.to_json() for event in new_events]
            event_count = 0
            for event in old_events:
                row   = event.to_json()
                actor = row["actor"]
                mine  = actor.get("person_id") == migration.alias
                if mine:
                    actor["person_id"] = migration.primary
                if private:
                    row["scope"]    = target
                    seqs[event.seq] = next_seq
                    row["seq"]      = next_seq
                    next_seq += 1
                    if row["key"] and row["key"] in keys:
                        row["key"] = f"{source}:{event.seq}:{row['key']}"
                event_count += int(private or mine)
                rows.append(row)
            notes      = self.notes(destination) if private else {}
            note_count = 0
            # 引用的原话已经过了保留期的，在目标私聊里也占一个编号：照样查不到，不会指到那里的别的消息。
            pruned = sorted(
                {
                    ref["seq"]
                    for note in self.notes(scope).values()
                    for ref in note.sources
                    if private and ref.get("scope") == source
                }
                - set(seqs)
            )
            seqs.update(zip(pruned, range(next_seq, next_seq + len(pruned)), strict=True))
            next_seq += len(pruned)
            for note in self.notes(scope).values():
                mine = note.subject == alias_subject
                if mine:
                    data = {**note.data, "person_id": migration.primary}
                    note = note.with_changes(subject=primary_subject, data=data)
                if private:
                    refs = tuple(
                        {**ref, "scope": target, "seq": seqs[ref["seq"]]}
                        if ref.get("scope") == source
                        else ref
                        for ref in note.sources
                    )
                    note = note.with_changes(scope=target, sources=refs)
                if migration.merge and note.id in notes and notes[note.id] != note:
                    raise ValueError("同编号记忆内容冲突，保留双方记录。")
                notes[note.id] = note
                note_count += int(private or mine)
            pages, page_count = self._merge_pages(
                scope, destination, alias_subject, primary_subject
            )
            count += event_count + note_count + page_count
            if not migration.merge or not (event_count or note_count or page_count):
                continue
            changed.update((scope, destination))
            if event_count:
                by_file: dict[Path, list[str]] = {}
                for row in rows:
                    path = self.events.root / destination / (month_of(row["ts"]) + ".jsonl")
                    by_file.setdefault(path, []).append(json.dumps(row, ensure_ascii=False))
                for path, lines in by_file.items():
                    migration.stage(path, ("\n".join(lines) + "\n").encode())
                if private:
                    for path in self.events._files(source):
                        migration.stage(path, None)
            if note_count:
                migration.json(
                    self._notes_path(destination), [note.to_json() for note in notes.values()]
                )
            if page_count:
                migration.json(self._pages_path(destination), pages)
            if private:
                for path in (self._pages_path(source), self._notes_path(source)):
                    migration.stage(path, None)
            # 忘掉一个人的时刻跟着账号走，那之前说的话合并后也不再写入
            moved  = state["scopes"].setdefault(scope, _scope_state()).pop("forgotten_subjects", {})
            record = state["scopes"].setdefault(destination, _scope_state())
            marks  = record.setdefault("forgotten_subjects", {})
            for subject, at in moved.items():
                if subject == alias_subject:
                    subject = primary_subject
                marks[subject] = max(at, marks.get(subject, 0))
            for name in {scope, destination}:
                record = state["scopes"].setdefault(name, _scope_state())
                record["generation"] += 1
                if name == destination:
                    record["next_seq"]      = next_seq
                    record["last_event_at"] = max(
                        (r["ts"] for r in rows), default=record["last_event_at"]
                    )
                elif private:
                    state["scopes"][name] = {**_scope_state(), "generation": record["generation"]}
        if changed:
            migration.json(self._state_path(), state)

            def refresh() -> None:
                self._state = state
                for name in changed:
                    self.events._logs.pop(name, None)
                    self._notes.pop(name, None)
                    self._pages.pop(name, None)
                    self._dirty_notes.discard(name)

            migration.after.append(refresh)
        return count
