"""应用配置发布、插件订阅和并发限流更新。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from core.app import XiaoQingApp
from tests.helpers.app_test_support import plugin_context_for


@pytest.mark.unit
def test_manual_reload_notifies_pendo_config_subscription(temp_app_root: Path):
    app     = XiaoQingApp(temp_app_root)
    context = plugin_context_for(
        app,
        "pendo",
        manifest_capabilities=frozenset({"config_subscription"}),
    )
    subscription = context.capabilities.config_subscription
    assert subscription is not None
    received: list[Mapping[str, Any]] = []
    subscription.subscribe(received.append)
    config            = app.config_manager.snapshot().mutable_config()
    config["plugins"] = {"pendo": {"manual_revision": "seen"}}
    app.config_manager.config_path.write_text(json.dumps(config), encoding="utf-8")

    app.reload_config()

    assert received[-1]["plugins"]["pendo"]["manual_revision"] == "seen"
    app.scheduler.shutdown()


@pytest.mark.asyncio
@pytest.mark.unit
async def test_pendo_subscription_preserves_each_fast_revision_snapshot(temp_app_root: Path):
    app     = XiaoQingApp(temp_app_root)
    context = plugin_context_for(
        app,
        "pendo",
        manifest_capabilities=frozenset({"config_subscription"}),
    )
    subscription = context.capabilities.config_subscription
    assert subscription is not None
    received: list[str] = []
    first_entered       = asyncio.Event()
    first_release       = asyncio.Event()

    async def receive(view: Mapping[str, Any]) -> None:
        received.append(str(view["plugins"]["pendo"]["revision_value"]))
        if len(received) == 1:
            first_entered.set()
            await first_release.wait()

    subscription.subscribe(receive)
    first_config            = app.config_manager.snapshot().mutable_config()
    first_config["plugins"] = {"pendo": {"revision_value": "rev-1"}}
    app.config_manager.config_path.write_text(json.dumps(first_config), encoding="utf-8")
    app.config_manager.reload(notify=True)

    second_config            = app.config_manager.snapshot().mutable_config()
    second_config["plugins"] = {"pendo": {"revision_value": "rev-2"}}
    app.config_manager.config_path.write_text(json.dumps(second_config), encoding="utf-8")
    app.config_manager.reload(notify=True)

    await first_entered.wait()
    assert received == ["rev-1"]
    first_release.set()
    for _ in range(20):
        if len(received) == 2:
            break
        await asyncio.sleep(0)

    assert received == ["rev-1", "rev-2"]
    await asyncio.gather(*tuple(app._config_apply_tasks), return_exceptions=True)
    app.scheduler.shutdown()


@pytest.mark.unit
def test_app_apply_config_updates_admins(temp_app_root: Path):
    """Test _apply_config updates admin set"""
    from core.config import ConfigSnapshot

    app = XiaoQingApp(temp_app_root)

    new_snapshot = ConfigSnapshot(
        config  = app.config,
        secrets = {"admin_user_ids": [99999], "onebot_token": "", "inbound_token": ""},
    )

    app._apply_config(new_snapshot)

    assert app.identity_service.is_admin(99999) is True
    assert app.identity_service.is_admin(12345) is False


@pytest.mark.unit
def test_stale_ordinary_apply_cannot_restore_admins_after_new_security_generation(
    temp_app_root: Path,
):
    from core.config import ConfigSnapshot

    app          = XiaoQingApp(temp_app_root)
    old_snapshot = ConfigSnapshot(
        config   = app.config,
        secrets  = {"admin_user_ids": [111], "onebot_token": "", "inbound_token": ""},
        revision = 1,
    )
    new_snapshot = ConfigSnapshot(
        config   = app.config,
        secrets  = {"admin_user_ids": [222], "onebot_token": "", "inbound_token": ""},
        revision = 2,
    )
    original_claim = app._claim_config_apply_owner

    def publish_new_security_during_old_apply(snapshot):
        owner = original_claim(snapshot)
        app._apply_security_snapshot(new_snapshot)
        return owner

    app._claim_config_apply_owner = publish_new_security_during_old_apply
    app._apply_config(old_snapshot)

    assert app.identity_service.is_admin(111) is False
    assert app.identity_service.is_admin(222) is True


@pytest.mark.unit
def test_reload_updates_routing_prefixes(temp_app_root: Path):
    app   = XiaoQingApp(temp_app_root)
    event = {"post_type": "message", "message_type": "private", "user_id": 1, "message": "!help"}
    assert not app.dispatcher.parser.parse(event).has_command_prefix

    config                     = app.config_manager.snapshot().mutable_config()
    config["command_prefixes"] = ["!"]
    app.config_manager.config_path.write_text(json.dumps(config), encoding="utf-8")
    app.reload_config()

    assert app.dispatcher.parser.parse(event).has_command_prefix
    assert not app.dispatcher.parser.parse({**event, "message": "/help"}).has_command_prefix


@pytest.mark.unit
def test_app_apply_config_resizes_dispatcher_limiter_without_replacing_it(
    temp_app_root: Path,
):
    """热更新只调整同一个 limiter，不能让旧、新容量同时放行。"""
    from core.config import ConfigSnapshot

    app      = XiaoQingApp(temp_app_root)
    original = app.dispatcher.semaphore

    same_config                    = dict(app.config)
    same_config["max_concurrency"] = app._dispatcher_concurrency
    app._apply_config(ConfigSnapshot(config=same_config, secrets=app.secrets, revision=1))

    assert app.dispatcher.semaphore is original

    changed_config                    = dict(same_config)
    changed_config["max_concurrency"] = app._dispatcher_concurrency + 1
    app._apply_config(ConfigSnapshot(config=changed_config, secrets=app.secrets, revision=2))

    assert app.dispatcher.semaphore is original
    assert app.dispatcher.semaphore.capacity == changed_config["max_concurrency"]


@pytest.mark.unit
def test_app_apply_config_validates_scalars_before_publishing_side_effects(
    temp_app_root: Path,
):
    from core.config import ConfigSnapshot

    app                                    = XiaoQingApp(temp_app_root)
    app.dispatcher.refresh_prefix_cache    = Mock()
    app.plugin_manager.configure_execution = Mock()
    app._configure_plugin_watch            = Mock()
    invalid_config                         = dict(app.config)
    invalid_config["session_timeout"]      = "5m"

    with pytest.raises(ValueError, match="session_timeout"):
        app._apply_config(ConfigSnapshot(config=invalid_config, secrets=app.secrets, revision=1))

    app.dispatcher.refresh_prefix_cache.assert_not_called()
    app.plugin_manager.configure_execution.assert_not_called()
    app._configure_plugin_watch.assert_not_called()
