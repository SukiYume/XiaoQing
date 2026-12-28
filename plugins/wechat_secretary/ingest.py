# 从已提交的微信快照读取联系人和消息，逐分片推进镜像。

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


def _modified(path: Path) -> float:
    try:
        wal = Path(f"{path}-wal").stat().st_mtime
    except FileNotFoundError:
        # 微信做完检查点会删掉 -wal。
        wal = 0
    return max(path.stat().st_mtime, wal)


def databases(root: Path) -> list[Path]:
    """要导入的库，联系人在前，消息分片按最近写入排列。微信的分片编号和时间先后无关。"""

    found = [
        path
        for pattern in ("*.db", "*/*.db")
        for path in root.glob(pattern)
        if re.fullmatch(r"(contact|message_[0-9]+)\.db", path.name) and path.is_file()
    ]
    return sorted(found, key=lambda path: (path.name != "contact.db", -_modified(path)))


def _contacts(db: sqlite3.Connection, known: Mapping[str, str]) -> Iterator[dict[str, str]]:
    for chat, name in db.execute(
        """SELECT username, coalesce(nullif(remark,''),nullif(nick_name,''),'')
           FROM contact WHERE username<>''"""
    ):
        if known.get(chat) != name:
            yield {"kind": "contact", "chat": chat, "name": name}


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


_SYSTEM       = (10000, 10002)
_MEDIA_LABELS = {
    3 : "[图片]",
    34: "[语音]",
    42: "[名片]",
    43: "[视频]",
    47: "[表情]",
    50: "[通话]",
    67: "[名片]",
}
_APP_LABELS = {
    4   : "分享",
    5   : "链接",
    6   : "文件",
    8   : "表情",
    19  : "聊天记录",
    33  : "小程序",
    36  : "小程序",
    2000: "转账",
    2001: "红包",
}
# 群里的系统消息和被引用的 XML 前面带着“发送者:”一行。
_PREFIX  = re.compile(r"\A\s*[\w@.-]+:\s*(?=<)")
_AT_LIST = re.compile(r"<atuserlist>\s*(?:<!\[CDATA\[)?([^<\]]*)")


def _xml(text: str) -> ElementTree.Element | None:
    text = _PREFIX.sub("", text).strip()
    if not text.startswith("<") or "<!DOCTYPE" in text:
        return None
    try:
        return ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None


def _declared_type(node: ElementTree.Element, default: int) -> int:
    """``<type>`` 里的消息种类。内容由发送方决定，不是数字或长得不像种类编号时取 ``default``。"""

    raw = (node.findtext("type") or "").strip()
    return int(raw) if raw.isdecimal() and len(raw) <= 9 else default


def _readable(text: str, msg_type: int) -> str:
    """把微信原生 XML 消息转成可读文本，避免原始标签和 CDN 字段污染镜像、检索与分诊。"""

    low  = msg_type & 0xFFFFFFFF
    high = msg_type >> 32
    if low in _MEDIA_LABELS:
        return _MEDIA_LABELS[low]
    if low == 1:
        return text
    xml = _xml(text)
    if low in _SYSTEM:
        if xml is None:
            # 普通文字，有的夹着 <img> 图标。
            return re.sub(r"<[^>]+>", "", text).strip()
        note = (
            xml.findtext(".//revokemsg/content")
            or xml.findtext(".//revokemsg/replacemsg")
            or xml.findtext(".//replacemsg")
            or ""
        ).strip()
        return note or "[系统消息]"
    if xml is None:
        return "[非文本消息]" if text.lstrip().startswith("<") else text

    if low == 48:
        loc   = xml.find(".//location")
        place = "" if loc is None else (loc.get("poiname") or loc.get("label") or "").strip()
        return f"[位置] {place}" if place else "[位置]"

    app = xml.find(".//appmsg")
    if app is not None:
        app_type = _declared_type(app, high)
        title    = (app.findtext("title") or "").strip()
        if app_type == 57:
            return title or "[引用消息]"
        if app_type == 87:
            ann = (app.findtext("textannouncement") or "").strip()
            if not ann:
                nested = _xml(app.findtext("announcement") or "")
                ann    = "" if nested is None else (nested.findtext(".//datadesc") or "").strip()
            return f"[群公告] {ann}" if ann else "[群公告]"
        if app_type == 53:
            return title or "[接龙]"
        if app_type == 51:
            desc   = (app.findtext(".//finderFeed/desc") or title or "").strip()
            nick   = (app.findtext(".//finderFeed/nickname") or "").strip()
            detail = f"{nick}：{desc}" if nick and desc else (desc or nick)
            return f"[视频号] {detail}" if detail else "[视频号]"
        if app_type == 2001:
            note = (app.findtext(".//wcpayinfo/sendertitle") or title or "").strip()
            return f"[红包] {note}" if note else "[红包]"
        if app_type in _APP_LABELS:
            tag = _APP_LABELS[app_type]
            return f"[{tag}] {title}" if title else f"[{tag}]"
        return title or "[卡片消息]"

    title = (xml.findtext(".//title") or "").strip()
    return title or "[非文本消息]"


def _quoted(text: str, msg_type: int) -> tuple[str, str, set[str]]:
    """引用回复里的原文、原消息的 ``server_id`` 和原发送者。普通文字里粘贴的 XML 不算引用。"""

    xml   = _xml(text) if msg_type != 1 and "<refermsg" in text else None
    refer = None if xml is None else xml.find(".//refermsg")
    if refer is None:
        return "", "", set()
    content = refer.findtext("content") or ""
    kind    = _declared_type(refer, 49)
    quote   = _readable(content, kind) if content or kind in _MEDIA_LABELS else ""
    # 群聊里 chatusr 是原发送者，也有留空的；fromusr 是群或原发送者。两个一起看才不会漏。
    senders = {refer.findtext("fromusr") or "", refer.findtext("chatusr") or ""}
    return quote, (refer.findtext("svrid") or "").strip(), senders


def _mentioned(source: str, owner: str) -> bool:
    """群消息的 ``msgsource`` 有没有点到机主。名单用逗号分隔，有的客户端以逗号开头。"""

    listed = _AT_LIST.search(source)
    return listed is not None and not {owner, "notify@all"}.isdisjoint(
        name.strip() for name in listed[1].split(",")
    )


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
    positions: Mapping[str, int],
    since: int,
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
        group    = chat.endswith("@chatroom")
        position = positions.get(chat, 0)
        # 以主键定位新增行。撤回时微信把原来那一行就地换成系统消息，编号都不变，所以再看最近几行。
        rows = db.execute(
            f"""SELECT local_id, sort_seq, server_id, create_time, local_type, real_sender_id,
                       CAST(message_content AS BLOB), WCDB_CT_message_content,
                       CAST(source AS BLOB), WCDB_CT_source
                FROM {table} WHERE local_id > ? AND (local_id > ? OR local_type IN (10000, 10002))
                AND create_time >= ? ORDER BY sort_seq, local_id""",
            (position - 64, position, since),
        )
        for msg_id, sort_seq, server_id, timestamp, kind, sender_id, body, ct, src, src_ct in rows:
            sender = names.get(sender_id, "")
            text   = _text(body, ct)
            if sender and group:
                text = text.removeprefix(f"{sender}:\n")
            revoke = False
            if kind in _SYSTEM and server_id:
                xml    = _xml(text)
                revoke = xml is not None and xml.find("revokemsg") is not None
            if msg_id <= position and not revoke:
                continue
            quote, quote_id, quoted = _quoted(text, kind)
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
                "mentioned": group and (owner in quoted or _mentioned(_text(src, src_ct), owner)),
                "text"     : _readable(text, kind),
                "quote"    : quote,
                "quote_id" : quote_id,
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
    # 快照里还没导入镜像的页。None 表示按读取进度把整个库补读一遍。
    dirty: set[int] | None = None


class Reader:
    def __init__(
        self,
        root: Path,
        key: bytes | Mapping[str, bytes],
        owner: str,
        cache: Path,
        mirror: Mirror,
        history_days: int = 0,
    ) -> None:
        self.root   = root
        self.key    = key
        self.owner  = owner
        self.cache  = cache
        self.mirror = mirror
        # 历史窗口从第一次启动的时刻往前数，重启后不变。0 天表示全部历史。
        self.since = mirror.started() - history_days * 86400 if history_days else 0
        self.shards: dict[Path, _Shard] = {}
        self.failures: dict[str, str] = {}
        self.missing: set[Path] = set()

    def poll(self) -> None:
        """导入每个库的新内容。一个库读不出时记下原因，其余库照常导入。"""

        paths = databases(self.root)
        if not any(path.name.startswith("message_") for path in paths):
            raise FileNotFoundError("db_storage 中没有消息分片")
        for path in paths:
            db_key = key_for_db(self.root, path, self.key)
            if db_key is None:
                if path not in self.missing:
                    self.missing.add(path)
                    logging.warning("数据库 %s 缺少分库密钥，已跳过", path.name)
                continue
            shard = self.shards.get(path)
            if shard is None:
                shard = self.shards[path] = _Shard(Snapshot(path, db_key, self.cache / path.name))
            whole = shard.dirty is None
            try:
                self._import(path, shard)
            except (OSError, ValueError, sqlite3.Error) as error:
                reason = f"{type(error).__name__}: {error}"
                if self.failures.get(path.name) != reason:
                    logging.warning("数据库 %s 读取失败，稍后重试：%s", path.name, reason)
                self.failures[path.name] = reason
                continue
            if self.failures.pop(path.name, None):
                logging.info("数据库 %s 已恢复读取", path.name)
            # 每轮最多补读一个整库，读完先回头看活跃分片有没有新消息，再读下一个旧分片。
            if whole:
                return
        if not self.failures and not self.mirror.progress()[1]:
            self.mirror.finish_import()
            logging.info("历史消息已全部导入")

    def _import(self, path: Path, shard: _Shard) -> None:
        if shard.snapshot.refresh():
            changed     = shard.snapshot.changed_pages
            shard.dirty = None if changed is None or shard.dirty is None else shard.dirty | changed
        if shard.dirty == set():
            return
        # 进程启动后第一次读到这个库时 dirty 为 None，会补上退出前已解密但没写进镜像的消息。
        # 镜像写入失败时 dirty 保持不变，下一轮接着导入。
        target = shard.snapshot.target
        uri    = target.resolve().as_uri() + "?mode=ro&immutable=1"
        try:
            with closing(sqlite3.connect(uri, uri=True)) as db:
                if path.name == "contact.db":
                    self.mirror.ingest(_contacts(db, self.mirror.names()))
                else:
                    only = None
                    if shard.dirty is None:
                        shard.pages = None
                    else:
                        shard.pages = shard.pages or _build_shard_map(target, db)
                        only        = _dirty_tables(target, db, shard.pages, shard.dirty)
                    positions = self.mirror.positions(path.name)
                    self.mirror.ingest(
                        _messages(db, path.name, self.owner, positions, self.since, only)
                    )
        except sqlite3.DatabaseError as error:
            # 库文件损坏时重新解密。锁等待、磁盘写满等属于子类 OperationalError，快照仍然可用。
            if type(error) is sqlite3.DatabaseError:
                shard.snapshot.invalidate()
                shard.dirty = None
            raise
        shard.dirty = set()
