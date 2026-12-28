"""微信秘书测试共用：镜像消息、按 SQLCipher 4 逐页加密的数据库和它的 WAL。"""

import hashlib
import hmac
import os
import sqlite3
import struct
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes


def message(local_id: int, **fields: Any) -> dict[str, Any]:
    return {
        "kind"     : "message",
        "shard"    : "a",
        "chat"     : "room",
        "local_id" : local_id,
        "sort_seq" : local_id,
        "server_id": str(local_id),
        "time"     : 20,
        "type"     : 1,
        "sender"   : "guest",
        "mine"     : False,
        "mentioned": False,
        "text"     : '下周的"文献讨论会"改期',
        "quote"    : "",
        "quote_id" : "",
        "revoke"   : False,
        **fields,
    }


def wal_checksum(data: bytes, a: int = 0, b: int = 0) -> tuple[int, int]:
    for x, y in struct.iter_unpack("<II", data):
        a = (a + x + b) % 2**32
        b = (b + y + a) % 2**32
    return a, b


class EncryptedDB:
    # 用 SQLite 自己排布表和索引，为每页预留 IV 和 HMAC 空间。
    def __init__(self, path: Path, key: bytes):
        self.conn = sqlite3.connect(":memory:")
        self.conn.execute("VACUUM")
        header          = bytearray(self.conn.serialize())
        header[20]      = 80
        header[105:107] = (4096 - 80).to_bytes(2, "big")
        self.conn.deserialize(header)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.wal  = Path(f"{path}-wal")
        self.shm  = Path(f"{path}-shm")
        self.salt = os.urandom(16)
        self.enc  = hashlib.pbkdf2_hmac("sha512", key, self.salt, 256000, 32)
        salt      = bytes(v ^ 58 for v in self.salt)
        self.mac  = hashlib.pbkdf2_hmac("sha512", self.enc, salt, 2, 32)

    def _pages(self) -> list[bytes]:
        self.conn.commit()
        data                = bytearray(self.conn.serialize())
        data[18:20]         = b"\2\2"
        result: list[bytes] = []
        for offset in range(0, len(data), 4096):
            iv = os.urandom(16)
            encryptor = Cipher(algorithms.AES(self.enc), modes.CBC(iv)).encryptor()
            start = offset or 16
            body = encryptor.update(bytes(data[start : offset + 4016])) + encryptor.finalize() + iv
            auth = hmac.new(self.mac, body, hashlib.sha512)
            auth.update(struct.pack("<I", len(result) + 1))
            result.append((self.salt if offset == 0 else b"") + body + auth.digest())
        return result

    def checkpoint(self) -> None:
        self.path.write_bytes(b"".join(self._pages()))
        self.wal.write_bytes(b"")
        self.shm.write_bytes(b"")

    def commit(self) -> None:
        if not self.wal.stat().st_size:
            self.salts    = os.urandom(8)
            header        = struct.pack(">IIII", 0x377F0682, 3007000, 4096, 0) + self.salts
            self.checksum = wal_checksum(header)
            self.wal.write_bytes(header + struct.pack(">II", *self.checksum))
            self.frames = 0
        pages = self._pages()
        with self.wal.open("ab") as wal:
            for number, page in enumerate(pages, 1):
                frame = struct.pack(">II", number, len(pages) if number == len(pages) else 0)
                self.checksum = wal_checksum(frame + page, *self.checksum)
                wal.write(frame + self.salts + struct.pack(">II", *self.checksum) + page)
                self.frames += 1
        index = (
            struct.pack(
                "<IIIBBHIIII", 3007000, 0, 1, 1, 0, 4096, self.frames, len(pages), *self.checksum
            )
            + self.salts
        )
        self.shm.write_bytes((index + struct.pack("<II", *wal_checksum(index))) * 2)


def commit_diff(db: EncryptedDB, previous: bytes) -> bytes:
    """仅把明文页相对 previous 发生变化的页面写入 WAL，模拟真实 SQLite 增量提交。"""
    db.conn.commit()
    raw     = bytes(db.conn.serialize())
    current = db._pages()
    if not db.wal.stat().st_size:
        db.salts    = os.urandom(8)
        header      = struct.pack(">IIII", 0x377F0682, 3007000, 4096, 0) + db.salts
        db.checksum = wal_checksum(header)
        db.wal.write_bytes(header + struct.pack(">II", *db.checksum))
        db.frames = 0
    changed = [
        (number, page)
        for number, page in enumerate(current, 1)
        if raw[(number - 1) * 4096 : number * 4096] != previous[(number - 1) * 4096 : number * 4096]
    ]
    with db.wal.open("ab") as wal:
        for idx, (number, page) in enumerate(changed):
            size        = len(current) if idx == len(changed) - 1 else 0
            frame       = struct.pack(">II", number, size)
            db.checksum = wal_checksum(frame + page, *db.checksum)
            wal.write(frame + db.salts + struct.pack(">II", *db.checksum) + page)
            db.frames += 1
    index = (
        struct.pack("<IIIBBHIIII", 3007000, 0, 1, 1, 0, 4096, db.frames, len(current), *db.checksum)
        + db.salts
    )
    db.shm.write_bytes((index + struct.pack("<II", *wal_checksum(index))) * 2)
    return raw
