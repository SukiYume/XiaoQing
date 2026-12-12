"""把 SSH 完整输出排空到受控归档，并向会话发送有界的首尾摘要。"""

from __future__ import annotations

import asyncio
import codecs
import math
import os
import stat
import subprocess
import tempfile
import uuid
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, BinaryIO

from core.shared.atomic_store import keyed_path_lock, protect_directory
from core.shared.lifecycle import to_thread_owned
from core.shared.text import bounded_external_text

from .config import COMMAND_TIMEOUT

_FINAL_RESERVE_CHARS       = 512
_ARCHIVE_MARKER            = b"\n\n--- output exceeded archive budget; middle omitted ---\n\n"
_ARCHIVE_WRITE_BATCH_BYTES = 256 * 1024


@dataclass(frozen=True)
class SSHOutputPolicy:
    """单条命令的消息与归档预算，不限制远端命令本身。"""

    command_timeout_seconds       : float = float(COMMAND_TIMEOUT)
    delivery_max_actions          : int   = 6
    delivery_max_text_chars       : int   = 10_000
    delivery_max_message_chars    : int   = 1_800
    delivery_head_chars           : int   = 6_000
    delivery_tail_chars           : int   = 2_000
    delivery_send_interval_seconds: float = 0.35
    delivery_send_timeout_seconds : float = 5.0
    archive_max_bytes             : int   = 64 * 1024 * 1024
    archive_tail_bytes            : int   = 1024 * 1024
    archive_retention_files       : int   = 20

    @classmethod
    def from_context(cls, context: Any) -> SSHOutputPolicy:
        options                = context.get_settings_snapshot().plugin_config("qingssh")
        parsed: dict[str, Any] = {}
        for field in fields(cls):
            if field.name not in options:
                continue
            value    = options[field.name]
            integral = isinstance(field.default, int)
            try:
                if isinstance(value, bool) or (
                    integral and isinstance(value, float) and not value.is_integer()
                ):
                    raise ValueError
                number = int(value) if integral else float(value)
                if not math.isfinite(number):
                    raise ValueError
            except (OverflowError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"{field.name} must be a finite {'integer' if integral else 'number'}"
                ) from exc
            parsed[field.name] = number
        return cls(**parsed)

    def __post_init__(self) -> None:
        if self.command_timeout_seconds < 0:
            raise ValueError("command_timeout_seconds must be zero or positive")
        if not 2 <= self.delivery_max_actions <= 20:
            raise ValueError("delivery_max_actions must be between 2 and 20")
        if not 1024 <= self.delivery_max_text_chars <= 60_000:
            raise ValueError("delivery_max_text_chars must be between 1024 and 60000")
        if not 256 <= self.delivery_max_message_chars <= 3_000:
            raise ValueError("delivery_max_message_chars must be between 256 and 3000")
        if not 256 <= self.delivery_head_chars:
            raise ValueError("delivery_head_chars must be at least 256")
        if not 128 <= self.delivery_tail_chars:
            raise ValueError("delivery_tail_chars must be at least 128")
        if self.delivery_head_chars > self.delivery_max_message_chars * (
            self.delivery_max_actions - 1
        ):
            raise ValueError("delivery_head_chars exceeds the reserved output action capacity")
        if (
            self.delivery_head_chars + self.delivery_tail_chars + _FINAL_RESERVE_CHARS
            > self.delivery_max_text_chars
        ):
            raise ValueError("Delivery head/tail budgets exceed delivery_max_text_chars")
        if not 0 <= self.delivery_send_interval_seconds <= 60:
            raise ValueError("delivery_send_interval_seconds must be between 0 and 60")
        if not 0 < self.delivery_send_timeout_seconds <= 300:
            raise ValueError("delivery_send_timeout_seconds must be between 0 and 300")
        if not 1024 * 1024 <= self.archive_max_bytes <= 1024 * 1024 * 1024:
            raise ValueError("archive_max_bytes must be between 1 MiB and 1 GiB")
        if not 64 * 1024 <= self.archive_tail_bytes <= self.archive_max_bytes // 2:
            raise ValueError(
                "archive_tail_bytes must be between 64 KiB and half the archive budget"
            )
        if not 1 <= self.archive_retention_files <= 1000:
            raise ValueError("archive_retention_files must be between 1 and 1000")


@dataclass(frozen=True)
class SSHOutputSummary:
    """命令输出结束后可安全记录的传输统计。"""

    total_chars       : int
    total_bytes       : int
    delivery_truncated: bool
    delivery_errors   : int


class _Archive:
    """原始字节分批落盘；达到上限后只更新末尾的一段。"""

    def __init__(self, directory: Path, policy: SSHOutputPolicy):
        self.directory                = directory
        self.policy                   = policy
        self.file: BinaryIO | None    = None
        self.path: Path | None        = None
        self.destination: Path | None = None
        self.error                    = ""
        self.created_directory        = False
        self.tail                     = b""

    def write(self, chunk: bytes) -> None:
        if self.error:
            return
        try:
            if self.file is None:
                if self.directory.is_symlink() or (
                    os.name == "nt"
                    and self.directory.exists()
                    and bool(
                        getattr(self.directory.lstat(), "st_file_attributes", 0)
                        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
                    )
                ):
                    raise OSError("unsafe archive directory")
                self.created_directory = not self.directory.exists()
                protect_directory(self.directory)
                fd, name = tempfile.mkstemp(
                    prefix=".ssh-output-", suffix=".tmp", dir=self.directory
                )
                self.path = Path(name)
                self.file = os.fdopen(fd, "w+b")
            head  = self.policy.archive_max_bytes - self.policy.archive_tail_bytes
            count = min(len(chunk), head - self.file.tell())
            if count:
                self.file.write(chunk[:count])
            if count < len(chunk):
                self.tail = (
                    self.tail + chunk[max(count, len(chunk) - self.policy.archive_tail_bytes) :]
                )[-self.policy.archive_tail_bytes :]
        except (OSError, subprocess.SubprocessError) as exc:
            self.error = type(exc).__name__
            self.discard()

    def finish(self, truncated: bool) -> None:
        if self.file is None or self.path is None:
            return
        try:
            if truncated:
                # 两个截点各自回到 UTF-8 字符边界；标记也计入总字节预算。
                end = self.file.tell()
                self.file.seek(max(0, end - 4))
                last = self.file.read()
                # 左端可能从多字节字符中间开始；只截掉未完成的尾字符。
                decoder = codecs.getincrementaldecoder("utf-8")(errors="ignore")
                decoder.decode(last, final=False)
                self.file.seek(end - len(decoder.getstate()[0]))
                self.file.write(_ARCHIVE_MARKER)
                self.tail = (
                    self.tail[-(self.policy.archive_tail_bytes - len(_ARCHIVE_MARKER)) :]
                    .decode("utf-8", errors="ignore")
                    .encode("utf-8")
                )
            self.file.write(self.tail)
            self.file.flush()
            os.fsync(self.file.fileno())
            self.file.close()
            self.file   = None
            destination = self.directory / f"ssh-output-{uuid.uuid4().hex}.txt"
            with keyed_path_lock(self.directory):
                self.path.replace(destination)
                self.path        = None
                self.destination = destination
                archives         = sorted(
                    (
                        p
                        for p in self.directory.glob("ssh-output-*.txt")
                        if p != destination and not p.is_symlink() and p.is_file()
                    ),
                    key=lambda p: (p.stat().st_mtime_ns, p.name),
                )
                for old in archives[
                    : max(0, len(archives) + 1 - self.policy.archive_retention_files)
                ]:
                    with suppress(OSError):
                        old.unlink(missing_ok=True)
        except OSError as exc:
            self.error = type(exc).__name__
            self.discard()

    def discard(self) -> None:
        if self.file is not None:
            with suppress(OSError):
                self.file.close()
            self.file = None
        for path in (self.path, self.destination):
            if path is not None:
                with suppress(OSError):
                    path.unlink(missing_ok=True)
        self.path = self.destination = None
        if self.created_directory:
            with suppress(OSError):
                self.directory.rmdir()


class SSHOutputRelay:
    """一个有界首尾缓冲供发送；磁盘归档独立保留原始字节。"""

    def __init__(
        self,
        *,
        output_dir: Path,
        policy: SSHOutputPolicy,
        send_text: Callable[[str], Awaitable[None]],
    ) -> None:
        self.policy     = policy
        self._send_text = send_text
        self._archive   = _Archive(output_dir, policy)
        self._batch     = bytearray()
        self._preview   = ""
        self._visible = self._total = self._bytes = 0
        self._sent = self._actions = self._chars = self._errors = 0
        self._changed  = asyncio.Event()
        self._closed   = False
        self._finished = False
        self._sender = asyncio.create_task(self._send_head(), name="qingssh-output-sender")

    async def feed(self, text: Any) -> None:
        if self._closed or text is None or not (value := str(text)):
            return
        policy = self.policy
        raw = value.encode("utf-8", errors="replace")
        visible = bounded_external_text(
            value, max_chars=len(value), max_bytes=len(raw), suffix="", strip=False
        )
        self._total += len(value)
        self._bytes += len(raw)
        self._visible += len(visible)
        head  = self._preview[: policy.delivery_head_chars]
        added = visible[: policy.delivery_head_chars - len(head)]
        tail  = (
            self._preview[policy.delivery_head_chars :]
            + visible[max(len(added), len(visible) - policy.delivery_tail_chars) :]
        )
        self._preview = head + added + tail[-policy.delivery_tail_chars :]
        self._changed.set()
        offset = 0
        while offset < len(raw) and not self._archive.error:
            count = min(_ARCHIVE_WRITE_BATCH_BYTES - len(self._batch), len(raw) - offset)
            self._batch.extend(raw[offset : offset + count])
            offset += count
            if len(self._batch) == _ARCHIVE_WRITE_BATCH_BYTES:
                await self._flush_archive()

    async def _flush_archive(self) -> None:
        if self._batch:
            chunk = bytes(self._batch)
            self._batch.clear()
            await to_thread_owned(self._archive.write, chunk)

    async def _send(self, value: str) -> None:
        value = value[
            : min(
                self.policy.delivery_max_message_chars,
                self.policy.delivery_max_text_chars - self._chars,
            )
        ]
        if value:
            self._actions += 1
            self._chars += len(value)
            try:
                async with asyncio.timeout(self.policy.delivery_send_timeout_seconds):
                    await self._send_text(value)
            except Exception:
                self._errors += 1

    async def _send_head(self) -> None:
        policy = self.policy
        loop   = asyncio.get_running_loop()
        while self._actions < policy.delivery_max_actions - 1:
            await self._changed.wait()
            self._changed.clear()
            end = min(self._visible, policy.delivery_head_chars)
            if self._sent == end:
                if self._closed or end == policy.delivery_head_chars:
                    return
                continue
            # 小片段按时间合并；数据足够时立即拆出一条消息。
            deadline = loop.time() + policy.delivery_send_interval_seconds
            while not self._closed and end - self._sent < policy.delivery_max_message_chars:
                try:
                    async with asyncio.timeout_at(deadline):
                        await self._changed.wait()
                except TimeoutError:
                    break
                self._changed.clear()
                end = min(self._visible, policy.delivery_head_chars)
            chunk = self._preview[
                self._sent : min(end, self._sent + policy.delivery_max_message_chars)
            ]
            self._sent += len(chunk)
            await self._send(chunk)
            if self._sent < end or self._closed:
                self._changed.set()
            if policy.delivery_send_interval_seconds and self._sent < policy.delivery_head_chars:
                await asyncio.sleep(policy.delivery_send_interval_seconds)

    async def finish(self, status: str) -> SSHOutputSummary:
        if self._closed:
            raise RuntimeError("SSH output relay is already closed")
        self._closed = True
        self._changed.set()
        await asyncio.shield(self._sender)
        truncated         = self._visible > self._sent
        archive_truncated = self._bytes > self.policy.archive_max_bytes
        summary           = status.strip()
        if truncated:
            await self._flush_archive()
            await to_thread_owned(self._archive.finish, archive_truncated)
            summary += f"\n⚠️ 消息输出已截断（原始 {self._total} 字符），以上为开头摘要。"
            if self._archive.destination:
                label = "受控首尾归档" if archive_truncated else "完整输出"
                summary += f"\n{label}文件：{self._archive.destination.name}"
            else:
                summary += f"\n完整输出归档失败（{self._archive.error}）"
            heading   = "\n末尾摘要：\n"
            available = min(
                self.policy.delivery_tail_chars,
                self.policy.delivery_max_message_chars - len(summary) - len(heading),
                self._visible - self._sent,
            )
            if available > 0:
                summary += heading + self._preview[-available:]
        elif self._archive.file is not None:
            await to_thread_owned(self._archive.discard)
        self._batch.clear()
        await self._send(summary)
        self._finished = True
        return SSHOutputSummary(self._total, self._bytes, truncated, self._errors)

    async def abort(self) -> None:
        if not self._finished:
            self._closed = True
            self._sender.cancel()
            await asyncio.gather(self._sender, return_exceptions=True)
            self._batch.clear()
            await to_thread_owned(self._archive.discard)
