"""Telegram 轮询、媒体与分片投递回执。"""

import asyncio

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from core.channels.admission import InboundEventUnavailable
from core.sdk.delivery import DeliveryReceipt
from core.sdk.interfaces import DeliveryTarget
from core.sdk.plugin_base import text
from core.sdk.types import CanonicalAction, CanonicalSegment


def _updates():
    first = {
        "message_id"      : 7,
        "chat"            : {"type": "supergroup", "id": -100123},
        "from"            : {"id": 42, "first_name": "Q"},
        "caption"         : "🌙 @test_bot",
        "caption_entities": [{"offset": 3, "length": 9, "type": "mention"}],
        "reply_to_message": {"message_id": 2},
        "photo"           : [
            {"width": 2, "height": 3, "file_id": "small"},
            {"width": 4, "height": 5, "file_id": "large"},
        ],
        "voice"   : {"file_id": "voice"},
        "document": {"file_id": "file"},
        "sticker" : {"file_id": "sticker", "is_animated": True},
    }
    return [
        {
            "update_id": number - 1,
            "message"  : {
                **first,
                "message_id": number,
                "from"      : {"id": 43} if number == 9 else first["from"],
            },
        }
        for number in (7, 8, 9)
    ]


@pytest.fixture
async def telegram():
    from core.channels.telegram.adapter import Adapter

    received = asyncio.Event()
    events   = []
    offsets  = []
    closed   = asyncio.Event()

    def collect(event):
        if str(event.message_id) == "8" and len(offsets) == 1:
            raise InboundEventUnavailable("queue full")
        events.append(event)
        if len(events) == 3:
            received.set()
        # 第一条一直没处理完，后面的照样收下
        return asyncio.create_task(closed.wait() if len(events) == 1 else asyncio.sleep(0))

    delivered = []

    async def api(request):
        method = request.match_info["method"]
        data   = await request.json()
        if method == "getMe":
            result = {"id": 99, "username": "test_bot"}
        elif method == "getUpdates":
            offsets.append(data["offset"])
            if len(offsets) > 2:
                await closed.wait()
                result = []
            else:
                result = _updates()
        elif method == "getChatMember":
            result = {
                "user"  : {"id": data["user_id"]},
                "status": "administrator" if str(data["user_id"]) == "42" else "creator",
            }
        elif (
            method in {"sendPhoto", "sendDocument", "sendVoice", "sendAudio", "sendVideo"}
            or method == "sendMessage"
            and data.get("text") != "hi"
        ):
            if data.get("text") == "unavailable":
                return web.json_response({"ok": False, "error_code": 502}, status=502)
            delivered.append((method, data))
            result = {"message_id": len(delivered)}
        elif method == "getFile":
            result = {"file_path": "photos/sample.jpg"}
        else:
            return web.json_response({"ok": False, "error_code": 400}, status=400)
        return web.json_response({"ok": True, "result": result})

    async def photo(_request):
        return web.Response(body=b"sample")

    server = web.Application()
    server.add_routes(
        [web.post("/botTOKEN/{method}", api), web.get("/file/botTOKEN/photos/sample.jpg", photo)]
    )
    async with TestServer(server) as remote, aiohttp.ClientSession() as session:
        from types import SimpleNamespace

        adapter = Adapter(
            "tg",
            {"api_base": str(remote.make_url("")).rstrip("/")},
            {"bot_token": "TOKEN"},
            SimpleNamespace(http_session=session, receive=collect),
        )
        await adapter.start()
        try:
            yield adapter, received, events, offsets, delivered
        finally:
            await adapter.stop()
            polls = len(offsets)
            closed.set()
        # 停止时在途的轮询至多一条，之后不再取更新。
        await asyncio.sleep(0.05)
        assert len(offsets) <= polls + 1


async def test_poll_admits_past_a_slow_update_and_retries_a_refused_one(telegram):
    adapter, received, events, offsets, _ = telegram
    await asyncio.wait_for(received.wait(), 3)
    event = events[0]
    assert (event.group_id, event.user_id, event.self_id) == ("-100123", "42", "99")
    assert [s.type for s in event.segments] == [
        "reply",
        "text",
        "mention",
        "image",
        "audio",
        "file",
        "sticker",
    ]
    assert event.segments[2].data["user_id"] == "99" and event.segments[3].data["file"] == "large"
    assert await adapter.get_image(file_id="large") == {"base64": "c2FtcGxl"}
    async with asyncio.timeout(3):
        while len(offsets) < 3:
            await asyncio.sleep(0.01)
    assert offsets == [0, 7, 9]
    assert [str(e.message_id) for e in events] == ["7", "8", "9"]
    assert [event.sender.role for event in events] == [
        "admin",
        "admin",
        "owner",
    ]
    from tests.helpers.app_test_support import identity_service

    for member in events:
        principal = identity_service().issue_user_principal(
            member.plugin_event(),
            user_id    = member.user_id,
            group_id   = member.group_id,
            is_private = False,
            channel_id = "tg",
        )
        assert principal.can_manage_group(member.group_id)


@pytest.fixture
def action():
    return CanonicalAction(
        channel_id = "tg",
        kind       = "send_message",
        target     = DeliveryTarget("private", "42", "tg"),
        segments   = [text("hi")],
    )


async def test_send_distinguishes_rejection_partial_and_unknown(telegram, action, monkeypatch):
    adapter, *_, delivered = telegram
    assert await adapter.send_action(action) is False
    partial = action.model_copy(
        update={
            "segments": [
                CanonicalSegment(type="image", data={"file": "existing"}),
                CanonicalSegment(type="text", data={"text": "x" * 1024 + "hi"}),
            ]
        }
    )
    assert [await adapter.send_action(part) for part in adapter.prepare_actions(partial)] == [
        True,
        False,
    ]

    delivered.clear()
    failure = action.model_copy(
        update={
            "segments": [action.segments[0].model_copy(update={"data": {"text": "unavailable"}})]
        }
    )
    assert await adapter.send_action(failure) is None

    async def timeout(*args):
        raise TimeoutError

    monkeypatch.setattr(adapter, "_api", timeout)
    assert await adapter.send_action(action) is None


async def test_reply_caption_and_all_media_share_one_receipt(telegram, action):
    adapter, *_, delivered = telegram
    receipt = DeliveryReceipt(
        expected_actions=1, commit=lambda: None, rollback=lambda: None, unknown=lambda: None
    )
    mixed = CanonicalAction(
        channel_id = "tg",
        kind       = "send_message",
        target     = action.target,
        receipt    = receipt,
        segments   = [
            {"type": "reply", "data": {"message_id": 17}},
            text("a" * 5200),
            {"type": "image", "data": {"file": "photo1"}},
            {"type": "file", "data": {"file": "doc1"}},
            {"type": "audio", "data": {"file": "voice1", "format": "voice"}},
            {"type": "audio", "data": {"file": "audio1"}},
            {"type": "video", "data": {"file": "video1"}},
        ],
    )
    for part in adapter.prepare_actions(mixed):
        assert await adapter.send_action(part) is True
    assert delivered[0][1]["reply_parameters"] == {
        "message_id"                 : 17,
        "allow_sending_without_reply": True,
    }
    assert all("reply_parameters" not in body for _, body in delivered[1:])
    assert [name for name, _ in delivered] == [
        "sendPhoto",
        "sendMessage",
        "sendMessage",
        "sendDocument",
        "sendVoice",
        "sendAudio",
        "sendVideo",
    ]
    assert delivered[0][1]["caption"] == "a" * 1024 and "text" not in delivered[0][1]
    assert [len(d["text"]) for _, d in delivered[1:3]] == [4096, 80]
    assert receipt.message_ids == tuple(range(1, 8))


@pytest.mark.parametrize(
    "field,meta,kind",
    [
        ("document", {"mime_type": "image/png"}, "image"),
        ("sticker", {}, "image"),
        ("sticker", {"is_video": True}, "sticker"),
    ],
)
async def test_media_input_classification(telegram, field, meta, kind):
    adapter = telegram[0]
    event   = adapter.event(
        {
            "message": {
                "chat"      : {"type": "private"},
                "from"      : {"id": 42},
                "message_id": 91,
                field       : {"file_id": "abc", **meta},
            }
        }
    )
    assert event.segments[0].type == kind and event.segments[0].data["file_id"] == "abc"


@pytest.mark.parametrize(
    ("command", "received"),
    [("/help", "/help 天气"), ("/help@Test_Bot", "/help 天气"), ("/help@other_bot", None)],
)
async def test_group_command_for_another_bot_is_left_alone(telegram, command, received):
    event = telegram[0].event(
        {
            "message": {
                "chat"      : {"type": "group", "id": -1},
                "from"      : {"id": 42},
                "message_id": 92,
                "text"      : command + " 天气",
                "entities"  : [{"type": "bot_command", "offset": 0, "length": len(command)}],
            }
        }
    )
    text = event and "".join(segment.data["text"] for segment in event.segments)
    assert text == received


async def test_unreachable_server_is_retried_and_rejected_token_stops_startup(unused_tcp_port):
    """启动时连不上就在后台重试，恢复后照常收消息。令牌被拒才中止启动。"""

    from types import SimpleNamespace

    from core.channels.telegram.adapter import Adapter

    accepted = asyncio.Event()
    token_ok = True

    async def api(request):
        if not token_ok:
            return web.json_response({"ok": False, "error_code": 401}, status=401)
        if request.match_info["method"] == "getMe":
            return web.json_response({"ok": True, "result": {"id": 99, "username": "test_bot"}})
        if accepted.is_set():
            await asyncio.sleep(60)
        update = {"message_id": 1, "chat": {"type": "private"}, "from": {"id": 42}, "text": "hi"}
        return web.json_response({"ok": True, "result": [{"update_id": 1, "message": update}]})

    def receive(_event):
        accepted.set()
        return asyncio.create_task(asyncio.sleep(0))

    upstream = web.Application()
    upstream.router.add_post("/botTOKEN/{method}", api)
    remote = TestServer(upstream, port=unused_tcp_port)
    async with aiohttp.ClientSession() as session:

        def build():
            return Adapter(
                "tg",
                {"api_base": f"http://127.0.0.1:{unused_tcp_port}"},
                {"bot_token": "TOKEN"},
                SimpleNamespace(http_session=session, receive=receive),
            )

        adapter = build()
        await adapter.start()
        try:
            async with remote:
                await asyncio.wait_for(accepted.wait(), 5)
                token_ok = False
                with pytest.raises(RuntimeError, match="bot_token"):
                    await build().start()
        finally:
            await adapter.stop()
