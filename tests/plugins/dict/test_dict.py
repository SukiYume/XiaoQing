"""dict 插件的解析、资源完整性和查询测试。"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.sdk.message import PluginRequest
from plugins.dict import main as dict_main
from tests.helpers import REPOSITORY_ROOT
from tests.helpers.assertions import logged_events, text_segments_text

ROOT       = REPOSITORY_ROOT
PLUGIN_DIR = ROOT / "plugins" / "dict"


@pytest.fixture
def context() -> SimpleNamespace:
    return SimpleNamespace(plugin_dir=PLUGIN_DIR, request_id="dict-test")


@pytest.fixture
def empty_context(temp_data_dir: Path) -> SimpleNamespace:
    """插件目录里没有词典资源：任何真正去读词典的命令都会得到资源错误。"""

    return SimpleNamespace(plugin_dir=temp_data_dir, request_id="dict-test")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("-e galaxy", "galaxy → 星系"),
        ("-e 星系", "星系 → galaxy"),
        ('-e "AB magnitude"', "AB magnitude → AB星等"),
    ],
)
async def test_real_assets_support_both_directions_and_current_terms(
    query: str, expected: str, context
):
    response = await dict_main.handle(PluginRequest(command="dict", args=query), context)
    rendered = text_segments_text(response)

    assert expected in rendered
    assert "共找到" in rendered


async def test_exact_miss_offers_ranked_fuzzy_suggestions_and_command(context):
    response = await dict_main.handle(
        PluginRequest(command="dict", args="fast radio --exact"), context
    )
    rendered = text_segments_text(response)

    assert rendered.startswith("❌ 没有完全匹配“fast radio”的词条（英译中）")
    assert "相近词条（模糊匹配共 1 条）" in rendered
    assert "1. fast radio burst → 缩写：FRB。快速射电暴" in rendered
    assert "查看全部：/dict 'fast radio'" in rendered


async def test_second_page_uses_global_numbering_and_bidirectional_navigation(context):
    response = await dict_main.handle(
        PluginRequest(command="dict", args="galaxy -p 2 -n 3"), context
    )
    rendered = text_segments_text(response)

    assert rendered.startswith("📖 “galaxy”｜英译中\n\n4. galaxy bar")
    assert "共找到 351 条结果｜第 2/117 页｜每页 3 条" in rendered
    assert "上一页：/dict galaxy --size 3 --page 1" in rendered
    assert "下一页：/dict galaxy --size 3 --page 3" in rendered
    assert rendered.count(" → ") == 3


@pytest.mark.parametrize("args", ["--size 2 -- -ray", '"black hole" --size 2', "星系 --size 2"])
async def test_navigation_command_can_be_sent_back_as_is(args: str, context):
    async def page(text: str) -> str:
        return text_segments_text(
            await dict_main.handle(PluginRequest(command="dict", args=text), context)
        )

    first = await page(args)
    (command,) = re.findall(r"下一页：/dict (.+)", first)
    second = await page(command)

    assert "｜第 2/" in second and "｜每页 2 条" in second
    assert first.splitlines()[0] == second.splitlines()[0]


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        ("--unknown galaxy", "未知选项"),
        ("-e --exact galaxy", "精确匹配选项不能重复"),
        ("-n 2 --num 3 galaxy", "每页条数选项不能重复"),
        ("--size 2 --page-size 3 galaxy", "每页条数选项不能重复"),
        ("-n", "每页条数选项缺少数值"),
        ("-n 0 galaxy", "1 到 100"),
        ("-n 101 galaxy", "1 到 100"),
        ("-n ２０ galaxy", "ASCII 整数"),
        ("-p 2 --page 3 galaxy", "页码选项不能重复"),
        ("-p", "页码选项缺少数值"),
        ("-p 0 galaxy", "ASCII 整数"),
        (f"-p {dict_main.MAX_PAGE + 1} galaxy", f"1 到 {dict_main.MAX_PAGE}"),
        ("-p ２ galaxy", "ASCII 整数"),
        ('"galaxy', "引号没有闭合"),
        ("help extra", "不接受额外参数"),
        ("galaxy\nstar", "控制字符"),
        ("a" * (dict_main.MAX_QUERY_CHARS + 1), "查询词不能超过"),
        ("a" * (dict_main.MAX_ARGUMENT_CHARS + 1), "命令参数不能超过"),
    ],
)
async def test_malformed_commands_fail_closed(
    args: str, expected: str, empty_context: SimpleNamespace
):
    # 非法命令必须在查词典之前被拒绝：若真的去查，回复会是词典资源缺失的错误而不是 expected。
    response = await dict_main.handle(PluginRequest(command="dict", args=args), empty_context)

    assert expected in text_segments_text(response)


async def test_logs_do_not_include_query_text(context, caplog):
    canary = "DICT-PRIVATE-CANARY-2d84f7"
    caplog.set_level(logging.INFO)

    await dict_main.handle(PluginRequest(command="dict", args=canary), context)

    assert canary not in caplog.text
    (query_log,) = logged_events(caplog, "dict.query")
    assert query_log.fields["query_length"] == len(canary)  # 只记查询的长度


def test_packaged_dictionaries_match_their_manifest():
    assets = PLUGIN_DIR / "assets"
    manifest = json.loads((assets / "manifest.json").read_text(encoding="utf-8"))
    for spec in manifest["files"].values():
        payload = (assets / spec["filename"]).read_bytes()
        assert len(payload) == spec["bytes"]
        assert hashlib.sha256(payload).hexdigest() == spec["sha256"]
        assert len(payload.splitlines()) == spec["entries"]


async def test_missing_resource_returns_installation_message(empty_context):
    response = await dict_main.handle(PluginRequest(command="dict", args="galaxy"), empty_context)

    assert "astrodict_ec.txt" in text_segments_text(response)
