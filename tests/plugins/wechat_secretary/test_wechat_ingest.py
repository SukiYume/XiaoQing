# 合成分片覆盖历史导入、WAL 增量、撤回与检查点切换。

import hashlib
import secrets
import sqlite3
from contextlib import ExitStack
from pathlib import Path

import pytest
import zstandard

from plugins.wechat_secretary import ingest
from plugins.wechat_secretary.ingest import Reader
from plugins.wechat_secretary.mirror import Mirror
from tests.helpers.wechat_test_support import EncryptedDB, commit_diff

GROUP = "team@chatroom"
TABLE = "Msg_" + hashlib.md5(GROUP.encode(), usedforsecurity=False).hexdigest()


def _shard(stack: ExitStack, path: Path, key: bytes, member: str) -> EncryptedDB:
    shard = EncryptedDB(path, key)
    stack.callback(shard.conn.close)
    shard.conn.execute("CREATE TABLE Name2Id(user_name TEXT)")
    shard.conn.executemany("INSERT INTO Name2Id VALUES (?)", [(GROUP,), (member,), ("owner",)])
    shard.conn.execute(
        f"""CREATE TABLE {TABLE}(
            local_id INTEGER PRIMARY KEY, sort_seq, server_id, create_time, local_type,
            real_sender_id, message_content, WCDB_CT_message_content, source, WCDB_CT_source)"""
    )
    return shard


def test_import_and_tail(tmp_path: Path) -> None:
    key    = secrets.token_bytes(32)
    root   = tmp_path / "db_storage"
    quote  = "<msg><appmsg><refermsg><content>会议记录</content></refermsg></appmsg></msg>"
    revoke = "<sysmsg><revokemsg><newmsgid>103</newmsgid></revokemsg></sysmsg>"
    compress = zstandard.ZstdCompressor(write_content_size=False).compress
    with ExitStack() as stack:
        mirror = Mirror(tmp_path / "mirror.sqlite3")
        stack.callback(mirror.close)
        for kind, sql in (
            (
                "contact",
                "CREATE TABLE contact(username,remark,nick_name);"
                "INSERT INTO contact VALUES ('team@chatroom','工作组','群聊')",
            ),
            (
                "session",
                "CREATE TABLE SessionTable(username);"
                "INSERT INTO SessionTable VALUES ('team@chatroom')",
            ),
        ):
            book = EncryptedDB(root / kind / f"{kind}.db", key)
            stack.callback(book.conn.close)
            book.conn.executescript(sql)
            book.checkpoint()
        first  = _shard(stack, root / "message/message_0.db", key, "alice")
        second = _shard(stack, root / "message/message_1.db", key, "bob")
        first.conn.execute(
            f"INSERT INTO {TABLE} VALUES (1,10,101,1,49,2,?,4,?,4)",
            (compress("alice:\n收到".encode()), compress(quote.encode())),
        )
        first.checkpoint()
        second.conn.execute(f"INSERT INTO {TABLE} VALUES (1,20,102,2,1,2,?,0,NULL,0)", (revoke,))
        second.checkpoint()

        reader = Reader(root, key, "owner", tmp_path, mirror)
        reader.poll()
        batch = mirror.batch(0)
        assert {r["kind"] for r in batch} == {"contact", "session", "message"}
        history = [r for r in batch if r["kind"] == "message"]
        assert [r["sender"] for r in history] == ["alice", "bob"]
        assert all(not r["hot"] and not r["revoke"] for r in history)
        assert history[0]["text"] == "收到"
        assert history[0]["quote"] == "会议记录"
        assert history[0]["source"] == quote
        assert mirror.search("收到")[0]["name"] == "工作组"

        second.conn.execute(f"INSERT INTO {TABLE} VALUES (2,30,103,3,1,3,'已处理',0,NULL,0)")
        second.commit()
        reader.poll()
        (reply,) = mirror.batch(batch[-1]["seq"])
        assert reply["hot"] and reply["mine"]

        second.conn.execute(
            f"UPDATE {TABLE} SET local_type=10000, message_content=? WHERE local_id=2", (revoke,)
        )
        second.commit()
        reader.poll()
        (recalled,) = mirror.batch(reply["seq"])
        assert recalled["revoke"] == "103"
        second.checkpoint()
        reader.poll()
        assert not mirror.batch(recalled["seq"])

        third = _shard(stack, root / "message/message_2.db", key, "charlie")
        third.conn.execute(f"INSERT INTO {TABLE} VALUES (1,40,104,4,1,2,'下一项',0,NULL,0)")
        third.checkpoint()
        reader.poll()
        (recent,) = mirror.batch(recalled["seq"])
        assert recent["hot"] and recent["sender"] == "charlie"


def test_incremental_dirty_tables_and_restart(tmp_path: Path, monkeypatch) -> None:
    key   = secrets.token_bytes(32)
    root  = tmp_path / "db_storage"
    cache = tmp_path / "cache"
    with ExitStack() as stack:
        mirror = Mirror(tmp_path / "mirror.sqlite3")
        stack.callback(mirror.close)
        shard = EncryptedDB(root / "message/message_0.db", key)
        stack.callback(shard.conn.close)
        shard.conn.execute("CREATE TABLE Name2Id(user_name TEXT)")
        chats = [f"chat_{i}" for i in range(120)]
        shard.conn.executemany(
            "INSERT INTO Name2Id VALUES (?)", [(c,) for c in chats] + [("alice",), ("owner",)]
        )
        for chat in chats:
            tbl = "Msg_" + hashlib.md5(chat.encode(), usedforsecurity=False).hexdigest()
            shard.conn.execute(
                f"""CREATE TABLE {tbl}(
                    local_id INTEGER PRIMARY KEY, sort_seq, server_id, create_time, local_type,
                    real_sender_id, message_content, WCDB_CT_message_content, source, WCDB_CT_source)"""
            )
            shard.conn.execute(f"INSERT INTO {tbl} VALUES (1,10,1,1,1,121,'历史消息',0,NULL,0)")
        shard.checkpoint()
        baseline = bytes(shard.conn.serialize())

        first = Reader(root, key, "owner", cache, mirror)
        first.poll()
        cursor = mirror.cursor()

        # 重启后缓存有效且无变更，不重新解密或重复导入。
        restarted = Reader(root, key, "owner", cache, mirror)
        restarted.poll()
        assert mirror.cursor() == cursor

        seen_dirty: list[set[str]] = []
        orig_dirty                 = ingest._dirty_tables

        def spy_dirty(*args, **kwargs):
            result = orig_dirty(*args, **kwargs)
            seen_dirty.append(set(result))
            return result

        monkeypatch.setattr(ingest, "_dirty_tables", spy_dirty)

        target_chat = "chat_77"
        target_table = "Msg_" + hashlib.md5(target_chat.encode(), usedforsecurity=False).hexdigest()
        shard.conn.execute(
            f"INSERT INTO {target_table} VALUES (2,20,200,2,1,121,'增量新消息',0,NULL,0)"
        )
        baseline = commit_diff(shard, baseline)
        restarted.poll()
        assert seen_dirty == [{target_table}]
        (msg,) = mirror.batch(cursor)
        assert msg["chat"] == target_chat and msg["text"] == "增量新消息" and msg["hot"]

        # 新建表同时写入消息也能被增量定位。
        new_chat = "new_chat"
        new_table = "Msg_" + hashlib.md5(new_chat.encode(), usedforsecurity=False).hexdigest()
        shard.conn.execute("INSERT INTO Name2Id VALUES (?)", (new_chat,))
        shard.conn.execute(
            f"""CREATE TABLE {new_table}(
                local_id INTEGER PRIMARY KEY, sort_seq, server_id, create_time, local_type,
                real_sender_id, message_content, WCDB_CT_message_content, source, WCDB_CT_source)"""
        )
        shard.conn.execute(
            f"INSERT INTO {new_table} VALUES (1,30,300,3,1,121,'新会话消息',0,NULL,0)"
        )
        commit_diff(shard, baseline)
        restarted.poll()
        assert new_table in seen_dirty[-1]
        (new_msg,) = mirror.batch(msg["seq"])
        assert new_msg["chat"] == new_chat and new_msg["text"] == "新会话消息"


def test_failed_write_is_imported_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key   = secrets.token_bytes(32)
    root  = tmp_path / "db_storage"
    cache = tmp_path / "cache"
    with ExitStack() as stack:
        mirror = Mirror(tmp_path / "mirror.sqlite3")
        stack.callback(mirror.close)
        shard = _shard(stack, root / "message/message_0.db", key, "alice")
        shard.checkpoint()
        reader = Reader(root, key, "owner", cache, mirror)
        reader.poll()

        # 快照已经追上新消息，镜像却没写成，随后节点退出。
        shard.conn.execute(f"INSERT INTO {TABLE} VALUES (1,10,101,1,1,2,'别漏掉我',0,NULL,0)")
        shard.commit()
        with monkeypatch.context() as patch:
            locked = sqlite3.OperationalError("database is locked")
            patch.setattr(mirror, "ingest", lambda rows: (_ for _ in ()).throw(locked))
            reader.poll()
        assert "database is locked" in reader.failures["message_0.db"]
        assert (cache / "message_0.db").is_file()

        Reader(root, key, "owner", cache, mirror).poll()
        (row,) = mirror.pending()
        assert row["text"] == "别漏掉我"


def test_broken_database_and_message_do_not_block_others(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    key  = secrets.token_bytes(32)
    root = tmp_path / "db_storage"
    with ExitStack() as stack:
        mirror = Mirror(tmp_path / "mirror.sqlite3")
        stack.callback(mirror.close)
        contact = root / "contact/contact.db"
        contact.parent.mkdir(parents=True)
        contact.write_bytes(bytes(4096))
        shard = _shard(stack, root / "message/message_0.db", key, "alice")
        shard.conn.executemany(
            f"INSERT INTO {TABLE} VALUES (?,?,?,1,1,2,?,?,NULL,0)",
            [(1, 10, 101, b"\x28\xb5\x2f\xfdbroken", 4), (2, 20, 102, "正常", 0)],
        )
        shard.checkpoint()
        reader = Reader(root, key, "owner", tmp_path / "cache", mirror)
        reader.poll()
        reader.poll()
        assert [row["text"] for row in mirror.batch(0)] == ["[消息内容无法解压]", "正常"]
        assert caplog.text.count("contact.db 读取失败") == 1
        # 联系人库还没读成，历史水位先不锁定。
        assert not mirror.imported()
