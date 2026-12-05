"""Source RCON 编解码、错误分类和并发状态机契约。"""

from __future__ import annotations

import asyncio
import struct
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from plugins.minecraft import rcon as rcon_module
from plugins.minecraft.rcon import (
    RCON_MAX_PACKET_BODY_BYTES,
    PacketType,
    RconClient,
    RconCommandResult,
    RconErrorKind,
    RconPacket,
    RconProtocolError,
)


class _Reader:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    async def readexactly(self, size: int) -> bytes:
        if size > len(self.payload):
            partial, self.payload = self.payload, b""
            raise asyncio.IncompleteReadError(partial=partial, expected=size)
        result, self.payload = self.payload[:size], self.payload[size:]
        return result


class _TimeoutReader:
    async def readexactly(self, _size: int) -> bytes:
        await asyncio.wait_for(asyncio.Event().wait(), timeout=10)
        raise AssertionError("unreachable")


class _PayloadThenTimeoutReader(_Reader):
    async def readexactly(self, size: int) -> bytes:
        if self.payload:
            return await super().readexactly(size)
        await asyncio.wait_for(asyncio.Event().wait(), timeout=10)
        raise AssertionError("unreachable")


class _Writer:
    def __init__(self) -> None:
        self.payload     = b""
        self.closed      = False
        self.close_calls = 0

    def write(self, payload: bytes) -> None:
        self.payload += payload

    async def drain(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True
        self.close_calls += 1

    async def wait_closed(self) -> None:
        return None

    def is_closing(self) -> bool:
        return self.closed


class _EchoWriter(_Writer):
    """收到命令包后稍后才把同 ID 的响应送进 reader，并记录同时在途的命令数。"""

    def __init__(self, reader: asyncio.StreamReader) -> None:
        super().__init__()
        self.reader    = reader
        self.in_flight = 0
        self.maximum   = 0

    def write(self, payload: bytes) -> None:
        packet, _remaining = RconPacket.decode(payload)
        self.in_flight += 1
        self.maximum = max(self.maximum, self.in_flight)
        asyncio.get_running_loop().call_later(0.01, self._respond, packet)

    def _respond(self, packet: RconPacket) -> None:
        self.in_flight -= 1
        self.reader.feed_data(
            RconPacket(packet.request_id, PacketType.RESPONSE, packet.payload).encode()
        )


def _connected_client(
    payload: bytes,
    *,
    timeout: float         = 0.1,
    reader: Any            = None,
    writer: _Writer | None = None,
) -> tuple[RconClient, _Writer]:
    client = RconClient("127.0.0.1", 25575, "secret", timeout=timeout)
    actual_writer     = writer or _Writer()
    client._reader    = cast(asyncio.StreamReader, reader or _Reader(payload))  # noqa: SLF001
    client._writer    = cast(asyncio.StreamWriter, actual_writer)  # noqa: SLF001
    client._connected = True  # noqa: SLF001
    return client, actual_writer


def _packet(request_id: int, packet_type: int, payload: bytes) -> bytes:
    body = struct.pack("<ii", request_id, packet_type) + payload + b"\x00\x00"
    return struct.pack("<i", len(body)) + body


class TestRconPacket:
    def test_decode_requires_double_nul_valid_utf8_and_no_embedded_nul(self) -> None:
        valid = RconPacket(7, PacketType.RESPONSE, "ok").encode()
        with pytest.raises(RconProtocolError, match="double-NUL"):
            RconPacket.decode(valid[:-1] + b"x")
        with pytest.raises(RconProtocolError, match="UTF-8"):
            RconPacket.decode(_packet(7, PacketType.RESPONSE, b"\xff"))
        with pytest.raises(RconProtocolError, match="embedded NUL"):
            RconPacket.decode(_packet(7, PacketType.RESPONSE, b"a\x00b"))

    def test_encode_rejects_embedded_nul_and_oversized_payload(self) -> None:
        with pytest.raises(RconProtocolError, match="embedded NUL"):
            RconPacket(1, PacketType.COMMAND, "a\0b").encode()
        with pytest.raises(RconProtocolError, match="safety limit"):
            RconPacket(1, PacketType.COMMAND, "x" * RCON_MAX_PACKET_BODY_BYTES).encode()


class TestRconConnection:
    @pytest.mark.asyncio
    async def test_concurrent_connect_opens_and_authenticates_once(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls  = 0
        reader = _Reader(RconPacket(1, PacketType.COMMAND, "").encode())
        writer = _Writer()

        async def open_connection(_host: str, _port: int) -> tuple[Any, Any]:
            nonlocal calls
            calls += 1
            await asyncio.sleep(0)
            return reader, writer

        monkeypatch.setattr(rcon_module.asyncio, "open_connection", open_connection)
        client = RconClient("127.0.0.1", 25575, "secret")

        first, second = await asyncio.gather(client.connect(), client.connect())

        assert first.success and second.success
        assert calls == 1

    @pytest.mark.asyncio
    async def test_auth_rejection_is_typed_and_closes_writer(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reader = _Reader(RconPacket(-1, PacketType.COMMAND, "").encode())
        writer = _Writer()

        async def open_connection(_host: str, _port: int) -> tuple[Any, Any]:
            return reader, writer

        monkeypatch.setattr(rcon_module.asyncio, "open_connection", open_connection)
        client = RconClient("127.0.0.1", 25575, "wrong")

        result = await client.connect()

        assert result.error_kind is RconErrorKind.AUTH
        assert "认证失败" in result.error_message
        assert writer.closed is True
        assert client.connected is False


class TestRconCommand:
    @pytest.mark.asyncio
    async def test_command_timeout_is_typed_and_disconnects(self) -> None:
        client, writer = _connected_client(
            b"",
            timeout = 0.01,
            reader  = _TimeoutReader(),
        )
        result = await client.command("list")
        assert result.error_kind is RconErrorKind.TIMEOUT
        assert writer.closed is True
        assert client.connected is False

    @pytest.mark.asyncio
    async def test_cancellation_disconnects_and_propagates(self) -> None:
        client, writer = _connected_client(b"", reader=_TimeoutReader())
        task = asyncio.create_task(client.command("list"))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert writer.closed is True
        assert client.connected is False

    @pytest.mark.asyncio
    async def test_protocol_mismatch_discards_partial_response_and_disconnects(self) -> None:
        payload = (
            RconPacket(1, PacketType.RESPONSE, "a" * 4096).encode()
            + RconPacket(99, PacketType.RESPONSE, "partial-tail").encode()
        )
        client, writer = _connected_client(payload)
        result = await client.command("list")
        assert result.response == ""
        assert result.error_kind is RconErrorKind.PROTOCOL
        assert writer.closed is True

    @pytest.mark.asyncio
    async def test_cumulative_response_limit_is_typed_and_disconnects(self) -> None:
        chunk  = RconPacket(1, PacketType.RESPONSE, "a" * 4096).encode()
        chunks = RconClient.MAX_RESPONSE_BYTES // 4096 + 1
        client, writer = _connected_client(chunk * chunks)
        result = await client.command("list")
        assert result.error_kind is RconErrorKind.RESPONSE_LIMIT
        assert writer.closed is True

    @pytest.mark.asyncio
    async def test_commands_are_serialized_on_one_connection(self) -> None:
        reader = asyncio.StreamReader()
        writer = _EchoWriter(reader)
        client, _writer = _connected_client(b"", timeout=1.0, reader=reader, writer=writer)

        first, second = await asyncio.gather(client.command("one"), client.command("two"))

        assert {first.response, second.response} == {"one", "two"}
        assert writer.maximum == 1


class TestRconResponseFraming:
    @pytest.mark.asyncio
    async def test_exact_full_chunk_without_terminator_ends_after_short_timeout(self) -> None:
        first   = "a" * 4096
        encoded = RconPacket(1, PacketType.RESPONSE, first).encode()
        reader  = _PayloadThenTimeoutReader(encoded)
        client, _writer = _connected_client(
            b"",
            timeout = 1.0,
            reader  = reader,
        )
        client.RESPONSE_CHUNK_TIMEOUT = 0.01
        response                      = await client._send_command("list")  # noqa: SLF001
        assert response.payload == first
        assert response.truncated is True

    @pytest.mark.asyncio
    async def test_cumulative_deadline_expires_before_next_chunk(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        first = "a" * 4096
        client, _writer = _connected_client(
            RconPacket(1, PacketType.RESPONSE, first).encode(),
            timeout=1.0,
        )

        class Clock:
            values = iter((10.0, 12.0))

            def time(self) -> float:
                return next(self.values)

        clock = Clock()
        monkeypatch.setattr(rcon_module.asyncio, "get_running_loop", lambda: clock)
        with pytest.raises(TimeoutError, match="cumulative"):
            await client._send_command("list")  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_oversized_packet_is_rejected_before_body_read(self) -> None:
        encoded_length = (RCON_MAX_PACKET_BODY_BYTES + 1).to_bytes(4, "little", signed=True)
        client         = RconClient("127.0.0.1", 25575, "secret")
        client._reader = cast(asyncio.StreamReader, _Reader(encoded_length))  # noqa: SLF001
        with pytest.raises(RconProtocolError, match="packet length"):
            await client._read_packet(1.0)  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_truncated_header_body_and_peer_close_are_distinct(self) -> None:
        client         = RconClient("127.0.0.1", 25575, "secret")
        client._reader = cast(asyncio.StreamReader, _Reader(b"\x01"))  # noqa: SLF001
        with pytest.raises(RconProtocolError, match="header was truncated"):
            await client._read_packet(1.0)  # noqa: SLF001

        client._reader = cast(  # noqa: SLF001
            asyncio.StreamReader,
            _Reader(struct.pack("<i", 10) + b"x" * 5),
        )
        with pytest.raises(RconProtocolError, match="body was truncated"):
            await client._read_packet(1.0)  # noqa: SLF001

        client._reader = cast(asyncio.StreamReader, _Reader(b""))  # noqa: SLF001
        with pytest.raises(ConnectionError, match="closed"):
            await client._read_packet(1.0)  # noqa: SLF001


@pytest.mark.asyncio
async def test_real_loopback_tcp_auth_and_split_command_round_trip() -> None:
    requests: list[RconPacket] = []
    handler_done               = asyncio.Event()

    async def read_packet(reader: asyncio.StreamReader) -> RconPacket:
        header = await reader.readexactly(4)
        length = struct.unpack("<i", header)[0]
        body   = await reader.readexactly(length)
        packet, remaining = RconPacket.decode(header + body)
        assert remaining == b""
        return packet

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            auth = await read_packet(reader)
            requests.append(auth)
            writer.write(RconPacket(auth.request_id, PacketType.COMMAND, "").encode())
            await writer.drain()

            command = await read_packet(reader)
            requests.append(command)
            writer.write(RconPacket(command.request_id, PacketType.RESPONSE, "a" * 4096).encode())
            writer.write(RconPacket(command.request_id, PacketType.RESPONSE, "tail").encode())
            await writer.drain()
            await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
            handler_done.set()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    socket = server.sockets[0]
    port   = int(socket.getsockname()[1])
    client = RconClient("127.0.0.1", port, "loopback-secret", timeout=1.0)
    try:
        connected = await client.connect()
        result    = await client.command("list")
        assert connected.success is True
        assert result == RconCommandResult(True, response="a" * 4096 + "tail")
        assert [(packet.packet_type, packet.payload) for packet in requests] == [
            (PacketType.LOGIN, "loopback-secret"),
            (PacketType.COMMAND, "list"),
        ]
    finally:
        await client.disconnect()
        server.close()
        await server.wait_closed()
        await asyncio.wait_for(handler_done.wait(), timeout=1.0)


@pytest.mark.asyncio
async def test_rcon_partial_continuation_discards_connection():
    from plugins.minecraft.rcon import PacketType, RconClient, RconPacket

    reader = asyncio.StreamReader()
    writer = SimpleNamespace(
        is_closing  = lambda: False,
        write       = lambda data: None,
        drain       = AsyncMock(),
        close       = lambda: None,
        wait_closed = AsyncMock(),
    )
    client = RconClient("localhost", 25575, "fake", timeout=0.1)
    client.RESPONSE_CHUNK_TIMEOUT = 0.01
    client._reader, client._writer, client._connected = (reader, writer, True)
    reader.feed_data(RconPacket(1, PacketType.RESPONSE, "a" * 4096).encode())
    reader.feed_data(RconPacket(1, PacketType.RESPONSE, "tail").encode()[:8])
    result = await client.command("list")
    assert not result.success and (not client.connected)
