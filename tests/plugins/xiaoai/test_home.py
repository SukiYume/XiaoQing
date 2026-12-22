"""Device discovery, validated plans, infrared boundaries and natural-language routing."""

from __future__ import annotations

import asyncio
import json
import re
import time
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest

from core.sdk.interfaces import PluginCapabilities
from core.sdk.message import PluginRequest
from core.sdk.router import resolve_catalog_invocation
from plugins.xiaoai import auth, catalog, client, home, login, main, operations, planner, weather
from tests.helpers.assertions import logged_events, message_parts
from tests.helpers.http import callback_result, mocked_aiohttp
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context

LAMP    = catalog.device_key("123")
FEEDER  = "xiaomi.feeder.pi2001"
SPEAKER = "xiaomi.wifispeaker.lx06"
# 绑定的小爱音箱档案：红外扩展经它静默转发
PROFILE = {
    "did"      : "speaker",
    "silent"   : False,
    "directive": {"siid": 5, "aiid": 5, "inputs": ["text", "silent"]},
}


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
        "devices"      : {"d1": device},
        "specs"        : {model: {"capabilities": catalog.normalize_spec(spec)}},
        "feeding_grams": {},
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
    context = plugin_test_context(
        tmp_path,
        "xiaoai",
        current_user_id    = 42,
        current_channel_id = "qq",
        data_dir           = tmp_path,
        http_session       = object(),
        capabilities=PluginCapabilities(ai=ai),
    )
    monkeypatch.setattr(operations.asyncio, "sleep", AsyncMock())
    return context, io, cat, ai, spec


def plan(op="set", capability="p2.2", **extra):
    return {"operations": [{"device": "d1", "capability": capability, "op": op, **extra}]}


async def test_entire_plan_validates_before_any_action(env):
    ctx, io, cat, _, _ = env
    p = plan("action", "a2.1", args=[10])
    p["operations"].append({"device": "d1", "capability": "p2.2", "op": "set", "value": 101})
    with pytest.raises(client.BridgeError):
        await operations.execute_plan(ctx, io, cat, p, None, PROFILE)
    io.miot_action.assert_not_awaited()
    assert not (ctx.data_dir / "device-requests.json").exists()


async def test_canonical_operation_duplicate_and_message_guard(env):
    ctx, io, cat, _, _ = env
    p = plan("action", "a2.1", args=[10])
    await operations.execute_plan(ctx, io, cat, p, 1, PROFILE)
    p["operations"][0]["device"] = "台灯"
    other = plan("action", "a2.2", args=[])
    assert (await operations.execute_plan(ctx, io, cat, p, 2, PROFILE)).state == "unknown"
    assert (await operations.execute_plan(ctx, io, cat, other, 1, PROFILE)).state == "unknown"
    io.miot_action.assert_awaited_once()


async def test_partial_failure_and_timeout_stop_following_actions(env, caplog):
    ctx, io, cat, _, _ = env
    io.miot_action.side_effect = TimeoutError("secret-token")
    p = plan("action", "a2.1", args=[10])
    p["operations"].append({"device": "d1", "capability": "a2.2", "op": "action", "args": []})
    result = await operations.execute_plan(ctx, io, cat, p, None, PROFILE)
    assert result.state == "unknown" and "secret" not in result.result_text
    assert (await operations.execute_plan(ctx, io, cat, p, None, PROFILE)).state == "unknown"
    io.miot_action.assert_awaited_once()
    assert logged_events(caplog, "device.operation.failed")
    assert "secret-token" not in caplog.text


async def test_cancel_preserves_submission_record(env):
    ctx, io, cat, _, _ = env
    io.miot_action.side_effect = asyncio.CancelledError()
    p = plan("action", "a2.1", args=[10])
    with pytest.raises(asyncio.CancelledError):
        await operations.execute_plan(ctx, io, cat, p, None, PROFILE)
    assert (await operations.execute_plan(ctx, io, cat, p, None, PROFILE)).state == "unknown"
    io.miot_action.assert_awaited_once()


async def test_stale_readback_stops_composite_change(env):
    ctx, io, cat, _, _ = env
    io.miot_request.return_value[0]["value"] = 50
    p = plan(value=100)
    p["operations"].append({"device": "d1", "capability": "a2.2", "op": "action", "args": []})
    assert (await operations.execute_plan(ctx, io, cat, p, None, PROFILE)).state == "unknown"
    io.miot_action.assert_not_awaited()


async def test_read_only_queries_never_create_action_journal(env):
    ctx, io, cat, _, _ = env
    await operations.execute_plan(ctx, io, cat, plan("read"), None, PROFILE)
    assert not (ctx.data_dir / "device-requests.json").exists()
    io.miot_set_props.assert_not_awaited()


async def test_discovery_is_account_and_region_scoped(env, monkeypatch):
    ctx, io, _, _, spec = env
    entry = {"instances": [{"model": "test.device", "version": 1, "type": "urn:test"}]}
    request = AsyncMock(side_effect=[entry, spec, entry, spec, entry, spec])
    monkeypatch.setattr(catalog, "request_json", request)
    monkeypatch.setattr(client, "request_json", request)
    for account, region in (("a", "cn"), ("b", "cn"), ("b", "de")):
        result = await catalog.discover(ctx, io, account, region, refresh=False)
        assert result["account_id"] == account and result["region"] == region


async def test_ir_swing_forces_silent_and_reports_unverified(env):
    ctx, io, cat, _, _ = env
    cat["devices"]["d1"]["model"]          = "miir.aircondition.ir02"
    cat["specs"]["miir.aircondition.ir02"] = {"capabilities": {}}

    output = await operations.execute_plan(
        ctx, io, cat, plan("action", "x.swing", args=[True]), None, PROFILE
    )
    io.miot_action.assert_awaited_once_with("speaker", (5, 5), ["打开台灯扫风", True])
    assert output.state == "unknown"
    io.miot_request.assert_not_awaited()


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
            natural = await main.handle(PluginRequest(command="xiaoai", args="台灯调最高"), ctx)
            assert natural.command_outcome.state == "completed"
            assert cloud.writes == [("set", {"did": "123", "siid": 2, "piid": 2, "value": 100})]
            await main.handle(PluginRequest(command="xiaoai", args="执行 今天天气"), ctx)
            assert cloud.writes[1:] == [
                ("action", {"did": "spk", "siid": 5, "aiid": 5, "in": ["今天天气", True]})
            ]
            await main.handle(PluginRequest(command="xiaoai", args="执行 今天天气"), ctx)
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


@pytest.fixture
async def structured(env):
    """一台已配置每份 10 克的喂食器（规格同 ``env`` 里的灯），数据目录里是真实的凭据和偏好文件。"""

    ctx, _io, _cat, ai, spec = env
    client.write_json(ctx.data_dir / "speaker.json", {"account_id": "u", "region": "cn"})
    client.write_json(ctx.data_dir / "token.json", _token("u"))
    client.write_json(
        ctx.data_dir / "preferences.json", {"account_id": "u", "feeding_grams": {LAMP: 10}}
    )
    devices = [{"did": "123", "name": "台灯", "model": FEEDER, "isOnline": True}]
    async with aiohttp.ClientSession() as session:
        with mocked_aiohttp() as mocked:
            ctx.http_session = session
            yield ctx, _Cloud(mocked, devices, {FEEDER: spec}), ai


async def test_structured_discovery_and_execution_skip_plugin_ai(structured):
    ctx, cloud, ai = structured
    devices = json.loads((await home.handle(ctx, "数据", {})).result_text)
    assert devices["devices"][LAMP]["name"] == "台灯"
    assert "did" not in devices["devices"][LAMP]
    assert "p2.2" in (await home.handle(ctx, f"接口 {LAMP} 1", {})).result_text
    ctx.request_texts = ("出两份粮",)
    await home.handle(ctx, "调用 " + json.dumps(plan("action", "a2.1", args=[20], device=LAMP)), {})
    assert cloud.writes == [("action", {"did": "123", "siid": 2, "aiid": 1, "in": [2]})]
    ai.complete.assert_not_awaited()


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
    inventory = (await home.handle(ctx, "刷新设备", {})).result_text
    assert "书房灯" in inventory and "台灯" in inventory
    guide = (await home.handle(ctx, "能力 书房灯", {})).result_text
    assert "打开书房灯" in guide and "亮度" in guide and "2700" in guide and "查当前状态" in guide
    feeder = (await home.handle(ctx, "台灯", {})).result_text
    assert "每份约 10 克" in feeder and "一份粮" in feeder
    raw = (await home.handle(ctx, '接口 {"device":"书房灯","page":2}', {})).result_text
    assert "接口 2/" in raw and "设备编号" in raw
    assert cloud.writes == []
    ai.complete.assert_not_awaited()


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


async def test_query_entry_is_declared_read_and_never_changes_devices(structured):
    """``查询 <原话>`` 声明为只读：读取计划回报数值，带设置的计划整份拒绝，设备一次也不写。"""

    ctx, cloud, ai = structured
    root = shipped_commands("xiaoai", main.handle)[0].catalog
    assert resolve_catalog_invocation(root, "查询 台灯现在多亮").node.effect == "read"
    ai.complete.side_effect = [
        SimpleNamespace(content=json.dumps({"devices": [LAMP]})),
        SimpleNamespace(content=json.dumps(plan("read", device=LAMP))),
        SimpleNamespace(content=json.dumps({"devices": [LAMP]})),
        SimpleNamespace(content=json.dumps(plan(value=100, device=LAMP))),
    ]
    answer = await home.handle(ctx, "查询 台灯现在多亮", {})
    assert answer.state == "completed" and "100" in answer.result_text
    assert json.loads(ai.complete.await_args_list[0].args[1][1]["content"])["request"] == (
        "台灯现在多亮"
    )
    with pytest.raises(client.BridgeError):
        await home.handle(ctx, "查询 台灯调到最亮", {})
    assert cloud.writes == []


@pytest.mark.parametrize("grams,portions", [(10, 1), (20, 2), (50, 5), (150, 15)])
async def test_feeder_grams_are_converted_to_wire_portions(env, grams, portions):
    ctx, io, cat, _, _ = env
    await operations.execute_plan(
        ctx, io, portion_feeder(cat), plan("action", "a2.1", args=[grams]), None, PROFILE
    )
    io.miot_action.assert_awaited_once_with("123", (2, 1), [portions])


@pytest.mark.parametrize("grams", [0, 5, 15, 151, -10, True, 10.5])
async def test_unrepresentable_feeding_blocks_entire_plan_before_submission(env, grams):
    ctx, io, cat, _, _ = env
    p = plan(value=100)
    p["operations"].append(plan("action", "a2.1", args=[grams])["operations"][0])
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await operations.execute_plan(ctx, io, portion_feeder(cat), p, None, PROFILE)
    io.miot_action.assert_not_awaited()
    io.miot_set_props.assert_not_awaited()
    assert not (ctx.data_dir / "device-requests.json").exists()


async def test_speaker_forwarding_cannot_bypass_feeding_quantity_guard(env):
    ctx, io, cat, _, _ = env
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await main.execute(ctx, "出5克粮", None, check=False)
    cap = cat["specs"]["test.device"]["capabilities"]["a2.1"]
    cap.update(
        type   = "urn:miot-spec-v2:action:execute-text-directive:0000:test:1",
        inputs = [{"name": "text", "format": "string"}],
    )
    with pytest.raises(client.BridgeError, match="出粮已拦截"):
        await operations.execute_plan(
            ctx, io, cat, plan("action", "a2.1", args=["出5克粮"]), None, PROFILE
        )
    io.miot_action.assert_not_awaited()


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
    await home.handle(ctx, "调用 " + json.dumps(call), {})
    assert cloud.writes == [("action", {"did": "123", "siid": 2, "aiid": 1, "in": [2]})]


async def test_confirmation_deadline_bounds_hung_read(env, monkeypatch, caplog):
    ctx, io, cat, _, _ = env
    monkeypatch.setattr(operations, "CONFIRM_TIMEOUT_SECONDS", 0.01)

    async def hanging(*args):
        await asyncio.Event().wait()

    io.miot_request.side_effect = hanging
    result = await operations.execute_plan(ctx, io, cat, plan(value=100), None, PROFILE)
    assert result.state == "unknown"
    io.miot_set_props.assert_awaited_once()
    assert any(
        event.fields.get("reason_code") == "timeout" and event.fields["duration_s"] >= 0
        for event in logged_events(caplog)
    )


async def test_cancel_during_confirmation_preserves_single_submission(env, caplog):
    ctx, io, cat, _, _ = env
    caplog.set_level("INFO")
    io.miot_request.side_effect = [io.miot_request.return_value, asyncio.CancelledError()]
    with pytest.raises(asyncio.CancelledError):
        await operations.execute_plan(ctx, io, cat, plan(value=100), None, PROFILE)
    assert len(logged_events(caplog, "device.confirmation.cancelled")) == 1
    assert (
        await operations.execute_plan(ctx, io, cat, plan(value=100), None, PROFILE)
    ).state == "unknown"
    io.miot_set_props.assert_awaited_once()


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
            result = await main.handle(PluginRequest(command="xiaoai", args="办公照明调到30"), ctx)
    assert result.command_outcome.state == "completed"
    assert cloud.writes == [("set", {"did": "123", "siid": 2, "piid": 2, "value": 30})]


async def test_rejected_device_write_stops_the_remaining_actions(env):
    ctx, io, cat, _, _ = env
    io.miot_set_props.return_value = [-704042011]
    sequence = plan(value=100)
    sequence["operations"] += plan("action", "a2.1", args=[10])["operations"]
    result = await operations.execute_plan(ctx, io, cat, sequence, None, PROFILE)
    assert result.state == "error"
    io.miot_action.assert_not_awaited()


LOGIN     = re.compile(r"https://account\.xiaomi\.com/pass/serviceLogin\?.*")
QR        = re.compile(r"https://account\.xiaomi\.com/longPolling/loginUrl\?.*")
POLL      = re.compile(r"https://ak\.lp\.account\.xiaomi\.com/lp/s\?.*")
STS       = re.compile(r"https://sts\.api\.io\.mi\.com/sts\?.*")
MINA_STS  = re.compile(r"https://api2\.mina\.mi\.com/sts\?.*")
DEVICES   = re.compile(r"https://api\.io\.mi\.com/app/home/device_list")
PROP_GET  = re.compile(r"https://api\.io\.mi\.com/app/miotspec/prop/get")
PROP_SET  = re.compile(r"https://api\.io\.mi\.com/app/miotspec/prop/set")
ACTION    = re.compile(r"https://api\.io\.mi\.com/app/miotspec/action")
UBUS      = re.compile(r"https://api2\.mina\.mi\.com/remote/ubus")
MINA_LIST = re.compile(r"https://api2\.mina\.mi\.com/admin/v2/device_list\?.*")
SPEC_ALL  = re.compile(r"https://miot-spec\.org/miot-spec-v2/instances\?.*")
SPEC_ONE  = re.compile(r"https://miot-spec\.org/miot-spec-v2/instance\?.*")


DIRECTIVE = {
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


def _grant(sid):
    host = "sts.api.io.mi.com" if sid == "xiaomiio" else "api2.mina.mi.com"
    return {
        "code"     : 0,
        "userId"   : "42",
        "passToken": "private-token",
        "ssecurity": "a2V5",
        "nonce"    : "1",
        "location" : f"https://{host}/sts?ticket=private",
    }


class _Xiaomi:
    """小米账号（扫码登录、令牌续期）与米家云端（设备列表、规格）的 HTTP 替身。

    ``scanned`` 为真后轮询接口才给出授权；``renewal`` 为 ``"login_required"`` 时令牌续期被要求重新登录；
    ``device_error`` 不为空时设备列表请求抛出该异常。``renewals`` 记录每次续期请求的服务类型，
    ``device_requests`` 统计设备列表请求（米家与音箱两个接口）。
    """

    def __init__(self, mocked):
        self.scanned         = False
        self.grant           = _grant("xiaomiio")
        self.renewal         = "ok"
        self.device_error    = None
        self.renewals        = []
        self.device_requests = 0
        mocked.get(LOGIN, callback=self._service_login, repeat=True)
        mocked.get(QR, callback=self._qr, repeat=True)
        mocked.get(POLL, callback=self._poll, repeat=True)
        mocked.get(STS, callback=self._service_token("io-new"), repeat=True)
        mocked.get(MINA_STS, callback=self._service_token("mina-new"), repeat=True)
        mocked.post(DEVICES, callback=self._device_list, repeat=True)
        mocked.get(MINA_LIST, callback=self._mina_list, repeat=True)
        mocked.get(SPEC_ALL, callback=self._spec_index, repeat=True)
        mocked.get(SPEC_ONE, callback=self._spec, repeat=True)

    def _service_login(self, _url, **kwargs):
        sid     = kwargs["params"]["sid"]
        cookies = kwargs["cookies"]
        if "passToken" not in cookies:
            return callback_result(
                payload={
                    "code"    : 70016,
                    "qs"      : "encoded",
                    "callback": "https://sts.api.io.mi.com/sts",
                }
            )
        self.renewals.append(sid)
        if sid == "xiaomiio" and self.renewal == "login_required":
            return callback_result(payload={"code": 70016})
        return callback_result(payload=_grant(sid) | {"passToken": ""})

    def _qr(self, _url, **_kwargs):
        body = {
            "code"    : 0,
            "loginUrl": "https://ak.account.xiaomi.com/longPolling/login?ticket=secret-qr",
            "lp"      : "https://ak.lp.account.xiaomi.com/lp/s?ticket=private",
            "timeout" : 300,
        }
        return callback_result(body="&&&START&&&" + json.dumps(body))

    def _poll(self, _url, **_kwargs):
        return callback_result(payload=self.grant if self.scanned else {"code": 0})

    @staticmethod
    def _service_token(value):
        def callback(_url, **_kwargs):
            return callback_result(
                headers={"Set-Cookie": f"serviceToken={value}; Path=/"}, body="ok"
            )

        return callback

    def _device_list(self, _url, **_kwargs):
        self.device_requests += 1
        if self.device_error is not None:
            raise self.device_error
        devices = [{"did": "123", "model": "lx06", "name": "卧室音箱"}]
        return callback_result(payload={"code": 0, "result": {"list": devices}})

    def _mina_list(self, _url, **_kwargs):
        self.device_requests += 1
        return callback_result(
            payload={"code": 0, "data": [{"miotDID": "123", "deviceID": "mina-123"}]}
        )

    def _spec_index(self, _url, **_kwargs):
        return callback_result(
            payload={"instances": [{"model": "lx06", "version": 1, "type": "urn:lx06"}]}
        )

    def _spec(self, _url, **_kwargs):
        return callback_result(payload=DIRECTIVE)


@pytest.fixture
async def environment(tmp_path, monkeypatch):
    choices_sent = asyncio.Event()
    token        = {
        "userId"       : "42",
        "passToken"    : "private-token",
        "deviceId"     : "device",
        "xiaomiio"     : ["a2V5", "io"],
        "micoapi"      : ["a2V5", "mina"],
        "_refreshed_at": {sid: time.time() for sid in auth.SERVICES},
    }

    async def send(action):
        message = message_parts(action)
        if any(
            segment.get("data", {}).get("text", "").startswith("扫码授权已完成")
            for segment in message
        ):
            choices_sent.set()
        return True

    # 二维码未确认时每秒轮询一次；测试里缩短成 10 毫秒。
    real_sleep = asyncio.sleep

    async def quick_sleep(delay, *args):
        await real_sleep(min(delay, 0.01), *args)

    monkeypatch.setattr(asyncio, "sleep", quick_sleep)
    async with aiohttp.ClientSession() as session:
        with mocked_aiohttp() as mocked:
            context = plugin_test_context(
                tmp_path,
                "xiaoai",
                data_dir     = tmp_path,
                http_session = session,
                send_action=AsyncMock(side_effect=send),
                get_command_catalog=lambda: tuple(
                    spec.catalog for spec in shipped_commands("xiaoai", main.handle)
                ),
            )
            yield SimpleNamespace(
                context      = context,
                choices_sent = choices_sent,
                xiaomi       = _Xiaomi(mocked),
                token        = token,
                flows        = [],
            )


async def _command(context, args, user_id, channel="qq"):
    bound = replace(context, current_user_id=user_id, current_channel_id=channel)
    return await main.handle(PluginRequest(command="xiaoai", args=args), bound)


async def _start_login(env, user_id=100, channel="qq"):
    """发起登录，并记下这次创建的扫码流程，供后面核对是否已关闭。"""

    reply   = await _command(env.context, "登录", user_id, channel)
    pending = login.runtime(env.context).pending
    if pending is not None and pending.flow not in env.flows:
        env.flows.append(pending.flow)
    return reply


def _closed(flow):
    return flow.session is None and not flow.poll_url and not flow.login_url


@pytest.mark.parametrize("channel,account", [("qq", "qq:100"), ("tg", "tg:100")])
async def test_message_login_selects_speaker_and_commits_only_after_owner_selection(
    environment, channel, account
):
    env     = environment
    context = env.context
    # 入口先按随插件发布的命令声明核对群聊和管理员身份。
    from core.sdk.interfaces import PluginPrincipal
    from core.sdk.router import command_access

    for declaration in shipped_commands("xiaoai", main.handle):
        private = PluginPrincipal(kind="user", user_id=100, is_private=True)
        group = PluginPrincipal(kind="user", user_id=100, group_id=1, is_bot_admin=True)
        assert command_access(declaration.catalog, group) == "context"
        assert command_access(declaration.catalog, private) == "bot_admin"
        assert command_access(declaration.catalog, private, is_bot_admin=True) is None
    reply = await _start_login(env, channel=channel)
    assert reply.command_outcome.state == "incomplete"
    action = context.send_action.await_args.args[0]
    assert str(action.target.user_id) == "100" and action.target.channel_id == channel
    assert action.sensitive is True
    image = next(x for x in message_parts(action) if x["type"] == "image")
    assert image["data"]["file"].startswith("base64://")
    assert "secret-qr" not in str(reply)
    assert not (context.data_dir / "token.json").exists()
    assert (await _command(context, "取消登录", 200)).command_outcome.state == "error"
    assert (await _command(context, "取消登录", 100, "work")).command_outcome.state == "error"
    assert (await _start_login(env, 200)).command_outcome.state == "error"
    env.xiaomi.scanned = True
    await asyncio.wait_for(env.choices_sent.wait(), 5)
    assert not (context.data_dir / "token.json").exists()
    assert (await _command(context, "选择 1", 200)).command_outcome.state == "error"
    assert (await _command(context, "选择 1", 100, "work")).command_outcome.state == "error"
    assert (await _command(context, "选择 1", 100, channel)).command_outcome.state == "completed"
    profile = client.read_json(context.data_dir / "speaker.json")
    assert profile["notify_user_id"] == account
    assert profile["account_id"] == "42" and profile["did"] == "123"
    assert client.read_json(context.data_dir / "token.json")["passToken"] == "private-token"
    await main.shutdown(context)
    assert env.flows and all(_closed(flow) for flow in env.flows)


async def test_cancel_and_shutdown_close_waiter_without_writing_credentials(environment):
    env     = environment
    context = env.context
    await _start_login(env)
    first = login.runtime(context).pending.task
    await _command(context, "取消登录", 100)
    assert first.done() and _closed(env.flows[0])
    await _start_login(env)
    await main.shutdown(context)
    assert _closed(env.flows[1]) and not login.runtime(context).pending
    assert not (context.data_dir / "token.json").exists()


async def test_selection_expiry_preserves_existing_credentials(environment):
    env     = environment
    context = env.context
    client.write_json(context.data_dir / "token.json", {"old": "preserve"})
    await _start_login(env)
    env.xiaomi.scanned = True
    await asyncio.wait_for(env.choices_sent.wait(), 5)
    login.runtime(context).pending.expires_at = time.monotonic() - 1
    assert (await _command(context, "选择 1", 100)).command_outcome.state == "error"
    assert client.read_json(context.data_dir / "token.json") == {"old": "preserve"}
    await main.shutdown(context)


@pytest.mark.parametrize(
    "recipient,channel,user",
    [("qq:100", "qq", "100"), ("work:100", "work", "100"), ("home:alice", "home", "alice")],
)
async def test_notification_commits_only_after_delivery_and_retries_failure(
    environment, recipient, channel, user
):
    env     = environment
    context = env.context
    client.write_json(context.data_dir / "token.json", env.token)
    client.write_json(
        context.data_dir / "speaker.json",
        {"region": "cn", "notify_user_id": recipient, "account_id": "42"},
    )
    manager = login.runtime(context).manager
    manager.mark_required(env.token)
    deliveries = await main.scheduled_auth(context)
    assert len(deliveries) == 1
    assert deliveries[0].target.user_id == user
    assert deliveries[0].target.channel_id == channel
    assert not manager.status()["notified_at"]
    await deliveries[0].receipt.record(False)
    again = await main.scheduled_auth(context)
    assert len(again) == 1
    await again[0].receipt.record(True)
    assert manager.status()["notified_at"] > 0
    assert await main.scheduled_auth(context) == []
    # 新授权清除提醒状态，旧回执回调保持新状态。
    client.write_json(context.data_dir / "auth-state.json", {})
    manager.mark_required(env.token)
    outstanding = await main.scheduled_auth(context)
    client.write_json(context.data_dir / "auth-state.json", {})
    await outstanding[0].receipt.record(True)
    assert manager.status() == {}


async def test_schedule_rejects_partial_account_rebinding(environment):
    env = environment
    client.write_json(env.context.data_dir / "token.json", env.token)
    client.write_json(
        env.context.data_dir / "speaker.json",
        {"region": "cn", "notify_user_id": "qq:200", "account_id": "other-account"},
    )
    manager = login.runtime(env.context).manager
    manager.mark_required(env.token)
    # 账号对不上时直接放弃；若继续往下走，已标记失效的令牌会给 200 号发出登录提醒。
    assert await main.scheduled_auth(env.context) == []
    assert not manager.status()["notified_at"]


async def test_old_receipt_preserves_new_expiration_of_same_account(environment):
    env = environment
    client.write_json(env.context.data_dir / "token.json", env.token)
    client.write_json(
        env.context.data_dir / "speaker.json",
        {"region": "cn", "notify_user_id": "qq:100", "account_id": "42"},
    )
    manager = login.runtime(env.context).manager
    manager.mark_required(env.token)
    delivery = (await main.scheduled_auth(env.context))[0]
    client.write_json(env.context.data_dir / "auth-state.json", {})
    manager.mark_required(env.token)
    await delivery.receipt.record(True)
    assert not manager.status()["notified_at"]


@pytest.mark.parametrize("expired", [False, True])
async def test_cloud_rejection_reminds_only_when_account_renewal_requires_login(
    environment, monkeypatch, expired
):
    env = environment
    client.write_json(env.context.data_dir / "token.json", env.token)
    client.write_json(
        env.context.data_dir / "speaker.json",
        {"region": "cn", "notify_user_id": "qq:100", "account_id": "42"},
    )
    env.xiaomi.renewal = "login_required" if expired else "ok"
    monkeypatch.setattr(client, "request_json", AsyncMock(return_value={"code": 401}))
    deliveries = await main.scheduled_auth(env.context)
    assert len(deliveries) == int(expired)
    assert bool(login.runtime(env.context).manager.status().get("needs_login")) == expired
    assert env.xiaomi.renewals == ["xiaomiio"]


async def test_manual_renewal_updates_both_services_without_device_actions(environment):
    env = environment
    client.write_json(env.context.data_dir / "token.json", env.token)
    assert (await _command(env.context, "续期", 100)).command_outcome.state == "completed"
    assert env.xiaomi.renewals == list(auth.SERVICES)
    assert env.xiaomi.device_requests == 0


async def test_external_grant_location_stops_login_without_disclosing_or_replacing_credentials(
    environment,
):
    env = environment
    client.write_json(env.context.data_dir / "token.json", env.token)
    env.xiaomi.grant["location"] = "https://other.example.test/sts"
    await _start_login(env)
    pending            = login.runtime(env.context).pending
    env.xiaomi.scanned = True
    await asyncio.wait_for(pending.task, 5)
    assert _closed(pending.flow)
    assert client.read_json(env.context.data_dir / "token.json") == env.token
    assert not env.choices_sent.is_set()
    assert "private-token" not in str(env.context.send_action.await_args_list)
