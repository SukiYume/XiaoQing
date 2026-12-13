"""Windows 生产启动链的一环：运行一个子进程，把 stdout、stderr 写进各自会轮转的日志。

监控器（``run-bot-monitor.ps1``）不直接重定向输出：子进程一直占着日志文件，Windows 上就没法改名轮转。
这里用两个线程各读一条管道、写一份日志，文件满了先关闭再改名重开。子进程放进 Job Object，本程序
退出或被结束时整棵进程树一起结束。

用法::

    python scripts/run_process_with_rotating_logs.py --stdout-log <文件> --stderr-log <文件> \\
        --max-bytes <字节数> --backup-count <份数> --cwd <目录> -- <命令> [参数...]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import threading
from pathlib import Path
from typing import BinaryIO

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.shared.windows_job import WindowsJob  # noqa: E402

_READ_SIZE = 64 * 1024
# 主进程退出后，后代可能还占着管道；最多等这么久就不再等剩下的输出。
_DRAIN_SECONDS = 5.0


def pump(stream: BinaryIO, path: Path, max_bytes: int, backup_count: int) -> None:
    """把一条输出流写进日志，直到管道关闭；超过 ``max_bytes`` 时改名为 ``.1``、``.2``…，最多留 ``backup_count`` 份。"""

    log = path.open("ab", buffering=0)
    while chunk := stream.read(_READ_SIZE):
        if log.tell() and log.tell() + len(chunk) > max_bytes:
            log.close()
            backups = [path.with_name(f"{path.name}.{i}") for i in range(1, backup_count + 1)]
            for older, newer in zip(
                reversed(backups), [*reversed(backups[:-1]), path], strict=True
            ):
                if newer.exists():
                    newer.replace(older)
            log = path.open("ab", buffering=0)
        log.write(chunk)
    log.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--stdout-log", required=True, type=Path)
    parser.add_argument("--stderr-log", required=True, type=Path)
    parser.add_argument("--max-bytes", required=True, type=int)
    parser.add_argument("--backup-count", required=True, type=int)
    parser.add_argument("--cwd", required=True, type=Path)
    parser.add_argument("command", nargs="+")
    args = parser.parse_args(argv)

    process = subprocess.Popen(
        args.command,
        cwd           = args.cwd,
        stdin         = subprocess.DEVNULL,
        stdout        = subprocess.PIPE,
        stderr        = subprocess.PIPE,
        bufsize       = 0,
        creationflags = subprocess.CREATE_NO_WINDOW,
    )
    job     = WindowsJob(process.pid)
    threads = [
        threading.Thread(
            target=pump, args=(stream, path, args.max_bytes, args.backup_count), daemon=True
        )
        for stream, path in ((process.stdout, args.stdout_log), (process.stderr, args.stderr_log))
    ]
    for thread in threads:
        thread.start()
    code = process.wait()
    for thread in threads:
        thread.join(_DRAIN_SECONDS)
    job.close()
    return code


if __name__ == "__main__":
    raise SystemExit(main())
