"""提供有界参数解析、加权抽样和不重复抽样的随机选择插件。"""

from __future__ import annotations

import logging
import random

from core.sdk.args import tokenize
from core.sdk.interfaces import PluginContextProtocol
from core.sdk.message import PluginRequest
from core.sdk.plugin_base import Segments, segments
from core.sdk.router import CommandCatalogNode, get_context_command_root
from core.shared.log import LogEvent

logger = logging.getLogger(__name__)

MIN_OPTIONS        = 2
MAX_OPTIONS        = 50
MAX_CHOICES        = 10
DEFAULT_CHOICES    = 1
MAX_ARGUMENT_CHARS = 4_096
MAX_QUESTION_CHARS = 100
MAX_OPTION_CHARS   = 200

CHOICE_EMOJIS = ("🎲", "🎯", "✨", "🌟", "💫", "🎰", "🔮", "🎪")
_RNG          = random.SystemRandom()

HELP_TEXT = """
🎲 随机选择助手

用法
/选择 <问题> <选项1> <选项2> ...
/选择 <问题> <选项1> <选项2> -n 3
/选择 <问题> <选项1> <选项2> -u

问题或选项含空格时请使用引号，例如：
/选择 "今天吃什么" "ice cream" 火锅

规则
• 默认有放回；重复选项会增加该文本的权重
• -u / --unique：按文本去重后不放回抽样
• -n：只能指定一次，数量为 1–10 的 ASCII 整数
• --：其后的 -n、-u 等文本会被当作普通选项

问题最长 100 字，单个选项最长 200 字，支持 2–50 个选项。
""".strip()


class ChoiceArgumentError(ValueError):
    """可安全返回给用户的选择参数错误。"""


def _is_bounded_text(value: str, max_chars: int) -> bool:
    return 0 < len(value) <= max_chars and value.isprintable()


def _parse_choice_tokens(tokens: list[str]) -> tuple[list[str], int, bool]:
    """从分好的词里取出位置参数、``-n`` 的数量和 ``-u``；``--`` 之后的词都算位置参数。"""
    positional: list[str]  = []
    count     : int | None = None
    unique                 = False
    remaining              = iter(tokens)
    for token in remaining:
        if token == "--":
            positional.extend(item.strip() for item in remaining)
            break
        if token in {"-u", "--unique"}:
            unique = True
        elif token == "-n":
            if count is not None:
                raise ChoiceArgumentError("-n 只能指定一次")
            value = next(remaining, None)
            if value is None:
                raise ChoiceArgumentError("-n 后必须提供选择数量")
            if not value.isascii() or not value.isdecimal() or len(value) > 2:
                raise ChoiceArgumentError("选择数量必须是 1–10 的 ASCII 整数")
            count = int(value)
        elif token.startswith("-"):
            raise ChoiceArgumentError("存在不支持的命令选项；如需选择该文本，请先使用 --")
        else:
            positional.append(token.strip())
    return positional, DEFAULT_CHOICES if count is None else count, unique


def _parse_choice_args(
    args: str, root: CommandCatalogNode | None
) -> tuple[str | None, list[str], int, bool]:
    """一次性解析命令参数；空参数或 ``root`` 下的 help 子命令返回空请求。"""
    if len(args) > MAX_ARGUMENT_CHARS:
        raise ChoiceArgumentError(f"参数过长，最多支持 {MAX_ARGUMENT_CHARS} 个字符")
    try:
        tokens = tokenize(args, strict=True)
    except ValueError as exc:
        raise ChoiceArgumentError("参数中的引号未正确闭合") from exc
    node = root.resolve_child(tokens[0]) if tokens and root is not None else None
    if not tokens or (len(tokens) == 1 and node is not None and node.name == "help"):
        return None, [], DEFAULT_CHOICES, False

    positional, choice_count, unique = _parse_choice_tokens(tokens)
    if not positional:
        raise ChoiceArgumentError("请提供问题和至少两个选项")
    question = positional[0]
    if not _is_bounded_text(question, MAX_QUESTION_CHARS):
        raise ChoiceArgumentError(f"问题必须为 1–{MAX_QUESTION_CHARS} 个可显示字符")
    return question, positional[1:], choice_count, unique


def _make_choice(options: list[str], count: int, unique: bool) -> list[str]:
    """按请求执行有放回或按文本去重后的不放回抽样。"""
    if len(options) < MIN_OPTIONS:
        raise ChoiceArgumentError(f"至少需要 {MIN_OPTIONS} 个选项")
    if len(options) > MAX_OPTIONS:
        raise ChoiceArgumentError(f"选项过多，最多支持 {MAX_OPTIONS} 个选项")
    if any(not _is_bounded_text(option, MAX_OPTION_CHARS) for option in options):
        raise ChoiceArgumentError(f"每个选项必须为 1–{MAX_OPTION_CHARS} 个可显示字符")
    if not 1 <= count <= MAX_CHOICES:
        raise ChoiceArgumentError(f"选择数量必须是 1–{MAX_CHOICES} 的整数")

    if not unique:
        # 重复文本保留为多个候选位置，因此可以自然表达权重。
        return _RNG.choices(options, k=count)

    distinct_options = list(dict.fromkeys(options))
    if count > len(distinct_options):
        raise ChoiceArgumentError(
            f"去重模式下，选择数量不能超过不同选项数量（{count} > {len(distinct_options)}）"
        )
    return _RNG.sample(distinct_options, k=count)


def _format_choice_result(question: str, choices: list[str], total_options: int) -> str:
    """把已验证的抽样结果格式化为一段消息。"""
    emoji = _RNG.choice(CHOICE_EMOJIS)
    if len(choices) == 1:
        return f"{emoji} {question}：{choices[0]}"

    lines = [f"{emoji} {question}："]
    lines.extend(f"  {index}. {choice}" for index, choice in enumerate(choices, 1))
    lines.append(f"\n已从 {total_options} 个选项中选择 {len(choices)} 个")
    return "\n".join(lines)


async def handle(request: PluginRequest, context: PluginContextProtocol) -> Segments:
    """插件命令入口；回复只回显已验证的问题和选项。"""
    try:
        question, options, choice_count, unique = _parse_choice_args(
            request.args, get_context_command_root(context, "choice.choice")
        )
        if question is None:
            return segments(HELP_TEXT)

        choices        = _make_choice(options, choice_count, unique)
        distinct_count = len(dict.fromkeys(options))
        logger.info(
            LogEvent(
                "choice.made",
                question_length = len(question),
                options         = len(options),
                distinct        = distinct_count,
                count           = choice_count,
                unique          = unique,
            )
        )
        total_options = distinct_count if unique else len(options)
        return segments(_format_choice_result(question, choices, total_options))
    except ChoiceArgumentError as exc:
        return segments(f"❌ {exc}")
