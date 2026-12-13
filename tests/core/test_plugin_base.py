"""
plugin_base 工具函数单元测试
"""

import asyncio
import base64
import threading

import pytest

from core.sdk.plugin_base import (
    build_action,
    config_bool,
    config_float,
    config_int,
    gather_bounded,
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

    async def test_gather_bounded_rejects_invalid_limit(self):
        with pytest.raises(ValueError, match="positive"):
            await gather_bounded((), limit=0)

    async def test_run_sync_runs_callback_off_the_event_loop(self):
        loop_thread = threading.get_ident()

        def blocking(value: str, *, suffix: str) -> tuple[str, int]:
            return value + suffix, threading.get_ident()

        result, worker_thread = await run_sync(blocking, "value", suffix="!")

        assert result == "value!"
        assert worker_thread != loop_thread


class TestBuildAction:
    """build_action() 函数测试"""

    def test_build_action_uses_none_not_truthiness_to_select_target(self):
        """目标类型由 None 区分；构造层不应把整数 0 静默改成另一类消息。"""

        segs = [{"type": "text", "data": {"text": "Hello"}}]

        group_action = build_action(segs, user_id=12345, group_id=0, channel_id="test")
        private_action = build_action(segs, user_id=0, group_id=None, channel_id="test")
        assert (group_action.target.kind, group_action.target.target_id) == ("group", "0")
        assert (private_action.target.kind, private_action.target.target_id) == ("private", "0")

    def test_build_action_no_target(self):
        segs = [{"type": "text", "data": {"text": "Hello"}}]
        action = build_action(segs, user_id=None, group_id=None)
        assert action is None


class TestJsonUtils:
    """JSON 工具函数测试"""

    def test_load_json_with_default(self, tmp_path):
        result = load_json(tmp_path / "nonexistent.json", {"key": "value"})
        assert result == {"key": "value"}

    def test_write_and_load_json(self, tmp_path):
        json_path = tmp_path / "test.json"
        data      = {"name": "测试", "count": 42, "items": [1, 2, 3]}

        write_json(json_path, data)
        loaded = load_json(json_path, {})

        assert loaded == data

    @pytest.mark.parametrize("payload", [b"{", b"\xff"])
    def test_load_json_raises_on_damaged_file(self, tmp_path, payload: bytes):
        path = tmp_path / "state.json"
        path.write_bytes(payload)

        with pytest.raises(ValueError):
            load_json(path, {})
        assert path.read_bytes() == payload


class TestSplitMessageSegments:
    """split_message_segments() 函数测试"""

    @pytest.mark.parametrize("max_length", [0, -1])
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
            [{"type": "text", "data": {"text": "abc", "style": "emphasis"}, "source": "plugin"}],
            [{"type": "text", "data": {"text": "def", "style": "emphasis"}, "source": "plugin"}],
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


def test_qr_image_returns_inline_png_segment():
    segment = qr_image("https://example.invalid/login?key=abc")

    assert segment["type"] == "image"
    file = segment["data"]["file"]
    assert file.startswith("base64://")
    assert base64.b64decode(file.removeprefix("base64://")).startswith(b"\x89PNG\r\n\x1a\n")


def test_config_bool_accepts_only_booleans():
    assert config_bool(False, True) is False
    assert config_bool(1, True) is True
    assert config_bool("false", True) is True
    assert config_bool(None, False) is False


def test_config_int_clamps_and_rejects_non_integers():
    assert config_int(5, 1, minimum=2, maximum=9) == 5
    assert config_int(1, 4, minimum=2, maximum=9) == 2
    assert config_int(99, 4, minimum=2, maximum=9) == 9
    assert config_int(True, 4, minimum=2, maximum=9) == 4
    assert config_int(3.0, 4, minimum=2, maximum=9) == 4
    assert config_int("3", 4, minimum=2, maximum=9) == 4


def test_config_float_clamps_and_rejects_non_finite_values():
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
def test_resolve_bot_name_strips_and_falls_back_to_default(value, expected):
    assert resolve_bot_name(value) == expected
