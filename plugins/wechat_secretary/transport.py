import asyncio
import hmac
import json
import logging
import sqlite3
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

from aiohttp import ClientSession, ClientTimeout, ClientWebSocketResponse, WSMsgType, web

from core.shared.log import LogEvent

from .mirror import Mirror
from .worker import execute, folders

log = logging.getLogger(__name__)

PORT        = 12008
MAX_MESSAGE = 8 * 1024 * 1024
BATCH_ROWS  = 2000  # 一批最多同步多少条，合起来超过 MAX_MESSAGE 时减半重试
JOB_TIMEOUT = 300


class Link:
    def __init__(self, mirror: Mirror, token: str):
        self.mirror                                             = mirror
        self.auth                                               = f"Bearer {token}".encode()
        self.ws: web.WebSocketResponse | None                   = None
        self.pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        # 本机最近一次报来的状态：镜像里共有多少条，历史是否导入完，哪些目录可以交办任务。
        # 每次连上以后，本机报来进度之前 total 是 None。
        self.total: int | None  = None
        self.imported           = False
        self.folders: list[str] = []

    @property
    def online(self) -> bool:
        return self.ws is not None and self.ws.prepared and not self.ws.closed

    async def run(self, job: dict[str, Any]) -> dict[str, Any]:
        ws = self.ws
        if ws is None or not self.online:
            raise ConnectionError("本机节点离线")
        task_id                               = job["id"]
        reply: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self.pending[task_id]                 = reply
        try:
            async with asyncio.timeout(JOB_TIMEOUT):
                await ws.send_json({"job": job})
                return await reply
        except (TimeoutError, asyncio.CancelledError):
            try:
                async with asyncio.timeout(2):
                    await ws.send_json({"cancel": task_id})
            except (ConnectionError, TimeoutError):
                await ws.close()
            raise
        finally:
            self.pending.pop(task_id, None)

    async def accept(self, request: web.Request) -> web.WebSocketResponse:
        if not hmac.compare_digest(request.headers.get("Authorization", "").encode(), self.auth):
            raise web.HTTPUnauthorized()
        if self.ws is not None:
            raise web.HTTPConflict()

        ws = web.WebSocketResponse(heartbeat=15, max_msg_size=MAX_MESSAGE)
        self.ws, self.total = ws, None
        try:
            await ws.prepare(request)
            await ws.send_json({"cursor": self.mirror.cursor()})
            async for message in ws:
                if message.type != WSMsgType.TEXT:
                    break
                try:
                    packet = message.json()
                    if "result" in packet:
                        reply  = self.pending.get(packet["id"])
                        result = packet["result"]
                        if not isinstance(result, dict) or not isinstance(result.get("text"), str):
                            raise ValueError("本机回报无效")
                        if reply is not None and not reply.done():
                            reply.set_result(result)
                        continue
                    if "folders" in packet:
                        if not isinstance(packet["folders"], list):
                            raise ValueError("目录列表无效")
                        self.folders = [str(name) for name in packet["folders"]]
                        continue
                    if "total" in packet:
                        self.total, self.imported = int(packet["total"]), bool(packet["imported"])
                        continue
                    rows = packet["rows"]
                    if not isinstance(rows, list) or len(rows) > BATCH_ROWS:
                        raise ValueError("镜像批次无效")
                    await asyncio.to_thread(self.mirror.receive, rows)
                except (KeyError, TypeError, ValueError, sqlite3.Error) as error:
                    log.warning(LogEvent("sync.rejected", error=error))
                    # 原因随关闭帧交给本机节点写进日志，关闭帧里最多放 123 字节。
                    reason = str(error).encode()[:120].decode(errors="ignore")
                    await ws.close(code=1008, message=reason.encode())
                    break
                # 事务提交才应答，断线后从同一个 SQLite 游标续传。
                await ws.send_json({"cursor": self.mirror.cursor()})
        except ConnectionError:
            pass
        finally:
            self.ws = None
            for reply in self.pending.values():
                if not reply.done():
                    reply.set_exception(ConnectionError("本机连接中断，请核对执行结果"))
        return ws

    async def close(self, app: web.Application) -> None:
        if self.ws is not None:
            await self.ws.close(code=1001)


LINK = web.AppKey("link", Link)


async def start_server(mirror: Mirror, token: str, port: int = PORT) -> web.AppRunner:
    if not token.strip():
        raise ValueError("请配置微信秘书同步令牌")
    app       = web.Application()
    app[LINK] = Link(mirror, token)
    app.router.add_get("/sync", app[LINK].accept)
    app.on_shutdown.append(app[LINK].close)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", port).start()
    except OSError:
        await runner.cleanup()
        raise
    return runner


async def _work(
    ws: ClientWebSocketResponse, mirror: Mirror, job: dict[str, Any], roots: Sequence[Path]
) -> None:
    task_id = job["id"]
    # 修改任务在动手前领取，连接中断后由机主核对结果，重连不会重复写入。
    try:
        claimed = True
        if job.get("kind") == "modify" and job.get("approved") is True:
            with mirror.db:
                mirror.db.execute("CREATE TABLE IF NOT EXISTS executed(id TEXT PRIMARY KEY)")
                claimed = (
                    mirror.db.execute(
                        "INSERT OR IGNORE INTO executed VALUES (?)", (task_id,)
                    ).rowcount
                    == 1
                )
        if claimed:
            result = await execute(job, roots, Path("data/wechat_staging"))
        else:
            result = {"text": "本机已接收过该修改，请先核对执行结果"}
    except Exception:
        # 远端在等回报，任何失败都要答复。
        log.exception("协办任务 %s 失败", task_id)
        result = {"text": "本机协办失败，请核对执行结果"}
    with suppress(ConnectionError):
        await ws.send_json({"id": task_id, "result": result})


async def _upload(ws: ClientWebSocketResponse, mirror: Mirror, cursor: int) -> int | None:
    rows = mirror.batch(cursor, BATCH_ROWS)
    while rows:
        payload = json.dumps({"rows": rows}, ensure_ascii=False)
        if len(payload.encode()) < MAX_MESSAGE:
            async with asyncio.timeout(20):
                await ws.send_str(payload)
            return int(rows[-1]["seq"])
        if len(rows) == 1:
            raise ValueError("单条微信记录超过传输上限")
        rows = rows[: len(rows) // 2]
    return None


async def sync(
    mirror: Mirror,
    token: str,
    port: int = PORT,
    *,
    roots: Sequence[Path] = (),
    via: str              = "",
) -> None:
    url     = f"ws://127.0.0.1:{port}/sync"
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        ClientSession(timeout=ClientTimeout(total=10)) as client,
        client.ws_connect(url, headers=headers, heartbeat=15, max_msg_size=MAX_MESSAGE) as ws,
    ):
        cursor                              = -1
        expected                            = None
        reported                            = None
        jobs: dict[str, asyncio.Task[None]] = {}
        await ws.send_json({"folders": folders(roots)})
        try:
            while True:
                # 心跳、游标和协办共用一个接收点，任务执行期间仍可同步镜像。
                try:
                    message = await ws.receive(timeout=20 if cursor < 0 or expected else 0.2)
                except TimeoutError:
                    if cursor < 0 or expected:
                        raise
                else:
                    if message.type != WSMsgType.TEXT:
                        raise ConnectionError(f"微信同步连接关闭 {message.extra or message.data}")
                    packet = message.json()
                    if not isinstance(packet, dict):
                        raise ValueError("微信同步数据无效")
                    if "cancel" in packet:
                        if task := jobs.get(packet["cancel"]):
                            task.cancel()
                        continue
                    if "job" in packet:
                        job     = packet["job"]
                        task_id = job.get("id") if isinstance(job, dict) else None
                        if not isinstance(task_id, str) or not task_id.isdecimal():
                            raise ValueError("协办任务编号无效")
                        jobs = {k: t for k, t in jobs.items() if not t.done()}
                        if task_id not in jobs:
                            jobs[task_id] = asyncio.create_task(_work(ws, mirror, job, roots))
                        continue
                    if cursor < 0:
                        log.info(
                            "%s已连上远端，从第 %s 条之后续传",
                            f"经 {via} " if via else "",
                            packet.get("cursor"),
                        )
                    cursor = packet.get("cursor", -1)
                    if not isinstance(cursor, int) or not 0 <= cursor <= mirror.cursor():
                        raise ValueError("微信镜像游标无效")
                    if expected and cursor != expected:
                        raise ValueError("微信镜像游标不一致")
                if (progress := mirror.progress()) != reported:
                    reported = progress
                    total, imported = progress
                    await ws.send_json({"total": total, "imported": imported})
                expected = await _upload(ws, mirror, cursor)
        finally:
            for task in jobs.values():
                if not task.cancelling():
                    task.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)
