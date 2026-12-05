"""Device discovery, validated plans, infrared boundaries and natural-language routing."""

import asyncio
import json
import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import pytest_asyncio

from core.message import PluginRequest
from plugins.xiaoai import catalog, client, home, main, operations, planner, weather
from tests.helpers.http import callback_result, mocked_aiohttp
from tests.helpers.xiaoai_test_support import (
    ACTION,
    DEVICES,
    PROP_GET,
    PROP_SET,
    SPEC_ALL,
    SPEC_ONE,
    UBUS,
)

LAMP    = catalog.device_key("123")
FEEDER  = "xiaomi.feeder.pi2001"
SPEAKER = "xiaomi.wifispeaker.lx06"


def prop(iid, name, fmt="uint8", access=None, **kwargs):
    return {
        "iid"        : iid,
        "type"       : f"urn:miot-spec-v2:property:{name}:0000:test:1",
        "description": name,
        "format"     : fmt,
        "access"     : access if access is not None else ["read", "write"],
        **kwargs,
    }


def action(iid, name, inputs=None):
    return {
        "iid"        : iid,
        "type"       : f"urn:miot-spec-v2:action:{name}:0000:test:1",
        "description": name,
        "in"         : inputs or [],
        "out"        : [],
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    spec = {
        "services": [
            {
                "iid"        : 2,
                "type"       : "urn:miot-spec-v2:service:light:0000:test:1",
                "description": "light",
                "properties" : [
                    prop(1, "on", "bool"),
                    prop(2, "brightness", **{"value-range": [1, 100, 1]}),
                    prop(8, "feeding-measure", access=[], **{"value-range": [0, 150, 1]}),
                ],
                "actions": [action(1, "pet-food-out", [8]), action(2, "turn-off")],
                "events" : [{"iid": 1, "description": "finished", "arguments": [8]}],
            }
        ]
    }
    model  = "test.device"
    device = {"did": "123", "name": "台灯", "model": model, "online": True, "room": ""}
    cat    = {
        "devices": {"d1": device},
        "specs"  : {model: {"capabilities": catalog.normalize_spec(spec)}},
    }
    io = SimpleNamespace(
        miot_set_props=AsyncMock(return_value=[0]),
        miot_action=AsyncMock(return_value=0),
        miot_request=AsyncMock(
            return_value=[
                {
                    "did"       : "123",
                    "siid"      : 2,
                    "piid"      : 2,
                    "value"     : 100,
                    "code"      : 0,
                    "updateTime": time.time(),
                }
            ]
        ),
        device_list=AsyncMock(
            return_value=[{"did": "123", "name": "台灯", "model": model, "isOnline": True}]
        ),
    )
    ai = SimpleNamespace(complete=AsyncMock())
    context = SimpleNamespace(
        current_user_id = 42,
        request_id      = None,
        data_dir        = tmp_path,
        state           = {},
        http_session    = object(),
        capabilities=SimpleNamespace(ai=ai),
    )
    monkeypatch.setattr(operations.asyncio, "sleep", AsyncMock())
    return context, io, cat, ai, spec


def plan(op="set", capability="p2.2", **extra):
    return {"operations": [{"device": "d1", "capability": capability, "op": op, **extra}]}


@pytest.mark.asyncio
async def test_entire_plan_validates_before_any_action(env):
    ctx, io, cat, _, _ = env
    p = plan("action", "a2.1", args=[10])
    p["operations"].append({"device": "d1", "capability": "p2.2", "op": "set", "value": 101})
    with pytest.raises(client.BridgeError):
        await operations.execute_plan(ctx, io, cat, p, None)
    io.miot_action.assert_not_awaited()
    assert not (ctx.data_dir / "device-requests.json").exists()


@pytest.mark.asyncio
async def test_canonical_operation_duplicate_and_message_guard(env):
    ctx, io, cat, _, _ = env
    p = plan("action", "a2.1", args=[10])
    await operations.execute_plan(ctx, io, cat, p, 1)
    p["operations"][0]["device"] = "台灯"
    assert "重复保护" in await operations.execute_plan(ctx, io, cat, p, 2)
    assert "重复保护" in await operations.execute_plan(
        ctx, io, cat, plan("action", "a2.2", args=[]), 1
    )
    io.miot_action.assert_awaited_once()


@pytest.mark.asyncio
async def test_partial_failure_and_timeout_stop_following_actions(env, caplog):
    ctx, io, cat, _, _ = env
    io.miot_action.side_effect = TimeoutError("secret-token")
    p = plan("action", "a2.1", args=[10])
    p["operations"].append({"device": "d1", "capability": "a2.2", "op": "action", "args": []})
    result = await operations.execute_plan(ctx, io, cat, p, None)
    assert "待确认" in result and "secret" not in result
    assert "重复保护" in await operations.execute_plan(ctx, io, cat, p, None)
    io.miot_action.assert_awaited_once()
    assert "device.operation.failed" in caplog.text
    assert "TimeoutError" in caplog.text
    assert "secret-token" not in caplog.text


@pytest.mark.asyncio
async def test_cancel_preserves_submission_record(env):
    ctx, io, cat, _, _ = env
    io.miot_action.side_effect = asyncio.CancelledError()
    p = plan("action", "a2.1", args=[10])
    with pytest.raises(asyncio.CancelledError):
        await operations.execute_plan(ctx, io, cat, p, None)
    assert "重复保护" in await operations.execute_plan(ctx, io, cat, p, None)


@pytest.mark.asyncio
async def test_stale_readback_stops_composite_change(env):
    ctx, io, cat, _, _ = env
    io.miot_request.return_value[0]["value"] = 50
    p = plan(value=100)
    p["operations"].append({"device": "d1", "capability": "a2.2", "op": "action", "args": []})
    assert "尚未达到目标" in await operations.execute_plan(ctx, io, cat, p, None)
    io.miot_action.assert_not_awaited()


@pytest.mark.asyncio
async def test_read_only_queries_never_create_action_journal(env):
    ctx, io, cat, _, _ = env
    await operations.execute_plan(ctx, io, cat, plan("read"), None)
    assert not (ctx.data_dir / "device-requests.json").exists()
    io.miot_set_props.assert_not_awaited()


@pytest.mark.asyncio
async def test_discovery_is_account_and_region_scoped(env, monkeypatch):
    ctx, io, _, _, spec = env
    entry = {"instances": [{"model": "test.device", "version": 1, "type": "urn:test"}]}
    request = AsyncMock(side_effect=[entry, spec, entry, spec, entry, spec])
    monkeypatch.setattr(catalog, "request_json", request)
    monkeypatch.setattr(client, "request_json", request)
    for account, region in (("a", "cn"), ("b", "cn"), ("b", "de")):
        result = await catalog.discover(ctx, io, account, region)
        assert result["account_id"] == account and result["region"] == region


@pytest.mark.asyncio
async def test_ir_swing_forces_silent_and_reports_unverified(env):
    ctx, io, cat, _, _ = env
    cat["devices"]["d1"]["model"]          = "miir.aircondition.ir02"
    cat["specs"]["miir.aircondition.ir02"] = {"capabilities": {}}
    profile                                = {
        "did"      : "speaker",
        "silent"   : False,
        "directive": {"siid": 5, "aiid": 5, "inputs": ["text", "silent"]},
    }
    output = await operations.execute_plan(
        ctx, io, cat, plan("action", "x.swing", args=[True]), None, profile
    )
    io.miot_action.assert_awaited_once_with("speaker", (5, 5), ["打开台灯扫风", True])
    assert "静默转发" in output and "待确认" in output
    io.miot_request.assert_not_awaited()


@pytest.mark.asyncio
async def test_model_plan_stays_within_selected_devices(env):
    ctx, _, cat, ai, _ = env
    cat["devices"]["other"] = cat["devices"]["d1"] | {"name": "其他设备", "did": "456"}
    ai.complete.side_effect = [
        SimpleNamespace(content=json.dumps({"devices": ["d1"]})),
        SimpleNamespace(
            content=json.dumps(
                {
                    "operations": [
                        {"device": "其他设备", "capability": "p2.2", "op": "set", "value": 100}
                    ]
                }
            )
        ),
    ]
    with pytest.raises(client.BridgeError, match="选择范围外"):
        await planner.plan(ctx, "台灯亮度调最高", cat, {})


@pytest.mark.asyncio
async def test_weather_location_and_forecast(env, monkeypatch):
    ctx     = env[0]
    request = AsyncMock(
        side_effect=[
            {
                "results": [
                    {"name": "北京", "latitude": 39.9, "longitude": 116.4, "country": "中国"}
                ]
            },
            {
                "timezone": "Asia/Shanghai",
                "daily"   : {
                    "time"                         : ["2026-10-26"],
                    "weather_code"                 : [0],
                    "temperature_2m_min"           : [10],
                    "temperature_2m_max"           : [20],
                    "precipitation_probability_max": [0],
                },
            },
        ]
    )
    monkeypatch.setattr(weather, "request_json", request)
    result = await weather.lookup(ctx, "北京")
    assert "2026-10-26" in result and "10–20°C" in result and "Open-Meteo" in result
    assert request.call_args_list[1].kwargs["params"]["timezone"] == "auto"


def test_portion_preferences_are_scoped_and_validated(env):
    ctx, _, cat, _, _ = env
    settings = home.preferences(ctx, "a")
    home.save_preference(ctx, settings, "份量 d1 10", cat)
    assert home.preferences(ctx, "a")["feeding_grams"]["d1"] == 10
    assert "feeding_grams" not in home.preferences(ctx, "b")
    with pytest.raises(client.BridgeError):
        home.save_preference(ctx, settings, "份量 d1 200", cat)


@pytest.mark.asyncio
async def test_default_handler_routes_to_home_explicit_keeps_speaker(env):
    ctx, _io, _cat, ai, spec = env
    speaker = {
        "name"      : "卧室音箱",
        "model"     : SPEAKER,
        "region"    : "cn",
        "did"       : "spk",
        "mina_id"   : "mina-1",
        "silent"    : True,
        "directive" : {"siid": 5, "aiid": 5, "inputs": ["text", "silent"]},
        "account_id": "u",
    }
    client.write_json(ctx.data_dir / "speaker.json", speaker)
    client.write_json(ctx.data_dir / "token.json", _token("u"))
    devices = [
        {"did": "123", "name": "台灯", "model": "test.device", "isOnline": True},
        {"did": "spk", "name": "卧室音箱", "model": SPEAKER, "isOnline": True},
    ]
    ai.complete.side_effect = [
        SimpleNamespace(content=json.dumps({"devices": [LAMP]})),
        SimpleNamespace(content=json.dumps(plan(value=100, device=LAMP))),
    ]
    async with aiohttp.ClientSession() as session:
        with mocked_aiohttp() as mocked:
            ctx.http_session = session
            cloud            = _Cloud(mocked, devices, {"test.device": spec})
            natural          = str(
                await main.handle(PluginRequest(command="xiaoai", args="台灯调最高", event={}), ctx)
            )
            assert "云端最近回报" in natural
            assert cloud.writes == [("set", {"did": "123", "siid": 2, "piid": 2, "value": 100})]
            explicit = str(
                await main.handle(
                    PluginRequest(command="xiaoai", args="执行 今天天气", event={}), ctx
                )
            )
            assert "指令已提交" in explicit
            assert cloud.writes[1:] == [
                ("action", {"did": "spk", "siid": 5, "aiid": 5, "in": ["今天天气", True]})
            ]
            duplicate = await main.handle(
                PluginRequest(command="xiaoai", args="执行 今天天气", event={}), ctx
            )
            assert "重复保护" in str(duplicate)
            assert len(cloud.writes) == 2


def portion_feeder(cat):
    cat                           = deepcopy(cat)
    model                         = "xiaomi.feeder.pi2001"
    cat["specs"][model]           = cat["specs"].pop("test.device")
    cat["devices"]["d1"]["model"] = model
    cat["feeding_grams"]          = {"d1": 10}
    return cat


class _Cloud:
    """米家云端与公开规格站的 HTTP 替身：记录每次设备写入（属性设置、动作）的参数。

    ``writes`` 里是 ``("set", 参数)`` / ``("action", 参数)``；属性读回统一回报亮度 100；音箱问答
    接口回 500；``specs`` 里没有的型号在规格索引中查不到。
    """

    def __init__(self, mocked, devices, specs):
        self.devices = devices
        self.specs   = specs
        self.writes  = []
        mocked.post(DEVICES, callback=self._device_list, repeat=True)
        mocked.post(PROP_GET, callback=self._prop_get, repeat=True)
        mocked.post(PROP_SET, callback=self._prop_set, repeat=True)
        mocked.post(ACTION, callback=self._action, repeat=True)
        mocked.post(UBUS, callback=self._ubus, repeat=True)
        mocked.get(SPEC_ALL, callback=self._spec_index, repeat=True)
        mocked.get(SPEC_ONE, callback=self._spec, repeat=True)

    @staticmethod
    def _reply(payload, status=200):
        return callback_result(status=status, payload=payload)

    @staticmethod
    def _params(kwargs):
        return json.loads(kwargs["data"]["data"])["params"]

    def _device_list(self, _url, **_kwargs):
        return self._reply({"code": 0, "result": {"list": self.devices}})

    def _prop_get(self, _url, **kwargs):
        result = [
            {**item, "value": 100, "code": 0, "updateTime": time.time()}
            for item in self._params(kwargs)
        ]
        return self._reply({"code": 0, "result": result})

    def _prop_set(self, _url, **kwargs):
        params = self._params(kwargs)
        self.writes.extend(("set", item) for item in params)
        return self._reply({"code": 0, "result": [{**item, "code": 0} for item in params]})

    def _action(self, _url, **kwargs):
        self.writes.append(("action", self._params(kwargs)))
        return self._reply({"code": 0, "result": {"code": 0}})

    def _ubus(self, _url, **_kwargs):
        return self._reply({}, status=500)

    def _spec_index(self, _url, **_kwargs):
        instances = [
            {"model": model, "version": 1, "type": f"urn:test:{model}"} for model in self.specs
        ]
        return self._reply({"instances": instances})

    def _spec(self, url, **_kwargs):
        return self._reply(self.specs[str(url.query["type"]).removeprefix("urn:test:")])


def _token(user):
    return {
        "userId"       : user,
        "deviceId"     : "device",
        "xiaomiio"     : ["a2V5", "io"],
        "micoapi"      : ["a2V5", "mina"],
        "_refreshed_at": {"xiaomiio": time.time(), "micoapi": time.time()},
    }


@pytest_asyncio.fixture
async def structured(env):
    """一台已配置每份 10 克的喂食器（规格同 ``env`` 里的灯），数据目录里是真实的凭据和偏好文件。"""

    ctx, _io, _cat, ai, spec = env
    client.write_json(ctx.data_dir / "speaker.json", {"account_id": "u", "region": "cn"})
    client.write_json(ctx.data_dir / "token.json", _token("u"))
    client.write_json(
        ctx.data_dir / "preferences.json",
        {"account_id": "u", "feeding_grams": {LAMP: 10}},
    )
    devices = [{"did": "123", "name": "台灯", "model": FEEDER, "isOnline": True}]
    async with aiohttp.ClientSession() as session:
        with mocked_aiohttp() as mocked:
            ctx.http_session = session
            yield ctx, _Cloud(mocked, devices, {FEEDER: spec}), ai


@pytest.mark.asyncio
async def test_structured_discovery_and_execution_skip_plugin_ai(structured):
    ctx, cloud, ai = structured
    devices = json.loads(await home.handle(ctx, "数据", {}))
    assert devices["devices"][LAMP]["name"] == "台灯"
    assert "did" not in devices["devices"][LAMP]
    assert "p2.2" in await home.handle(ctx, f"接口 {LAMP} 1", {})
    ctx.request_texts = ("出两份粮",)
    result            = await home.handle(
        ctx, "调用 " + json.dumps(plan("action", "a2.1", args=[20], device=LAMP)), {}
    )
    assert "已提交 2 份" in result
    assert cloud.writes == [("action", {"did": "123", "siid": 2, "aiid": 1, "in": [2]})]
    ai.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_device_guide_uses_discovered_light_and_feeder_capabilities(structured):
    ctx, cloud, ai = structured
    light_model = "yeelink.light.lamp4"
    lamp        = deepcopy(cloud.specs[FEEDER])
    lamp["services"][0]["properties"].extend(
        [
            prop(3, "color-temperature", unit="kelvin", **{"value-range": [2700, 6500, 100]}),
            prop(4, "mode", **{"value-list": [{"value": 0, "description": "Reading"}]}),
        ]
    )
    cloud.specs[light_model] = lamp
    cloud.devices.append({"did": "456", "name": "书房灯", "model": light_model, "isOnline": True})
    inventory = await home.handle(ctx, "刷新设备", {})
    assert "书房灯" in inventory and "台灯" in inventory
    guide = await home.handle(ctx, "能力 书房灯", {})
    assert "打开书房灯" in guide and "亮度" in guide and "2700" in guide and "查当前状态" in guide
    feeder = await home.handle(ctx, "台灯", {})
    assert "每份约 10 克" in feeder and "一份粮" in feeder
    raw = await home.handle(ctx, '接口 {"device":"书房灯","page":2}', {})
    assert "接口 2/" in raw and "设备编号" in raw
    assert cloud.writes == []
    ai.complete.assert_not_awaited()


@pytest.mark.asyncio
async def test_natural_language_rejects_invalid_later_step_before_any_device_write(structured):
    ctx, cloud, ai = structured
    p = plan(value=100, device=LAMP)
    p["operations"].append({"device": LAMP, "capability": "a99.1", "op": "action", "args": []})
    ai.complete.side_effect = [
        SimpleNamespace(content=json.dumps({"devices": [LAMP]})),
        SimpleNamespace(content=json.dumps(p)),
    ]
    with pytest.raises(client.BridgeError, match="未在该设备规格中定义"):
        await home.handle(ctx, "台灯亮度调最高", {})
    assert cloud.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("grams,portions", [(10, 1), (20, 2), (50, 5), (150, 15)])
async def test_feeder_grams_are_converted_to_wire_portions(env, grams, portions):
    ctx, io, cat, _, _ = env
    result = await operations.execute_plan(
        ctx, io, portion_feeder(cat), plan("action", "a2.1", args=[grams]), None
    )
    io.miot_action.assert_awaited_once_with("123", (2, 1), [portions])
    assert f"已提交 {portions} 份" in result and f"约 {grams} 克" in result


@pytest.mark.asyncio
@pytest.mark.parametrize("grams", [0, 5, 15, 151, -10, True, 10.5])
async def test_unrepresentable_feeding_blocks_entire_plan_before_submission(env, grams):
    ctx, io, cat, _, _ = env
    p = plan(value=100)
    p["operations"].append(plan("action", "a2.1", args=[grams])["operations"][0])
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await operations.execute_plan(ctx, io, portion_feeder(cat), p, None)
    io.miot_action.assert_not_awaited()
    io.miot_set_props.assert_not_awaited()
    assert not (ctx.data_dir / "device-requests.json").exists()


@pytest.mark.asyncio
async def test_speaker_forwarding_cannot_bypass_feeding_quantity_guard(env):
    ctx, io, cat, _, _ = env
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await main.execute(ctx, "出5克粮", None)
    cap = cat["specs"]["test.device"]["capabilities"]["a2.1"]
    cap.update(
        type   = "urn:miot-spec-v2:action:execute-text-directive:0000:test:1",
        inputs = [{"name": "text", "format": "string"}],
    )
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await operations.execute_plan(ctx, io, cat, plan("action", "a2.1", args=["出5克粮"]), None)
    io.miot_action.assert_not_awaited()


@pytest.mark.asyncio
async def test_delegated_call_checks_amount_against_initiator_words(structured):
    """代为执行时按 Core 传入的发起人原话核对数量；参数里不能自带原话。"""

    ctx, cloud, _ai = structured
    ctx.request_texts = ("出一份粮",)
    call = plan("action", "a2.1", args=[20], device=LAMP)
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await home.handle(ctx, "调用 " + json.dumps(call), {})
    forged = call | {"original_request": "出两份粮"}
    with pytest.raises(client.BridgeError, match="operations"):
        await home.handle(ctx, "调用 " + json.dumps(forged), {})
    assert cloud.writes == []

    ctx.request_texts = ("出一份粮", "改成两份")
    result            = await home.handle(ctx, "调用 " + json.dumps(call), {})
    assert "已提交 2 份" in result


@pytest.mark.asyncio
async def test_confirmation_deadline_bounds_hung_read(env, monkeypatch, caplog):
    ctx, io, cat, _, _ = env
    monkeypatch.setattr(operations, "CONFIRM_TIMEOUT_SECONDS", 0.01)

    async def hanging(*args):
        await asyncio.Event().wait()

    io.miot_request.side_effect = hanging
    result = await operations.execute_plan(ctx, io, cat, plan(value=100), None)
    assert "确认等待已超时" in result
    io.miot_set_props.assert_awaited_once()
    assert "reason_code=timeout" in caplog.text
    assert "duration_s=" in caplog.text


@pytest.mark.asyncio
async def test_cancel_during_confirmation_preserves_single_submission(env, caplog):
    ctx, io, cat, _, _ = env
    caplog.set_level("INFO")
    io.miot_request.side_effect = [io.miot_request.return_value, asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await operations.execute_plan(ctx, io, cat, plan(value=100), None)
    assert "device.confirmation.cancelled" in caplog.text
    assert "重复保护" in await operations.execute_plan(ctx, io, cat, plan(value=100), None)
    io.miot_set_props.assert_awaited_once()


@pytest.mark.asyncio
async def test_single_pass_http_flow_waits_for_fresh_state(env, monkeypatch):
    ctx, _, _, ai, spec = env
    client.write_json(ctx.data_dir / "speaker.json", {"account_id": "u", "region": "cn"})
    client.write_json(ctx.data_dir / "token.json", _token("u"))
    devices = [{"did": "123", "name": "办公照明", "model": "test.device", "isOnline": True}]
    reads   = []

    def report(cloud, _url, **kwargs):
        params = cloud._params(kwargs)
        reads.append(params)
        stamp = time.time() if len(reads) > 1 else time.time() - 3600
        return cloud._reply(
            {
                "code"  : 0,
                "result": [{**p, "value": 30, "code": 0, "updateTime": stamp} for p in params],
            }
        )

    monkeypatch.setattr(_Cloud, "_prop_get", report)
    ai.complete.return_value = SimpleNamespace(content=json.dumps(plan(value=30, device=LAMP)))
    async with aiohttp.ClientSession() as session:
        with mocked_aiohttp() as mocked:
            ctx.http_session = session
            cloud            = _Cloud(mocked, devices, {"test.device": spec})
            result           = str(
                await main.handle(
                    PluginRequest(command="xiaoai", args="办公照明调到30", event={}), ctx
                )
            )
    assert "状态已核对" in result
    assert cloud.writes == [("set", {"did": "123", "siid": 2, "piid": 2, "value": 30})]


@pytest.mark.asyncio
async def test_rejected_device_write_stops_the_remaining_actions(env):
    ctx, io, cat, _, _ = env
    io.miot_set_props.return_value = [-704042011]
    sequence = plan(value=100)
    sequence["operations"] += plan("action", "a2.1", args=[10])["operations"]
    result = await operations.execute_plan(ctx, io, cat, sequence, None)
    assert "设备返回失败" in result
    io.miot_action.assert_not_awaited()
