import hashlib
import hmac
import json
import os
import struct
import sys
from pathlib import Path
from typing import BinaryIO

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

PAGE       = 4096
FRAME      = 24 + PAGE
_RESERVED  = bytes(80)
_PACK_PAGE = struct.Struct("<I").pack

if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes.wintypes import HANDLE

    _kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel.CreateFileW.restype = HANDLE

    def _shared(path: Path) -> BinaryIO:
        # GENERIC_READ、共享读写删除、OPEN_EXISTING。让微信照常轮换 WAL 文件。
        handle = _kernel.CreateFileW(str(path), 0x80000000, 7, None, 3, 0, None)
        if handle == HANDLE(-1).value:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
        except OSError:
            _kernel.CloseHandle(HANDLE(handle))
            raise
        # 微信用 -shm 第 120 到 127 字节做强制锁。缓冲读取会越过要读的范围碰到锁区而报错。
        return os.fdopen(fd, "rb", buffering=0)

else:

    def _shared(path: Path) -> BinaryIO:
        return path.open("rb", buffering=0)


def _page(raw: bytes, number: int, keys: tuple[bytes, bytes]) -> bytes:
    # 首页以盐代替 SQLite 文件头。每页认证密文、IV 和小端页号。
    start = 16 if number == 1 else 0
    auth  = hmac.digest(keys[1], raw[start:-64] + _PACK_PAGE(number), "sha512")
    if len(raw) != PAGE or not hmac.compare_digest(auth, raw[-64:]):
        raise ValueError(f"SQLCipher 第 {number} 页认证失败")
    decrypt     = Cipher(algorithms.AES(keys[0]), modes.CBC(raw[-80:-64])).decryptor()
    header      = b"SQLite format 3\0" if number == 1 else b""
    body: bytes = decrypt.update(raw[start:-80]) + decrypt.finalize()
    return header + body + _RESERVED


def _resolve_keys(key: bytes, first_page: bytes) -> tuple[bytes, bytes]:
    if len(key) != 32 or len(first_page) != PAGE:
        raise ValueError("SQLCipher 口令或首页长度错误")
    salt     = first_page[:16]
    mac_salt = bytes(b ^ 0x3A for b in salt)
    # 优先匹配已派生的分库 enc_key（2 次迭代），不匹配再按主口令做 256000 次 PBKDF2 派生。
    raw_mac = hashlib.pbkdf2_hmac("sha512", key, mac_salt, 2, 32)
    if hmac.compare_digest(
        hmac.digest(raw_mac, first_page[16:-64] + _PACK_PAGE(1), "sha512"),
        first_page[-64:],
    ):
        _page(first_page, 1, (key, raw_mac))
        return key, raw_mac
    enc  = hashlib.pbkdf2_hmac("sha512", key, salt, 256000, 32)
    pair = (enc, hashlib.pbkdf2_hmac("sha512", enc, mac_salt, 2, 32))
    _page(first_page, 1, pair)
    return pair


def verify_key(path: Path, key: bytes) -> None:
    with _shared(path) as source:
        _resolve_keys(key, source.read(PAGE))


def _checksum(data: bytes, order: str, a: int = 0, b: int = 0) -> tuple[int, int]:
    for x, y in struct.iter_unpack(order + "II", data):
        a = (a + x + b) & 0xFFFFFFFF
        b = (b + y + a) & 0xFFFFFFFF
    return a, b


def _header(path: Path, size: int) -> bytes:
    try:
        with _shared(path) as source:
            return source.read(size)
    except FileNotFoundError:
        return b""


def _wal_state(path: Path) -> tuple[bytes, bytes]:
    head  = _header(Path(f"{path}-wal"), 32)
    index = _header(Path(f"{path}-shm"), 96)
    if index and any(index):
        if (
            len(index) != 96
            or index[:48] != index[48:]
            or int.from_bytes(index[:4], sys.byteorder) != 3007000
            or index[12] != 1
            or _checksum(index[:40], "=") != struct.unpack_from("=II", index, 40)
        ):
            raise OSError("WAL 索引尚未稳定")
        if not int.from_bytes(index[16:20], sys.byteorder):
            return b"", b""
        if index[32:40] != head[16:24] or int.from_bytes(index[14:16], sys.byteorder) != PAGE:
            raise OSError("WAL 索引与日志世代不一致")
    else:
        index = b""
    if head:
        if len(head) != 32 or int.from_bytes(head[8:12], "big") != PAGE:
            raise ValueError("WAL 页长错误")
        if int.from_bytes(head[:4], "big") not in (0x377F0682, 0x377F0683):
            raise ValueError("WAL 文件头错误")
        if _checksum(head[:24], ">" if head[3] & 1 else "<") != struct.unpack_from(">II", head, 24):
            raise ValueError("WAL 文件头校验失败")
    return head, index


class Snapshot:
    # 仅导入线程读写 target。冷启动和 WAL 世代切换时重建，平时复用持久化快照并只追赶增量帧。
    def __init__(self, path: Path, key: bytes, target: Path):
        self.path                               = path
        self.key                                = key
        self.target                             = target
        self.state_path                         = target.with_name(target.name + ".state.json")
        self.salt                               = b""
        self.keys: tuple[bytes, bytes] | None   = None
        self.head                               = b""
        self.frame                              = 0
        self.checksum                           = (0, 0)
        self.stamp: tuple[int, int, int] | None = None
        self.changed_pages: set[int] | None     = None
        self._load_state()

    def _load_state(self) -> None:
        if not self.target.is_file() or not self.state_path.is_file():
            return
        try:
            if self.target.stat().st_size < PAGE:
                return
            with self.target.open("rb") as existing:
                if existing.read(16) != b"SQLite format 3\0":
                    return
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
            stamp    = saved["stamp"]
            salt     = bytes.fromhex(saved["salt"])
            head     = bytes.fromhex(saved["head"])
            frame    = saved["frame"]
            checksum = saved["checksum"]
            if (
                isinstance(stamp, list)
                and len(stamp) == 3
                and all(type(v) is int for v in stamp)
                and len(salt) == 16
                and len(head) in (0, 32)
                and type(frame) is int
                and frame >= 0
                and isinstance(checksum, list)
                and len(checksum) == 2
                and all(type(v) is int for v in checksum)
            ):
                self.stamp    = (stamp[0], stamp[1], stamp[2])
                self.salt     = salt
                self.head     = head
                self.frame    = frame
                self.checksum = (checksum[0], checksum[1])
        except (OSError, ValueError, TypeError, KeyError):
            self.stamp    = None
            self.salt     = b""
            self.head     = b""
            self.frame    = 0
            self.checksum = (0, 0)

    def _save_state(self) -> None:
        payload = {
            "stamp"   : list(self.stamp) if self.stamp else None,
            "salt"    : self.salt.hex(),
            "head"    : self.head.hex(),
            "frame"   : self.frame,
            "checksum": list(self.checksum),
        }
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(self.state_path)

    def invalidate(self) -> None:
        self.stamp         = None
        self.changed_pages = None
        self.state_path.unlink(missing_ok=True)
        self.target.unlink(missing_ok=True)

    def _frames(
        self, head: bytes, index: bytes, reload: bool
    ) -> tuple[dict[int, bytes], int, int, tuple[int, int]]:
        if self.keys is None:
            raise ValueError("SQLCipher 密钥尚未初始化")
        order = ">" if head[3] & 1 else "<"
        frame = 0 if reload else self.frame
        checksum = struct.unpack_from(">II", head, 24) if frame == 0 else self.checksum
        limit = int.from_bytes(index[16:20], sys.byteorder) if index else None
        updates: dict[int, bytes] = {}
        pending: dict[int, bytes] = {}
        commit, pages, last = frame, 0, checksum
        with _shared(Path(f"{self.path}-wal")) as wal:
            wal.seek(32 + frame * FRAME)
            while limit is None or frame < limit:
                data = wal.read(FRAME)
                if len(data) != FRAME:
                    break
                number, size = struct.unpack_from(">II", data)
                checksum = _checksum(data[:8] + data[24:], order, *checksum)
                if (
                    not number
                    or data[8:16] != head[16:24]
                    or checksum != struct.unpack_from(">II", data, 16)
                ):
                    # 没有索引时和 SQLite 恢复日志一样，第一个无效帧之后都是上一世代的残留。
                    if limit is None:
                        break
                    raise ValueError(f"WAL 第 {frame + 1} 帧校验失败")
                pending[number] = _page(data[24:], number, self.keys)
                frame += 1
                if size:
                    updates.update(pending)
                    pending.clear()
                    commit, pages, last = frame, size, checksum
        if index and (
            commit != limit
            or last != struct.unpack_from("=II", index, 24)
            or (updates and pages != int.from_bytes(index[20:24], sys.byteorder))
        ):
            raise OSError("WAL 提交帧与索引不一致")
        return updates, pages, commit, last

    def _base(self, scratch: Path, size: int) -> None:
        with _shared(self.path) as source, scratch.open("wb") as output:
            first_page = source.read(PAGE)
            salt       = first_page[:16]
            if self.keys is None or salt != self.salt or not salt:
                self.keys = _resolve_keys(self.key, first_page)
                self.salt = salt
            output.write(_page(first_page, 1, self.keys))
            for offset in range(PAGE, size, PAGE):
                # SQLite 在 1 GiB 处保留整页给文件锁。
                if offset == 1 << 30:
                    source.seek(PAGE, os.SEEK_CUR)
                    output.write(bytes(PAGE))
                    continue
                output.write(_page(source.read(PAGE), offset // PAGE + 1, self.keys))

    def refresh(self) -> bool:
        stat         = self.path.stat()
        stamp        = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        salt_changed = False
        if self.keys is None:
            with _shared(self.path) as source:
                first_page = source.read(PAGE)
            salt         = first_page[:16]
            keys         = _resolve_keys(self.key, first_page)
            salt_changed = bool(self.salt) and salt != self.salt
            self.keys    = keys
            self.salt    = salt
        elif stamp != self.stamp:
            salt_changed = _header(self.path, 16) != self.salt

        head, index = _wal_state(self.path)
        reload = (
            salt_changed
            or not self.target.is_file()
            or self.stamp is None
            or (head != self.head if self.head else stamp != self.stamp)
        )
        if head:
            count = (Path(f"{self.path}-wal").stat().st_size - 32) // FRAME
            limit = int.from_bytes(index[16:20], sys.byteorder) if index else count
            if count < limit:
                raise OSError("WAL 文件短于索引")
            reload |= self.frame > limit
        elif not reload:
            return False

        self.target.parent.mkdir(parents=True, exist_ok=True)
        scratch = self.target.with_name(self.target.name + ".tmp")
        try:
            if reload:
                self._base(scratch, stat.st_size)
                # 大库读取期间允许同一世代继续提交，采用主库读完后的提交水位。
                current, index = _wal_state(self.path)
                if head != current:
                    raise OSError("主库读取期间发生 WAL 切换")
            updates, pages, frame, checksum = (
                self._frames(head, index, reload) if head else ({}, 0, 0, (0, 0))
            )
            if not reload and not updates:
                return False
            if head and _wal_state(self.path)[0] != head:
                raise OSError("读取期间发生 WAL 切换")

            # 全部帧通过认证后再动私有副本，失败时让下轮从主库重建。
            if not reload:
                self.target.replace(scratch)
            with scratch.open("r+b") as output:
                for number, data in updates.items():
                    if number <= pages:
                        output.seek((number - 1) * PAGE)
                        output.write(data)
                if pages:
                    output.truncate(pages * PAGE)
            scratch.replace(self.target)
        except (OSError, ValueError):
            self.stamp         = None
            self.changed_pages = None
            scratch.unlink(missing_ok=True)
            self.state_path.unlink(missing_ok=True)
            raise
        self.stamp, self.head, self.frame, self.checksum = stamp, head, frame, checksum
        self.changed_pages = None if reload else set(updates)
        self._save_state()
        return True
