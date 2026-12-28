import hashlib
import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

import pytest

from plugins.wechat_secretary.pages import Snapshot, verify_key
from tests.helpers.wechat_test_support import EncryptedDB


@contextmanager
def _writer_lock(path: Path) -> Iterator[None]:
    """Windows 上 SQLite 写入时对 -shm 第 120 字节起的强制锁。其他系统的锁不影响读取。"""

    with path.open("r+b", buffering=0) as shm:
        if sys.platform == "win32":
            import msvcrt

            shm.seek(120)
            msvcrt.locking(shm.fileno(), msvcrt.LK_NBLCK, 8)
        yield
        if sys.platform == "win32":
            shm.seek(120)
            msvcrt.locking(shm.fileno(), msvcrt.LK_UNLCK, 8)


def _values(path: Path) -> list[int]:
    with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        return [row[0] for row in conn.execute("SELECT value FROM items")]


def test_authenticated_checkpoint_and_wal(tmp_path: Path) -> None:
    key    = os.urandom(32)
    db     = EncryptedDB(tmp_path / "source.db", key)
    reader = Snapshot(db.path, key, tmp_path / "view.db")
    with closing(db.conn) as conn:
        conn.executescript("CREATE TABLE items(value); INSERT INTO items VALUES (1)")
        db.checkpoint()
        verify_key(db.path, key)
        verify_key(db.path, db.enc)
        raw_reader = Snapshot(db.path, db.enc, tmp_path / "raw_view.db")
        assert raw_reader.refresh() and _values(raw_reader.target) == [1]
        with pytest.raises(ValueError):
            verify_key(db.path, os.urandom(32))
        assert reader.refresh() and _values(reader.target) == [1]
        assert not reader.refresh()

        conn.execute("INSERT INTO items VALUES (2)")
        db.commit()
        assert reader.refresh() and _values(reader.target) == [1, 2]
        old_index = db.shm.read_bytes()
        conn.execute("INSERT INTO items VALUES (3)")
        db.commit()
        index = db.shm.read_bytes()
        db.shm.write_bytes(old_index)
        assert not reader.refresh()
        db.shm.write_bytes(index)
        wal = db.wal.read_bytes()
        db.wal.write_bytes(wal[:-1] + bytes([wal[-1] ^ 1]))
        with pytest.raises(ValueError):
            reader.refresh()
        assert _values(reader.target) == [1, 2]
        db.wal.write_bytes(wal)
        assert reader.refresh() and _values(reader.target) == [1, 2, 3]

        conn.execute("INSERT INTO items VALUES (4)")
        db.checkpoint()
        assert reader.refresh() and _values(reader.target) == [1, 2, 3, 4]
        conn.execute("INSERT INTO items VALUES (5)")
        db.commit()
        db.shm.write_bytes(old_index)
        with pytest.raises(OSError):
            reader.refresh()
        # 仅 WAL 可用时，截断的最后一帧前面的未提交页也要留给下一轮。
        db.shm.write_bytes(bytes(96))
        wal = db.wal.read_bytes()
        db.wal.write_bytes(wal[:-1])
        assert not reader.refresh()
        db.wal.write_bytes(wal)
        assert reader.refresh() and _values(reader.target) == [1, 2, 3, 4, 5]

        db.checkpoint()
        raw = db.path.read_bytes()
        db.path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with pytest.raises(ValueError):
            reader.refresh()
        assert _values(reader.target) == [1, 2, 3, 4, 5]


def test_persistent_cache_reuses_base_and_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key    = os.urandom(32)
    db     = EncryptedDB(tmp_path / "source.db", key)
    target = tmp_path / "cache" / "source.db"
    with closing(db.conn) as conn:
        conn.executescript("CREATE TABLE items(value); INSERT INTO items VALUES (1)")
        db.checkpoint()
        first = Snapshot(db.path, key, target)
        assert first.refresh() and first.changed_pages is None
        assert _values(target) == [1]

        # 模拟重启：复用持久化快照，无变更时不重读主库。
        restarted = Snapshot(db.path, key, target)
        monkeypatch.setattr(restarted, "_base", lambda *a: (_ for _ in ()).throw(AssertionError()))
        assert not restarted.refresh()

        # 增量 WAL 帧只追赶增量，不触发主库重建。
        conn.execute("INSERT INTO items VALUES (2)")
        db.commit()
        assert restarted.refresh() and restarted.changed_pages is not None
        assert _values(target) == [1, 2]

        # 缓存文件头损坏或主库换盐时自动重建。
        target.write_bytes(b"corrupted" * 600)
        rebuilt = Snapshot(db.path, key, target)
        assert rebuilt.refresh() and rebuilt.changed_pages is None
        assert _values(target) == [1, 2]

        db.salt = os.urandom(16)
        db.enc  = hashlib.pbkdf2_hmac("sha512", key, db.salt, 256000, 32)
        db.mac  = hashlib.pbkdf2_hmac("sha512", db.enc, bytes(v ^ 58 for v in db.salt), 2, 32)
        db.checkpoint()
        resalted = Snapshot(db.path, key, target)
        assert resalted.refresh() and resalted.changed_pages is None
        assert _values(target) == [1, 2]


def test_read_while_writer_holds_index_lock(tmp_path: Path) -> None:
    key    = os.urandom(32)
    db     = EncryptedDB(tmp_path / "source.db", key)
    reader = Snapshot(db.path, key, tmp_path / "view.db")
    with closing(db.conn) as conn:
        conn.executescript("CREATE TABLE items(value); INSERT INTO items VALUES (1)")
        db.checkpoint()
        conn.execute("INSERT INTO items VALUES (2)")
        db.commit()
        db.shm.write_bytes(db.shm.read_bytes() + bytes(32 * 1024 - 96))
        with _writer_lock(db.shm):
            assert reader.refresh() and _values(reader.target) == [1, 2]


def test_stale_frames_after_unclean_exit(tmp_path: Path) -> None:
    key    = os.urandom(32)
    db     = EncryptedDB(tmp_path / "source.db", key)
    reader = Snapshot(db.path, key, tmp_path / "view.db")
    with closing(db.conn) as conn:
        conn.executescript("CREATE TABLE items(value); INSERT INTO items VALUES (1)")
        db.checkpoint()
        conn.execute("INSERT INTO items VALUES (2)")
        db.commit()
        old = db.wal.read_bytes()
        db.checkpoint()
        conn.execute("INSERT INTO items VALUES (3)")
        db.commit()
        # 日志从头覆盖写入，尾部还留着上一世代的帧，索引文件已经丢失。
        db.wal.write_bytes(db.wal.read_bytes() + old[32:])
        db.shm.unlink()
        assert reader.refresh() and _values(reader.target) == [1, 2, 3]
        assert not reader.refresh()
