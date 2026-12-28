# 合成分片覆盖历史导入、WAL 增量、撤回与检查点切换。

import hashlib
import os
import secrets
import sqlite3
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import pytest
import zstandard

from plugins.wechat_secretary import ingest
from plugins.wechat_secretary.ingest import Reader
from plugins.wechat_secretary.mirror import Mirror
from tests.helpers.wechat_test_support import EncryptedDB, commit_diff

GROUP = "team@chatroom"
TABLE = "Msg_" + hashlib.md5(GROUP.encode(), usedforsecurity=False).hexdigest()
LATER = 4_000_000_000  # 晚于镜像第一次启动的发送时间


def _quote_xml(fromusr: str, chatusr: str, content: str, kind: int | str = 1) -> str:
    return (
        "<?xml version='1.0'?><msg><appmsg><title>还在国内么</title><type>57</type><refermsg>"
        f"<type>{kind}</type><svrid>77</svrid><fromusr>{fromusr}</fromusr>"
        f"<chatusr>{chatusr}</chatusr><displayname>某人</displayname><content>{content}</content>"
        "</refermsg></appmsg></msg>"
    )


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


def _fill(shard: EncryptedDB, *rows: tuple[Any, ...]) -> None:
    """按 (local_id, server_id, create_time, local_type, 发送者编号, 正文, source) 写入消息。"""

    shard.conn.executemany(
        f"INSERT INTO {TABLE} VALUES (?1,?1*10,?2,?3,?4,?5,?6,0,?7,0)",
        [(*r, None)[:7] for r in rows],
    )


def _import_all(reader: Reader) -> None:
    while not reader.mirror.progress()[1]:
        reader.poll()


def test_import_and_tail(tmp_path: Path) -> None:
    key = secrets.token_bytes(32)
    root = tmp_path / "db_storage"
    quote = f"alice:\n{_quote_xml('team@chatroom', 'owner', '会议记录')}"
    revoke = "<sysmsg type='revokemsg'><revokemsg><content>bob 撤回了一条消息</content></revokemsg></sysmsg>"
    compress = zstandard.ZstdCompressor(write_content_size=False).compress
    with ExitStack() as stack:
        mirror = Mirror(tmp_path / "mirror.sqlite3")
        stack.callback(mirror.close)
        book = EncryptedDB(root / "contact/contact.db", key)
        stack.callback(book.conn.close)
        book.conn.executescript(
            "CREATE TABLE contact(username,remark,nick_name);"
            "INSERT INTO contact VALUES ('team@chatroom','工作组','群聊')"
        )
        book.checkpoint()
        # 分片编号和时间先后无关，最近写过的 message_0 先导入。
        old    = _shard(stack, root / "message/message_1.db", key, "alice")
        active = _shard(stack, root / "message/message_0.db", key, "bob")
        old.conn.execute(
            f"INSERT INTO {TABLE} VALUES (1,10,101,1,{57 << 32 | 49},2,?,4,NULL,0)",
            (compress(quote.encode()),),
        )
        old.checkpoint()
        # 聊天里粘贴的 XML 没有撤回和引用的效果。
        _fill(active, (1, 102, 2, 1, 2, revoke))
        active.checkpoint()
        os.utime(old.path, (1, 1))
        os.utime(old.wal, (1, 1))

        reader = Reader(root, key, "owner", tmp_path, mirror)
        reader.poll()
        reader.poll()
        # 旧分片还没读，活跃分片又来了新消息：下一轮先导入新消息，再读旧分片。
        _fill(active, (2, 103, LATER, 1, 2, "bob:\n下午开会"))
        active.commit()
        _import_all(reader)
        name, pasted, fresh, history = mirror.batch(0, 100)
        assert name["name"] == mirror.chats()[0]["name"] == "工作组"
        assert pasted["text"] == revoke and not pasted["revoke"] and not pasted["hot"]
        assert fresh["text"] == "下午开会" and fresh["sender"] == "bob" and fresh["hot"]
        assert history["text"] == "还在国内么" and history["quote"] == "会议记录"
        assert history["quote_id"] == "77" and history["mentioned"] and not history["hot"]

        # 微信把撤回的消息就地换成系统通知，local_id 和 server_id 不变。
        active.conn.execute(
            f"UPDATE {TABLE} SET local_type=10000,real_sender_id=0,message_content=? WHERE local_id=2",
            (revoke,),
        )
        active.commit()
        reader.poll()
        (recalled,) = mirror.batch(history["seq"], 100)
        assert recalled["revoke"] and recalled["hot"] and recalled["server_id"] == "103"
        assert recalled["text"] == "bob 撤回了一条消息"
        assert [row["revoked"] for row in mirror.recent(GROUP)] == [0, 0, 1]
        active.checkpoint()
        reader.poll()
        assert mirror.cursor() == recalled["seq"]

        third = _shard(stack, root / "message/message_2.db", key, "charlie")
        _fill(third, (1, 104, LATER, 1, 3, "已处理"))
        third.checkpoint()
        reader.poll()
        (reply,) = mirror.batch(recalled["seq"], 100)
        assert reply["hot"] and reply["mine"]


def test_history_window_counts_from_first_start(tmp_path: Path) -> None:
    key = secrets.token_bytes(32)
    with ExitStack() as stack:
        mirror = Mirror(tmp_path / "mirror.sqlite3")
        stack.callback(mirror.close)
        shard = _shard(stack, tmp_path / "db_storage/message/message_0.db", key, "alice")
        day   = 86400
        _fill(
            shard,
            (1, 101, mirror.started() - 3 * day, 1, 2, "三天前"),
            (2, 102, mirror.started() - day, 1, 2, "昨天"),
        )
        shard.checkpoint()
        reader = Reader(tmp_path / "db_storage", key, "owner", tmp_path / "cache", mirror, 2)
        _import_all(reader)
        assert [row["text"] for row in mirror.recent(GROUP)] == ["昨天"]
        assert not mirror.pending()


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
        _import_all(first)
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
            f"INSERT INTO {target_table} VALUES (2,20,200,{LATER},1,121,'增量新消息',0,NULL,0)"
        )
        baseline = commit_diff(shard, baseline)
        restarted.poll()
        assert seen_dirty == [{target_table}]
        (msg,) = mirror.batch(cursor, 100)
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
        (new_msg,) = mirror.batch(msg["seq"], 100)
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
        shard.conn.execute(f"INSERT INTO {TABLE} VALUES (1,10,101,{LATER},1,2,'别漏掉我',0,NULL,0)")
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
        # 正文解压不出，或者 <type> 长到 int() 不肯转换，都只影响这一条。
        huge = "9" * 5000
        card = f"<msg><appmsg><title>卡片</title><type>{huge}</type></appmsg></msg>"
        shard.conn.executemany(
            f"INSERT INTO {TABLE} VALUES (?1,?1*10,?1+100,1,?2,2,?3,?4,NULL,0)",
            [
                (1, 1, b"\x28\xb5\x2f\xfdbroken", 4),
                (2, 49, card, 0),
                (3, 49, _quote_xml(GROUP, "alice", "原话", huge), 0),
                (4, 1, "正常", 0),
            ],
        )
        shard.checkpoint()
        reader = Reader(root, key, "owner", tmp_path / "cache", mirror)
        reader.poll()
        reader.poll()
        assert [(row["text"], row["quote"]) for row in mirror.batch(0, 100)] == [
            ("[消息内容无法解压]", ""),
            ("卡片", ""),
            ("还在国内么", "原话"),
            ("正常", ""),
        ]
        assert caplog.text.count("contact.db 读取失败") == 1
        # 联系人库一直读不出时，首次导入算没完成，但新来信照常分诊。
        shard.conn.execute(f"INSERT INTO {TABLE} VALUES (5,50,105,{LATER},1,2,'新来信',0,NULL,0)")
        shard.commit()
        reader.poll()
        assert not mirror.progress()[1]
        assert [row["text"] for row in mirror.pending()] == ["新来信"]


def test_xml_messages_are_normalized_to_readable_text() -> None:
    quote_xml = _quote_xml("wxid_a", "", '&lt;msg&gt;&lt;img aeskey="secret"/&gt;&lt;/msg&gt;', 3)
    ann_xml   = (
        '<?xml version="1.0"?><msg><appmsg><type>87</type>'
        "<textannouncement>明早九点消防演习</textannouncement></appmsg></msg>"
    )
    img_xml  = '<?xml version="1.0"?><msg><img aeskey="abc" cdnthumburl="xyz"/></msg>'
    file_xml = (
        '<?xml version="1.0"?><msg><appmsg><type>6</type><title>报告.pdf</title></appmsg></msg>'
    )
    loc_xml     = '<?xml version="1.0"?><msg><location poiname="主楼" label="海淀区"/></msg>'
    revoke_xml  = "<sysmsg><revokemsg><content>撤回了一条消息</content></revokemsg></sysmsg>"
    join_xml    = "wxid_a:\n<sysmsg type='sysmsgtemplate'><sysmsgtemplate/></sysmsg>"
    red_packet  = '<img src="HongbaoIcon.png"/>  你领取了红包'
    sticker_xml = "<msg><appmsg><type>8</type><title/></appmsg></msg>"

    assert ingest._readable(quote_xml, (57 << 32) | 49) == "还在国内么"
    assert ingest._quoted(quote_xml, (57 << 32) | 49) == ("[图片]", "77", {"wxid_a", ""})
    assert ingest._quoted(quote_xml, 1) == ("", "", set())
    nested = _quote_xml(
        "room",
        "wxid_a",
        "wxid_a:\n&lt;msg&gt;&lt;appmsg&gt;&lt;title&gt;纪要&lt;/title&gt;&lt;/appmsg&gt;&lt;/msg&gt;",
        49,
    )
    assert ingest._quoted(nested, (57 << 32) | 49)[0] == "纪要"
    assert ingest._readable(ann_xml, (87 << 32) | 49) == "[群公告] 明早九点消防演习"
    assert ingest._readable(img_xml, 3) == "[图片]"
    assert ingest._readable(file_xml, (6 << 32) | 49) == "[文件] 报告.pdf"
    assert ingest._readable(sticker_xml, (8 << 32) | 49) == "[表情]"
    assert ingest._readable(loc_xml, 48) == "[位置] 主楼"
    assert ingest._readable(revoke_xml, 10000) == "撤回了一条消息"
    assert ingest._readable(join_xml, 10000) == "[系统消息]"
    assert ingest._readable(red_packet, 10000) == "你领取了红包"
    assert ingest._readable("<msg>用户手打的XML</msg>", 1) == "<msg>用户手打的XML</msg>"


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        ("owner", True),
        ("wxid_a,owner", True),
        ("<![CDATA[,owner]]>", True),
        ("<![CDATA[notify@all]]>", True),
        ("<![CDATA[]]>", False),
        ("owner_2,wxid_a", False),
    ],
)
def test_mention_list_forms(names: str, expected: bool) -> None:
    source = f"<msgsource><atuserlist>{names}</atuserlist><silence>0</silence></msgsource>"
    assert ingest._mentioned(source, "owner") is expected
    assert not ingest._mentioned("<msgsource><silence>0</silence></msgsource>", "owner")
