"""控制字符检查和外部文本的清洗、限长。"""

from core.shared.text import bounded_external_text, has_control_characters


class TestControlCharacters:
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
                bounded_external_text(value, max_chars=32, max_bytes=64, default="fallback")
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

    def test_replaces_unpaired_surrogates_before_measuring_utf8(self):
        assert bounded_external_text("a\ud800b", max_chars=8, max_bytes=8) == "a?b"

    def test_strict_fields_fall_back_instead_of_using_partial_values(self):
        assert (
            bounded_external_text("x" * 20, max_chars=5, max_bytes=5, default="N/A", truncate=False)
            == "N/A"
        )
