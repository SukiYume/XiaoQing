"""小爱桥接的单次提交、答复归属和型号协议。"""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import pytest_asyncio

from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from core.router import command_access
from plugins.xiaoai import client, main
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.http import callback_result, mocked_aiohttp
from tests.helpers.xiaoai_test_support import (
    ACTION,
    DEVICES,
    MINA_LIST,
    SPEC_ALL,
    SPEC_ONE,
    UBUS,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "command_text",
    [
        "设备 extra",
        "数据 extra",
        "刷新设备 extra",
        "续期 extra",
        "状态 extra",
        "检查 extra",
        "帮助 extra",
        "取消登录 extra",
        "接口",
        "调用",
        "天气城市",
        "份量",
    ],
)
async def test_explicit_command_mistakes_return_help_before_cloud_or_planner(command_text):
    reply = await main.handle(
        PluginRequest(command="xiaoai", args=command_text, event={}), SimpleNamespace()
    )
    assert "/help 米家 " + command_text.split()[0] in reply[0]["data"]["text"]


@pytest.mark.asyncio
async def test_shared_spec_fetch_reuses_index_and_selects_latest(monkeypatch):
    request = AsyncMock(return_value={"services": []})
    monkeypatch.setattr(client, "request_json", request)
    index = [
        {"model": "test.model", "version": 1, "type": "urn:old"},
        {"model": "test.model", "version": 2, "type": "urn:new"},
    ]
    assert await client.fetch_spec(None, "test.model", index) == {"type": "urn:new", "services": []}
    request.assert_awaited_once_with(
        None, "GET", client.SPEC_ROOT + "instance", params={"type": "urn:new"}
    )
    with pytest.raises(client.BridgeError, match="暂无公开规格"):
        await client.fetch_spec(None, "missing.model", index)
    assert request.await_count == 1


@pytest.mark.parametrize("account,recipient", [("old", 123), ("new", None)])
def test_shared_binding_preserves_notification_owner_only_for_same_account(
    tmp_path, account, recipient
):
    client.write_json(tmp_path / "speaker.json", {"account_id": "old", "notify_user_id": 123})
    client.save_binding(tmp_path, {"userId": account}, {"name": "音箱"})
    profile = client.read_json(tmp_path / "speaker.json")
    assert profile["account_id"] == account
    assert profile.get("notify_user_id") == recipient
    assert client.read_json(tmp_path / "token.json") == {"userId": account}
    assert client.read_json(tmp_path / "auth-state.json") == {}


def test_shared_journal_enforces_capacity_including_message_identity(tmp_path):
    ctx = SimpleNamespace(current_user_id=42, request_id=None, data_dir=tmp_path)
    path = tmp_path / "requests.json"
    client.write_json(path, {str(i): time.time() for i in range(999)})
    before = path.read_bytes()
    with pytest.raises(client.BridgeError, match="上限"):
        client.reserve_request(ctx, 2, "requests.json", ["new"])
    assert path.read_bytes() == before
    assert client.reserve_request(ctx, None, "requests.json", []) is True
    assert path.read_bytes() == before


def _nlp_reply(request_id, timestamp_ms, question, answer):
    """音箱 ubus 接口的 ``nlp_result_get`` 响应：一条已完成的问答。"""

    nlp = {
        "meta"    : {"request_id": request_id, "timestamp": timestamp_ms},
        "response": {
            "answer": [{"intention": {"query": question}, "content": {"to_speak": answer}}]
        },
    }
    info = {"result": [{"nlp": json.dumps(nlp)}]}
    return {"code": 0, "data": {"code": 0, "info": json.dumps(info)}}


class _Cloud:
    """米家云端（设备列表、动作、音箱问答）的 HTTP 替身：记录动作参数，结果由测试设定。

    ``action_outcome`` 为异常时在请求发出时抛出，为整数时作为动作返回码；``mina_replies`` 依次
    给出每次音箱问答查询的响应（列表项可以是调用时才生成响应的函数），用尽或未设置时云端回 500。
    """

    def __init__(self, mocked, model):
        self.devices        = [{"did": "123", "model": model, "isOnline": True}]
        self.actions        = []
        self.action_outcome = 0
        self.mina_replies   = []
        mocked.post(DEVICES, callback=self._device_list, repeat=True)
        mocked.post(ACTION, callback=self._action, repeat=True)
        mocked.post(UBUS, callback=self._ubus, repeat=True)

    def _device_list(self, _url, **_kwargs):
        return callback_result(payload={"code": 0, "result": {"list": self.devices}})

    def _action(self, _url, **kwargs):
        self.actions.append(json.loads(kwargs["data"]["data"])["params"])
        if isinstance(self.action_outcome, BaseException):
            raise self.action_outcome
        return callback_result(payload={"code": 0, "result": {"code": self.action_outcome}})

    def _ubus(self, _url, **_kwargs):
        if not self.mina_replies:
            return callback_result(status=500, payload={})
        reply = self.mina_replies.pop(0)
        return callback_result(payload=reply() if callable(reply) else reply)


@pytest_asyncio.fixture
async def env(tmp_path):
    profile = {
        "name"     : "卧室音箱",
        "model"    : "xiaomi.wifispeaker.lx06",
        "region"   : "cn",
        "did"      : "123",
        "mina_id"  : "mina-123",
        "silent"   : True,
        "directive": {"siid": 5, "aiid": 5, "inputs": ["text", "silent"]},
    }
    client.write_json(tmp_path / "speaker.json", profile)
    client.write_json(
        tmp_path / "token.json",
        {
            "userId"       : "secret",
            "deviceId"     : "device",
            "xiaomiio"     : ["a2V5", "io"],
            "micoapi"      : ["a2V5", "mina"],
            "_refreshed_at": {"xiaomiio": time.time(), "micoapi": time.time()},
        },
    )
    async with aiohttp.ClientSession() as session:
        with mocked_aiohttp() as mocked:
            cloud   = _Cloud(mocked, profile["model"])
            context = SimpleNamespace(
                current_user_id = 42,
                request_id      = None,
                data_dir        = tmp_path,
                http_session    = session,
                state           = {},
            )
            yield context, cloud


@pytest.mark.asyncio
async def test_exact_directive_and_persistent_duplicate_guard(env):
    context, cloud = env
    assert "已提交" in await main.execute(context, "打开台灯", 1)
    assert cloud.actions == [{"did": "123", "siid": 5, "aiid": 5, "in": ["打开台灯", True]}]
    context.state.clear()
    assert "重复保护" in await main.execute(context, "打开台灯", 2)
    assert "重复保护" in await main.execute(context, "开台灯", 1)
    assert len(cloud.actions) == 1


@pytest.mark.asyncio
async def test_duplicate_text_allows_new_message_at_twenty_seconds(env, monkeypatch):
    context, cloud = env
    now = time.time()
    monkeypatch.setattr(main.time, "time", lambda: now)
    assert "已提交" in await main.execute(context, "开台灯", 1)
    now += 19.9
    assert "20 秒" in await main.execute(context, "开台灯", 2)
    now += 0.1
    assert "已提交" in await main.execute(context, "开台灯", 2)
    assert len(cloud.actions) == 2
    now += 21
    assert "重复保护" in await main.execute(context, "开台灯", 2)
    assert len(cloud.actions) == 2


@pytest.mark.asyncio
async def test_timeout_is_ambiguous_and_never_retried(env, caplog):
    context, cloud = env
    cloud.action_outcome = TimeoutError("password token secret")
    result               = await main.execute(context, "打开台灯", None)
    assert "待确认" in result and "secret" not in result
    assert "重复保护" in await main.execute(context, "打开台灯", None)
    assert len(cloud.actions) == 1
    assert "speaker.submit.unconfirmed" in caplog.text
    assert "TimeoutError" in caplog.text
    assert "password token secret" not in caplog.text


@pytest.mark.asyncio
async def test_cancellation_retains_journal(env):
    context, cloud = env
    cloud.action_outcome = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await main.execute(context, "打开台灯", None)
    assert "重复保护" in await main.execute(context, "打开台灯", None)


@pytest.mark.asyncio
async def test_check_is_read_only_and_offline_blocks(env):
    context, cloud = env
    assert "正常" in await main.execute(context, "检查", None, check=True)
    assert not (context.data_dir / "requests.json").exists()
    cloud.devices[0]["isOnline"] = False
    with pytest.raises(client.BridgeError, match="离线"):
        await main.execute(context, "开灯", None)
    assert cloud.actions == []


def test_answers_require_new_id_time_and_matching_question():
    now     = int(time.time() * 1000)
    message = {
        "request_id"  : "new",
        "timestamp_ms": now,
        "response"    : {
            "answer": [
                {"question": "家里温湿度是多少？", "content": "26 度，50%"},
            ]
        },
    }
    assert main.matching_answer([message], "家里温湿度是多少", now, set()) == "26 度，50%"
    assert main.matching_answer([message], "家里温湿度是多少", now, {"new"}) == ""
    assert main.matching_answer([message], "家里温湿度是多少", now + 1, set()) == ""
    assert main.matching_answer([message], "开灯", now, set()) == ""


def test_spec_uses_semantics_and_input_order():
    spec = {
        "services": [
            {
                "iid"       : 5,
                "properties": [
                    {
                        "iid"   : 1,
                        "type"  : "urn:miot-spec-v2:property:text-content:abc",
                        "format": "string",
                    },
                    {
                        "iid"   : 2,
                        "type"  : "urn:miot-spec-v2:property:silent-execution:abc",
                        "format": "bool",
                    },
                ],
                "actions": [
                    {"iid": 4, "type": "urn:miot-spec-v2:action:play-radio:abc", "in": []},
                    {
                        "iid" : 5,
                        "type": "urn:miot-spec-v2:action:execute-text-directive:abc",
                        "in"  : [2, 1],
                    },
                ],
            }
        ]
    }
    assert client.directive_spec(spec) == {"siid": 5, "aiid": 5, "inputs": ["silent", "text"]}
    spec["services"][0]["properties"][1]["format"] = "uint8"
    with pytest.raises(client.BridgeError):
        client.directive_spec(spec)


@pytest.mark.asyncio
async def test_account_single_request_no_retry_and_no_sensitive_errors(monkeypatch):
    request = AsyncMock(return_value={"code": 401, "message": "secret password"})
    monkeypatch.setattr(client, "request_json", request)
    account = client.TokenAccount(object(), {"userId": "u", "xiaomiio": ["key", "token"]})
    with pytest.raises(client.BridgeError) as raised:
        await account.mi_request("xiaomiio", "https://api.io.mi.com/app/miotspec/action", {}, {})
    assert "secret" not in str(raised.value)
    assert request.await_count == 1
    with pytest.raises(client.BridgeError):
        await account.mi_request("xiaomiio", "https://evil.example/action", {}, {})
    assert request.await_count == 1


@pytest.mark.asyncio
async def test_handler_help_status_and_busy(env):
    context, cloud = env
    assert "配置已就绪" in str(
        await main.handle(PluginRequest(command="xiaoai", args="状态", event={}), context)
    )
    assert "查看设备" in str(
        await main.handle(PluginRequest(command="xiaoai", args="执行", event={}), context)
    )
    context.state["xiaoai_lock"] = asyncio.Lock()
    async with context.state["xiaoai_lock"]:
        assert "正在处理" in str(
            await main.handle(PluginRequest(command="xiaoai", args="开灯", event={}), context)
        )
    assert cloud.actions == []


def test_xiaoai_control_requires_a_private_administrator():
    private = PluginPrincipal(kind="user", user_id=42, is_private=True)
    group = PluginPrincipal(kind="user", user_id=42, group_id=200, is_bot_admin=True)
    for spec in shipped_commands("xiaoai", main.handle):
        node = spec.catalog
        assert command_access(node, private) == "bot_admin"
        assert command_access(node, group) == "context"
        assert command_access(node, private, is_bot_admin=True) is None


@pytest.mark.asyncio
async def test_real_library_protocol_uses_cloud_once():
    import aiohttp

    from tests.helpers.http import mocked_aiohttp

    token = {"userId": "u", "deviceId": "dev", "xiaomiio": ["a2V5", "token"]}
    url   = "https://api.io.mi.com/app/miotspec/action"
    async with aiohttp.ClientSession() as session:
        io, _ = client.services(session, token, "cn")
        with mocked_aiohttp() as mocked:
            mocked.post(url, payload={"code": 0, "result": {"code": 0}})
            assert await io.miot_action("123", (5, 5), ["打开台灯", True]) == 0
            calls = [call for entries in mocked.requests.values() for call in entries]
            assert len(calls) == 1
            payload = json.loads(calls[0].kwargs["data"]["data"])
            assert payload["params"] == {
                "did" : "123",
                "siid": 5,
                "aiid": 5,
                "in"  : ["打开台灯", True],
            }
            assert calls[0].kwargs["allow_redirects"] is False


@pytest.mark.asyncio
async def test_polling_returns_only_current_answer(env, monkeypatch):
    context, cloud = env

    def fresh_answer():
        # 回答时间在轮询时才取：总晚于执行开始时记下的时刻，机器忙时也不会被当成旧回答。
        return _nlp_reply("fresh", int(time.time() * 1000), "温度多少", "25度")

    no_answers         = {"code": 0, "data": {"code": 0, "info": json.dumps({"result": []})}}
    cloud.mina_replies = [no_answers, fresh_answer]
    monkeypatch.setattr(main.asyncio, "sleep", AsyncMock())
    assert "小爱回复：25度" in await main.execute(context, "温度多少", None)
    assert len(cloud.actions) == 1


@pytest.mark.asyncio
async def test_setup_binds_miot_id_and_keeps_password_in_memory(tmp_path, monkeypatch):
    import miservice

    from plugins.xiaoai import setup

    class Account:
        def __init__(self, session, username, password, token_store, otp_callback):
            assert token_store is None
            assert password == "test-password"
            self.token = {
                "userId"  : "u",
                "deviceId": "device",
                "xiaomiio": ["a2V5", "token"],
                "micoapi" : ["a2V5", "token"],
            }

        async def login(self, sid):
            return True

    monkeypatch.setattr(miservice, "MiAccount", Account)
    answers = iter(["test-user", "1"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(setup.getpass, "getpass", lambda _: "test-password")
    monkeypatch.setattr(setup.logging, "disable", lambda _: None)
    model = "xiaomi.wifispeaker.lx06"
    spec  = {
        "services": [
            {
                "iid"       : 5,
                "properties": [
                    {
                        "iid"   : 1,
                        "type"  : "urn:miot-spec-v2:property:text-content:abc",
                        "format": "string",
                    },
                    {
                        "iid"   : 2,
                        "type"  : "urn:miot-spec-v2:property:silent-execution:abc",
                        "format": "bool",
                    },
                ],
                "actions": [
                    {
                        "iid" : 5,
                        "type": "urn:miot-spec-v2:action:execute-text-directive:abc",
                        "in"  : [1, 2],
                    }
                ],
            }
        ]
    }
    with mocked_aiohttp() as mocked:
        mocked.post(
            DEVICES,
            payload={
                "code"  : 0,
                "result": {"list": [{"did": 123, "model": model, "name": "卧室"}]},
            },
        )
        mocked.get(
            MINA_LIST,
            payload={"code": 0, "data": [{"miotDID": "123", "deviceID": "mina"}]},
        )
        mocked.get(
            SPEC_ALL,
            payload={"instances": [{"model": model, "version": 1, "type": "urn:spec"}]},
        )
        mocked.get(SPEC_ONE, payload=spec)
        await setup.setup(tmp_path, "cn", False)
    profile = client.read_json(tmp_path / "speaker.json")
    assert profile["did"] == "123" and profile["mina_id"] == "mina"
    assert profile["silent"] is True
    assert profile["directive"] == {"siid": 5, "aiid": 5, "inputs": ["text", "silent"]}
    assert "test-password" not in (tmp_path / "token.json").read_text()
