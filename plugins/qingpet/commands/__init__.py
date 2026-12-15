"""青宠命令处理器包；主入口按职责模块直接导入处理器。"""

from core.sdk.address import channel_name, scoped_owner
from core.sdk.router import CommandCatalogNode


def split_first_word(text: str) -> tuple[str, str]:
    """把参数拆成首个词和其余部分；参数为空时返回 ``("", "")``。"""
    parts = text.strip().split(maxsplit=1)
    if not parts:
        return "", ""
    return parts[0], parts[1] if len(parts) > 1 else ""


def subcommand_name(catalog: CommandCatalogNode, word: str) -> str:
    """``word`` 在 ``catalog`` 下对应的子命令规范名；子命令和别名只在 plugin.json 里声明，不是时返回空串。"""
    node = catalog.resolve_child(word)
    return node.name if node is not None else ""


def parse_target_user(text: str) -> str | None:
    """数字账号可直接填写，字符串账号使用 @ 前缀。"""
    raw   = text.strip()
    value = raw.removeprefix("@")
    if not (raw.startswith("@") or raw.isdecimal()) or not value or any(c.isspace() for c in value):
        return None
    try:
        return str(scoped_owner(channel_name(), value))
    except ValueError:
        return None
