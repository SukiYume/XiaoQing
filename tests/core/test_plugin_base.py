"""
plugin_base 工具函数单元测试
"""

import asyncio
import base64
import json
import threading
from pathlib import Path

import pytest

from core.plugin_base import (
    bounded_external_text,
    build_action,
    config_bool,
    config_float,
    config_int,
    emoji,
    face,
    gather_bounded,
    has_control_characters,
    image,
    image_url,
    load_json,
    qr_image,
    resolve_bot_name,
    run_sync,
    segments,
    split_message_segments,
    text,
    write_json,
)


class TestMessageSegments:
    """消息段构建函数测试"""

    @pytest.mark.parametrize("content", ["Hello World", "你好世界 🌍"], ids=["ascii", "unicode"])
    def test_text_segment(self, content: str):
        """测试文本消息段（含中文和 emoji）"""
        seg = text(content)
        assert seg == {"type": "text", "data": {"text": content}}

    def test_image_segment(self):
        """测试本地图片消息段"""
        seg = image("/path/to/image.png")
        # 使用 Path 生成标准 file URI（相对路径会被 resolve 为绝对路径）
        expected_uri = Path("/path/to/image.png").resolve().as_uri()
        assert seg == {"type": "image", "data": {"file": expected_uri}}

    def test_emoji_segment(self):
        """测试表情图片消息段保留 emoji 元数据"""
        seg = emoji("/path/to/emoji.png", summary="无语")
        expected_uri = Path("/path/to/emoji.png").resolve().as_uri()
        assert seg == {
            "type": "emoji",
            "data": {
                "file"   : expected_uri,
                "summary": "无语",
            },
        }

    def test_image_url_segment(self):
        """测试网络图片消息段"""
        seg = image_url("https://example.com/image.png")
        assert seg == {"type": "image", "data": {"file": "https://example.com/image.png"}}

    def test_face_segment(self):
        """测试 QQ face 消息段"""
        seg = face(277)
        assert seg == {"type": "face", "data": {"id": "277"}}

    def test_default_rejects_c0_and_del_but_not_c1(self):
        assert has_control_characters("a\x00b") is True
        assert has_control_characters("a\x7fb") is True
        assert has_control_characters("a\x85b") is False

    def test_formatting_whitespace_can_be_allowed(self):
        assert has_control_characters("a\t\nb", allow_formatting_whitespace=True) is False
        assert has_control_characters("a\x08b", allow_formatting_whitespace=True) is True

    def test_c1_range_can_be_rejected(self):
        assert has_control_characters("a\x85b", include_c1=True) is True


class TestBoundedExternalText:
    def test_rejects_non_scalars_booleans_and_nonfinite_values(self):
        for value in ({"secret": "value"}, ["value"], True, float("inf")):
            assert (
                bounded_external_text(
                    value,
                    max_chars = 32,
                    max_bytes = 64,
                    default   = "fallback",
                )
                == "fallback"
            )

    def test_strips_ansi_controls_and_obeys_both_budgets(self):
        result = bounded_external_text(
            "\x1b[31mred\x1b[0m\x00" + "砖" * 20,
            max_chars = 10,
            max_bytes = 16,
            suffix    = "…",
            strip     = False,
        )

        assert "\x1b" not in result and "\x00" not in result
        assert result.endswith("…")
        assert len(result) <= 10
        assert len(result.encode("utf-8")) <= 16

    def test_byte_budget_defaults_to_four_bytes_per_character(self):
        assert bounded_external_text("砖" * 8, max_chars=8) == "砖" * 8
        assert bounded_external_text("x" * 20, max_chars=8) == "x" * 7 + "…"
        for max_bytes in (0, -1, True):
            with pytest.raises(ValueError, match="max_bytes"):
                bounded_external_text("x", max_chars=8, max_bytes=max_bytes)
        with pytest.raises(ValueError, match="max_chars"):
            bounded_external_text("x", max_chars=0)

    def test_replaces_unpaired_surrogates_before_measuring_utf8(self):
        assert bounded_external_text("a\ud800b", max_chars=8, max_bytes=8) == "a?b"

    def test_strict_fields_fall_back_instead_of_using_partial_values(self):
        assert (
            bounded_external_text(
                "x" * 20,
                max_chars = 5,
                max_bytes = 5,
                default   = "N/A",
                truncate  = False,
            )
            == "N/A"
        )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("Hello", [text("Hello")]),
        ("", [text("")]),
        (
            [text("Hello"), image_url("https://example.com/image.png")],
            [text("Hello"), image_url("https://example.com/image.png")],
        ),
        (None, []),
    ],
)
def test_segments(value, expected):
    assert segments(value) == expected


class TestAsyncTools:
    @pytest.mark.asyncio
    async def test_gather_bounded_preserves_order_and_limit(self):
        active = 0
        peak   = 0

        async def work(value: int) -> int:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0)
            active -= 1
            return value

        result = await gather_bounded((work(value) for value in range(5)), limit=2)

        assert result == [0, 1, 2, 3, 4]
        assert peak <= 2

    @pytest.mark.asyncio
    async def test_gather_bounded_rejects_invalid_limit(self):
        with pytest.raises(ValueError, match="positive"):
            await gather_bounded((), limit=0)

    @pytest.mark.asyncio
    async def test_run_sync_runs_callback_off_the_event_loop(self):
        loop_thread = threading.get_ident()

        def blocking(value: str, *, suffix: str) -> tuple[str, int]:
            return value + suffix, threading.get_ident()

        result, worker_thread = await run_sync(blocking, "value", suffix="!")

        assert result == "value!"
        assert worker_thread != loop_thread


class TestBuildAction:
    """build_action() 函数测试"""

    def test_build_group_message(self):
        """测试构建群消息；同时有 user_id 和 group_id 时优先群消息"""
        segs = [{"type": "text", "data": {"text": "Hello"}}]
        action = build_action(segs, user_id=12345, group_id=67890)

        assert action is not None
        assert action["action"] == "send_group_msg"
        assert action["params"]["group_id"] == 67890
        assert action["params"]["message"] == segs

    def test_build_private_message(self):
        """测试构建私聊消息"""
        segs = [{"type": "text", "data": {"text": "Hello"}}]
        action = build_action(segs, user_id=12345, group_id=None)

        assert action is not None
        assert action["action"] == "send_private_msg"
        assert action["params"]["user_id"] == 12345
        assert action["params"]["message"] == segs

    def test_build_action_uses_none_not_truthiness_to_select_target(self):
        """目标类型由 None 区分；构造层不应把整数 0 静默改成另一类消息。"""

        segs = [{"type": "text", "data": {"text": "Hello"}}]

        group_action = build_action(segs, user_id=12345, group_id=0)
        private_action = build_action(segs, user_id=0, group_id=None)

        assert group_action == {
            "action": "send_group_msg",
            "params": {"group_id": 0, "message": segs},
        }
        assert private_action == {
            "action": "send_private_msg",
            "params": {"user_id": 0, "message": segs},
        }

    def test_build_action_empty_segments(self):
        """测试空消息段返回 None"""
        action = build_action([], user_id=12345, group_id=None)
        assert action is None

    def test_build_action_no_target(self):
        """测试无目标返回 None"""
        segs = [{"type": "text", "data": {"text": "Hello"}}]
        action = build_action(segs, user_id=None, group_id=None)
        assert action is None


class TestJsonUtils:
    """JSON 工具函数测试"""

    def test_load_json_nonexistent(self, tmp_path: Path):
        """测试加载不存在的文件"""
        result = load_json(tmp_path / "nonexistent.json")
        assert result == {}

    def test_load_json_with_default(self, tmp_path: Path):
        """测试加载不存在的文件使用默认值"""
        result = load_json(tmp_path / "nonexistent.json", {"key": "value"})
        assert result == {"key": "value"}

    def test_write_and_load_json(self, tmp_path: Path):
        """测试写入和读取 JSON"""
        json_path = tmp_path / "test.json"
        data      = {"name": "测试", "count": 42, "items": [1, 2, 3]}

        write_json(json_path, data)
        loaded = load_json(json_path)

        assert loaded == data

    @pytest.mark.parametrize("payload", [b"{", b"\xff"])
    @pytest.mark.parametrize("with_backup", [False, True])
    def test_load_json_strict_error_and_recovery(
        self, tmp_path: Path, payload: bytes, with_backup: bool
    ) -> None:
        path = tmp_path / "state.json"
        path.write_bytes(payload)
        recovered = {"version": 1}
        if with_backup:
            path.with_suffix(".json.bak").write_text(json.dumps(recovered), encoding="utf-8")

        with pytest.raises((json.JSONDecodeError, UnicodeDecodeError)):
            load_json(path, raise_on_error=True)
        assert path.read_bytes() == payload

        fallback = {"missing": True}
        assert load_json(path, fallback) == (recovered if with_backup else fallback)
        if with_backup:
            assert json.loads(path.read_text(encoding="utf-8")) == recovered
        else:
            assert path.read_bytes() == payload


class TestSplitMessageSegments:
    """split_message_segments() 函数测试"""

    def test_short_message_no_split(self):
        """短消息不拆分"""
        segs   = segments("Hello World")
        result = split_message_segments(segs)
        assert len(result) == 1
        assert result[0] == segs

    def test_empty_segments(self):
        """空消息段不拆分"""
        result = split_message_segments([])
        assert len(result) == 1

    @pytest.mark.parametrize("max_length", [0, -1, True, 1.5])
    def test_invalid_max_length_is_rejected(self, max_length):
        with pytest.raises(ValueError, match="positive integer"):
            split_message_segments(segments("test"), max_length=max_length)

    def test_split_preserves_text_metadata_without_mutating_input(self):
        segment = {
            "type"  : "text",
            "data"  : {"text": "abcdef", "style": "emphasis"},
            "source": "plugin",
        }

        result = split_message_segments([segment], max_length=3)

        assert result == [
            [
                {
                    "type"  : "text",
                    "data"  : {"text": "abc", "style": "emphasis"},
                    "source": "plugin",
                }
            ],
            [
                {
                    "type"  : "text",
                    "data"  : {"text": "def", "style": "emphasis"},
                    "source": "plugin",
                }
            ],
        ]
        assert segment == {
            "type"  : "text",
            "data"  : {"text": "abcdef", "style": "emphasis"},
            "source": "plugin",
        }

    def test_mixed_content_splits_text_without_duplicating_media(self):
        """混合消息也限制文本长度，同时保持非文本段的原始顺序和唯一性。"""
        segs = [
            {"type": "text", "data": {"text": "A" * 5000}},
            {"type": "image", "data": {"file": "test.png"}},
        ]
        result = split_message_segments(segs, max_length=300)
        assert len(result) > 1
        assert all(
            sum(len(seg["data"]["text"]) for seg in chunk if seg.get("type") == "text") <= 300
            for chunk in result
        )
        flattened = [seg for chunk in result for seg in chunk]
        assert (
            "".join(seg["data"]["text"] for seg in flattened if seg.get("type") == "text")
            == "A" * 5000
        )
        assert [seg for seg in flattened if seg.get("type") == "image"] == [segs[1]]


@pytest.mark.parametrize(
    ("content", "limit"),
    [
        ("A" * 1000, 300),
        ("a\nb", 1),
        ("a" * 10 + "\nb", 10),
        ("a" * 3000 + "\nb", 3000),
        ("\n".join(f"文件{i}.txt" for i in range(50)), 100),
    ],
)
def test_split_keeps_each_chunk_within_budget_and_preserves_all_text(content, limit):
    chunks = split_message_segments(segments(content), max_length=limit)
    parts = ["".join(segment["data"]["text"] for segment in chunk) for chunk in chunks]
    assert max(map(len, parts)) <= limit
    assert "".join(parts) == content


def test_qr_image_returns_inline_png_segment() -> None:
    segment = qr_image("https://example.invalid/login?key=abc")

    assert segment["type"] == "image"
    file = segment["data"]["file"]
    assert file.startswith("base64://")
    assert base64.b64decode(file.removeprefix("base64://")).startswith(b"\x89PNG\r\n\x1a\n")


def test_config_bool_accepts_only_booleans() -> None:
    assert config_bool(False, True) is False
    assert config_bool(1, True) is True
    assert config_bool("false", True) is True
    assert config_bool(None, False) is False


def test_config_int_clamps_and_rejects_non_integers() -> None:
    assert config_int(5, 1, minimum=2, maximum=9) == 5
    assert config_int(1, 4, minimum=2, maximum=9) == 2
    assert config_int(99, 4, minimum=2, maximum=9) == 9
    assert config_int(True, 4, minimum=2, maximum=9) == 4
    assert config_int(3.0, 4, minimum=2, maximum=9) == 4
    assert config_int("3", 4, minimum=2, maximum=9) == 4


def test_config_float_clamps_and_rejects_non_finite_values() -> None:
    assert config_float(0.5, 1.0, minimum=0.0, maximum=2.0) == 0.5
    assert config_float(3, 1.0, minimum=0.0, maximum=2.0) == 2.0
    assert config_float(-1, 1.0, minimum=0.0, maximum=2.0) == 0.0
    assert config_float(float("nan"), 1.0, minimum=0.0, maximum=2.0) == 1.0
    assert config_float(float("inf"), 1.0, minimum=0.0, maximum=2.0) == 1.0
    assert config_float(True, 1.0, minimum=0.0, maximum=2.0) == 1.0
    assert config_float("0.5", 1.0, minimum=0.0, maximum=2.0) == 1.0


@pytest.mark.parametrize(
    ("value", "expected"),
    [("阿青", "阿青"), ("  阿青  ", "阿青"), ("", "小青"), ("  ", "小青"), (None, "小青")],
)
def test_resolve_bot_name_strips_and_falls_back_to_default(value, expected) -> None:
    assert resolve_bot_name(value) == expected
