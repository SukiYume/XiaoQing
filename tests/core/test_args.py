"""参数解析模块单元测试。"""

import pytest

from core.args import chinese_number, parse, parse_int, quote_token, tokenize


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("0", 0), ("+12", 12), ("-7", -7), ("0042", 42)],
)
def test_parse_int_accepts_strict_ascii_integer_tokens(raw: str, expected: int) -> None:
    assert parse_int(raw) == expected


@pytest.mark.parametrize("raw", ["", " 1", "1_0", "１２", "1.0"])
def test_parse_int_rejects_non_protocol_integer_tokens(raw: str) -> None:
    assert parse_int(raw) is None


def test_parse_int_applies_inclusive_range() -> None:
    assert parse_int("5", minimum=5, maximum=5) == 5
    assert parse_int("4", minimum=5) is None
    assert parse_int("6", maximum=5) is None


class TestTokenize:
    """tokenize() 函数测试"""

    def test_splits_on_whitespace_and_keeps_quoted_segments(self):
        assert tokenize(' 你好 "带 空格"   末尾') == ["你好", "带 空格", "末尾"]

    def test_escaped_quotes(self):
        """引号中的转义引号由统一 shlex 词法层处理。"""
        result = tokenize(r'"hello \"world"')
        assert result == ['hello "world']

    def test_unclosed_quote_can_be_strict(self):
        with pytest.raises(ValueError, match="No closing quotation"):
            tokenize('"hello world', strict=True)

    def test_parse_unclosed_quote_keeps_free_text_command_arguments(self):
        result = parse('search "fast radio burst')

        assert result.tokens == ["search", '"fast', "radio", "burst"]
        assert result.options == {}

    @pytest.mark.parametrize(
        "value",
        ["", "乳白", "fast radio burst", "Barnard's", 'a "quoted" value', r"a\b"],
    )
    def test_quote_token_round_trips_one_value(self, value):
        assert tokenize(quote_token(value), strict=True) == [value]

    def test_quote_token_rejects_non_string_values(self):
        with pytest.raises(TypeError, match="must be a string"):
            quote_token(1)


@pytest.mark.parametrize(
    ("raw", "tokens", "options"),
    [
        ("", [], {}),
        ("-v -o output", [], {"v": "true", "o": "output"}),
        ("--help --verbose", [], {"help": "true", "verbose": "true"}),
        ("command -v input.txt", ["command"], {"v": "input.txt"}),
        ("command --verbose=true input.txt", ["command", "input.txt"], {"verbose": "true"}),
        (
            "query -p -o value --format json input.txt",
            ["query", "input.txt"],
            {"p": "true", "o": "value", "format": "json"},
        ),
        ('-o "output file.txt"', [], {"o": "output file.txt"}),
        ("--mode=first --mode=last", [], {"mode": "last"}),
        ("-abc", ["-abc"], {}),
        ("-1 -2.5 value", ["-1", "-2.5", "value"], {}),
        ("--offset -1 --scale -1.5", [], {"offset": "-1", "scale": "-1.5"}),
        ("-v -- -x --mode=step -1+2", ["-x", "--mode=step", "-1+2"], {"v": "true"}),
        (
            "-1+2 -12:34:56 -3σ -输出 值 --3d --输出",
            ["-1+2", "-12:34:56", "-3σ", "-输出", "值", "--3d", "--输出"],
            {},
        ),
        (
            "--output-format=json --cache_key value",
            [],
            {"output-format": "json", "cache_key": "value"},
        ),
    ],
)
def test_parse_separates_positional_tokens_and_options(raw, tokens, options):
    result = parse(raw)
    assert result.tokens == tokens
    assert result.options == options


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("零", 0),
        ("两", 2),
        ("十", 10),
        ("十二", 12),
        ("二十三", 23),
        ("八百", 800),
        ("三百五十", 350),
        ("一百零五", 105),
        ("一千零五十", 1050),
        ("十二万", 120000),
        # 末尾省掉单位的口语读法
        ("一百二", 120),
        ("一千五", 1500),
        ("三万五", 35000),
    ],
)
def test_chinese_number_reads_spoken_numerals(text: str, expected: int) -> None:
    assert chinese_number(text) == expected


@pytest.mark.parametrize("text", ["", "半", "12", "一半", "十点", "１２", "²"])
def test_chinese_number_rejects_anything_else(text: str) -> None:
    assert chinese_number(text) is None
