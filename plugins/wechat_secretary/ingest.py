# 从已提交的微信快照读取联系人、会话和消息，逐分片推进镜像游标。

import hashlib
import logging
import re
import sqlite3
import struct
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from xml.etree import ElementTree

import zstandard

from .mirror import Mirror
from .pages import PAGE, Snapshot


def databases(root: Path) -> list[Path]:
    return sorted(
        path
        for pattern in ("*.db", "*/*.db")
        for path in root.glob(pattern)
        if re.fullmatch(r"(contact|session|message_[0-9]+)\.db", path.name) and path.is_file()
    )


def _directory(db: sqlite3.Connection, kind: str) -> Iterator[dict[str, str]]:
    table   = "contact" if kind == "contact" else "SessionTable"
    columns = {row[1].lower() for row in db.execute(f"PRAGMA table_info({table})")}
    names   = [f"nullif({col}, '')" for col in ("remark", "nick_name") if col in columns]
    # 会话缺少名称时保留空值，镜像查询会回退到联系人备注。
    display = f"coalesce({', '.join(names)}, '')" if names else "''"
    for chat, name in db.execute(f"SELECT username, {display} FROM {table} WHERE username <> ''"):
        yield {"kind": kind, "chat": chat, "name": name}


def _text(data: bytes | None, compression: int) -> str:
    if not data:
        return ""
    if compression == 4:
        try:
            with zstandard.ZstdDecompressor().stream_reader(data) as stream:
                data = stream.read()
        except zstandard.ZstdError:
            return "[消息内容无法解压]"
    return data.decode("utf-8", errors="replace")


def _references(text: str, source: str, msg_type: int) -> tuple[str, str]:
    quote = revoke = ""
    for value in (text, source):
        if "<refermsg" not in value and "<revokemsg" not in value:
            continue
        if "<!DOCTYPE" in value:
            continue
        try:
            xml = ElementTree.fromstring(value)
        except ElementTree.ParseError:
            continue
        quote = quote or xml.findtext(".//refermsg/content") or ""
        # 普通聊天中粘贴的 XML 没有撤回权限。
        if msg_type in (10000, 10002) and xml.tag == "sysmsg":
            revoke = xml.findtext("revokemsg/newmsgid") or xml.findtext("revokemsg/msgid") or ""
    return quote, revoke


@dataclass
class _ShardMap:
    owners       : dict[int, str]
    tables       : dict[str, int]
    schema_cookie: int


def _page_children(page: bytes, is_first: bool) -> list[int] | None:
    hdr  = 100 if is_first else 0
    kind = page[hdr]
    if kind not in (0x02, 0x05):
        return None
    count    = struct.unpack_from(">H", page, hdr + 3)[0]
    right    = struct.unpack_from(">I", page, hdr + 8)[0]
    children = [right] if right else []
    for index in range(count):
        offset = struct.unpack_from(">H", page, hdr + 12 + 2 * index)[0]
        child  = struct.unpack_from(">I", page, offset)[0]
        if child:
            children.append(child)
    return children


def _walk_btree(
    stream: BinaryIO, start_pages: Iterable[int], table: str, owners: dict[int, str], size: int
) -> None:
    stack          = list(start_pages)
    seen: set[int] = set()
    while stack:
        page_no = stack.pop()
        if page_no <= 0 or page_no in seen:
            continue
        pos = (page_no - 1) * PAGE
        if pos + PAGE > size:
            continue
        seen.add(page_no)
        owners[page_no] = table
        hdr             = 100 if page_no == 1 else 0
        stream.seek(pos + hdr)
        if stream.read(1) in (b"\x02", b"\x05"):
            stream.seek(pos)
            children = _page_children(stream.read(PAGE), page_no == 1)
            if children:
                stack.extend(children)


def _build_shard_map(target: Path, db: sqlite3.Connection) -> _ShardMap:
    tables = dict(
        db.execute(
            "SELECT name, rootpage FROM sqlite_schema WHERE type='table' AND name LIKE 'Msg_%'"
        )
    )
    owners: dict[int, str] = {}
    size                   = target.stat().st_size
    with target.open("rb") as stream:
        stream.seek(40)
        cookie = struct.unpack(">I", stream.read(4))[0]
        for name, rootpage in tables.items():
            _walk_btree(stream, (rootpage,), name, owners, size)
    return _ShardMap(owners=owners, tables=tables, schema_cookie=cookie)


def _dirty_tables(
    target: Path, db: sqlite3.Connection, shard_map: _ShardMap, changed_pages: set[int]
) -> set[str]:
    dirty: set[str] = set()
    size            = target.stat().st_size
    with target.open("rb") as stream:
        stream.seek(40)
        cookie = struct.unpack(">I", stream.read(4))[0]
        if cookie != shard_map.schema_cookie:
            current = dict(
                db.execute(
                    "SELECT name, rootpage FROM sqlite_schema WHERE type='table' AND name LIKE 'Msg_%'"
                )
            )
            for name, rootpage in current.items():
                if shard_map.tables.get(name) != rootpage:
                    dirty.add(name)
                    _walk_btree(stream, (rootpage,), name, shard_map.owners, size)
            shard_map.tables        = current
            shard_map.schema_cookie = cookie
        for page_no in changed_pages:
            table = shard_map.owners.get(page_no)
            if table:
                dirty.add(table)
                _walk_btree(stream, (page_no,), table, shard_map.owners, size)
    return dirty


def _messages(
    db: sqlite3.Connection,
    shard: str,
    owner: str,
    positions: dict[str, tuple[int, int]],
    only_tables: set[str] | None = None,
) -> Iterator[dict[str, Any]]:
    if only_tables is not None and not only_tables:
        return
    # real_sender_id 在各自分片的 Name2Id 中编号。
    names  = dict(db.execute("SELECT rowid, user_name FROM Name2Id WHERE user_name <> ''"))
    tables = (
        only_tables
        if only_tables is not None
        else {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    )
    for chat in names.values():
        table = "Msg_" + hashlib.md5(chat.encode(), usedforsecurity=False).hexdigest()
        if table not in tables:
            continue
        seq, local_id = positions.get(chat, (0, 0))
        # 以主键定位新增行。微信也可能原地把近期消息替换为撤回通知。
        rows = db.execute(
            f"""SELECT local_id, sort_seq, server_id, create_time, local_type, real_sender_id,
                       CAST(message_content AS BLOB), WCDB_CT_message_content,
                       CAST(source AS BLOB), WCDB_CT_source
                FROM {table} WHERE local_id > ? AND (local_id > ? OR local_type IN (10000, 10002))
                ORDER BY sort_seq, local_id""",
            (local_id - 64, local_id),
        )
        for msg_id, sort_seq, server_id, timestamp, kind, sender_id, body, ct, src, src_ct in rows:
            sender = names.get(sender_id, "")
            text   = _text(body, ct)
            if sender and chat.endswith("@chatroom"):
                text = text.removeprefix(f"{sender}:\n")
            source = _text(src, src_ct)
            quote, revoke = _references(text, source, kind)
            if (sort_seq, msg_id) <= (seq, local_id) and msg_id <= local_id and not revoke:
                continue
            yield {
                "kind"     : "message",
                "shard"    : shard,
                "chat"     : chat,
                "local_id" : msg_id,
                "sort_seq" : sort_seq,
                "server_id": str(server_id or ""),
                "time"     : timestamp,
                "type"     : kind,
                "sender"   : sender,
                "mine"     : bool(sender and sender == owner),
                "text"     : text,
                "source"   : source,
                "quote"    : quote,
                "revoke"   : revoke,
            }


def key_for_db(root: Path, path: Path, key: bytes | Mapping[str, bytes]) -> bytes | None:
    if isinstance(key, bytes):
        return key
    rel = path.relative_to(root).as_posix()
    return key.get(rel) or key.get(path.name)


@dataclass
class _Shard:
    snapshot: Snapshot
    pages   : _ShardMap | None = None
    # 快照里还没导入镜像的页。None 表示按游标把整个库补读一遍。
    dirty: set[int] | None = None


class Reader:
    def __init__(
        self,
        root: Path,
        key: bytes | Mapping[str, bytes],
        owner: str,
        cache: Path,
        mirror: Mirror,
    ) -> None:
        self.root                       = root
        self.key                        = key
        self.owner                      = owner
        self.cache                      = cache
        self.mirror                     = mirror
        self.shards: dict[Path, _Shard] = {}
        self.failures: dict[str, str]   = {}
        self.missing: set[Path]         = set()
        self.ready                      = False

    def poll(self) -> None:
        """导入每个库的新内容。一个库读不出时记下原因，其余库照常导入。"""

        paths = databases(self.root)
        if not any(path.name.startswith("message_") for path in paths):
            raise FileNotFoundError("db_storage 中没有消息分片")
        failures = {}
        for path in paths:
            db_key = key_for_db(self.root, path, self.key)
            if db_key is None:
                if path not in self.missing:
                    self.missing.add(path)
                    logging.warning("数据库 %s 缺少分库密钥，已跳过", path.name)
                continue
            try:
                self._import(path, db_key)
            except (OSError, ValueError, sqlite3.Error) as error:
                failures[path.name] = f"{type(error).__name__}: {error}"
        for name, reason in failures.items():
            if self.failures.get(name) != reason:
                logging.warning("数据库 %s 读取失败，稍后重试：%s", name, reason)
        for name in self.failures.keys() - failures.keys():
            logging.info("数据库 %s 已恢复读取", name)
        self.failures = failures
        # 全部库都导入过一遍才锁定历史水位，否则晚到的历史消息会被当成新来信。
        if not self.ready and not failures:
            self.mirror.finish_import()
            self.ready = True

    def _import(self, path: Path, key: bytes) -> None:
        target = self.cache / path.name
        shard  = self.shards.get(path)
        if shard is None:
            shard = self.shards[path] = _Shard(Snapshot(path, key, target))
        if shard.snapshot.refresh():
            changed     = shard.snapshot.changed_pages
            shard.dirty = None if changed is None or shard.dirty is None else shard.dirty | changed
        if shard.dirty == set():
            return
        # 进程启动后第一次读到这个库时 dirty 为 None，会补上退出前已解密但没写进镜像的消息。
        # 镜像写入失败时 dirty 保持不变，下一轮接着导入。
        uri = target.resolve().as_uri() + "?mode=ro&immutable=1"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as db:
                if path.stem in ("contact", "session"):
                    self.mirror.ingest(_directory(db, path.stem))
                else:
                    only = None
                    if shard.dirty is None:
                        shard.pages = None
                    else:
                        shard.pages = shard.pages or _build_shard_map(target, db)
                        only        = _dirty_tables(target, db, shard.pages, shard.dirty)
                    positions = self.mirror.positions(path.name)
                    self.mirror.ingest(_messages(db, path.name, self.owner, positions, only))
        except sqlite3.DatabaseError as error:
            # 库文件损坏时重新解密。锁等待、磁盘写满等属于子类 OperationalError，快照仍然可用。
            if type(error) is sqlite3.DatabaseError:
                shard.snapshot.invalidate()
                shard.dirty = None
            raise
        shard.dirty = set()
