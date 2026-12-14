"""通道协议及其在单进程应用中的路由和回执。"""

import json
import re
import shutil
from pathlib import Path

import aiohttp
import pytest

from core.app import XiaoQingApp
from core.sdk.address import (
    channel_context,
    format_owner_id,
    format_scope,
    parse_owner_id,
    parse_scope,
)
from core.sdk.delivery import PendingFanout
from core.sdk.interfaces import DeliveryTarget
from core.sdk.plugin_base import build_action, text
from core.sdk.types import CanonicalAction, CanonicalEvent
from tests.helpers.filesystem_faults import fail_replace_onto


@pytest.mark.parametrize(
    "channel,target",
    [
        ("qq", "123"),
        ("tg-west", "-100123"),
        ("a_b", "123@chatroom"),
        ("qq", "a.*[]:/\\中文"),
        ("a" * 32, "A" * 105),
    ],
)
def test_durable_address(channel: str, target: str):
    scope = format_scope(channel, "group", target)
    assert re.fullmatch(r"g[A-Za-z0-9_-]+", scope)
    assert len(scope + "." + "f" * 32 + ".json") <= 255
    assert parse_scope(scope) == (channel, "group", target)
    assert parse_owner_id(format_owner_id(channel, target)) == (channel, target)
    destination = DeliveryTarget("group", target, channel)
    pending = PendingFanout(event_id="one", payload=[text("Hi")], targets=(destination,), commit={})
    restored = PendingFanout.model_validate_json(pending.model_dump_json())
    assert restored.claimed_target(scope + "." + "f" * 32) == destination.scope


def test_addresses_require_an_origin_and_keep_native_text():
    with channel_context(""):
        with pytest.raises(ValueError):
            DeliveryTarget("private", "123")
    assert format_owner_id("qq", 123) == "qq:123"
    assert format_scope("qq", "private", 123) == "u-2-qq-gezdg"
    for user in ("00123", "123", "0", "a:b", "南"):
        assert parse_owner_id(format_owner_id("web", user)) == ("web", user)
        assert parse_scope(format_scope("web", "private", user)).target_id == user
    for bare in ("123", "u123", "g123", ""):
        with pytest.raises(ValueError):
            parse_owner_id(bare)
        with pytest.raises(ValueError):
            parse_scope(bare)


def test_action_preserves_channel_and_standard_segments():
    action = CanonicalAction.model_validate(
        {
            "kind"      : "send_message",
            "channel_id": "tg",
            "target"    : {"kind": "private", "target_id": "123", "channel_id": "tg"},
            "segments"  : [{"type": "mention", "data": {"user_id": "12"}}],
        }
    )
    assert action.target.channel_id == action.channel_id == "tg"
    assert CanonicalAction.model_validate(action.model_dump()) == action


async def test_settlement_replay_and_forget_across_channels(temp_app_root):
    import time

    from core.app.scheduling import ScheduledSettlements
    from core.sdk.delivery import ScheduledDelivery

    app       = XiaoQingApp(temp_app_root)
    book      = ScheduledSettlements(temp_app_root)
    targets   = (DeliveryTarget("group", "-1009", "tg"), DeliveryTarget("group", 9, "qq"))
    principal = app.identity_service.issue(
        kind="scheduled_system", delivery_targets=targets, schedule_delivery="broadcast"
    )
    replayed = []

    async def settle(plugin, *args, principal, request_id):
        replayed.append((plugin, principal.delivery_targets, request_id))

    for target in targets:
        book.begin(
            ScheduledDelivery(target, (text("hi"),), settle="finish"),
            "probe",
            principal,
            "request",
            settle,
        )
    restored = ScheduledSettlements(temp_app_root)
    restored.forget(targets[0].scope)
    await restored.replay("probe", app.identity_service, settle)
    assert replayed == [("probe", targets, "request")]
    for owner in ("tg:42", "qq:42"):
        await app._create_user_schedule(owner, {"at": time.time() + 3600}, "run", {})
    try:
        await app.plugin_context.forget_scope(format_scope("tg", "private", 42))
        assert (
            not app.user_schedules.entries("tg:42")
            and len(app.user_schedules.entries("qq:42")) == 1
        )
    finally:
        await app.scheduler.shutdown_async()


@pytest.mark.parametrize(
    ("settings", "field"),
    [
        ({"channels": {"tg": {"type": "telegram", "mode": "typo"}}}, "mode"),
        ({"channels": {"tg": {"type": "telegram", "api_base": "http://example.org"}}}, "api_base"),
        (
            {
                "channels": {
                    "tg": {
                        "type"          : "telegram",
                        "mode"          : "webhook",
                        "webhook_listen": "http://0.0.0.0:8765",
                    }
                }
            },
            "webhook_listen",
        ),
        (
            {"channels": {"qq": {"type": "onebot", "onebot_ws_uri": "https://example.org"}}},
            "onebot_ws_uri",
        ),
        ({"channels": {"bridge": {"type": "generic", "listen": "http://0.0.0.0:8833"}}}, "listen"),
        (
            {
                "channels": {
                    "bridge": {
                        "type"               : "generic",
                        "listen"             : "http://localhost:8833",
                        "ack_timeout_seconds": 0,
                    }
                }
            },
            "ack_timeout_seconds",
        ),
        ({"identity_links": {"tg:456": "tg:456"}}, "identity_links"),
        ({"identity_links": {"tg:456": "123", "qq:123": "bridge:77"}}, "identity_links"),
    ],
)
def test_invalid_channel_snapshot(temp_app_root, settings, field):
    from core.app.config import ConfigManager, normalize_config
    from core.shared.config import ConfigSourceStatus
    from core.shared.exceptions import ConfigLoadError

    config_file = temp_app_root / "config/config.json"
    config_file.write_text(json.dumps(settings))
    manager = ConfigManager(config_file, temp_app_root / "config/secrets.json")
    with pytest.raises(ConfigLoadError) as rejected:
        normalize_config(settings)
    assert field in str(rejected.value)
    assert manager.snapshot().config_status is ConfigSourceStatus.INVALID


def test_merge_file_failure_restores_all_stores_and_code(tmp_path, monkeypatch):
    from core.runtime import identity

    registry = identity.IdentityRegistry(tmp_path / "accounts.db", {})
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    first.write_bytes(b"original")
    _, code = registry.command("qq:123", "link", "", {}, None)

    def prepare(migration):
        migration.stage(first, b"merged")
        migration.stage(second, b"second")
        return 2

    # 写第二个文件时磁盘写满，第一笔写入和绑定必须一起回滚。
    with monkeypatch.context() as disk, pytest.raises(OSError, match="disk full"):
        fail_replace_onto(disk, "second.json", "disk full")
        registry.command("tg:456", "link", code + " --merge", {"files": prepare}, None)
    assert first.read_bytes() == b"original" and not second.exists()
    assert registry.resolve("tg:456") == "tg:456"
    registry.command("tg:456", "link", code + " --merge", {"files": prepare}, None)
    assert first.read_bytes() == b"merged" and second.read_bytes() == b"second"
    assert registry.resolve("tg:456") == "qq:123"


@pytest.mark.parametrize("switching", [False, True])
def test_power_loss_while_merging_is_undone_on_restart(tmp_path, monkeypatch, switching):
    """合并或换主账号时，第一个文件写完后断电：重启时恢复原内容和原来的绑定，可以重新执行。"""

    from core.runtime import identity

    store, crashed = tmp_path / "store", tmp_path / "crashed"
    store.mkdir()
    (store / "first.json").write_bytes(b"original")
    registry = identity.IdentityRegistry(store / "accounts.db", {})
    _, code = registry.command("qq:123", "link", "", {}, None)
    command = code + " --merge"
    if switching:
        registry.command("tg:456", "link", code, {}, None)
        command = "primary"
    before = registry.resolve("tg:456"), registry.resolve("qq:123")
    write  = identity.atomic_write_bytes

    def write_then_snapshot(path, data):
        write(path, data)
        shutil.copytree(store, crashed, dirs_exist_ok=True)

    monkeypatch.setattr(identity, "atomic_write_bytes", write_then_snapshot)

    def hook(root):
        def stage(migration):
            migration.stage(root / "first.json", b"merged")
            return 1

        return {"files": stage}

    registry.command("tg:456", "link", command, hook(store), None)
    monkeypatch.undo()
    assert (crashed / "first.json").read_bytes() == b"merged"
    restarted = identity.IdentityRegistry(crashed / "accounts.db", {})
    assert (crashed / "first.json").read_bytes() == b"original"
    assert (restarted.resolve("tg:456"), restarted.resolve("qq:123")) == before
    restarted.command("tg:456", "link", command, hook(crashed), None)
    assert (crashed / "first.json").read_bytes() == b"merged"
    assert restarted.linked == ({"qq:123": "tg:456"} if switching else {"tg:456": "qq:123"})


@pytest.mark.parametrize("switching", [False, True])
def test_writes_after_a_merge_survive_unlink_and_restart(tmp_path, monkeypatch, switching):
    """提交时恢复日志正被占用、没能删掉：占用期间不能解绑，之后写入的内容在解绑和重启后都保留。"""

    from core.runtime.identity import IdentityRegistry

    registry = IdentityRegistry(tmp_path / "accounts.db", {})
    stored   = tmp_path / "first.json"
    stored.write_bytes(b"original")
    _, code = registry.command("qq:123", "link", "", {}, None)
    command, primary, alias = code + " --merge", "qq:123", "bridge:Alice Bob"
    if switching:
        registry.command("bridge:Alice Bob", "link", code, {}, None)
        command, primary, alias = "primary", alias, primary
    unlink = Path.unlink

    def locked(path, missing_ok=False):
        if path.suffix == ".recovery":
            raise PermissionError(path)
        unlink(path, missing_ok=missing_ok)

    def merge(migration):
        migration.stage(stored, b"merged")
        return 1

    with monkeypatch.context() as busy:
        busy.setattr(Path, "unlink", locked)
        registry.command("bridge:Alice Bob", "link", command, {"files": merge}, None)
        stored.write_bytes(b"newer")
        with pytest.raises(PermissionError):
            registry.command(primary, "unlink", alias, {}, None)
    assert registry.resolve(alias) == primary
    registry.command(primary, "unlink", alias, {}, None)

    restarted = IdentityRegistry(tmp_path / "accounts.db", {})
    assert restarted.resolve(alias) == alias
    assert stored.read_bytes() == b"newer"


async def test_registered_channel_dispatches_and_replies(
    temp_app_root, unused_tcp_port_factory, monkeypatch
):
    from pydantic import BaseModel

    from core.app.config import ConfigLoadError, normalize_config
    from core.channels.generic.adapter import Adapter
    from core.channels.registry import ChannelRegistration

    class Config(BaseModel):
        type  : str
        listen: str

    class CustomBridge(Adapter):
        platform = "custom"

    channels = {
        name: {"type": "custom", "listen": f"http://127.0.0.1:{unused_tcp_port_factory()}"}
        for name in ("work", "home")
    }
    with pytest.raises(ConfigLoadError, match="listen"):
        normalize_config({"channels": {"extra": {"type": "custom"}}}, {"custom": Config})
    (temp_app_root / "config/config.json").write_text(json.dumps({"channels": channels}))
    (temp_app_root / "config/secrets.json").write_text(
        json.dumps({"channels": {name: {"inbound_token": name} for name in channels}})
    )
    app = XiaoQingApp(
        temp_app_root, channel_types={"custom": ChannelRegistration(Config, CustomBridge)}
    )

    async def process(event):
        assert isinstance(event, CanonicalEvent)
        assert event.raw_text == "hello"
        assert event.plugin_event()["message"] == [text("hello")]
        return build_action([text("reply")], event.user_id, event.group_id)

    monkeypatch.setattr(app.channel_manager, "process", process)
    await app.start()
    try:
        from unittest.mock import AsyncMock

        async with aiohttp.ClientSession() as client:
            for name, settings in channels.items():
                adapter = app.channel_manager.adapters[name]
                send = AsyncMock(return_value=True)
                monkeypatch.setattr(adapter, "send_action", send)
                payload = {
                    "platform"  : "custom",
                    "channel_id": name,
                    "user_id"   : "person",
                    "chat_type" : "private",
                    "message_id": "1",
                }
                if name == "work":
                    payload["raw_text"] = "hello"
                else:
                    payload["segments"] = [text("hello")]
                url     = settings["listen"] + "/event"
                headers = {"Authorization": "Bearer " + name}
                async with client.post(url, headers=headers, json=payload) as response:
                    assert response.status == 200
                send.assert_awaited_once()
                action = send.await_args.args[0]
                assert action.target == DeliveryTarget("private", "person", name)
                other = "work" if name == "home" else "home"
                async with client.post(
                    url, headers=headers, json={**payload, "channel_id": other}
                ) as response:
                    assert response.status == 400
                async with client.post(
                    url, headers={"Authorization": "Bearer " + other}, json=payload
                ) as response:
                    assert response.status == 401
                send.assert_awaited_once()
    finally:
        await app.stop()
    assert not app.shutdown_errors


@pytest.mark.parametrize("parts", ["empty", "redirect"])
async def test_invalid_adapter_parts_roll_back_before_send(temp_app_root, parts):
    from unittest.mock import AsyncMock, Mock

    from core.sdk.delivery import DeliveryReceipt

    app            = XiaoQingApp(temp_app_root)
    action         = build_action([text("private")], "owner", None, "origin")
    outcomes       = []
    action.receipt = DeliveryReceipt(
        commit   = lambda: outcomes.append(True),
        rollback = lambda: outcomes.append(False),
        unknown  = lambda: outcomes.append(None),
    )
    redirected = build_action([text("private")], "other", None, "origin")
    adapter    = Mock(
        prepare_actions=Mock(return_value=[] if parts == "empty" else [redirected]),
        send_action=AsyncMock(),
    )
    app.channel_manager.adapters["origin"] = adapter
    with pytest.raises(ValueError, match="original target"):
        await app._send_action(action)
    assert outcomes == [False]
    adapter.send_action.assert_not_awaited()


@pytest.mark.parametrize("channel_credentials", [None, [], {"qq": None}])
def test_invalid_channel_credentials_reject_flat_token(temp_app_root, channel_credentials):
    from core.app.config import ConfigLoadError, ConfigManager

    config  = temp_app_root / "config/config.json"
    secrets = temp_app_root / "config/secrets.json"
    config.write_text(json.dumps({"channels": {"qq": {"type": "onebot"}}}))
    secrets.write_text(json.dumps({"onebot_token": "flat", "channels": channel_credentials}))
    manager = ConfigManager(config, secrets)
    with pytest.raises(ConfigLoadError, match="secrets.channels"):
        _ = manager.channel_credentials


async def test_inline_reply_excludes_sensitive_private_action(temp_app_root, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from core.sdk.plugin_base import send_sensitive_private

    app = XiaoQingApp(temp_app_root)
    sender = AsyncMock(return_value=True)
    app.channel_manager.adapters["source"] = Mock(
        prepare_actions=lambda action: [action], send_action=sender
    )
    event = CanonicalEvent(
        channel_id = "source",
        platform   = "test",
        chat_type  = "group",
        user_id    = "requester",
        group_id   = "group",
    )
    context = SimpleNamespace(current_channel_id="source", send_action=app._send_action)

    async def process(event):
        assert await send_sensitive_private(context, event.user_id, [text("private credential")])
        return build_action([text("check private chat")], event.user_id, event.group_id)

    monkeypatch.setattr(app.channel_manager, "process", process)
    app.channel_manager.accepting = True
    [public] = await app.channel_manager.receive(event, inline=True)
    assert public.target == DeliveryTarget("group", "group", "source")
    assert [s.data for s in public.segments] == [{"text": "check private chat"}]
    sender.assert_awaited_once()
    [private] = sender.await_args.args
    assert private.sensitive and private.target == DeliveryTarget("private", "requester", "source")
    assert [s.data for s in private.segments] == [{"text": "private credential"}]
