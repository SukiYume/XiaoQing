"""dict 插件的解析、资源完整性和查询测试。"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.message import PluginRequest
from plugins.dict import main as dict_main
from tests.helpers.assertions import logged_events, text_segments_text
from tests.helpers.paths import REPOSITORY_ROOT

ROOT       = REPOSITORY_ROOT
PLUGIN_DIR = ROOT / "plugins" / "dict"


@pytest.fixture
def context() -> SimpleNamespace:
    return SimpleNamespace(plugin_dir=PLUGIN_DIR, request_id="dict-test")


@pytest.fixture
def empty_context(temp_data_dir: Path) -> SimpleNamespace:
    """插件目录里没有词典资源：任何真正去读词典的命令都会得到资源错误。"""

    return SimpleNamespace(plugin_dir=temp_data_dir, request_id="dict-test")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("-e galaxy", "galaxy → 星系"),
        ("-e 星系", "星系 → galaxy"),
        ('-e "AB magnitude"', "AB magnitude → AB星等"),
    ],
)
async def test_real_assets_support_both_directions_and_current_terms(
    query: str,
    expected: str,
    context: SimpleNamespace,
) -> None:
    response = await dict_main.handle(PluginRequest(command="dict", args=query, event={}), context)
    rendered = text_segments_text(response)

    assert expected in rendered
    assert "共找到" in rendered


@pytest.mark.asyncio
async def test_exact_miss_offers_ranked_fuzzy_suggestions_and_command(
    context: SimpleNamespace,
) -> None:
    response = await dict_main.handle(
        PluginRequest(command="dict", args="fast radio --exact", event={}), context
    )
    rendered = text_segments_text(response)

    assert rendered.startswith("❌ 没有完全匹配“fast radio”的词条（英译中）")
    assert "相近词条（模糊匹配共 1 条）" in rendered
    assert "1. fast radio burst → 缩写：FRB。快速射电暴" in rendered
    assert "查看全部：/dict 'fast radio'" in rendered


@pytest.mark.asyncio
async def test_second_page_uses_global_numbering_and_bidirectional_navigation(
    context: SimpleNamespace,
) -> None:
    response = await dict_main.handle(
        PluginRequest(command="dict", args="galaxy -p 2 -n 3", event={}), context
    )
    rendered = text_segments_text(response)

    assert rendered.startswith("📖 “galaxy”｜英译中\n\n4. galaxy bar")
    assert "共找到 351 条结果｜第 2/117 页｜每页 3 条" in rendered
    assert "上一页：/dict galaxy --size 3 --page 1" in rendered
    assert "下一页：/dict galaxy --size 3 --page 3" in rendered
    assert rendered.count(" → ") == 3


def test_generated_navigation_command_round_trips_option_like_quoted_query() -> None:
    command = dict_main._query_command(
        '-nova\'s "field"',
        exact_match = True,
        max_results = 20,
        page        = 2,
    )

    assert command == "/dict --exact --size 20 --page 2 -- '-nova'\"'\"'s \"field\"'"
    assert dict_main._parse_request(command.removeprefix("/dict ")) == dict_main.DictionaryRequest(
        "query",
        query       = '-nova\'s "field"',
        exact_match = True,
        max_results = 20,
        page        = 2,
    )


@pytest.mark.asyncio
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
    args: str,
    expected: str,
    empty_context: SimpleNamespace,
) -> None:
    # 非法命令必须在查词典之前被拒绝：若真的去查，回复会是词典资源缺失的错误而不是 expected。
    response = await dict_main.handle(
        PluginRequest(command="dict", args=args, event={}), empty_context
    )

    assert expected in text_segments_text(response)


@pytest.mark.asyncio
async def test_logs_do_not_include_query_text(
    context: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    canary = "DICT-PRIVATE-CANARY-2d84f7"
    caplog.set_level(logging.INFO)

    await dict_main.handle(PluginRequest(command="dict", args=canary, event={}), context)

    assert canary not in caplog.text
    (query_log,) = logged_events(caplog, "dict.query")
    assert query_log.fields["query_length"] == len(canary)  # 只记查询的长度


def _resource_for_payload(path: Path, payload: bytes, entries: int) -> dict_main.ResourceSpec:
    path.write_bytes(payload)
    return dict_main.ResourceSpec(
        path.name,
        hashlib.sha256(payload).hexdigest(),
        len(payload),
        entries,
    )


def test_dictionary_loader_rejects_missing_digest_and_count_mismatches(tmp_path: Path) -> None:
    missing      = tmp_path / "missing.txt"
    missing_spec = dict_main.ResourceSpec("missing.txt", "0" * 64, 1, 1)
    with pytest.raises(dict_main.DictionaryDataError, match="数据校验失败"):
        dict_main._load_dictionary(missing, missing_spec, (0, 0, 1))

    path        = tmp_path / "dictionary.txt"
    payload     = b"one\ttwo\n"
    valid_spec  = _resource_for_payload(path, payload, 1)
    info        = path.stat()
    fingerprint = (info.st_mtime_ns, info.st_ctime_ns, info.st_size)

    wrong_digest = dict_main.ResourceSpec(path.name, "0" * 64, len(payload), 1)
    with pytest.raises(dict_main.DictionaryDataError, match="数据校验失败"):
        dict_main._load_dictionary(path, wrong_digest, fingerprint)

    wrong_count = dict_main.ResourceSpec(
        path.name,
        valid_spec.sha256,
        len(payload),
        2,
    )
    with pytest.raises(dict_main.DictionaryDataError, match="数据校验失败"):
        dict_main._load_dictionary(path, wrong_count, fingerprint)


def test_resource_manifest_rejects_paths_and_unbounded_sizes() -> None:
    base = {
        "schema_version": 1,
        "files"         : {
            "english_to_chinese": {
                "filename": "../outside.txt",
                "sha256"  : "0" * 64,
                "bytes"   : 1,
                "entries" : 1,
            }
        },
    }
    with pytest.raises(dict_main.DictionaryDataError, match="资源清单无效"):
        dict_main._resource_spec(base, "english_to_chinese")

    base["files"]["english_to_chinese"]["filename"] = "dictionary.txt"
    base["files"]["english_to_chinese"]["bytes"]    = dict_main.MAX_DICTIONARY_BYTES + 1
    with pytest.raises(dict_main.DictionaryDataError, match="资源清单无效"):
        dict_main._resource_spec(base, "english_to_chinese")

    base["schema_version"]                       = True
    base["files"]["english_to_chinese"]["bytes"] = 1
    with pytest.raises(dict_main.DictionaryDataError, match="资源清单无效"):
        dict_main._resource_spec(base, "english_to_chinese")


@pytest.mark.asyncio
async def test_missing_resource_returns_installation_message(tmp_path: Path) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    manifest = {
        "schema_version": 1,
        "files"         : {
            "english_to_chinese": {
                "filename": "missing.txt",
                "sha256"  : "0" * 64,
                "bytes"   : 1,
                "entries" : 1,
            }
        },
    }
    (assets / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    response = await dict_main.handle(
        PluginRequest(command="dict", args="galaxy", event={}), SimpleNamespace(plugin_dir=tmp_path)
    )
    result = text_segments_text(response)

    assert result == ("天文学词典数据文件不存在: missing.txt；请重新安装包含 package data 的发行包")
