"""按用户隔离的论文笔记、主题、截稿日期、作者身份与 BibTeX 原子存储。"""

import hashlib
import json
import logging
import uuid
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any

from core.atomic_store import keyed_path_lock
from core.log import LogEvent
from core.plugin_base import atomic_write_bytes, atomic_write_text

from .bibtex import BibTeXParseError, citation_entries
from .constants import DATE_FORMAT, DATETIME_FORMAT

log = logging.getLogger(__name__)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid JSON constant: {value}")


def _deadline_sort_key(deadline: dict[str, Any]) -> tuple[int, str]:
    """按日期值排序；旧记录里的 2026-2-1 这类写法同样按真实日期排列。"""

    raw = str(deadline.get("date", ""))
    try:
        return 0, datetime.strptime(raw, DATE_FORMAT).date().isoformat()
    except ValueError:
        return 1, raw


def _owner_of(record: Any) -> int | None:
    """记录的所有者 QQ 号：兼容旧数字字符串，布尔值和畸形记录为 None。"""

    owner = record.get("user") if isinstance(record, dict) else None
    if type(owner) is int:
        return owner
    if not isinstance(owner, str) or not owner.strip():
        return None
    try:
        return int(owner.strip())
    except ValueError:
        return None


def _owned_by(record: Any, user_id: int) -> bool:
    return type(user_id) is int and user_id > 0 and _owner_of(record) == user_id


class PaperStorageCorruptionError(RuntimeError):
    """存储文档损坏；原文件已保留，必须由管理员显式修复。"""


class PaperStorage:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir       = data_dir
        self.notes_file     = data_dir / "paper_notes.json"
        self.writing_file   = data_dir / "writing_ideas.json"
        self.topics_file    = data_dir / "research_topics.json"
        self.deadlines_file = data_dir / "deadlines.json"
        # 每人一条作者身份：{"<QQ号>": {"field": "orcid" 或 "author", "value": ...}}
        self.identities_file = data_dir / "author_identities.json"

    def _validate_document(self, path: Path, value: dict[str, Any]) -> None:
        """验证后续读写依赖的嵌套容器，避免覆盖结构已损坏的原文件。"""

        collections: Iterable[Any]
        if path in {self.notes_file, self.writing_file}:
            collections = value.values()
        elif path == self.topics_file:
            collections = (value.get("keywords", []),)
        elif path == self.deadlines_file:
            collections = (value.get("deadlines", []),)
        elif path == self.identities_file:
            collections = (list(value.values()),)
        else:
            return
        for records in collections:
            if not isinstance(records, list) or any(
                not isinstance(record, dict) for record in records
            ):
                raise ValueError("paper storage contains an invalid record collection")

        if path == self.deadlines_file:
            for item in value.get("deadlines", []):
                # 旧账本里已投递的键以名称和日期标识，同一提醒的重试和撤回必须沿用。
                if "offer_key" not in item:
                    item["offer_key"] = f"deadline:{item.get('name', '')}:{item.get('date', '')}"

    def _load_json(self, path: Path) -> dict[str, Any]:
        """读取对象文档；损坏时生成隔离副本并拒绝继续覆盖。"""
        with keyed_path_lock(self.data_dir):
            if not path.exists():
                return {}
            try:
                payload = path.read_bytes()
                value   = json.loads(
                    payload.decode("utf-8"),
                    parse_constant=_reject_json_constant,
                )
                if not isinstance(value, dict):
                    raise ValueError("paper storage root must be an object")
                self._validate_document(path, value)
                return value
            except ValueError as exc:
                digest                           = hashlib.sha256(payload).hexdigest()[:12]
                quarantine                       = path.with_name(f"{path.name}.corrupt-{digest}")
                quarantine_error: OSError | None = None
                try:
                    if not quarantine.exists():
                        atomic_write_bytes(quarantine, payload)
                except OSError as quarantine_exc:
                    quarantine_error = quarantine_exc
                # 原文件保持只读直到人工修复；隔离副本没写成时一并记在这一行。
                log.error(
                    LogEvent(
                        "storage.corrupt",
                        error            = exc,
                        digest           = digest,
                        quarantine_error = quarantine_error,
                    )
                )
                raise PaperStorageCorruptionError(
                    "paper storage is corrupt; original preserved for explicit recovery"
                ) from exc
            except OSError as exc:
                log.error(LogEvent("storage.load_failed", error=exc))
                raise

    def _save_json(self, path: Path, data: dict[str, Any]) -> None:
        """原子保存 JSON 对象；编码或落盘失败时记录错误后原样抛出。

        没有返回值：调用方返回的 ``False`` 只表示业务上没有变化（重复、未找到），
        不会和磁盘写入失败混在一起。
        """
        with keyed_path_lock(self.data_dir):
            try:
                atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2))
            except Exception as exc:
                log.error(LogEvent("storage.save_failed", error=exc))
                raise

    def _add_text_record(self, path: Path, key: str, content: str, user_id: int) -> None:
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

    def _delete_text_record(self, path: Path, key: str, index: int, user_id: int) -> bool:
        """按当前用户可见的序号删除一条文本记录。"""
        with keyed_path_lock(self.data_dir):
            data = self._load_json(path)
            if key not in data:
                return False
            records       = data[key]
            owned_indices = [i for i, record in enumerate(records) if _owned_by(record, user_id)]
            if index < 0 or index >= len(owned_indices):
                return False
            records.pop(owned_indices[index])
            if not records:
                del data[key]
            self._save_json(path, data)
            return True

    # 论文笔记 ---------------------------------------------------------

    def add_paper_note(self, paper_id: str, content: str, user_id: int) -> None:
        self._add_text_record(self.notes_file, paper_id, content, user_id)

    def get_paper_notes(self, paper_id: str, user_id: int) -> list[dict[str, Any]]:
        data  = self._load_json(self.notes_file)
        notes = data.get(paper_id, [])
        return [note for note in notes if _owned_by(note, user_id)]

    def delete_paper_note(self, paper_id: str, index: int, user_id: int) -> bool:
        return self._delete_text_record(self.notes_file, paper_id, index, user_id)

    # 写作灵感 ---------------------------------------------------------

    def add_writing_idea(self, section: str, content: str, user_id: int) -> None:
        self._add_text_record(self.writing_file, section, content, user_id)

    def get_writing_ideas(self, section: str, user_id: int) -> list[dict[str, Any]]:
        data = self._load_json(self.writing_file)
        return [idea for idea in data.get(section, []) if _owned_by(idea, user_id)]

    def writing_section_counts(self, user_id: int) -> dict[str, int]:
        """一次读取统计当前用户各章节的灵感数量。"""

        data   = self._load_json(self.writing_file)
        counts = {
            section: sum(1 for idea in ideas if _owned_by(idea, user_id))
            for section, ideas in data.items()
            if isinstance(ideas, list)
        }
        return {section: count for section, count in counts.items() if count}

    def delete_writing_idea(self, section: str, index: int, user_id: int) -> bool:
        return self._delete_text_record(self.writing_file, section, index, user_id)

    # 研究主题 ---------------------------------------------------------

    def add_topic(self, keyword: str, user_id: int) -> bool:
        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.topics_file)
            if "keywords" not in data:
                data["keywords"] = []

            keyword = keyword.strip().lower()
            entries = data["keywords"]
            if not any(
                entry.get("value") == keyword and _owned_by(entry, user_id) for entry in entries
            ):
                entries.append({"value": keyword, "user": user_id})
                self._save_json(self.topics_file, data)
                return True
            return False

    def get_topics(self, user_id: int) -> list[str]:
        data = self._load_json(self.topics_file)
        return [
            str(entry.get("value"))
            for entry in data.get("keywords", [])
            if _owned_by(entry, user_id)
        ]

    def remove_topic(self, keyword: str, user_id: int) -> bool:
        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.topics_file)
            if "keywords" not in data:
                return False

            keyword = keyword.strip().lower()
            target  = next(
                (
                    entry
                    for entry in data["keywords"]
                    if entry.get("value") == keyword and _owned_by(entry, user_id)
                ),
                None,
            )
            if target is not None:
                data["keywords"].remove(target)
                self._save_json(self.topics_file, data)
                return True
            return False

    def clear_topics(self, user_id: int) -> None:
        """清空该用户的研究主题。"""
        with keyed_path_lock(self.data_dir):
            data             = self._load_json(self.topics_file)
            data["keywords"] = [
                entry for entry in data.get("keywords", []) if not _owned_by(entry, user_id)
            ]
            self._save_json(self.topics_file, data)

    # 个人 BibTeX 文献库 ----------------------------------------------

    def add_reference(self, user_id: int, bibcode: str, bibtex: str) -> bool:
        path = self.data_dir / f"references_{int(user_id)}.bib"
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
            if not new_entries or str(bibcode).strip() not in new_keys:
                raise BibTeXParseError("BibTeX export does not contain the requested bibcode")
            if existing_keys.intersection(new_keys):
                return False
            separator = "\n\n" if existing.strip() else ""
            atomic_write_text(path, existing.rstrip() + separator + bibtex.strip() + "\n")
            return True

    def get_references(self, user_id: int) -> str:
        path = self.data_dir / f"references_{int(user_id)}.bib"
        with keyed_path_lock(self.data_dir):
            return path.read_text(encoding="utf-8") if path.exists() else ""

    # 截稿日期 ---------------------------------------------------------

    def add_deadline(self, name: str, date: str, user_id: int) -> None:
        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.deadlines_file)
            if "deadlines" not in data:
                data["deadlines"] = []

            deadline = {
                "offer_key": f"deadline:{uuid.uuid4().hex}",
                "name"     : name.strip(),
                "date"     : date.strip(),
                "user"     : user_id,
                "created"  : datetime.now().strftime(DATETIME_FORMAT),
            }
            data["deadlines"].append(deadline)
            self._save_json(self.deadlines_file, data)

    def get_deadlines(self, user_id: int) -> list[dict[str, Any]]:
        data      = self._load_json(self.deadlines_file)
        deadlines = data.get("deadlines", [])
        deadlines = [deadline for deadline in deadlines if _owned_by(deadline, user_id)]
        return sorted(deadlines, key=_deadline_sort_key)

    def delete_deadline(self, index: int, user_id: int) -> dict[str, Any] | None:
        """按当前用户按日期排好的序号（0 起）删除一条截稿日期，返回删掉的那条；序号不对时为 None。"""

        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.deadlines_file)
            if "deadlines" not in data:
                return None

            deadlines = data["deadlines"]
            ordered   = [
                (i, deadline)
                for i, deadline in enumerate(deadlines)
                if _owned_by(deadline, user_id)
            ]
            ordered.sort(key=lambda item: _deadline_sort_key(item[1]))
            if index < 0 or index >= len(ordered):
                return None

            target_index, _ = ordered[index]
            deleted: dict[str, Any] = deadlines.pop(target_index)
            key                     = deleted["offer_key"]
            if any(_owned_by(item, user_id) and item["offer_key"] == key for item in deadlines):
                deleted.pop("offer_key")
            else:
                data.setdefault("withdrawals", {})[f"u{user_id}:{key}"] = user_id
            self._save_json(self.deadlines_file, data)
            return deleted

    def withdrawals(self) -> list[tuple[str, int]]:
        pending = self._load_json(self.deadlines_file).get("withdrawals", {})
        return [(key.removeprefix(f"u{owner}:"), owner) for key, owner in pending.items()]

    def confirm_withdrawal(self, key: str, user_id: int) -> None:
        with keyed_path_lock(self.data_dir):
            data    = self._load_json(self.deadlines_file)
            pending = data.get("withdrawals", {})
            for candidate in (f"u{user_id}:{key}", key):
                if pending.get(candidate) == user_id:
                    del pending[candidate]
                    self._save_json(self.deadlines_file, data)
                    return

    # 作者身份 ---------------------------------------------------------

    def set_identity(self, user_id: int, field: str, value: str) -> None:
        """记下这个人在 SciX 上的作者身份：``field`` 是 ``orcid`` 或 ``author``。"""

        with keyed_path_lock(self.data_dir):
            data               = self._load_json(self.identities_file)
            data[str(user_id)] = {"field": field, "value": value}
            self._save_json(self.identities_file, data)

    def get_identity(self, user_id: int) -> dict[str, str] | None:
        identity = self._load_json(self.identities_file).get(str(user_id))
        return identity if isinstance(identity, dict) else None

    def clear_identity(self, user_id: int) -> bool:
        with keyed_path_lock(self.data_dir):
            data = self._load_json(self.identities_file)
            if data.pop(str(user_id), None) is None:
                return False
            self._save_json(self.identities_file, data)
            return True

    def profile_owners(self) -> list[int]:
        """有作者身份、研究兴趣或截稿日期的用户，按 QQ 号排序。"""

        with keyed_path_lock(self.data_dir):
            identities = self._load_json(self.identities_file)
            records    = [
                *self._load_json(self.topics_file).get("keywords", []),
                *self._load_json(self.deadlines_file).get("deadlines", []),
            ]
        owners = {int(user) for user in identities} | {_owner_of(record) for record in records}
        return sorted(owner for owner in owners if owner is not None and owner > 0)
