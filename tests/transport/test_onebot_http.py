"""OneBot HTTP 发送器。"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import RawTestServer

from core.onebot import OneBotHttpSender
from tests.helpers.http import QueuedAiohttpSession, aiohttp_json_response


class TestOneBotHttpSender:
    """OneBotHttpSender 测试"""

    @pytest.fixture
    def sender(self):
        return OneBotHttpSender("http://localhost:3000", "test_token", MagicMock())

    @pytest.mark.asyncio
    async def test_revoked_credentials_never_start_an_anonymous_http_request(
        self,
        sender: OneBotHttpSender,
        monkeypatch,
    ):
        request = AsyncMock()
        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", request)

        sender.update(sender.http_base, "", credentials_trusted=False)

        assert sender.credentials_trusted is False
        assert await sender.request_action({"action": "get_status", "params": {}}) is None
        request.assert_not_awaited()

        sender.update(sender.http_base, "", credentials_trusted=True)
        assert sender.credentials_trusted is True

    @pytest.mark.asyncio
    async def test_request_uses_one_atomic_endpoint_auth_snapshot(
        self,
        sender: OneBotHttpSender,
        monkeypatch,
    ):
        entered                                    = asyncio.Event()
        release                                    = asyncio.Event()
        captured: list[tuple[str, dict[str, str]]] = []

        async def request(_session, _method, url, **kwargs):
            captured.append((url, dict(kwargs["headers"])))
            entered.set()
            await release.wait()
            return json.dumps({"status": "ok", "retcode": 0, "data": {}}).encode()

        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", request)
        task = asyncio.create_task(sender.request_action({"action": "get_status", "params": {}}))
        await entered.wait()

        sender.update("http://new-host:4000", "new_token")
        release.set()
        await task

        assert captured == [
            (
                "http://localhost:3000/get_status",
                {"Authorization": "Bearer test_token"},
            )
        ]
        assert (sender.http_base, sender.auth_token) == (
            "http://new-host:4000",
            "new_token",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "envelope",
        [
            {"status": "ok", "retcode": 0, "data": {"message_id": 7}},
            {"status": "failed", "retcode": 100, "data": {}},
            [{"status": "ok"}],
        ],
    )
    async def test_request_envelope_and_transmitted_credentials(self, envelope):
        calls = []

        async def receive(request):
            calls.append(
                (
                    request.method,
                    request.path,
                    request.headers.get("Authorization"),
                    await request.json(),
                )
            )
            return web.json_response(envelope)

        async with RawTestServer(receive) as server, ClientSession() as session:
            sender   = OneBotHttpSender(str(server.make_url("/")), "test_token", session)
            action   = {"action": "get_msg", "params": {"message_id": 7}}
            response = await sender.request_action(action)
        assert calls == [("POST", "/get_msg", "Bearer test_token", {"message_id": 7})]
        assert response == (envelope if isinstance(envelope, dict) else None)
        assert action == {"action": "get_msg", "params": {"message_id": 7}}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("segment", "normalized"),
        [
            ({"type": "text", "data": {"text": 123}}, {"type": "text", "data": {"text": "123"}}),
            (
                {"type": "emoji", "data": {"file": "emoji.png", "summary": "无语"}},
                {
                    "type": "image",
                    "data": {"file": "emoji.png", "summary": "无语", "sub_type": "emoji"},
                },
            ),
        ],
    )
    async def test_send_action_normalizes_message_before_http_commit(
        self, sender, monkeypatch, segment, normalized
    ):
        request = AsyncMock(return_value=b'{"status":"ok","retcode":0}')
        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", request)
        action = {"action": "send_group_msg", "params": {"group_id": 12345, "message": [segment]}}
        assert await sender.send_action(action) is True
        assert request.await_args.args[1:] == ("POST", "http://localhost:3000/send_group_msg")
        kwargs = request.await_args.kwargs["request_kwargs"]
        assert kwargs["json"] == {"group_id": 12345, "message": [normalized]}
        assert kwargs["timeout"].total == 15.0

    @pytest.mark.asyncio
    async def test_send_action_rejects_bad_segment_data_before_http_commit(
        self, sender: OneBotHttpSender, monkeypatch
    ):
        request = AsyncMock()
        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", request)
        action = {
            "action": "send_group_msg",
            "params": {"group_id": 12345, "message": [{"type": "text", "data": "bad"}]},
        }

        with pytest.raises(TypeError, match="segment data"):
            await sender.send_action(action)
        request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_send_action_with_empty_base(self, monkeypatch):
        request = AsyncMock()
        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", request)
        assert (
            await OneBotHttpSender("", "", MagicMock()).send_action(
                {"action": "test", "params": {}}
            )
            is False
        )
        request.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_send_action_rejects_nonzero_onebot_retcode(self, sender, monkeypatch):
        request = AsyncMock(return_value=b'{"status":"failed","retcode":100}')
        monkeypatch.setattr("core.onebot.aiohttp_request_bounded", request)
        assert await sender.send_action({"action": "send_group_msg", "params": {}}) is False

    @pytest.mark.asyncio
    async def test_send_action_preserves_unknown_http_outcome(self, sender, monkeypatch):
        monkeypatch.setattr(
            "core.onebot.aiohttp_request_bounded",
            AsyncMock(side_effect=asyncio.TimeoutError),
        )

        assert await sender.send_action({"action": "send_group_msg", "params": {}}) is None


def _assert_transport_guards(call: tuple[str, str, dict]) -> None:
    kwargs = call[2]
    assert kwargs["allow_redirects"] is False
    assert kwargs["auto_decompress"] is False
    assert kwargs["headers"]["Accept-Encoding"] == "gzip, deflate"


@pytest.mark.asyncio
async def test_onebot_private_provider_is_supported_and_bounded() -> None:
    response = aiohttp_json_response(
        {"status": "ok", "retcode": 0, "data": {"message_id": 9}},
        url="http://127.0.0.1:5700/send_private_msg",
    )
    response.headers.pop("Content-Type")
    session = QueuedAiohttpSession(response)
    sender  = OneBotHttpSender("http://127.0.0.1:5700", "token", session)

    result = await sender.request_action(
        {"action": "send_private_msg", "params": {"user_id": 1, "message": []}}
    )

    assert result == {"status": "ok", "retcode": 0, "data": {"message_id": 9}}
    assert session.requests[0][1] == "http://127.0.0.1:5700/send_private_msg"
    _assert_transport_guards(session.requests[0])
