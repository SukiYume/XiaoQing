# 临时记忆库只写入测试对话，验证定时秘书的私聊召回和身份隔离。

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from core.sdk.address import format_scope, owner_context, owner_scope
from core.sdk.interfaces import PluginCapabilities, PluginPrincipal, PluginSettingsSnapshot
from plugins.xiaoqing_memory.main import recall, record

OWNER   = "qq:42"
SCOPE   = owner_scope(OWNER)
PAYLOAD = {"scope": SCOPE, "text": "会议议题", "speaker": {"user_id": OWNER}}


def context(path: Path, principal: PluginPrincipal) -> Any:
    zone = ZoneInfo("Asia/Shanghai")
    return SimpleNamespace(
        caller                = "wechat_secretary",
        principal             = principal,
        state                 = {},
        get_settings_snapshot = lambda: PluginSettingsSnapshot(
            {"plugins": {"xiaoqing_memory": {"enabled": True}}}, {}, 1
        ),
        timezone = lambda: zone,
        now      = lambda: datetime.now(zone),
        data_dir = path,
        config   = {"enabled": True},
        capabilities=PluginCapabilities(is_system=principal.is_system),
    )


async def test_private_recall(tmp_path: Path) -> None:
    user = PluginPrincipal(kind="user", user_id="42", channel_id="qq", is_private=True)
    chat        = context(tmp_path, user)
    chat.caller = "xiaoqing_chat"
    event       = {
        "kind"  : "message",
        "origin": "user",
        "actor" : {"role": "user", "user_id": OWNER},
        "text"  : "会议议题涉及蓝色工作组",
        "ts"    : chat.now().timestamp(),
    }
    written = await record({"scope": SCOPE, "events": [event]}, chat)
    assert written and written["seqs"]

    system = PluginPrincipal(kind="scheduled_system", schedule_delivery="targeted")
    ctx       = context(tmp_path, system)
    ctx.state = chat.state
    result    = await recall(PAYLOAD, ctx)
    assert result and event["text"] in result["blocks"]["hits"]

    alias    = owner_scope("qq:43")
    mismatch = await recall({**PAYLOAD, "scope": alias}, ctx)
    assert mismatch and "error" in mismatch and "blocks" not in mismatch
    other = await recall({**PAYLOAD, "scope": alias, "speaker": {"user_id": "qq:43"}}, ctx)
    assert other and event["text"] not in other["blocks"]["hits"]
    with owner_context(lambda owner: OWNER if owner == "qq:43" else owner):
        for scope in (format_scope("qq", "group", "42"), owner_scope("test:42"), alias, "global"):
            reply = await recall({**PAYLOAD, "scope": scope}, ctx)
            assert reply and "error" in reply and "blocks" not in reply
    for principal in (user, PluginPrincipal(kind="lifecycle")):
        reply = await recall(PAYLOAD, context(tmp_path, principal))
        assert reply and "error" in reply and "blocks" not in reply
