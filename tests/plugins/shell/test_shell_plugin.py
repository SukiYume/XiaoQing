"""Shell 插件的配置、解析、执行与资源回收测试。"""

import logging
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from core.process_tree import ProcessResult
from core.public_errors import PUBLIC_ERROR_PREFIX
from core.router import command_access
from plugins.shell import config as shell_config
from plugins.shell import main as shell_main
from tests.helpers.assertions import logged_events, redacted_field, text_segments_text
from tests.helpers.asyncio_tools import run_with_subprocess_loop
from tests.helpers.command_catalog_test_support import shipped_commands
from tests.helpers.settings_snapshot import with_settings_reader

GIT_BASH_CONFIG = {
    "plugins": {
        "shell": {
            "terminal": {
                "backend"   : "git-bash",
                "executable": "C:/Program Files/Git/bin/bash.exe",
            }
        }
    }
}
GIT_BASH_PATH = r"C:\Program Files\Git\bin\bash.exe"


def _audit_statuses(caplog: pytest.LogCaptureFixture) -> list[str]:
    """/shell 写下的审计日志里的状态，按先后顺序。"""

    return [str(event.fields["status"]) for event in logged_events(caplog, "execute")]


@pytest.fixture
def mock_context():
    """模拟上下文"""
    context         = MagicMock()
    context.config  = {}
    context.secrets = {
        "plugins": {
            "shell": {
                "whitelist": ["ls", "pwd", "echo"],
                "timeout"  : 30,
            }
        }
    }
    return with_settings_reader(context)


@pytest.fixture
def mock_event():
    """模拟事件"""
    return {
        "user_id"     : 12345,
        "message_type": "group",
        "group_id"    : 67890,
    }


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
    def test_invalid_public_terminal_config_fails_closed(
        self, mock_context, terminal, error_fragment
    ):
        mock_context.config = {"plugins": {"shell": {"terminal": terminal}}}

        settings = shell_main._get_terminal_settings(mock_context)

        assert settings.error is not None
        assert error_fragment in settings.error

    def test_explicit_empty_replace_list_fails_closed(self, mock_context):
        mock_context.secrets["plugins"]["shell"] = {
            "whitelist"     : [],
            "whitelist_mode": "replace",
        }

        assert shell_main._get_whitelist(mock_context) == set()

    def test_extend_normalizes_entries_and_filters_shell_builtins(self, mock_context):
        mock_context.secrets["plugins"]["shell"] = {
            "whitelist"     : [" Custom-Tool ", "CD", None],
            "whitelist_mode": "extend",
        }

        whitelist = shell_main._get_whitelist(mock_context)
        assert "custom-tool" in whitelist
        assert "ls" in whitelist
        assert "cd" not in whitelist

    def test_only_boolean_true_disables_whitelist(self, mock_context):
        mock_context.secrets["plugins"]["shell"]["disable_whitelist"] = "false"
        assert shell_main._is_whitelist_disabled(mock_context) is False

        mock_context.secrets["plugins"]["shell"]["disable_whitelist"] = True
        assert shell_main._is_whitelist_disabled(mock_context) is True


class TestCommandValidation:
    """命令验证测试"""

    def test_validate_dangerous_pattern(self, mock_context):
        """测试危险模式被检测"""
        error = shell_main._validate_command("ls && rm file", mock_context)
        assert error is not None
        assert "危险" in error

    def test_dangerous_pattern_matching_is_case_insensitive(self, mock_context):
        error = shell_main._validate_command("MKFS /dev/example", mock_context)

        assert error is not None
        assert "危险" in error

    def test_validate_shell_builtin_rejected(self, mock_context):
        error = shell_main._validate_command("cd /tmp", mock_context)
        assert error is not None
        assert "内建" in error


class TestCommandSplit:
    """命令拆分测试"""

    def test_windows_exe_suffix_matches_extensionless_whitelist(self, monkeypatch, mock_context):
        monkeypatch.setattr(shell_main.sys, "platform", "win32")
        mock_context.secrets["plugins"]["shell"]["whitelist"] = ["python"]

        assert shell_main._validate_command("python.exe --version", mock_context) is None

    def test_split_path_with_spaces(self):
        """测试带空格路径仍作为单个参数"""
        result = shell_main._split_command('echo "C:/Users/user/Desktop/my file.py"')
        assert result[0] == "echo"
        assert "my file.py" in result[1]

    def test_windows_quoted_key_value_stays_one_argument(self, monkeypatch):
        monkeypatch.setattr(shell_main.sys, "platform", "win32")

        result = shell_main._split_command('echo output="C:/Program Files/x.txt"')

        assert result == ["echo", r"output=C:\Program Files\x.txt"]


class TestShellHandle:
    """Shell 主处理函数测试"""

    @pytest.mark.asyncio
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

    @pytest.mark.asyncio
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

    @pytest.mark.asyncio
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

    @pytest.mark.asyncio
    async def test_handle_combines_streams_with_one_output_budget(
        self,
        monkeypatch,
        mock_context,
        mock_event,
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

    @pytest.mark.asyncio
    async def test_handle_does_not_execute_malformed_quoted_command(
        self,
        monkeypatch,
        mock_context,
        mock_event,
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
    """进程树归属、输出预算和超时回收在 ``core.process_tree``（见 tests/core/test_process_tree.py）；
    这里只验证 /shell 怎样把执行结局写成返回码和提示。"""

    def test_a_real_command_runs_end_to_end(self):
        async def exercise():
            code, stdout, stderr = await shell_main._execute_command(
                [sys.executable, "-c", "print('ok')"], 30
            )
            assert (code, stdout.strip(), stderr) == (0, "ok", "")

        run_with_subprocess_loop(exercise)


SHELL_COMMAND_CANARY = "SHELL_TOKEN_CANARY"


@pytest.mark.asyncio
async def test_shell_command_is_executed_but_only_fingerprinted_in_logs(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    command = (
        f'python -c "print(1)" --token={SHELL_COMMAND_CANARY} '
        r"C:\private\operator-script.py"
    )
    run = AsyncMock(return_value=ProcessResult(0, "ok", ""))
    monkeypatch.setattr(shell_main, "run_process", run)
    context = with_settings_reader(
        SimpleNamespace(
            request_id = "req-shell",
            secrets    = {"plugins": {"shell": {"timeout": 17}}},
        )
    )

    with caplog.at_level(logging.INFO):
        response = await shell_main.handle(
            PluginRequest(command="shell", args=command, event={"user_id": "PRIVATE_USER_ID"}),
            context,
        )

    logged = caplog.text
    events = logged_events(caplog, "execute")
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
    assert all(event.fields["payload"] == redacted_field(command) for event in events)
