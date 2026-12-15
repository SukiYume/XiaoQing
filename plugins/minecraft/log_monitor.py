"""有界读取 Minecraft 日志，并提取需要转发的玩家事件。"""

from __future__ import annotations

import json
import logging
import os
import re
from collections import deque
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import BinaryIO

from core.shared.atomic_store import atomic_write_text
from core.shared.log import LogEvent

log = logging.getLogger(__name__)

# Minecraft 玩家名：日志事件正则与 /mc tell 校验共用。
PLAYER_NAME_PATTERN = r"[A-Za-z0-9_]{1,16}"


class PlayerEventType(str, Enum):
    """插件会转发的日志事件类型。"""

    CHAT        = "chat"
    JOIN        = "join"
    LEAVE       = "leave"
    DEATH       = "death"
    ADVANCEMENT = "advancement"


@dataclass(frozen=True, slots=True)
class PlayerEvent:
    """已解析且与原始日志行解耦的最小事件。"""

    event_type: PlayerEventType
    player    : str
    message   : str | None = None


@dataclass(slots=True)
class LogBatch:
    """一次有界轮询的事件、丢弃统计和待提交游标。"""

    events        : list[PlayerEvent]
    matched_total : int        = 0
    dropped_events: int        = 0
    skipped_bytes : int        = 0
    skipped_lines : int | None = 0
    cursor_before : int | None = None
    cursor_after  : int | None = None
    file_identity : str | None = None


class LogMonitor:
    """跟踪一个日志文件；只有投递确认后才持久化读取位置。"""

    LOG_PREFIX_PATTERN = re.compile(
        r"^\[\d{1,2}:\d{2}:\d{2}\] \[[^\]\r\n]+/INFO\]: (?P<body>[^\r\n]*)\Z"
    )
    CHAT_PATTERN     = re.compile(rf"^<(?P<player>{PLAYER_NAME_PATTERN})> (?P<message>.+)\Z")
    PRESENCE_PATTERN = re.compile(
        rf"^(?P<player>{PLAYER_NAME_PATTERN}) (?P<action>joined|left) the game\Z"
    )
    ADVANCEMENT_PATTERN = re.compile(
        rf"^(?P<player>{PLAYER_NAME_PATTERN}) has "
        r"(?:made the advancement|completed the challenge|reached the goal) "
        r"\[(?P<message>.+)\]\Z"
    )
    DEATH_PATTERN = re.compile(
        rf"^(?P<player>{PLAYER_NAME_PATTERN}) (?P<message>"
        r"(?:was slain|was shot|drowned|burned|fell|hit the ground|was blown up|"
        r"was killed|died|withered away|was squashed|was pricked|walked into a cactus|"
        r"suffocated|starved|was impaled|was fireballed|was pummeled|was stung|froze|"
        r"was skewered|was obliterated)(?: .*)?)\Z"
    )

    MAX_READ_BYTES              = 1024 * 1024
    MAX_EVENTS_PER_CHECK        = 1000
    MAX_SKIPPED_LINE_SCAN_BYTES = 4 * 1024 * 1024

    def __init__(self, log_path: str, *, state_path: str | Path | None = None) -> None:
        self.log_path                   = Path(log_path)
        self.state_path                 = Path(state_path) if state_path is not None else None
        self._last_position             = 0
        self._file_identity: str | None = None
        self._initialized               = False

    @staticmethod
    def _identity(stat: os.stat_result) -> str:
        return f"{stat.st_dev}:{stat.st_ino}"

    def _load_saved_position(self, *, file_identity: str, current_size: int) -> int | None:
        """已持久化的游标；日志换了文件或变短时从头读，没有游标时返回 ``None``。"""

        if self.state_path is None or not self.state_path.is_file():
            return None
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            if state["file_identity"] != file_identity or state["position"] > current_size:
                return 0
            return int(state["position"])
        except (ValueError, KeyError, TypeError) as exc:
            # 游标文件读不懂时从当前文件末尾继续，避免重放整份历史日志造成洪泛。
            log.error(LogEvent("log_monitor.cursor_rejected", error=exc))
            return current_size

    def initialize(self) -> bool:
        """读取文件身份；无历史游标时从末尾开始，不回放旧日志。"""

        try:
            with self.log_path.open("rb") as file:
                stat = os.fstat(file.fileno())
            file_identity  = self._identity(stat)
            saved_position = self._load_saved_position(
                file_identity=file_identity, current_size=stat.st_size
            )
            self._last_position = stat.st_size if saved_position is None else saved_position
            self._file_identity = file_identity
            self._initialized   = True
            log.info(
                LogEvent(
                    "log_monitor.init",
                    status   = "initialized",
                    payload  = str(self.log_path),
                    position = self._last_position,
                )
            )
            return True
        except FileNotFoundError:
            log.warning(LogEvent("log_monitor.init", status="missing", payload=str(self.log_path)))
        except Exception as exc:
            log.error(
                LogEvent("log_monitor.init", status="failed", payload=str(self.log_path), error=exc)
            )
        self._initialized = False
        return False

    def _count_skipped_lines(self, file: BinaryIO, start: int, end: int) -> int | None:
        if end - start > self.MAX_SKIPPED_LINE_SCAN_BYTES:
            return None
        count = 0
        file.seek(start)
        remaining = end - start
        while remaining > 0:
            chunk = file.read(min(64 * 1024, remaining))
            if not chunk:
                break
            count += chunk.count(b"\n")
            remaining -= len(chunk)
        return count

    @staticmethod
    def _drop_partial_prefix(
        file: BinaryIO, *, read_start: int, content: bytes
    ) -> tuple[bytes, int]:
        if read_start <= 0 or not content:
            return content, 0
        file.seek(read_start - 1)
        if file.read(1) == b"\n":
            return content, 0
        newline   = content.find(b"\n")
        discarded = len(content) if newline < 0 else newline + 1
        return content[discarded:], discarded

    @staticmethod
    def _keep_complete_lines(content: bytes, *, content_start: int) -> tuple[bytes, int]:
        last_newline = content.rfind(b"\n")
        if last_newline < 0:
            return b"", content_start
        cursor_after = content_start + last_newline + 1
        return content[: last_newline + 1], cursor_after

    def _read_window(self) -> tuple[bytes, LogBatch]:
        """读取一个有界窗口，返回完整行的内容和只带游标、跳过统计的批次。"""

        # fstat 与读取使用同一文件句柄，避免日志轮换时把两个不同文件拼在一起。
        with self.log_path.open("rb") as file:
            stat = os.fstat(file.fileno())
            current_size = stat.st_size
            current_identity = self._identity(stat)
            cursor_before = self._last_position
            rotated = current_identity != self._file_identity or current_size < cursor_before
            read_position = 0 if rotated else cursor_before
            if rotated:
                log.info(LogEvent("log_monitor.rotated"))
            if current_size == read_position:
                batch = LogBatch(
                    events        = [],
                    cursor_before = cursor_before,
                    cursor_after  = current_size,
                    file_identity = current_identity,
                )
                return b"", batch

            read_start                = read_position
            skipped_bytes             = 0
            skipped_lines: int | None = 0
            if current_size - read_position > self.MAX_READ_BYTES:
                read_start    = current_size - self.MAX_READ_BYTES
                skipped_bytes = read_start - read_position
                skipped_lines = self._count_skipped_lines(file, read_position, read_start)
                log.warning(
                    LogEvent("log_monitor.backlog_truncated", max_bytes=self.MAX_READ_BYTES)
                )
            file.seek(read_start)
            content = file.read(current_size - read_start)
            content, prefix_bytes = self._drop_partial_prefix(
                file, read_start=read_start, content=content
            )
            if prefix_bytes:
                skipped_bytes += prefix_bytes
                if skipped_lines is not None:
                    skipped_lines += 1
            content_start = read_start + prefix_bytes
            content, cursor_after = self._keep_complete_lines(content, content_start=content_start)
            batch = LogBatch(
                events        = [],
                skipped_bytes = skipped_bytes,
                skipped_lines = skipped_lines,
                cursor_before = cursor_before,
                cursor_after  = cursor_after,
                file_identity = current_identity,
            )
            return content, batch

    def check_updates(self) -> LogBatch:
        """读取一个有界窗口；异常时返回不可提交的空批次。"""

        if not self._initialized and not self.initialize():
            return LogBatch(events=[])
        try:
            content, batch = self._read_window()
            batch.events, batch.matched_total = self._parse_events(content)
        except Exception as exc:
            self._initialized = False
            log.error(
                LogEvent("log_monitor.poll", status="failed", payload=str(self.log_path), error=exc)
            )
            return LogBatch(events=[])
        batch.dropped_events = batch.matched_total - len(batch.events)
        return batch

    def commit(self, batch: LogBatch) -> bool:
        """仅提交仍与当前内存游标衔接的批次，拒绝乱序或重复确认。"""

        cursor_after  = batch.cursor_after
        file_identity = batch.file_identity
        if (
            batch.cursor_before != self._last_position
            or cursor_after is None
            or file_identity is None
        ):
            return False
        # 文件身份与位置都没变时静止日志不必每轮原子写盘。
        if cursor_after != self._last_position or file_identity != self._file_identity:
            if self.state_path is not None:
                state = {"version": 1, "position": cursor_after, "file_identity": file_identity}
                atomic_write_text(self.state_path, json.dumps(state))
            self._last_position = cursor_after
            self._file_identity = file_identity
        return True

    def _parse_events(self, content: bytes) -> tuple[list[PlayerEvent], int]:
        retained: deque[PlayerEvent] = deque(maxlen=self.MAX_EVENTS_PER_CHECK)
        matched_total = 0
        for line in content.decode("utf-8", errors="replace").splitlines():
            event = self._parse_line(line)
            if event is not None:
                matched_total += 1
                retained.append(event)
        return list(retained), matched_total

    def _parse_line(self, line: str) -> PlayerEvent | None:
        prefix = self.LOG_PREFIX_PATTERN.fullmatch(line)
        if prefix is None:
            return None
        body = prefix.group("body")

        match = self.CHAT_PATTERN.fullmatch(body)
        if match is not None:
            return PlayerEvent(PlayerEventType.CHAT, match.group("player"), match.group("message"))

        match = self.PRESENCE_PATTERN.fullmatch(body)
        if match is not None:
            event_type = (
                PlayerEventType.JOIN if match.group("action") == "joined" else PlayerEventType.LEAVE
            )
            return PlayerEvent(event_type, match.group("player"))

        match = self.ADVANCEMENT_PATTERN.fullmatch(body)
        if match is not None:
            return PlayerEvent(
                PlayerEventType.ADVANCEMENT, match.group("player"), match.group("message")
            )

        match = self.DEATH_PATTERN.fullmatch(body)
        if match is not None:
            return PlayerEvent(PlayerEventType.DEATH, match.group("player"), match.group("message"))
        return None


__all__ = ["LogBatch", "LogMonitor", "PlayerEvent", "PlayerEventType"]
