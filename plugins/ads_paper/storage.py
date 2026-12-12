"""按用户隔离的论文笔记、主题、截稿日期、作者身份与 BibTeX 原子存储。"""

import json
import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from core.sdk.address import owner_scope
from core.sdk.interfaces import OwnerMigration
from core.sdk.plugin_base import atomic_write_text
from core.shared.atomic_store import keyed_path_lock
from core.shared.log import LogEvent

from .bibtex import BibTeXParseError, citation_entries
from .constants import DATETIME_FORMAT

log = logging.getLogger(__name__)


class PaperStorage:
    """每份文档里的记录都带 ``user``（带通道的主账号），只读写自己的那些。"""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir       = data_dir
        self.notes_file     = data_dir / "paper_notes.json"
        self.writing_file   = data_dir / "writing_ideas.json"
        self.topics_file    = data_dir / "research_topics.json"
        self.deadlines_file = data_dir / "deadlines.json"
        # 每人一条作者身份：{"<用户标识>": {"field": "orcid" 或 "author", "value": ...}}
        self.identities_file = data_dir / "author_identities.json"

    def _load_json(self, path: Path) -> dict[str, Any]:
        """读取对象文档；读不懂时记下文件名并抛出 ``ValueError``，原文件留在原处等人工修复。"""
        with keyed_path_lock(self.data_dir):
            try:
                value: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return {}
            except ValueError as exc:
                log.error(LogEvent("storage.corrupt", file=path.name, error=exc))
                raise
            return value

    def _save_json(self, path: Path, data: dict[str, Any]) -> None:
        with keyed_path_lock(self.data_dir):
            atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))

    def _add_text_record(self, path: Path, key: str, content: str, user_id: int | str) -> None:
        """在同一锁内追加带作者和时间的文本记录。"""
        with keyed_path_lock(self.data_dir):
            data   = self._load_json(path)
            record = {
                "content": content.strip(),
                "time"   : datetime.now().strftime(DATETIME_FORMAT),
                "user"   : user_id,
            }
            data.setdefault(key, []).append(record)
            self._save_json(path, data)

    def _delete_text_record(self, path: Path, key: str, index: int, user_id: int | str) -> bool:
        """按当前用户可见的序号删除一条文本记录。"""
        with keyed_path_lock(self.data_dir):
            data = self._load_json(path)
            if key not in data:
                return False
            records       = data[key]
            owned_indices = [i for i, record in enumerate(records) if record.get("user") == user_id]
            if index < 0 or index >= len(owned_indices):
                return False
            records.pop(owned_indices[index])
            if not records:
                del data[key]
            self._save_json(path, data)
            return True

    # 论文笔记 ---------------------------------------------------------

    def add_paper_note(self, paper_id: str, content: str, user_id: int | str) -> None:
        self._add_text_record(self.notes_file, paper_id, content, user_id)

    def get_paper_notes(self, paper_id: str, user_id: int | str) -> list[dict[str, Any]]:
        notes = self._load_json(self.notes_file).get(paper_id, [])
        return [note for note in notes if note.get("user") == user_id]

    def delete_paper_note(self, paper_id: str, index: int, user_id: int | str) -> bool:
        return self._delete_text_record(self.notes_file, paper_id, index, user_id)

    # 写作灵感 ---------------------------------------------------------

    def add_writing_idea(self, section: str, content: str, user_id: int | str) -> None:
        self._add_text_record(self.writing_file, section, content, user_id)

    def get_writing_ideas(self, section: str, user_id: int | str) -> list[dict[str, Any]]:
        ideas = self._load_json(self.writing_file).get(section, [])
        return [idea for idea in ideas if idea.get("user") == user_id]

    def writing_section_counts(self, user_id: int | str) -> dict[str, int]:
        """一次读取统计当前用户各章节的灵感数量。"""

        counts = {
            section: sum(1 for idea in ideas if idea.get("user") == user_id)
            for section, ideas in self._load_json(self.writing_file).items()
        }
        return {section: count for section, count in counts.items() if count}

    def delete_writing_idea(self, section: str, index: int, user_id: int | str) -> bool:
        return self._delete_text_record(self.writing_file, section, index, user_id)

    # 研究主题 ---------------------------------------------------------

    def add_topic(self, keyword: str, user_id: int | str) -> bool:
        with keyed_path_lock(self.data_dir):
            data  = self._load_json(self.topics_file)
            topic = {"value": keyword.strip().lower(), "user": user_id}
            if topic in data.setdefault("keywords", []):
                return False
            data["keywords"].append(topic)
            self._save_json(self.topics_file, data)
            return True

    def get_topics(self, user_id: int | str) -> list[str]:
        topics = self._load_json(self.topics_file).get("keywords", [])
        return [topic["value"] for topic in topics if topic.get("user") == user_id]

    def remove_topic(self, keyword: str, user_id: int | str) -> bool:
        with keyed_path_lock(self.data_dir):
            data  = self._load_json(self.topics_file)
            topic = {"value": keyword.strip().lower(), "user": user_id}
            if topic not in data.get("keywords", []):
                return False
            data["keywords"].remove(topic)
            self._save_json(self.topics_file, data)
            return True

    def clear_topics(self, user_id: int | str) -> None:
        """清空该用户的研究主题。"""
        with keyed_path_lock(self.data_dir):
            data             = self._load_json(self.topics_file)
            data["keywords"] = [
                topic for topic in data.get("keywords", []) if topic.get("user") != user_id
            ]
            self._save_json(self.topics_file, data)

    # 个人 BibTeX 文献库 ----------------------------------------------

    def add_reference(self, user_id: int | str, bibcode: str, bibtex: str) -> bool:
        path = self.data_dir / f"references_{owner_scope(user_id)}.bib"
        with keyed_path_lock(self.data_dir):
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            try:
                existing_entries = citation_entries(existing)
                new_entries      = citation_entries(bibtex)
            except BibTeXParseError:
                log.error(LogEvent("bibtex.parse_failed", file_modified=False))
                raise
            existing_keys = {entry.citation_key for entry in existing_entries}
            new_keys      = {entry.citation_key for entry in new_entries}
            if bibcode not in new_keys:
                raise BibTeXParseError("BibTeX export does not contain the requested bibcode")
            if existing_keys.intersection(new_keys):
                return False
            separator = "\n\n" if existing.strip() else ""
            atomic_write_text(path, existing.rstrip() + separator + bibtex.strip() + "\n")
            return True

    def get_references(self, user_id: int | str) -> str:
        path = self.data_dir / f"references_{owner_scope(user_id)}.bib"
        with keyed_path_lock(self.data_dir):
            return path.read_text(encoding="utf-8") if path.exists() else ""

    # 截稿日期 ---------------------------------------------------------

    def add_deadline(self, name: str, date: str, user_id: int | str) -> None:
        with keyed_path_lock(self.data_dir):
            data     = self._load_json(self.deadlines_file)
            deadline = {
                "offer_key": f"deadline:{uuid.uuid4().hex}",
                "name"     : name.strip(),
                "date"     : date.strip(),
                "user"     : user_id,
                "created"  : datetime.now().strftime(DATETIME_FORMAT),
            }
            data.setdefault("deadlines", []).append(deadline)
            self._save_json(self.deadlines_file, data)

    def get_deadlines(self, user_id: int | str) -> list[dict[str, Any]]:
        """这个人的截稿日期，按日期（ISO 写法）从早到晚。"""

        deadlines = self._load_json(self.deadlines_file).get("deadlines", [])
        return sorted(
            (deadline for deadline in deadlines if deadline.get("user") == user_id),
            key=lambda deadline: deadline["date"],
        )

    def delete_deadline(self, index: int, user_id: int | str) -> dict[str, Any] | None:
        """按当前用户按日期排好的序号（0 起）删除一条截稿日期，返回删掉的那条；序号不对时为 None。"""

        with keyed_path_lock(self.data_dir):
            mine = self.get_deadlines(user_id)
            if index < 0 or index >= len(mine):
                return None
            deleted = mine[index]
            data    = self._load_json(self.deadlines_file)
            data["deadlines"].remove(deleted)
            key = f"{owner_scope(user_id)}:{deleted['offer_key']}"
            data.setdefault("withdrawals", {})[key] = user_id
            self._save_json(self.deadlines_file, data)
            return deleted

    def withdrawals(self) -> list[tuple[str, int | str]]:
        pending = self._load_json(self.deadlines_file).get("withdrawals", {})
        return [
            (key.removeprefix(f"{owner_scope(owner)}:"), owner) for key, owner in pending.items()
        ]

    def confirm_withdrawal(self, key: str, user_id: int | str) -> None:
        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.deadlines_file)
            data.get("withdrawals", {}).pop(f"{owner_scope(user_id)}:{key}", None)
            self._save_json(self.deadlines_file, data)

    # 作者身份 ---------------------------------------------------------

    def set_identity(self, user_id: int | str, field: str, value: str) -> None:
        """记下这个人在 SciX 上的作者身份：``field`` 是 ``orcid`` 或 ``author``。"""

        with keyed_path_lock(self.data_dir):
            data               = self._load_json(self.identities_file)
            data[str(user_id)] = {"field": field, "value": value}
            self._save_json(self.identities_file, data)

    def get_identity(self, user_id: int | str) -> dict[str, str] | None:
        return self._load_json(self.identities_file).get(str(user_id))

    def clear_identity(self, user_id: int | str) -> bool:
        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.identities_file)
            if data.pop(str(user_id), None) is None:
                return False
            self._save_json(self.identities_file, data)
            return True

    def profile_owners(self) -> list[int | str]:
        """有作者身份、研究兴趣或截稿日期的用户，按用户标识排序。"""

        with keyed_path_lock(self.data_dir):
            identities = self._load_json(self.identities_file)
            records    = [
                *self._load_json(self.topics_file).get("keywords", []),
                *self._load_json(self.deadlines_file).get("deadlines", []),
            ]
        owners = {*identities, *(record.get("user") for record in records)}
        return sorted(owner for owner in owners if owner)

    def migrate_owner(self, migration: OwnerMigration) -> int:
        migration.locks.enter_context(keyed_path_lock(self.data_dir))
        count = 0
        for path in (
            self.notes_file,
            self.writing_file,
            self.topics_file,
            self.deadlines_file,
            self.identities_file,
        ):
            data   = self._load_json(path)
            before = count
            if path == self.identities_file:
                if migration.alias in data:
                    identity = data.pop(migration.alias)
                    data.setdefault(migration.primary, identity)
                    count += 1
            else:
                for rows in data.values():
                    if isinstance(rows, list):
                        for row in rows:
                            if str(row.get("user")) == migration.alias:
                                row["user"] = migration.primary
                                count += 1
                withdrawals = data.get("withdrawals", {})
                for key, owner in list(withdrawals.items()):
                    if str(owner) == migration.alias:
                        del withdrawals[key]
                        bare = key.removeprefix(migration.source_scope + ":")
                        withdrawals[migration.target_scope + ":" + bare] = migration.primary
                        count += 1
            if migration.merge and count != before:
                migration.json(path, data)
        source = self.data_dir / f"references_{migration.source_scope}.bib"
        target = self.data_dir / f"references_{migration.target_scope}.bib"
        if source.exists():
            entries = citation_entries(source.read_text("utf-8"))
            count += len(entries)
            if migration.merge:
                old      = target.read_text("utf-8") if target.exists() else ""
                keys     = {entry.citation_key for entry in citation_entries(old)}
                combined = [
                    old,
                    *(entry.text for entry in entries if entry.citation_key not in keys),
                ]
                migration.stage(target, ("\n\n".join(filter(None, combined)) + "\n").encode())
                migration.stage(source, None)
        return count
