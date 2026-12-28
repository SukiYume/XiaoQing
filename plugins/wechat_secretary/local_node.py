"""Windows 本机入口。只读取机主配置的数据库，独立于小青主进程运行。"""

import argparse
import asyncio
import json
import logging
import os
import re
import shutil
import socket
import sqlite3
import sys
import threading
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

from aiohttp import ClientConnectorError, ClientError

from core.shared.process_tree import start_process

from .ingest import Reader, databases, key_for_db
from .mirror import Mirror
from .pages import verify_key
from .transport import PORT, sync
from .worker import usable_root


def _read(
    root: Path,
    key: bytes | Mapping[str, bytes],
    owner: str,
    history_days: int,
    path: Path,
    stop: threading.Event,
) -> None:
    cache = path.parent / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    with closing(Mirror(path, searchable=False)) as mirror:
        reader = Reader(root, key, owner, cache, mirror, history_days)
        while not stop.is_set():
            try:
                reader.poll()
            except (OSError, sqlite3.Error) as error:
                logging.warning("微信数据导入失败，稍后重试：%s", error)
                stop.wait(10)
            stop.wait(2 if reader.failures else 0.4)


def _ssh_env() -> tuple[str, dict[str, str] | None]:
    binary = shutil.which("ssh") or "ssh"
    if sys.platform != "win32":
        return binary, None
    # Git OpenSSH 执行 ProxyJump 时通过 SHELL 启动 POSIX 子命令，避免空值或误落到 WSL bash。
    resolved   = Path(binary).resolve()
    candidates = (
        (resolved.parents[2] / "bin" / "bash.exe", resolved.parent / "bash.exe")
        if len(resolved.parents) >= 3
        else (resolved.parent / "bash.exe",)
    )
    for bash in candidates:
        if bash.is_file():
            return str(resolved), {**os.environ, "SHELL": str(bash)}
    return binary, None


async def _tail(stream: asyncio.StreamReader) -> str:
    """把输出读到结束，只留最后 512 字节。"""

    tail = bytearray()
    while chunk := await stream.read(1024):
        tail.extend(chunk)
        del tail[:-512]
    return tail.decode("utf-8", errors="replace").strip()


async def _tunnel(mirror: Mirror, host: str, token: str, roots: list[Path]) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    ssh_bin, env = _ssh_env()
    # 连同 ProxyJump 启动的子进程一起管理，断线重连和节点退出时都不留下 ssh。
    tree = await start_process(
        [
            ssh_bin,
            "-N",
            "-T",
            "-C",
            "-L",
            f"127.0.0.1:{port}:127.0.0.1:{PORT}",
            "-oBatchMode=yes",
            "-oExitOnForwardFailure=yes",
            "-oConnectTimeout=5",
            "-oControlPath=none",
            "--",
            host,
        ],
        env          = env,
        merge_stderr = True,
    )
    assert tree.process.stdout is not None
    output = asyncio.create_task(_tail(tree.process.stdout))
    try:
        # 等待转发端口就绪，成功后在本条连接上持续同步。
        for _ in range(40):
            if tree.process.returncode is not None:
                break
            try:
                await sync(mirror, token, port, roots=roots, via=host)
                return
            except ClientConnectorError:
                await asyncio.sleep(0.2)
    finally:
        code = tree.process.returncode
        await tree.terminate()
        if detail := await output:
            logging.warning("ssh %s：%s", host, detail.splitlines()[-1][:200])
    raise ConnectionError(f"SSH 隧道没有就绪（退出码 {code}）")


async def _connect(mirror: Mirror, hosts: list[str], token: str, roots: list[Path]) -> None:
    while True:
        for host in hosts:
            try:
                await _tunnel(mirror, host, token, roots)
            except (OSError, ClientError, ValueError, sqlite3.Error) as error:
                logging.warning("经 %s 同步中断：%s: %s", host, type(error).__name__, error)
        await asyncio.sleep(3)


async def _run(
    root: Path,
    key: bytes | Mapping[str, bytes],
    owner: str,
    history_days: int,
    hosts: list[str],
    token: str,
    roots: list[Path],
) -> None:
    path = Path("data/wechat_secretary/wechat_mirror.sqlite3")
    stop = threading.Event()
    with closing(Mirror(path, searchable=False)) as mirror:
        try:
            async with asyncio.TaskGroup() as jobs:
                jobs.create_task(
                    asyncio.to_thread(_read, root, key, owner, history_days, path, stop)
                )
                jobs.create_task(_connect(mirror, hosts, token, roots))
        finally:
            stop.set()


def _parse_keys(
    options: Mapping[str, Any], parser: argparse.ArgumentParser
) -> bytes | dict[str, bytes]:
    raw_key = options.get("db_key", "")
    if isinstance(raw_key, str) and raw_key.strip():
        if not re.fullmatch(r"[0-9a-fA-F]{64}", raw_key.strip()):
            parser.error("db_key 须为 64 位十六进制字符串")
        return bytes.fromhex(raw_key.strip())

    raw_map = options.get("db_keys")
    if isinstance(raw_map, str) and raw_map.strip():
        key_file = Path(raw_map.strip())
        if not key_file.is_file():
            parser.error(f"找不到 db_keys 文件：{key_file}")
        raw_map = json.loads(key_file.read_text(encoding="utf-8-sig"))
    if isinstance(raw_map, Mapping) and raw_map:
        parsed: dict[str, bytes] = {}
        for name, item in raw_map.items():
            if not isinstance(name, str) or name.startswith("_"):
                continue
            hex_val = item.get("enc_key", "") if isinstance(item, Mapping) else item
            if not isinstance(hex_val, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", hex_val):
                parser.error(f"db_keys 中 {name} 的密钥须为 64 位十六进制字符串")
            parsed[name.replace("\\", "/").lstrip("/")] = bytes.fromhex(hex_val)
        if parsed:
            return parsed
    parser.error("请在本机 plugins.wechat_secretary 配置 db_key 或 db_keys")


def main() -> None:
    parser = argparse.ArgumentParser(description="个人微信只读节点")
    parser.add_argument("command", nargs="?", choices=["verify-key"], help="校验本机各数据库首页")
    verify = parser.parse_args().command == "verify-key"
    config = Path("config/secrets.json")
    if not config.is_file():
        parser.error("请在本机 config/secrets.json 配置 plugins.wechat_secretary")
    options = (
        json.loads(config.read_text(encoding="utf-8-sig"))
        .get("plugins", {})
        .get("wechat_secretary", {})
    )
    key  = _parse_keys(options, parser)
    root = Path(options.get("db_dir", ""))
    if not root.is_absolute() or not root.is_dir():
        parser.error("请将 db_dir 设为本机 db_storage 的绝对路径")

    required = databases(root)
    if not required:
        parser.error("db_dir 下找不到核心数据库")
    if not verify:
        files = required
    elif isinstance(key, bytes):
        files = sorted(root.rglob("*.db"))
    else:
        extra = [root / rel for rel in key if (root / rel).is_file()]
        files = sorted(set(required) | set(extra))

    owner = options.get("self_wxid", "")
    hosts = options.get("ssh_hosts", [])
    token = options.get("token", "")
    days  = options.get("history_days", 0)
    if not verify:
        if (
            not isinstance(hosts, list)
            or not hosts
            or not all(isinstance(h, str) and h.strip() for h in hosts)
        ):
            parser.error("请将 ssh_hosts 设为可用的 SSH 别名列表")
        if not owner or not token.strip():
            parser.error("请配置 self_wxid 和 token")
        if type(days) is not int or days < 0:
            parser.error("history_days 须为不小于 0 的整数，0 表示导入全部历史")
    failed = []
    for path in files:
        db_key = key_for_db(root, path, key)
        if db_key is None:
            failed.append(f"{path.relative_to(root)} (缺少密钥)")
            continue
        try:
            verify_key(path, db_key)
        except (ValueError, OSError):
            failed.append(str(path.relative_to(root)))
    if failed:
        parser.error(f"{len(failed)}/{len(files)} 个库读取或首页认证失败：{', '.join(failed)}")
    if verify:
        print(f"全部 {len(files)} 个数据库首页认证通过")
        return

    allowed = options.get("allowed_cwd_roots", [])
    if not isinstance(allowed, list) or not all(
        isinstance(p, str) and Path(p).is_absolute() and usable_root(Path(p)) for p in allowed
    ):
        parser.error(
            "请将 allowed_cwd_roots 设为本机目录的绝对路径列表，"
            "不能含符号链接、网络路径和以点开头或名称敏感的目录"
        )
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        asyncio.run(_run(root, key, owner, days, hosts, token, [Path(p) for p in allowed]))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
