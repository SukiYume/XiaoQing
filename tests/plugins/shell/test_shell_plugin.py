"""Shell 插件的配置、解析、执行与资源回收测试。"""

import logging
import sys
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from core.sdk.interfaces import PluginPrincipal
from core.sdk.message import PluginRequest
from core.sdk.public_errors import PUBLIC_ERROR_PREFIX
from core.sdk.router import command_access
from core.shared.process_tree import ProcessResult
from plugins.shell import config as shell_config
from plugins.shell import main as shell_main
from tests.helpers.assertions import logged_events, text_segments_text
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.plugin_manager_test_support import shipped_commands
from tests.helpers.settings_snapshot import plugin_test_context

GIT_BASH_CONFIG = {
    "plugins": {
        "shell": {
            "terminal": {"backend": "git-bash", "executable": "C:/Program Files/Git/bin/bash.exe"}
        }
    }
}
GIT_BASH_PATH      = r"C:\Program Files\Git\bin\bash.exe"
EXTENDED_WHITELIST = {"whitelist": [" Custom-Tool ", "CD", None], "whitelist_mode": "extend"}


def _audit_statuses(caplog: pytest.LogCaptureFixture) -> list[str]:
    """/shell 写下的审计日志里的状态，按先后顺序。"""

    return [str(event.fields["status"]) for event in logged_events(caplog, "command.run")]


@pytest.fixture
def mock_context(tmp_path):
    """shell 插件的上下文：白名单是 ls、pwd、echo，超时 30 秒。"""
    return plugin_test_context(
        tmp_path,
        "shell",
        secrets={"plugins": {"shell": {"whitelist": ["ls", "pwd", "echo"], "timeout": 30}}},
        get_command_catalog=lambda: tuple(
            spec.catalog for spec in shipped_commands("shell", shell_main.handle)
        ),
    )


@pytest.fixture
def mock_event():
    """模拟事件"""
    return {"user_id": 12345, "message_type": "group", "group_id": 67890}


class TestShellConfig:
    """Shell 配置测试"""

    @pytest.mark.parametrize(
        "terminal,error_fragment",
        [
            ("git-bash", "必须是对象"),
            ({"backend": "unknown"}, "direct 或 git-bash"),
            ({"backend": "git-bash"}, "需要非空"),
        ],
    )
    async def test_invalid_public_terminal_config_fails_closed(
        self, mock_context, mock_event, monkeypatch, terminal, error_fragment
    ):
        mock_context.config = {"plugins": {"shell": {"terminal": terminal}}}
        run                 = AsyncMock()
        monkeypatch.setattr(shell_main, "run_process", run)

        result = await shell_main.handle(
            PluginRequest(command="shell", args="ls", event=mock_event), mock_context
        )

        assert error_fragment in text_segments_text(result)
        run.assert_not_awaited()

    @pytest.mark.parametrize(
        "settings,command,allowed",
        [
            ({"whitelist": [], "whitelist_mode": "replace"}, "ls", False),
            ({"disable_whitelist": "false"}, "unlisted", False),
            ({"disable_whitelist": True}, "unlisted", True),
            ({"whitelist": ["python"]}, "python.exe --version", True),
            (EXTENDED_WHITELIST, "custom-tool", True),
            (EXTENDED_WHITELIST, "ls", True),
            (EXTENDED_WHITELIST, "cd", False),
            ({}, "ls && rm file", False),
            ({}, "MKFS /dev/example", False),
            ({}, "cd /tmp", False),
        ],
    )
    async def test_execution_policy(
        self, settings, command, allowed, mock_context, mock_event, monkeypatch
    ):
        mock_context.secrets["plugins"]["shell"].update(settings)
        monkeypatch.setattr(shell_main.sys, "platform", "win32")
        run = AsyncMock(side_effect=FileNotFoundError())
        monkeypatch.setattr(shell_main, "run_process", run)
        result = await shell_main.handle(
            PluginRequest(command="shell", args=command, event=mock_event), mock_context
        )
        assert result and run.await_count == int(allowed)


class TestShellHandle:
    """Shell 主处理函数测试"""

    @pytest.mark.parametrize(
        ("command", "argv"),
        [
            ('echo "C:/Users/user/my file.py"', ["echo", r"C:\Users\user\my file.py"]),
            ('echo output="C:/Program Files/x.txt"', ["echo", r"output=C:\Program Files\x.txt"]),
        ],
    )
    async def test_windows_quoted_paths_stay_one_argument(
        self, monkeypatch, mock_context, mock_event, command, argv
    ):
        monkeypatch.setattr(shell_main.sys, "platform", "win32")
        run = AsyncMock(return_value=ProcessResult(0, "", ""))
        monkeypatch.setattr(shell_main, "run_process", run)

        await shell_main.handle(
            PluginRequest(command="shell", args=command, event=mock_event), mock_context
        )

        assert run.await_args.args[0] == argv

    async def test_handle_list_distinguishes_enabled_from_available(
        self, monkeypatch, mock_context, mock_event
    ):
        monkeypatch.setattr(
            shell_main.shutil, "which", lambda name: name if name == "echo" else None
        )

        result = await shell_main.handle(
            PluginRequest(command="shell", args="list", event=mock_event), mock_context
        )

        rendered = text_segments_text(result)
        assert "当前 Bot PATH 可执行（1）" in rendered
        assert "当前 Bot PATH 未找到（2）" in rendered
        assert "echo" in rendered
        assert "ls" in rendered and "pwd" in rendered
        assert "启用列表不负责安装程序" in rendered

    async def test_handle_missing_executable_returns_actionable_error(
        self, monkeypatch, caplog, mock_context, mock_event
    ):
        run = AsyncMock(side_effect=FileNotFoundError(2, "not found"))
        monkeypatch.setattr(shell_main, "run_process", run)
        monkeypatch.setattr(shell_main.sys, "platform", "win32")

        with caplog.at_level(logging.INFO):
            result = await shell_main.handle(
                PluginRequest(command="shell", args="ls", event=mock_event), mock_context
            )

        rendered = text_segments_text(result)
        assert "找不到可执行命令 'ls'" in rendered
        assert "启用列表只控制允许执行的入口" in rendered
        assert "/shell cmd /c dir" in rendered
        assert PUBLIC_ERROR_PREFIX not in rendered
        run.assert_awaited_once()
        assert run.await_args.args[0] == ["ls"]
        assert run.await_args.kwargs["timeout"] == 30
        assert _audit_statuses(caplog) == ["started", "unavailable"]

    async def test_handle_executes_original_command_through_configured_git_bash(
        self, monkeypatch, mock_context, mock_event
    ):
        mock_context.config = GIT_BASH_CONFIG
        monkeypatch.setattr(shell_main.shutil, "which", lambda _name: GIT_BASH_PATH)
        run = AsyncMock(return_value=ProcessResult(0, "ok", ""))
        monkeypatch.setattr(shell_main, "run_process", run)
        command = 'echo "C:/Program Files/example.txt"'

        result = await shell_main.handle(
            PluginRequest(command="shell", args=command, event=mock_event), mock_context
        )

        assert "返回码: 0" in text_segments_text(result)
        run.assert_awaited_once()
        assert run.await_args.args[0] == [GIT_BASH_PATH, "--noprofile", "--norc", "-c", command]
        assert run.await_args.kwargs["timeout"] == 30

    async def test_handle_combines_streams_with_one_output_budget(
        self, monkeypatch, mock_context, mock_event
    ):
        monkeypatch.setattr(
            shell_main,
            "run_process",
            AsyncMock(return_value=ProcessResult(1, "o" * 6000, "e" * 6000)),
        )

        result = await shell_main.handle(
            PluginRequest(command="shell", args="echo ok", event=mock_event), mock_context
        )

        text = text_segments_text(result)
        assert "stdout" in text and "stderr" in text
        assert text.count("已省略中间内容") == 2
        assert len(text) <= shell_config.MAX_OUTPUT_LENGTH + 80

    async def test_handle_does_not_execute_malformed_quoted_command(
        self, monkeypatch, mock_context, mock_event
    ):
        run = AsyncMock()
        monkeypatch.setattr(shell_main, "run_process", run)

        result = await shell_main.handle(
            PluginRequest(command="shell", args='echo "unterminated', event=mock_event),
            mock_context,
        )

        assert "无法解析" in text_segments_text(result)
        run.assert_not_awaited()

    def test_shell_execution_requires_bot_admin(self):
        node = shipped_commands("shell", shell_main.handle)[0].catalog
        member = PluginPrincipal(kind="user", user_id=42, group_id=200)

        assert command_access(node, member) == "bot_admin"
        assert command_access(node, member, is_bot_admin=True) is None


class TestShellExecution:
    """进程树归属、输出预算和超时回收在 ``core.shared.process_tree``（见 tests/core/test_process_tree.py）；
    这里只验证 /shell 怎样把执行结局写成返回码和提示。"""

    def test_a_real_command_runs_end_to_end(self, mock_context, mock_event):
        mock_context.secrets["plugins"]["shell"]["disable_whitelist"] = True
        python = Path(sys.executable).as_posix()
        request = PluginRequest(
            command="shell", args=f'"{python}" -c "print(40 + 2)"', event=mock_event
        )

        async def exercise():
            text = text_segments_text(await shell_main.handle(request, mock_context))
            assert "返回码: 0" in text and "42" in text

        run_with_subprocess_loop(exercise)


SHELL_COMMAND_CANARY = "SHELL_TOKEN_CANARY"


async def test_shell_command_is_executed_but_only_fingerprinted_in_logs(
    monkeypatch, caplog, tmp_path
):
    command = (
        f'python -c "print(1)" --token={SHELL_COMMAND_CANARY} '
        r"C:\private\operator-script.py"
    )
    run = AsyncMock(return_value=ProcessResult(0, "ok", ""))
    monkeypatch.setattr(shell_main, "run_process", run)
    context = plugin_test_context(
        tmp_path,
        "shell",
        request_id = "req-shell",
        secrets    = {"plugins": {"shell": {"timeout": 17}}},
    )

    with caplog.at_level(logging.INFO):
        response = await shell_main.handle(
            PluginRequest(command="shell", args=command, event={"user_id": "PRIVATE_USER_ID"}),
            context,
        )

    logged = caplog.text
    events = logged_events(caplog, "command.run")
    argv   = run.await_args.args[0]
    assert argv[0] == "python"
    assert f"--token={SHELL_COMMAND_CANARY}" in argv
    assert run.await_args.kwargs["timeout"] == 17
    assert "ok" in text_segments_text(response)
    assert command not in logged
    assert SHELL_COMMAND_CANARY not in logged
    assert "operator-script.py" not in logged
    assert "PRIVATE_USER_ID" not in logged
    assert [event.fields["status"] for event in events] == ["started", "succeeded"]
    assert all(event.fields["command_chars"] == len(command) for event in events)
