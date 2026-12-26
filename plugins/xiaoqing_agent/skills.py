"""Bot 管理员办事时能用的技能：扫描各技能目录，把名字、简介和路径排成系统提示里的索引。

这里只读每份 ``SKILL.md`` 顶部的 frontmatter，正文由模型用 ``read_file`` 按需读。
"""

from __future__ import annotations

import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .config import AgentConfig

# 小青自己的技能放在插件数据目录的这个子目录里，她可以新建和修改。
OWN_SKILLS_DIR = "skills"
# 这台机器上各种 agent 共用的技能目录，只读。
SYSTEM_SKILL_DIRS  = ("~/.agents/skills", "~/.agent/skills")
_MAX_SKILLS        = 40
_DESCRIPTION_CHARS = 200
# 每份 SKILL.md 只读开头这么多字，frontmatter 要在这以内结束。
_HEAD_CHARS = 8192
# YAML 块标量开头的 ``>``、``|`` 和它后面的缩进、换行记号。
_BLOCK_MARK_RE = re.compile(r"^[>|][-+\d]*(?:\s|$)")


@dataclass(frozen=True, slots=True)
class Skill:
    name       : str
    description: str
    path       : Path
    own        : bool


def _plain(value: str) -> str:
    """一个字段的文字：去掉块标量记号或两端引号，写成一行。"""

    text  = " ".join(_BLOCK_MARK_RE.sub("", value.strip()).split())
    quote = text[:1]
    if quote in {'"', "'"} and len(text) > 1 and text.endswith(quote):
        text = text[1:-1].replace("''" if quote == "'" else '\\"', quote)
    return text


def _frontmatter(path: Path) -> dict[str, str]:
    """``path`` 顶部 frontmatter 的顶层字段，没有完整的 frontmatter 时为空。

    缩进的行（块标量的内容、折行、嵌套字段）都接在它所属的顶层字段后面。
    """

    with path.open(encoding="utf-8-sig") as stream:
        first, *lines = stream.read(_HEAD_CHARS).split("\n")
    if first.rstrip() != "---":
        return {}
    fields: dict[str, str] = {}
    key                    = ""
    for line in lines:
        if line.rstrip() == "---":
            return {name: _plain(value) for name, value in fields.items()}
        if line[:1].strip():
            key, _, value = line.partition(":")
            fields[key] = value
        else:
            fields[key] = f"{fields.get(key, '')}\n{line}"
    return {}


def find_skills(data_dir: Path, config: AgentConfig) -> list[Skill]:
    """小青自己的和系统共享的技能；同名的只留先找到的，自己的排在最前。

    读不了的目录和文件、没写简介的技能跳过，找够 ``_MAX_SKILLS`` 个就停。
    """

    system = (*(SYSTEM_SKILL_DIRS if config.system_skills else ()), *config.skill_dirs)
    own = data_dir / OWN_SKILLS_DIR
    found: dict[str, Skill] = {}
    for root in (own, *(Path(os.path.expanduser(item)).absolute() for item in system)):
        try:
            folders = sorted(root.iterdir())
        except OSError:
            continue
        for folder in folders:
            path = folder / "SKILL.md"
            try:
                fields = _frontmatter(path)
            except (OSError, UnicodeDecodeError):
                continue
            name        = fields.get("name") or folder.name
            description = fields.get("description", "")[:_DESCRIPTION_CHARS]
            if description and name not in found:
                found[name] = Skill(name, description, path, root == own)
                if len(found) == _MAX_SKILLS:
                    return list(found.values())
    return list(found.values())


def skill_index(skills: Sequence[Skill]) -> str:
    """每个技能一行：名字、来源、简介和 ``SKILL.md`` 的位置。"""

    return "\n".join(
        f"- {skill.name} [{'自有' if skill.own else '系统只读'}]：{skill.description}（{skill.path}）"
        for skill in skills
    )
