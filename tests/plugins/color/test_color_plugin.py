"""
Color 插件单元测试
"""

import asyncio
import json
import logging
import os
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from core.atomic_store import FileCacheLimits, keyed_path_lock
from core.interfaces import PluginPrincipal
from core.message import PluginRequest
from core.router import build_command_catalog_node, command_access, resolve_catalog_invocation
from plugins.color import convert as color_convert
from plugins.color import data_manager as color_data
from plugins.color import image_gen as color_image_gen
from plugins.color import main as color_main
from plugins.color import query as color_query
from plugins.color import stellar as color_stellar
from tests.helpers.assertions import logged_events, text_segments_text
from tests.helpers.paths import REPOSITORY_ROOT

ROOT = REPOSITORY_ROOT
# 和生产一样从 plugin.json 发布的命令目录；插件按它判断写入是不是走了 add、delete 节点。
COLOR_ROOT = build_command_catalog_node(
    "color",
    json.loads((ROOT / "plugins" / "color" / "plugin.json").read_text(encoding="utf-8"))[
        "commands"
    ][0],
    root=True,
)


class TestColorQuery:
    """颜色查询测试"""

    @pytest.fixture
    def sample_colors(self):
        """示例颜色数据"""
        return [
            {"name": "胭脂", "RGB": [213, 69, 71], "CMYK": [15, 85, 75, 0], "hex": "#D54547"},
            {"name": "朱砂", "RGB": [255, 89, 86], "CMYK": [0, 75, 70, 0], "hex": "#FF5956"},
            {"name": "海棠红", "RGB": [231, 113, 86], "CMYK": [8, 65, 75, 0], "hex": "#E77156"},
        ]

    def test_keyword_search_supports_pinyin_and_relevance_order(self):
        colors = [
            {
                "name"  : "中灰",
                "pinyin": "zhonghui",
                "RGB"   : [1, 1, 1],
                "CMYK"  : [0, 0, 0, 99],
                "hex"   : "#010101",
            },
            {
                "name"  : "红汞红",
                "pinyin": "honggonghong",
                "RGB"   : [2, 2, 2],
                "CMYK"  : [0, 0, 0, 98],
                "hex"   : "#020202",
            },
        ]

        assert [color["name"] for color in color_query.find_by_keyword(colors, "hong")] == [
            "红汞红",
            "中灰",
        ]

    def test_nearest_rgb_uses_perceptual_distance_and_stable_ties(self):
        # 第二项的 RGB 距离更大，CIE76 距离更小；同值副本验证稳定顺序。
        colors = [
            {"name": "green_shift", "RGB": [128, 110, 128]},
            {"name": "red_shift", "RGB": [148, 128, 128]},
            {"name": "same_red", "RGB": [148, 128, 128]},
        ]
        match = color_query.find_nearest_by_rgb(colors, [128, 128, 128])
        assert match is not None
        assert match[0]["name"] == "red_shift"
        assert match[1] == pytest.approx(8.3281490011)


class TestColorDataManager:
    """颜色数据管理器测试"""

    def test_bundled_palette_is_complete_and_rgb_hex_consistent(self, tmp_path):
        context = SimpleNamespace(
            plugin_dir       = ROOT / "plugins" / "color",
            data_dir         = tmp_path,
            current_group_id = 1001,
            current_user_id  = 42,
        )

        colors = color_data.load_colors(context)

        assert len(colors) == 526
        assert len({color["name"] for color in colors}) == 526
        assert all(color_convert.hex_to_rgb(color["hex"]) == color["RGB"] for color in colors)

    def test_custom_scope_fails_closed_without_authenticated_identity(self, tmp_path):
        context = SimpleNamespace(
            data_dir         = tmp_path,
            current_group_id = None,
            current_user_id  = None,
        )

        with pytest.raises(ValueError, match="requires a group or user scope"):
            color_data.load_custom_colors(context)

    def test_custom_colors_are_isolated_between_groups_and_private_chats(self, tmp_path):
        scopes = [
            SimpleNamespace(data_dir=tmp_path, current_group_id=group_id, current_user_id=42)
            for group_id in (101, 202, None)
        ]
        names = ("群一色", "群二色", "私聊色")
        for context, name in zip(scopes, names, strict=True):
            color = {
                "name"  : name,
                "pinyin": "",
                "RGB"   : [1, 2, 3],
                "hex"   : "#010203",
                "CMYK"  : [67, 33, 0, 99],
            }
            color_data.mutate_custom_colors(
                context, lambda colors, record=color: colors.append(record)
            )
        for context, name in zip(scopes, names, strict=True):
            assert [color["name"] for color in color_data.load_custom_colors(context)] == [name]

    def test_mutation_rejects_invalid_record_without_overwriting_file(self, tmp_path):
        context = SimpleNamespace(
            data_dir         = tmp_path,
            current_group_id = 1001,
            current_user_id  = 42,
        )
        custom_file = color_data._custom_file(context)
        custom_file.parent.mkdir(parents=True, exist_ok=True)
        original = [
            {
                "name"  : "合法色",
                "pinyin": "",
                "RGB"   : [1, 2, 3],
                "hex"   : "#010203",
                "CMYK"  : [67, 33, 0, 99],
            }
        ]
        custom_file.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(ValueError, match="RGB and HEX disagree"):
            color_data.mutate_custom_colors(
                context,
                lambda colors: colors.append(
                    {
                        "name"  : "坏色",
                        "pinyin": "",
                        "RGB"   : [1, 2, 3],
                        "hex"   : "#ffffff",
                        "CMYK"  : [0, 0, 0, 0],
                    }
                ),
            )

        assert json.loads(custom_file.read_text(encoding="utf-8")) == original


class TestColorHandle:
    @pytest.mark.asyncio
    async def test_search_exposes_machine_pagination_separately_from_ui_hints(self, tmp_path):
        context = self._context(tmp_path)
        first   = await color_main.handle(
            PluginRequest(command="color", args="search 红", event={}), context
        )
        assert first.command_outcome.next_command == "/color search 红 --page 2"
        assert "查看详情" in text_segments_text(first)
        assert "查看详情" not in first.command_outcome.result_text
        last = await color_main.handle(
            PluginRequest(command="color", args="search 红 --page 7", event={}), context
        )
        assert last.command_outcome.state == "completed" and last.command_outcome.next_command == ""
        assert "第 7/7 页" in last.command_outcome.result_text
        empty = await color_main.handle(
            PluginRequest(command="color", args="search 绝不匹配的颜色", event={}), context
        )
        assert (
            empty.command_outcome.state == "completed" and empty.command_outcome.next_command == ""
        )
        assert "没有结果" in empty.command_outcome.result_text

    @staticmethod
    def _context(tmp_path):
        return SimpleNamespace(
            plugin_dir          = ROOT / "plugins" / "color",
            data_dir            = tmp_path,
            current_group_id    = 1001,
            current_user_id     = 42,
            get_command_catalog = lambda: (COLOR_ROOT,),
        )

    @pytest.mark.asyncio
    async def test_rgb_space_form_and_picture_modifier_are_honored(self, tmp_path):
        context = self._context(tmp_path)

        plain = await color_main.handle(
            PluginRequest(command="color", args="-r 1 2 3", event={}), context
        )
        pictured = await color_main.handle(
            PluginRequest(command="color", args="-r 1 2 3 -p", event={}), context
        )

        assert "输入：RGB 1, 2, 3" in text_segments_text(plain)
        assert "最接近的收录色" in text_segments_text(pictured)
        assert [segment["type"] for segment in plain].count("image") == 0
        assert [segment["type"] for segment in pictured].count("image") == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "args",
        [
            "--unknown value",
            "-n 胭脂 --name 天青",
            "-n 胭脂 -r 1 2 3",
            "-n",
            "-p",
            "search",
            "list 0",
            "search 红 --page zero",
            '"乳白',
            "-n 胭脂 --picture=yes",
            "-r １２ 2 3",
        ],
    )
    async def test_ambiguous_or_malformed_commands_are_rejected(self, tmp_path, args):
        result = await color_main.handle(
            PluginRequest(command="color", args=args, event={}), self._context(tmp_path)
        )
        assert text_segments_text(result).startswith("❌")

    @pytest.mark.asyncio
    async def test_query_text_is_not_logged(self, tmp_path, caplog):
        canary = "private-color-canary"
        with caplog.at_level(logging.DEBUG, "plugins.color"):
            result = await color_main.handle(
                PluginRequest(command="color", args=f"-n {canary}", event={"user_id": 42}),
                self._context(tmp_path),
            )

        assert canary in text_segments_text(result)
        assert logged_events(caplog, "name.query")
        assert canary not in caplog.text

    @pytest.mark.asyncio
    async def test_builtin_name_cannot_be_shadowed_by_custom_color(self, tmp_path):
        context = self._context(tmp_path)

        result = await color_main.handle(
            PluginRequest(command="color", args="-w 乳白 1 2 3", event={"user_id": 42}), context
        )

        assert "已经定义" in text_segments_text(result)
        assert not color_data._custom_file(context).exists()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("args", "expected"),
        [
            ("-n 乳白", "#f9f4dc"),
            ("-x F9F4DC", "名称：乳白"),
            ("-c 4 5 18 0", "名称：乳白"),
            ("-a 乳", "乳白"),
            ("乳白", "名称：乳白"),
            ("rubai", "名称：乳白"),
            ("#f9f4dc", "名称：乳白"),
            ("249 244 220", "名称：乳白"),
            ("name 乳白", "名称：乳白"),
            ("hex f9f4dc", "名称：乳白"),
        ],
    )
    async def test_supported_color_queries(self, tmp_path, args, expected):
        result = await color_main.handle(
            PluginRequest(command="color", args=args, event={"user_id": 42}),
            self._context(tmp_path),
        )
        assert expected in text_segments_text(result)

    @pytest.mark.asyncio
    async def test_name_and_pinyin_search_are_paginated_with_replayable_commands(self, tmp_path):
        context = self._context(tmp_path)

        names = text_segments_text(
            await color_main.handle(
                PluginRequest(command="color", args="search 红", event={}), context
            )
        )
        pinyin = text_segments_text(
            await color_main.handle(
                PluginRequest(command="color", args="search hong --page 2", event={}), context
            )
        )

        assert "第 1/7 页｜共 124 种" in names
        assert "下一页：/color search 红 --page 2" in names
        assert "第 2/7 页｜共 127 种" in pinyin
        assert "上一页：/color search hong --page 1" in pinyin

    @pytest.mark.asyncio
    async def test_non_exact_values_return_a_labeled_nearest_palette_color(self, tmp_path):
        context = self._context(tmp_path)

        by_hex = text_segments_text(
            await color_main.handle(
                PluginRequest(command="color", args="#f9f4dd", event={}), context
            )
        )
        by_cmyk = text_segments_text(
            await color_main.handle(
                PluginRequest(command="color", args="4 5 18 1", event={}), context
            )
        )

        assert "最接近的收录色（近似匹配）" in by_hex
        assert "输入：HEX #f9f4dd" in by_hex
        assert "名称：乳白" in by_hex
        assert "输入：CMYK 4, 5, 18, 1" in by_cmyk
        assert "CIE76 色差" in by_cmyk

    @pytest.mark.asyncio
    async def test_custom_color_can_be_added_queried_and_deleted(self, tmp_path):
        context = self._context(tmp_path)

        added = await color_main.handle(
            PluginRequest(command="color", args="-w 审核红 #010203", event={"user_id": 42}), context
        )
        queried = await color_main.handle(
            PluginRequest(command="color", args="-n 审核红", event={"user_id": 99}), context
        )
        deleted = await color_main.handle(
            PluginRequest(command="color", args="-d 审核红", event={"user_id": 42}), context
        )

        assert "添加成功" in text_segments_text(added)
        assert "#010203" in text_segments_text(queried)
        assert "已删除" in text_segments_text(deleted)
        assert color_data.load_custom_colors(context) == []

    @pytest.mark.asyncio
    async def test_custom_palette_io_runs_off_event_loop(self, monkeypatch, tmp_path):
        context                    = self._context(tmp_path)
        custom_file                = color_data._custom_file(context)
        event_loop_thread          = threading.get_ident()
        replace_threads: list[int] = []
        real_replace               = os.replace

        def tracked_replace(source, destination, *args, **kwargs):
            if Path(destination) == custom_file:
                replace_threads.append(threading.get_ident())
            return real_replace(source, destination, *args, **kwargs)

        monkeypatch.setattr(os, "replace", tracked_replace)

        # 读取：测试线程（即事件循环线程）持有自定义色库的进程内锁。锁是可重入的，
        # 只有当读取真的跑在别的线程上，查询命令才会被它挡住。
        with keyed_path_lock(custom_file):
            query = asyncio.create_task(
                color_main.handle(
                    PluginRequest(command="color", args="-n 乳白", event={"user_id": 42}), context
                )
            )
            await asyncio.sleep(0.1)
            assert not query.done()

        assert "名称：乳白" in text_segments_text(await asyncio.wait_for(query, timeout=10))

        # 写入：落盘的 os.replace 发生在工作线程里。
        result = await color_main.handle(
            PluginRequest(command="color", args="-w 线程色 #010203", event={"user_id": 42}), context
        )

        assert "添加成功" in text_segments_text(result)
        assert [color["name"] for color in color_data.load_custom_colors(context)] == ["线程色"]
        assert replace_threads
        assert all(thread_id != event_loop_thread for thread_id in replace_threads)


class TestStellarColorData:
    def test_standard_library_parser_validates_real_table(self, tmp_path):
        context = SimpleNamespace(
            plugin_dir = ROOT / "plugins" / "color",
            data_dir   = tmp_path,
        )

        rows = color_stellar.load_stellar_colors(context)

        assert len(rows) == 105
        assert len({row.spectral_type for row in rows}) == 74
        assert rows[0].spectral_type == "M9.5V"
        assert rows[-1].spectral_type == "O1V"

    def test_stellar_parser_rejects_bad_schema(self, tmp_path):
        plugin_dir = tmp_path / "plugin"
        plugin_dir.mkdir()
        (plugin_dir / "stellar_colors.txt").write_text(
            "SpT Teff log(g) RGB Hex\nM6V nope 5.0 1,0,0 #ffffff\n",
            encoding="utf-8",
        )
        context = SimpleNamespace(plugin_dir=plugin_dir)

        with pytest.raises(ValueError, match="numeric value"):
            color_stellar.load_stellar_colors(context)


class TestColorImageGeneration:
    @pytest.mark.skipif(
        not color_image_gen.MATPLOTLIB_AVAILABLE,
        reason="matplotlib/numpy are unavailable",
    )
    @pytest.mark.asyncio
    async def test_real_renderer_produces_decodable_png(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            color_image_gen,
            "IMAGE_CACHE_LIMITS",
            FileCacheLimits(max_entries=2, max_bytes=2_000_000, ttl_seconds=60),
        )
        context = _color_context(tmp_path)
        first   = await color_image_gen.generate_color_image("red", [255, 0, 0], tmp_path, context)
        assert first
        with Image.open(first) as image:
            image.load()
            assert image.format == "PNG" and image.width > 0 and image.height > 0
        await color_image_gen.generate_color_image("blue", [0, 0, 255], tmp_path, context)
        assert (
            await color_image_gen.generate_color_image("red", [255, 0, 0], tmp_path, context)
            == first
        )
        await color_image_gen.generate_color_image("green", [0, 255, 0], tmp_path, context)
        assert Path(first).is_file() and len(list(tmp_path.glob("*.png"))) == 2


def _color_context(tmp_path: Path) -> SimpleNamespace:
    return SimpleNamespace(
        current_group_id    = 1001,
        current_user_id     = 42,
        data_dir            = tmp_path / "color-data",
        plugin_dir          = ROOT / "plugins" / "color",
        get_command_catalog = lambda: (COLOR_ROOT,),
    )


def test_color_write_aliases_require_administrator_access():
    member = PluginPrincipal(kind="user", user_id=42, group_id=1001)
    for alias in (
        "add",
        "write",
        "添加",
        "新增",
        "-w",
        "--write",
        "delete",
        "del",
        "remove",
        "删除",
        "-d",
        "--delete",
    ):
        action = resolve_catalog_invocation(COLOR_ROOT, alias).node
        assert command_access(action, member) == "bot_admin", alias
        assert command_access(action, member, is_bot_admin=True) is None


def test_color_custom_store_rejects_oversized_manual_scope_file(tmp_path):
    context     = _color_context(tmp_path)
    custom_file = color_data._custom_file(context)
    custom_file.parent.mkdir(parents=True)
    original = [{"name": str(index)} for index in range(201)]
    custom_file.write_text(json.dumps(original), encoding="utf-8")
    with pytest.raises(ValueError, match="count exceeds"):
        color_data.mutate_custom_colors(context, lambda colors: colors.clear())
    assert json.loads(custom_file.read_text(encoding="utf-8")) == original
