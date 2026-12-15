"""Source RCON 编解码、错误分类和并发状态机契约。"""

from __future__ import annotations

import asyncio
import struct
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest

from plugins.minecraft.rcon import (
    RCON_MAX_PACKET_BODY_BYTES,
    PacketType,
    RconClient,
    RconCommandResult,
    RconErrorKind,
    RconPacket,
    RconProtocolError,
)

CHUNK = "a" * 4096

OnCommand = Callable[[RconPacket, asyncio.StreamWriter], Awaitable[None]]


async def _read_packet(reader: asyncio.StreamReader) -> RconPacket:
    length = struct.unpack("<i", await reader.readexactly(4))[0]
    return RconPacket.decode(await reader.readexactly(length))


class FakeRconServer:
    """本机 TCP 上的假 RCON 服务端：按 Source RCON 协议认证，命令交给 ``on_command`` 回应。

    每条命令在自己的任务里回应，所以客户端在上一条命令没回应时又发下一条，``max_in_flight``
    会超过 1。
    """

    def __init__(self, on_command: OnCommand, *, password: str = "secret") -> None:
        self.on_command                       = on_command
        self.password                         = password
        self.port                             = 0
        self.connections                      = 0
        self.logins: list[str]                = []
        self.commands: list[str]              = []
        self.max_in_flight                    = 0
        self.command_received                 = asyncio.Event()
        self.peer_closed                      = asyncio.Event()
        self.server: asyncio.Server | None    = None
        self.answers: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        self.port   = int(self.server.sockets[0].getsockname()[1])

    async def stop(self) -> None:
        for answer in list(self.answers):
            answer.cancel()
        await asyncio.gather(*self.answers, return_exceptions=True)
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        try:
            login = await _read_packet(reader)
            self.logins.append(login.payload)
            accepted = login.payload == self.password
            reply_id = login.request_id if accepted else -1
            writer.write(RconPacket(reply_id, PacketType.COMMAND, "").encode())
            await writer.drain()
            if not accepted:
                await reader.read()
                return
            while True:
                command = await _read_packet(reader)
                self.commands.append(command.payload)
                self.command_received.set()
                answer = asyncio.create_task(self.on_command(command, writer))
                self.answers.add(answer)
                answer.add_done_callback(self.answers.discard)
                self.max_in_flight = max(self.max_in_flight, len(self.answers))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.peer_closed.set()
            writer.close()


def _replying(*payloads: str) -> OnCommand:
    """把每段 payload 作为同一条命令的响应包，一次写回。"""

    async def on_command(command: RconPacket, writer: asyncio.StreamWriter) -> None:
        writer.write(
            b"".join(
                RconPacket(command.request_id, PacketType.RESPONSE, payload).encode()
                for payload in payloads
            )
        )
        await writer.drain()

    return on_command


def _sending_then_closing(raw: bytes) -> OnCommand:
    """回应一段原始字节后关掉连接。"""

    async def on_command(command: RconPacket, writer: asyncio.StreamWriter) -> None:
        writer.write(raw)
        await writer.drain()
        writer.close()

    return on_command


async def _never_answer(command: RconPacket, writer: asyncio.StreamWriter) -> None:
    await asyncio.Event().wait()


async def _echo_after_delay(command: RconPacket, writer: asyncio.StreamWriter) -> None:
    await asyncio.sleep(0.01)
    await _replying(command.payload)(command, writer)


async def _drip_full_chunks(command: RconPacket, writer: asyncio.StreamWriter) -> None:
    """每 0.06 秒送一个整块响应，永远不发终止包。"""

    while True:
        await _replying(CHUNK)(command, writer)
        await asyncio.sleep(0.06)


@pytest.fixture
async def start_rcon() -> AsyncIterator[
    Callable[..., Awaitable[tuple[FakeRconServer, RconClient]]]
]:
    """启动假 RCON 服务端并返回连着它的真客户端；用例结束时关掉客户端和服务端。"""

    started: list[tuple[FakeRconServer, RconClient]] = []

    async def start(
        on_command: OnCommand,
        *,
        password: str        = "secret",
        client_password: str = "secret",
        timeout: float       = 1.0,
    ) -> tuple[FakeRconServer, RconClient]:
        server = FakeRconServer(on_command, password=password)
        await server.start()
        client = RconClient("127.0.0.1", server.port, client_password, timeout=timeout)
        started.append((server, client))
        return server, client

    yield start
    for server, client in started:
        await client.disconnect()
        await server.stop()


def _packet_body(request_id: int, packet_type: int, payload: bytes) -> bytes:
    return struct.pack("<ii", request_id, packet_type) + payload + b"\x00\x00"


class TestRconPacket:
    def test_decode_requires_double_nul_valid_utf8_and_no_embedded_nul(self):
        valid = RconPacket(7, PacketType.RESPONSE, "ok").encode()
        with pytest.raises(RconProtocolError, match="double-NUL"):
            RconPacket.decode(valid[4:-1] + b"x")
        with pytest.raises(RconProtocolError, match="UTF-8"):
            RconPacket.decode(_packet_body(7, PacketType.RESPONSE, b"\xff"))
        with pytest.raises(RconProtocolError, match="embedded NUL"):
            RconPacket.decode(_packet_body(7, PacketType.RESPONSE, b"a\x00b"))


class TestRconConnection:
    async def test_concurrent_connect_opens_and_authenticates_once(self, start_rcon):
        server, client = await start_rcon(_replying("ok"))

        first, second = await asyncio.gather(client.connect(), client.connect())

        assert first.success and second.success
        assert server.connections == 1
        assert server.logins == ["secret"]

    async def test_auth_rejection_is_typed_and_closes_the_connection(self, start_rcon):
        server, client = await start_rcon(_replying("ok"), client_password="wrong")

        result = await client.connect()

        assert result.error_kind is RconErrorKind.AUTH
        assert "认证失败" in result.error_message
        await asyncio.wait_for(server.peer_closed.wait(), 1.0)
        assert client.connected is False


class TestRconCommand:
    async def test_round_trip_joins_split_response_chunks(self, start_rcon):
        server, client = await start_rcon(_replying(CHUNK, "tail"))

        connected = await client.connect()
        result    = await client.command("list")

        assert connected.success is True
        assert result == RconCommandResult(True, response=CHUNK + "tail")
        assert (server.logins, server.commands) == (["secret"], ["list"])

    async def test_command_timeout_is_typed_and_disconnects(self, start_rcon):
        server, client = await start_rcon(_never_answer, timeout=0.05)

        result = await client.command("list")

        assert result.error_kind is RconErrorKind.TIMEOUT
        await asyncio.wait_for(server.peer_closed.wait(), 1.0)
        assert client.connected is False

    async def test_cancellation_disconnects_and_propagates(self, start_rcon):
        server, client = await start_rcon(_never_answer)

        task = asyncio.create_task(client.command("list"))
        await asyncio.wait_for(server.command_received.wait(), 1.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        await asyncio.wait_for(server.peer_closed.wait(), 1.0)
        assert client.connected is False

    async def test_protocol_mismatch_discards_partial_response_and_disconnects(self, start_rcon):
        async def mismatched_id(command: RconPacket, writer: asyncio.StreamWriter) -> None:
            writer.write(
                RconPacket(command.request_id, PacketType.RESPONSE, CHUNK).encode()
                + RconPacket(command.request_id + 1, PacketType.RESPONSE, "partial-tail").encode()
            )
            await writer.drain()

        server, client = await start_rcon(mismatched_id)

        result = await client.command("list")

        assert result.response == ""
        assert result.error_kind is RconErrorKind.PROTOCOL
        await asyncio.wait_for(server.peer_closed.wait(), 1.0)

    @pytest.mark.parametrize("command", ["say a\0b", "x" * 4097], ids=["nul", "oversized"])
    async def test_nul_or_oversized_command_is_rejected_before_connecting(
        self, start_rcon, command
    ):
        server, client = await start_rcon(_replying("ok"))

        result = await client.command(command)

        assert result.error_kind is RconErrorKind.INPUT
        assert server.connections == 0

    async def test_cumulative_response_limit_is_typed_and_disconnects(self, start_rcon):
        chunks = RconClient.MAX_RESPONSE_BYTES // len(CHUNK) + 1
        server, client = await start_rcon(_replying(*[CHUNK] * chunks))

        result = await client.command("list")

        assert result.error_kind is RconErrorKind.RESPONSE_LIMIT
        await asyncio.wait_for(server.peer_closed.wait(), 1.0)

    async def test_commands_are_serialized_on_one_connection(self, start_rcon):
        server, client = await start_rcon(_echo_after_delay)

        first, second = await asyncio.gather(client.command("one"), client.command("two"))

        assert {first.response, second.response} == {"one", "two"}
        assert server.max_in_flight == 1


class TestRconResponseFraming:
    async def test_exact_full_chunk_without_terminator_ends_after_short_timeout(self, start_rcon):
        server, client = await start_rcon(_replying(CHUNK))
        client.RESPONSE_CHUNK_TIMEOUT = 0.01

        result = await client.command("list")

        assert result == RconCommandResult(True, response=CHUNK, truncated=True)
        await asyncio.wait_for(server.peer_closed.wait(), 1.0)

    async def test_endless_chunks_end_at_the_response_deadline(self, start_rcon):
        _server, client = await start_rcon(_drip_full_chunks, timeout=0.15)

        result = await client.command("list")

        assert result.success and result.truncated
        assert len(result.response) >= 2 * len(CHUNK)

    @pytest.mark.parametrize(
        "raw, kind",
        [
            pytest.param(b"\x01", RconErrorKind.PROTOCOL, id="header-cut-short"),
            pytest.param(
                struct.pack("<i", 10) + b"x" * 5, RconErrorKind.PROTOCOL, id="body-cut-short"
            ),
            pytest.param(
                struct.pack("<i", RCON_MAX_PACKET_BODY_BYTES + 1),
                RconErrorKind.PROTOCOL,
                id="oversized-length",
            ),
            pytest.param(b"", RconErrorKind.TRANSPORT, id="peer-closes"),
        ],
    )
    async def test_broken_reply_is_typed_and_the_next_command_reconnects(
        self, start_rcon, raw, kind
    ):
        server, client = await start_rcon(_sending_then_closing(raw))

        failed = await client.command("list")

        assert failed.error_kind is kind
        assert client.connected is False

        server.on_command = _replying("ok")
        recovered         = await client.command("list")

        assert recovered == RconCommandResult(True, response="ok")
        assert server.connections == 2

    async def test_partial_continuation_discards_connection(self, start_rcon):
        async def full_chunk_then_half_a_packet(
            command: RconPacket, writer: asyncio.StreamWriter
        ) -> None:
            writer.write(
                RconPacket(command.request_id, PacketType.RESPONSE, CHUNK).encode()
                + RconPacket(command.request_id, PacketType.RESPONSE, "tail").encode()[:8]
            )
            await writer.drain()
            await asyncio.Event().wait()

        server, client = await start_rcon(full_chunk_then_half_a_packet)
        client.RESPONSE_CHUNK_TIMEOUT = 0.01

        result = await client.command("list")

        assert not result.success and result.error_kind is RconErrorKind.PROTOCOL
        await asyncio.wait_for(server.peer_closed.wait(), 1.0)
        assert client.connected is False
