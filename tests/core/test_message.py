"""
消息处理工具单元测试
"""

import pytest

from core.sdk.message import (
    configured_command_prefixes,
    extract_text,
    has_at_mention,
    is_clean_text_url_only,
    iter_message_segments,
    parse_text_command_context,
    scan_message,
)


def test_extract_text_keeps_only_text_segments():
    assert (
        extract_text(
            [
                {"type": "text", "data": {"text": "看图"}},
                {"type": "image", "data": {"file": "图.png"}},
            ]
        )
        == "看图"
    )


class TestMessageScan:
    def test_scan_message_collects_text_media_and_at(self):
        result = scan_message(
            [
                {"type": "mention", "data": {"user_id": "12345"}},
                {"type": "text", "data": {"text": "你好"}},
                {"type": "sticker", "data": {"id": "14"}},
            ],
            self_id="12345",
        )
        assert result.text == "你好"
        assert result.has_media is True
        assert result.is_at_me is True

    def test_iter_message_segments_filters_invalid_items(self):
        message = [
            {"type": "text", "data": {"text": "hi"}},
            None,
            "bad",
            {"type": "sticker", "data": {}},
        ]
        assert iter_message_segments(message) == (
            {"type": "text", "data": {"text": "hi"}},
            {"type": "sticker", "data": {}},
        )

    def test_has_at_mention_checks_standard_segments(self):
        event = {
            "self_id"    : "12345",
            "raw_message": "[CQ:at,qq=12345]",
            "message"    : [{"type": "mention", "data": {"user_id": "12345"}}],
        }
        assert has_at_mention(event, self_id="12345") is True


class TestParseTextCommandContext:
    @pytest.mark.parametrize(
        ("text", "clean", "named", "command", "name_only", "url_only"),
        [
            ("小青，/echo hi", "echo hi", True, False, False, False),
            ("/help", "help", False, True, False, False),
            ("你好啊小青", "你好啊小青", True, False, False, False),
            ("在吗", "在吗", False, False, False, False),
            ("小青", "", True, False, True, False),
            ("小青 https://example.com", "https://example.com", True, False, False, True),
            ("https://example.com", "https://example.com", False, False, False, True),
            ("看看 https://example.com", "看看 https://example.com", False, False, False, False),
        ],
    )
    def test_text_routing_signals(self, text, clean, named, command, name_only, url_only):
        result = parse_text_command_context(
            text, {"message": text}, bot_name="小青", prefixes=("/",)
        )
        assert result.clean_text == clean
        assert result.has_bot_name == named
        assert result.has_command_prefix == command
        assert result.has_prefix == (command or named)
        assert result.is_only_bot_name == name_only
        assert result.is_url_only == url_only
        assert not result.is_at_me

    def test_mentions_are_separate_from_command_text(self):
        event = {
            "self_id": "12345",
            "message": [
                {"type": "text", "data": {"text": "帮我看看 "}},
                {"type": "mention", "data": {"user_id": "12345"}},
                {"type": "text", "data": {"text": "这个"}},
            ],
            "raw_message": "帮我看看 [CQ:at,qq=12345] 这个",
        }
        result = parse_text_command_context(
            "帮我看看 这个", event, bot_name="", prefixes=("/",), self_id="12345"
        )

        assert result.is_at_me is True
        assert "[CQ:at" not in result.clean_text
        assert result.clean_text == "帮我看看 这个"


def test_configured_command_prefixes_default_to_slash():
    assert configured_command_prefixes({}) == ("/",)
    assert configured_command_prefixes({"command_prefixes": ("#", "!")}) == ("#", "!")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param("https://example.com", True, id="bare_https_url"),
        pytest.param("http://example.com/path?q=1", True, id="http_url_with_query"),
        pytest.param("  https://example.com  ", True, id="surrounding_whitespace"),
        pytest.param("看看 https://example.com", False, id="text_before_url"),
        pytest.param("https://example.com 看看", False, id="text_after_url"),
        pytest.param("https://a.com https://b.com", False, id="multiple_urls"),
        pytest.param("", False, id="empty"),
        pytest.param("ftp://example.com", False, id="non_http_scheme"),
        pytest.param("你好", False, id="plain_text"),
    ],
)
def test_is_clean_text_url_only(text: str, expected: bool):
    assert is_clean_text_url_only(text) is expected
