"""QingSSH 测试共享导入和私有 helper。"""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import paramiko
import pytest

from core.sdk.message import PluginRequest
from core.sdk.session import Session, SessionManager
from plugins.qingssh import ssh_manager as ssh_manager_module
from plugins.qingssh.config import SessionKeys
from plugins.qingssh.session_handlers import handle_session
from tests.helpers.settings_snapshot import settings_context


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """SSH 客户端从本次测试的临时用户目录读取配置和已知主机。"""
    directory = tmp_path / "home"
    directory.mkdir()
    monkeypatch.setenv("HOME", str(directory))
    monkeypatch.setenv("USERPROFILE", str(directory))


async def session_reply(context: Any, text: str, session: Session | None = None):
    """经插件的会话入口发送一条输入；不给会话时取共享会话的当前内容。"""
    if session is None:
        session = await context.get_session()
    return await handle_session(PluginRequest(text=text, active_session=session), context)


def command_parent(command: str, context: Any):
    """构造只负责提交一条后台命令的父事务回调。"""

    return lambda working: session_reply(context, command, working)


def ssh_session(data):
    return Session(user_id=10001, group_id=50001, plugin_name="qingssh", data=data)


async def connected_context(manager: Any):
    """用 Core 的真实会话事务驱动 SSH 命令以及后台作业的提交与回滚。"""
    sessions = SessionManager()
    seed     = connected_session()
    key      = (seed.user_id, seed.group_id)
    await sessions.create(*key, seed.plugin_name, initial_data=seed.data)
    actions = []

    async def send(action):
        actions.append(action)

    update = partial(sessions.update, *key)
    return settings_context(
        current_user_id  = seed.user_id,
        current_group_id = seed.group_id,
        request_id       = "qingssh-transaction-test",
        actions          = actions,
        send_action      = send,
        config           = {
            "plugins": {
                "qingssh": {
                    "delivery_send_interval_seconds": 0,
                    "delivery_send_timeout_seconds" : 0.2,
                }
            }
        },
        update_session = update,
        run_parent     = update,
        get_session    = partial(sessions.peek, *key),
        state          = {"ssh_manager": manager},
    )


async def wait_for_idle(context: Any) -> None:
    """等到共享会话回到没有后台作业的已连接状态。"""
    async with asyncio.timeout(5):
        while True:
            session = await context.get_session()
            if session.get(SessionKeys.STATE) == "connected" and not session.get(
                SessionKeys.CURRENT_TASK
            ):
                return
            await asyncio.sleep(0.005)


async def wait_for_job_release(context: Any) -> None:
    """已连接会话在作业收尾时对任何输入都回复提示；等到帮助能正常返回。"""
    async with asyncio.timeout(5):
        while True:
            reply = await session_reply(context, "help")
            if "SSH 会话帮助" in reply[0]["data"]["text"]:
                return
            await asyncio.sleep(0.005)


class CommandGateManager:
    def __init__(self, data_dir: Path, *, output: str = "", remote_confirmed: bool = True) -> None:
        self.data_dir                    = data_dir
        self.output                      = output
        self.remote_confirmed            = remote_confirmed
        self.calls: list[str]            = []
        self.close_operations: list[str] = []
        self.started                     = asyncio.Event()
        self.release                     = asyncio.Event()

    async def initialize(self) -> None:
        return None

    def is_connected(self, *_args: Any) -> bool:
        return True

    def disconnect(self, user_id: str, group_id: str, server_name: str) -> bool:
        self.close_operations.append("disconnect")
        return True

    async def stop_command(self, _user_id: str, _group_id: str, _server_name: str):
        self.close_operations.append("stop")
        return ssh_manager_module.CommandTerminationResult(
            found=True, local_cleaned=True, remote_confirmed=self.remote_confirmed
        )

    async def execute_command_stream(self, user, group, server, command, callback, *, timeout):
        assert timeout > 0
        self.calls.append(command)
        self.started.set()
        await self.release.wait()
        if self.output:
            await callback(self.output)
        return 0


def connected_session() -> Session:
    return ssh_session(
        {
            SessionKeys.STATE        : "connected",
            SessionKeys.SERVER_NAME  : "srv1",
            SessionKeys.COMMAND_COUNT: 0,
            SessionKeys.CWD          : "/initial",
            SessionKeys.ENV_VARS     : {},
            SessionKeys.HISTORY      : [],
        }
    )


def remote_channel(payload=b"", *, finished=False):
    """让 Paramiko 处理缓冲读取和关闭，仅替换远端请求应答与底层连接。"""
    channel              = paramiko.Channel(1)
    channel.active       = True
    channel.transport    = Mock()
    channel.exec_command = Mock()
    channel.in_buffer.feed(payload)
    channel.in_buffer.close()
    if finished:
        channel.exit_status = 0
        channel.status_event.set()
    return channel
