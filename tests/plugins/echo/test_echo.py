import pytest

from core.message import PluginRequest
from core.plugin_base import segments
from plugins.echo.main import HELP_TEXT, handle


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "args", "user_id", "expected"),
    [
        ("echo", "第一行\n\t第二行", None, "第一行\n\t第二行"),
        ("echo", "", None, HELP_TEXT),
        ("hello", "", 12345, "你好，12345！👋"),
        ("hello", "", None, "你好，未知用户！👋"),
        ("hello", "extra", 12345, "用法：/hello"),
    ],
)
async def test_reply(command, args, user_id, expected):
    request = PluginRequest(command=command, args=args, event={"user_id": user_id})
    assert await handle(request, None) == segments(expected)
