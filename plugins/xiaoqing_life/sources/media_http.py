"""给 ffmpeg 提供可寻址的本机媒体入口；远端每个字节块经过公共 HTTP 安全边界。"""

from __future__ import annotations

import asyncio
import re
import secrets
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass

import aiohttp
from aiohttp import web

from core.shared.bounded_http import (
    BROWSER_USER_AGENT,
    SafeHttpError,
    UnsafeUrlError,
    fetch_public_bytes,
)

from .base import SourceError
from .bilibili import REFERER

BLOCK_BYTES = 1024 * 1024
# B站 媒体的分发域名（含子域）：playurl 给的地址在前四个下面，CDN 会把部分 Range 请求 302 到 smtcdns.com 的边缘节点。
MEDIA_HOST_SUFFIXES = (
    "bilivideo.com",
    "bilivideo.cn",
    "bilivideo.net",
    "acgvideo.com",
    "smtcdns.com",
)
_MEDIA_HOSTS = tuple(f".{suffix}" for suffix in MEDIA_HOST_SUFFIXES)


@dataclass(slots=True)
class ByteBudget:
    remaining: int


class _MediaProxy:
    def __init__(self, urls: list[str], budget: ByteBudget) -> None:
        self.urls, self.budget = urls, budget
        self.size                           = 0
        self.cache: OrderedDict[int, bytes] = OrderedDict()
        self.lock                           = asyncio.Lock()
        self.handlers: set[asyncio.Task]    = set()

    async def block(self, index: int) -> bytes:
        async with self.lock:
            if index in self.cache:
                self.cache.move_to_end(index)
                return self.cache[index]
            start = index * BLOCK_BYTES
            end   = min(start + BLOCK_BYTES, self.size or start + BLOCK_BYTES) - 1
            for url in self.urls:
                if self.budget.remaining < end - start + 1:
                    raise SourceError("bili_video", "download_limit")
                # 失败请求也占字节预算，限制重试与客户端预读的总资源消耗。
                self.budget.remaining -= end - start + 1
                try:
                    response = await fetch_public_bytes(
                        url,
                        headers={"Referer": REFERER, "User-Agent": BROWSER_USER_AGENT},
                        timeout_seconds=15,
                        max_bytes=BLOCK_BYTES,
                        byte_range=(start, end),
                        allowed_schemes={"https"},
                        allowed_hosts=_MEDIA_HOSTS,
                        allowed_content_type_prefixes=(
                            "video/",
                            "audio/",
                            "application/octet-stream",
                            "binary/octet-stream",
                        ),
                    )
                except (SafeHttpError, UnsafeUrlError, aiohttp.ClientError, TimeoutError):
                    continue
                if response is None:
                    continue
                size = int(response.headers["Content-Range"].rsplit("/", 1)[1])
                if self.size and self.size != size:
                    continue
                self.size = size
                self.budget.remaining += end - start + 1 - len(response.body)
                self.cache[index] = response.body
                while len(self.cache) > 8:
                    self.cache.popitem(last=False)
                return response.body
            raise SourceError("bili_video", "download_failed_or_too_large")

    async def handle(self, request: web.Request) -> web.StreamResponse:
        start, end = 0, self.size - 1
        partial = "Range" in request.headers
        if partial:
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", request.headers["Range"])
            if match is None:
                raise web.HTTPRequestRangeNotSatisfiable()
            start = int(match[1])
            end   = min(int(match[2]), end) if match[2] else end
        if not 0 <= start <= end < self.size:
            raise web.HTTPRequestRangeNotSatisfiable()
        headers = {
            "Content-Type"  : "application/octet-stream",
            "Accept-Ranges" : "bytes",
            "Content-Length": str(end - start + 1),
        }
        if partial:
            headers["Content-Range"] = f"bytes {start}-{end}/{self.size}"
        response = web.StreamResponse(status=206 if partial else 200, headers=headers)
        task = asyncio.current_task()
        assert task is not None
        self.handlers.add(task)
        try:
            await response.prepare(request)
            if request.method != "HEAD":
                while start <= end:
                    block = await self.block(start // BLOCK_BYTES)
                    chunk = block[
                        start % BLOCK_BYTES : min(
                            len(block), end - (start // BLOCK_BYTES) * BLOCK_BYTES + 1
                        )
                    ]
                    await response.write(chunk)
                    start += len(chunk)
            await response.write_eof()
        except (ConnectionError, SourceError):
            response.force_close()
        finally:
            self.handlers.discard(task)
        return response


@asynccontextmanager
async def media_input(urls: list[str], budget: ByteBudget):
    """只绑定 loopback 的一次性入口；退出时取消连接及其正在读取的远端块。"""
    proxy = _MediaProxy(urls, budget)
    await proxy.block(0)
    app   = web.Application()
    token = secrets.token_hex(16)
    app.router.add_get("/" + token, proxy.handle)
    runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=1)
    try:
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        yield f"http://127.0.0.1:{runner.addresses[0][1]}/{token}"
    finally:
        pending = tuple(proxy.handlers)
        for task in pending:
            task.cancel()
        try:
            await asyncio.gather(*pending, return_exceptions=True)
        finally:
            await runner.cleanup()
