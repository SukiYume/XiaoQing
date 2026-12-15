"""从公开命令检查有放回抽样、去重、参数诊断和输出隐私。"""

import logging
from types import SimpleNamespace

import pytest

from core.sdk.message import PluginRequest
from plugins.choice import main as choice
from tests.helpers.assertions import text_segments_text
from tests.helpers.plugin_manager_test_support import shipped_commands


async def choose(args):
    context = SimpleNamespace(
        request_id          = "choice-test",
        secrets             = {},
        get_command_catalog = lambda: tuple(
            spec.catalog for spec in shipped_commands("choice", choice.handle)
        ),
    )
    return text_segments_text(
        await choice.handle(PluginRequest(command="choice", args=args), context)
    )


async def test_quoted_choices_and_repetition(caplog):
    caplog.set_level(logging.INFO)
    text = await choose('午饭 "素 菜" "素 菜" 火锅 -u -n 2')
    assert "素 菜" in text and "火锅" in text
    assert "已从 2 个选项中选择 2 个" in text
    multiple = await choose("午饭 A B -n 5")
    assert "已从 2 个选项中选择 5 个" in multiple
    assert "午饭" not in caplog.text and "火锅" not in caplog.text


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("", "随机选择助手"),
        ("问题 A", "至少需要"),
        ("问题 A A -n 2 -u", "不同选项数量"),
        ("问题 A B -n nope", "ASCII"),
        ("问题 A B --bad", "不支持"),
    ],
)
async def test_command_feedback(args, expected):
    assert expected in await choose(args)
