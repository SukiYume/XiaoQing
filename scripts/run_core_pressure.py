"""启动本机合成入站服务，以四个 HTTP 请求验证队列过载后的恢复。"""

from __future__ import annotations

import asyncio
import secrets
import socket
import sys
from pathlib import Path
from typing import Any

from aiohttp import ClientSession

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.channels.admission import InboundAdmission  # noqa: E402
from core.channels.onebot.server import InboundManager  # noqa: E402
from core.sdk.address import channel_context  # noqa: E402


async def post(session: ClientSession, endpoint: str, message_id: int) -> int:
    event = {
        "post_type"   : "message",
        "message_type": "private",
        "user_id"     : 1,
        "message_id"  : message_id,
        "message"     : "本地过载探针",
    }
    async with session.post(endpoint, json=event, allow_redirects=False) as response:
        await response.read()
        return response.status


async def probe() -> None:
    admitted             = asyncio.Event()
    release              = asyncio.Event()
    completed: list[int] = []

    arrivals: set[int] = set()

    def on_admit(event: dict[str, Any]) -> None:
        arrivals.add(event["message_id"])
        if {1, 2} <= arrivals:
            admitted.set()

    async def handle(event: dict[str, Any]) -> list[dict[str, Any]]:
        await release.wait()
        completed.append(event["message_id"])
        return []

    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    base   = f"http://127.0.0.1:{port}"
    token  = secrets.token_urlsafe(24)
    server = InboundManager(
        inbound_http_base = base,
        inbound_ws_uri    = "",
        token             = token,
        handler           = handle,
        admission=InboundAdmission(workers=1, queued=1),
        on_event_admitted=on_admit,
    )
    with channel_context("qq"):
        await server.start()
    try:
        async with ClientSession(headers={"Authorization": f"Bearer {token}"}) as session:
            endpoint = base + "/event"
            async with asyncio.timeout(10), asyncio.TaskGroup() as group:
                # 第一条和第二条都已接纳后再发第三条，保证只探测满队列。
                first  = group.create_task(post(session, endpoint, 1))
                second = group.create_task(post(session, endpoint, 2))
                await admitted.wait()
                refused = await post(session, endpoint, 3)
                release.set()
                accepted  = [await first, await second]
                recovered = await post(session, endpoint, 4)
        print(f"accepted={accepted} overloaded={refused} recovery={recovered} handled={completed}")
        if (
            accepted != [200, 200]
            or refused != 503
            or recovered != 200
            or sorted(completed) != [1, 2, 4]
        ):
            raise RuntimeError("入站过载或恢复检查失败")
    finally:
        release.set()
        await server.stop()


if __name__ == "__main__":
    asyncio.run(probe())
