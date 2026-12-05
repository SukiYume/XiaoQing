"""随机选择插件的解析、抽样和消息契约测试。"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.message import PluginRequest
from plugins.choice import main as choice
from tests.helpers.assertions import logged_events


@pytest.fixture
def context() -> SimpleNamespace:
    return SimpleNamespace(request_id="test-choice", secrets={})


class TestParseChoiceArgs:
    def test_basic_arguments(self) -> None:
        assert choice.parse_choice_args("问题 A B C") == (
            "问题",
            ["A", "B", "C"],
            1,
            False,
        )

    def test_quoted_text_and_both_flags(self) -> None:
        assert choice.parse_choice_args('"吃什么好" "ice cream" pizza -n 2 --unique') == (
            "吃什么好",
            ["ice cream", "pizza"],
            2,
            True,
        )

    def test_flags_may_appear_before_positional_text(self) -> None:
        assert choice.parse_choice_args("-u -n 2 问题 A B C") == (
            "问题",
            ["A", "B", "C"],
            2,
            True,
        )

    @pytest.mark.parametrize("args", ["", "   ", "help", "帮助"])
    def test_empty_or_help_arguments_return_empty_request(self, args: str) -> None:
        assert choice.parse_choice_args(args) == (None, [], 1, False)

    @pytest.mark.parametrize("args", ["-u", "-n 2", "--", "-u -n 2"])
    def test_flags_without_question_are_rejected(self, args: str) -> None:
        with pytest.raises(choice.ChoiceArgumentError, match="问题"):
            choice.parse_choice_args(args)

    @pytest.mark.parametrize("alias", ["help", "HELP", "帮助"])
    def test_help_with_extra_text_is_not_an_exact_help_request(self, alias: str) -> None:
        assert choice.parse_choice_args(f"{alias} 其余内容") == (
            alias,
            ["其余内容"],
            1,
            False,
        )

    def test_double_dash_treats_following_flags_as_text(self) -> None:
        assert choice.parse_choice_args("符号 -- -n -u") == (
            "符号",
            ["-n", "-u"],
            1,
            False,
        )

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (None, "必须是文本"),
            ("x" * 4_097, "参数过长"),
            ('问题 "A B', "引号"),
            ("问题 A B -n", "必须提供"),
            ("问题 A B -n two", "ASCII"),
            ("问题 A B -n １２", "ASCII"),
            ("问题 A B -n -1", "ASCII"),
            ("问题 A B -n 2 -n 3", "只能指定一次"),
            ("问题 A B --other", "不支持"),
        ],
    )
    def test_invalid_arguments_fail_with_stable_messages(
        self,
        args: object,
        message: str,
    ) -> None:
        with pytest.raises(choice.ChoiceArgumentError, match=message):
            choice.parse_choice_args(args)

    def test_question_must_be_bounded_and_printable(self) -> None:
        with pytest.raises(choice.ChoiceArgumentError, match="问题必须"):
            choice.parse_choice_args(f"{'问' * 101} A B")
        with pytest.raises(choice.ChoiceArgumentError, match="问题必须"):
            choice.parse_choice_args('"问\n题" A B')

    def test_question_without_options_is_left_for_sampling_validation(self) -> None:
        assert choice.parse_choice_args("问题") == ("问题", [], 1, False)


class TestMakeChoice:
    @pytest.mark.parametrize(
        ("options", "count", "unique", "message"),
        [
            (("A", "B"), 1, False, "必须是列表"),
            (["A"], 1, False, "至少需要"),
            ([str(index) for index in range(51)], 1, False, "选项过多"),
            (["", "B"], 1, False, "每个选项"),
            (["A\nB", "C"], 1, False, "每个选项"),
            (["A" * 201, "B"], 1, False, "每个选项"),
            (["A", "B"], 0, False, "1–10"),
            (["A", "B"], 11, False, "1–10"),
            (["A", "B"], True, False, "1–10"),
            (["A", "B"], 1, 1, "布尔值"),
        ],
    )
    def test_invalid_sampling_inputs_are_rejected(
        self,
        options: object,
        count: object,
        unique: object,
        message: str,
    ) -> None:
        with pytest.raises(choice.ChoiceArgumentError, match=message):
            choice.make_choice(options, count, unique)  # type: ignore[arg-type]


class TestFormatChoiceResult:
    def test_multiple_results_include_order_and_statistics(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rng                     = MagicMock()
        rng.choice.return_value = "🎯"
        monkeypatch.setattr(choice, "_RNG", rng)

        result = choice.format_choice_result("午饭", ["火锅", "日料"], 3)

        assert result == "🎯 午饭：\n  1. 火锅\n  2. 日料\n\n已从 3 个选项中选择 2 个"


class TestChoiceCommand:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("args", ["", "help", "帮助"])
    async def test_help_is_local(
        self, args: str, context: SimpleNamespace, caplog: pytest.LogCaptureFixture
    ) -> None:
        caplog.set_level(logging.INFO)
        result = await choice.handle(PluginRequest(command="choice", args=args, event={}), context)
        assert "随机选择助手" in str(result)
        assert logged_events(caplog) == []

    @pytest.mark.asyncio
    async def test_default_choice_uses_original_weighted_pool(
        self,
        context: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        rng                      = MagicMock()
        rng.choices.return_value = ["火锅"]
        rng.choice.return_value  = "🎲"
        monkeypatch.setattr(choice, "_RNG", rng)
        caplog.set_level(logging.INFO)

        result = await choice.handle(
            PluginRequest(command="choice", args="午饭 火锅 火锅 日料", event={}), context
        )

        assert "🎲 午饭：火锅" in str(result)
        rng.choices.assert_called_once_with(["火锅", "火锅", "日料"], k=1)
        (made,) = logged_events(caplog, "choice.made")
        assert made.fields["question_length"] == 2
        assert made.fields["options"] == 3
        assert made.fields["distinct"] == 2
        assert "午饭" not in caplog.text
        assert "火锅" not in caplog.text

    @pytest.mark.asyncio
    async def test_non_unique_overdraw_keeps_requested_count(
        self,
        context: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rng                      = MagicMock()
        rng.choices.return_value = ["A", "B", "A", "A", "B"]
        rng.choice.return_value  = "🎯"
        monkeypatch.setattr(choice, "_RNG", rng)

        result = await choice.handle(
            PluginRequest(command="choice", args="抽取 A B -n 5", event={}), context
        )

        assert "已从 2 个选项中选择 5 个" in str(result)

    @pytest.mark.asyncio
    async def test_unique_mode_reports_distinct_pool_size(
        self,
        context: SimpleNamespace,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rng                     = MagicMock()
        rng.sample.return_value = ["A", "B"]
        rng.choice.return_value = "✨"
        monkeypatch.setattr(choice, "_RNG", rng)

        result = await choice.handle(
            PluginRequest(command="choice", args="抽取 A A B C -n 2 -u", event={}), context
        )

        assert "已从 3 个选项中选择 2 个" in str(result)
        rng.sample.assert_called_once_with(["A", "B", "C"], k=2)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("args", "message"),
        [
            ("-u", "问题"),
            ("问题 A", "至少需要"),
            ("问题 A A -n 2 -u", "不同选项数量"),
            ("问题 A B -n nope", "ASCII"),
            ("问题 A B --bad", "不支持"),
        ],
    )
    async def test_user_input_errors_are_stable(
        self,
        args: str,
        message: str,
        context: SimpleNamespace,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        caplog.set_level(logging.INFO)
        result = await choice.handle(PluginRequest(command="choice", args=args, event={}), context)
        assert message in str(result)
        assert logged_events(caplog) == []
