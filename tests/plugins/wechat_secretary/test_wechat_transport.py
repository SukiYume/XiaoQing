import asyncio
import secrets
from contextlib import closing
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError

from plugins.wechat_secretary import local_node, transport
from plugins.wechat_secretary.mirror import Mirror
from plugins.wechat_secretary.transport import LINK, start_server, sync


async def test_sync_resume(tmp_path: Path) -> None:
    token = secrets.token_hex()
    with (
        closing(Mirror(tmp_path / "source.db")) as local,
        closing(Mirror(tmp_path / "remote.db")) as remote,
    ):
        runner = await start_server(remote, token, 0)
        host, port = runner.addresses[0]
        assert host == "127.0.0.1"
        try:
            with pytest.raises(WSServerHandshakeError) as error:
                await sync(local, secrets.token_hex(), port)
            assert error.value.status == 401

            local.ingest({"kind": "contact", "chat": str(i), "name": "同事"} for i in range(2005))
            # 远端已提交，本机在接收确认前掉线。
            async with (
                ClientSession() as client,
                client.ws_connect(
                    f"ws://{host}:{port}/sync",
                    headers={"Authorization": f"Bearer {token}"},
                ) as ws,
            ):
                assert await ws.receive_json() == {"cursor": 0}
                await ws.send_json({"rows": local.batch(0, 1)})
                async with asyncio.timeout(2):
                    while remote.cursor() != 1:
                        await asyncio.sleep(0.01)
            async with asyncio.timeout(2):
                while runner.app[LINK].ws is not None:
                    await asyncio.sleep(0.01)

            task = asyncio.create_task(sync(local, token, port))
            async with asyncio.timeout(3):
                while remote.cursor() != local.cursor():
                    await asyncio.sleep(0.01)
                local.finish_import()
                local.ingest([{"kind": "contact", "chat": "room", "name": "日程"}])
                while remote.cursor() != local.cursor():
                    await asyncio.sleep(0.01)
            assert local.batch(0, 3000) == remote.batch(0, 3000)
            assert (runner.app[LINK].total, runner.app[LINK].imported) == local.progress()
        finally:
            await runner.cleanup()
        with pytest.raises(ConnectionError):
            await task


def _ssh(returncode: int | None, output: bytes) -> SimpleNamespace:
    stdout = asyncio.StreamReader()
    stdout.feed_data(output)
    stdout.feed_eof()
    process = SimpleNamespace(returncode=returncode, stdout=stdout)
    return SimpleNamespace(process=process, terminate=AsyncMock())


@pytest.mark.parametrize(
    ("packet", "reason"),
    [
        ({"rows": [{"kind": "contact", "seq": 5, "chat": "1", "name": "甲"}]}, "缺少序号 1"),
        ({"folders": "project"}, "目录列表无效"),
    ],
)
async def test_rejected_packet_reports_reason(
    tmp_path: Path, packet: dict[str, Any], reason: str
) -> None:
    token = secrets.token_hex()
    with closing(Mirror(tmp_path / "remote.db")) as remote:
        runner = await start_server(remote, token, 0)
        host, port = runner.addresses[0]
        try:
            async with (
                ClientSession() as client,
                client.ws_connect(
                    f"ws://{host}:{port}/sync", headers={"Authorization": f"Bearer {token}"}
                ) as ws,
            ):
                await ws.receive_json()
                await ws.send_json(packet)
                closed = await ws.receive(timeout=2)
                assert closed.type == WSMsgType.CLOSE and reason in str(closed.extra)
        finally:
            await runner.cleanup()


async def test_route_and_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    git_root = tmp_path / "Git"
    git_ssh  = git_root / "usr" / "bin" / "ssh.exe"
    git_bash = git_root / "bin" / "bash.exe"
    git_ssh.parent.mkdir(parents=True)
    git_bash.parent.mkdir(parents=True)
    git_ssh.write_bytes(b"")
    git_bash.write_bytes(b"")
    monkeypatch.setattr(local_node.shutil, "which", lambda _name: str(git_ssh))

    failed = _ssh(255, b"kex_exchange_identification: banner line invalid\n")
    active = _ssh(None, b"")
    launch = AsyncMock(side_effect=[failed, active])
    monkeypatch.setattr(local_node, "start_process", launch)
    monkeypatch.setattr(local_node, "sync", AsyncMock(side_effect=asyncio.CancelledError))
    with closing(Mirror(tmp_path / "local.db")) as local, pytest.raises(asyncio.CancelledError):
        await local_node._connect(local, ["first", "second"], secrets.token_hex(), [])
    assert [call.args[0][-1] for call in launch.await_args_list] == ["first", "second"]
    first_call = launch.await_args_list[0]
    assert not any("StrictHostKeyChecking=" in arg for arg in first_call.args[0])
    if local_node.sys.platform == "win32":
        assert first_call.kwargs["env"]["SHELL"] == str(git_bash.resolve())
    assert "banner line invalid" in caplog.text and "退出码 255" in caplog.text
    failed.terminate.assert_awaited_once()
    active.terminate.assert_awaited_once()


async def _hold(started: asyncio.Event, stopped: asyncio.Event, *args: object) -> None:
    started.set()
    try:
        await asyncio.Event().wait()
    finally:
        stopped.set()


async def test_duplex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    token  = secrets.token_hex()
    result = {"text": "已完成", "name": "draft.txt", "content": "b2s="}
    worker = AsyncMock(return_value=result)
    monkeypatch.setattr(transport, "execute", worker)
    job = {"id": "1", "kind": "modify", "task": "整理目录", "path": "work", "approved": True}
    async with asyncio.timeout(8):
        with (
            closing(Mirror(tmp_path / "source.db")) as local,
            closing(Mirror(tmp_path / "remote.db")) as remote,
        ):
            runner = await start_server(remote, token, 0)
            link   = runner.app[LINK]
            with pytest.raises(ConnectionError):
                await link.run(job)
            client = asyncio.create_task(
                sync(local, token, runner.addresses[0][1], roots=[tmp_path])
            )
            try:
                local.ingest([{"kind": "contact", "chat": "1", "name": "甲"}])
                while remote.cursor() != 1:
                    await asyncio.sleep(0.01)
                assert link.folders[0] == tmp_path.name
                assert await link.run(job) == result
                worker.assert_awaited_once_with(job, [tmp_path], Path("data/wechat_staging"))

                # 保持本机任务挂起，同时同步新来信，再分别取消、超时和断开连接。
                for task_id in ("2", "3", "4"):
                    started            = asyncio.Event()
                    stopped            = asyncio.Event()
                    worker.side_effect = partial(_hold, started, stopped)
                    monkeypatch.setattr(transport, "JOB_TIMEOUT", 0.3 if task_id == "3" else 5)
                    request = asyncio.create_task(link.run({**job, "id": task_id}))
                    await started.wait()
                    if task_id == "2":
                        local.ingest([{"kind": "contact", "chat": "2", "name": "乙"}])
                        while remote.cursor() != 2:
                            await asyncio.sleep(0.01)
                        request.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await request
                    elif task_id == "3":
                        with pytest.raises(TimeoutError):
                            await request
                    else:
                        client.cancel()
                        with pytest.raises(ConnectionError):
                            await request
                    await stopped.wait()
                await asyncio.gather(client, return_exceptions=True)
                worker.side_effect = None
                client             = asyncio.create_task(
                    sync(local, token, runner.addresses[0][1], roots=[tmp_path])
                )
                local.ingest([{"kind": "contact", "chat": "3", "name": "丙"}])
                while remote.cursor() != 3:
                    await asyncio.sleep(0.01)
                assert await link.run({**job, "id": "4"}) != result
                assert worker.await_count == 4
            finally:
                await runner.cleanup()
                await asyncio.gather(client, return_exceptions=True)
