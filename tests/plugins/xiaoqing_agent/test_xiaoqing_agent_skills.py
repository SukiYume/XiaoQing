"""技能：从自有和系统共享的目录里发现，只有能读写本机文件的任务在系统提示里看到索引。"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from plugins.xiaoqing_agent.config import AgentConfig, parse_agent_config
from plugins.xiaoqing_agent.runtime import AgentRuntime
from plugins.xiaoqing_agent.skills import find_skills
from plugins.xiaoqing_agent.tasks import ChatRef
from tests.helpers.xiaoqing_agent_test_support import (
    ADMIN_ID,
    MEMBER_ID,
    FakeAI,
    agent_context,
    ai_response,
)


def _skill(root: Path, name: str, description: str, body: str = "") -> Path:
    path = root / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}", encoding="utf-8")
    return path


@pytest.mark.parametrize("system_skills", [True, False])
def test_the_first_directory_with_a_name_wins(tmp_path, user_home, system_skills):
    """自有目录最先，然后是主目录下两个共用目录，``skill_dirs`` 按书写顺序排在最后；目录内按名字排。"""

    own   = tmp_path / "skills"
    roots = {
        "own"   : own,
        "agents": user_home / ".agents" / "skills",
        "agent" : user_home / ".agent" / "skills",
        "extra" : tmp_path / "extra",
        "home"  : user_home / "more",
    }
    for name, holders in {
        "zeta"  : ("own", "agents", "agent", "extra", "home"),
        "alpha" : ("own",),
        "shared": ("agents", "agent", "extra", "home"),
        "mine"  : ("agent", "extra", "home"),
        "team"  : ("extra", "home"),
        "last"  : ("home",),
    }.items():
        for holder in holders:
            _skill(roots[holder], name, holder)
    config = AgentConfig(
        system_skills = system_skills,
        skill_dirs    = (str(tmp_path / "missing"), str(roots["extra"]), "~/more"),
    )

    found = find_skills(tmp_path, config)

    assert [(skill.name, skill.description) for skill in found] == [
        ("alpha", "own"),
        ("zeta", "own"),
        *(
            [("shared", "agents"), ("mine", "agent"), ("team", "extra")]
            if system_skills
            else [("mine", "extra"), ("shared", "extra"), ("team", "extra")]
        ),
        ("last", "home"),
    ]
    for skill in found:
        assert skill.path == roots[skill.description] / skill.name / "SKILL.md"
        assert skill.own is (skill.description == "own")


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ('---\nname: "ci"\ndescription: "修 \\"CI\\""\n---\n正文', ("ci", '修 "CI"')),
        ("---\ndescription: 'it''s ok'\nlicense: MIT\n---\n", ("folder", "it's ok")),
        ("---\nname: a\ndescription: >-\n  第一行\n  第二行\n---\n", ("a", "第一行 第二行")),
        ("---\r\nname: a\r\ndescription: |\r\n  one\r\n\r\n  two\r\n---\r\n", ("a", "one two")),
        ("---\ndescription: 用途：one\n  two\nname: a\n---\n", ("a", "用途：one two")),
        ("---\nname: a\nmetadata:\n  description: 嵌套的\n---\n", None),
        ("---\nname: a\n---\ndescription: 正文里的\n", None),
        ("---\nname: a\ndescription: 没有结束行\n", None),
        ("# 没有 frontmatter\ndescription: b\n", None),
        ("", None),
    ],
)
def test_frontmatter_as_found_in_real_skill_files(tmp_path, source, expected):
    path = tmp_path / "skills" / "folder" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_bytes(source.encode("utf-8"))

    found = find_skills(tmp_path, AgentConfig())

    assert [(skill.name, skill.description) for skill in found] == ([expected] if expected else [])


def test_unreadable_entries_are_skipped_and_the_index_stays_short(tmp_path):
    """读不了的跳过；简介最多 200 字，一共最多 40 个，自有的先占。"""

    root   = tmp_path / "skills"
    shared = tmp_path / "shared"
    for number in range(45):
        _skill(shared, f"s{number:02d}", "共用的")
    _skill(root, "good", "长" * 500)
    (root / "gbk").mkdir()
    (root / "gbk" / "SKILL.md").write_bytes("---\ndescription: 编码不对\n---\n".encode("gbk"))
    (root / "empty").mkdir()
    (root / "README.md").write_text("不是技能目录", encoding="utf-8")

    config = AgentConfig(skill_dirs=(str(root / "README.md"), str(shared)))
    skill, *others = find_skills(tmp_path, config)

    assert (skill.name, skill.description) == ("good", "长" * 200)
    assert [other.name for other in others] == [f"s{number:02d}" for number in range(39)]


async def _prompts(
    tmp_path: Path, user_id: int, *, prior_file: Path | None = None, **context_fields
) -> tuple[str, str]:
    """新开一件事时发给执行模型的系统提示和这一轮的请求。"""

    runtime = AgentRuntime(tmp_path)
    chat    = ChatRef(user_id, None, "qq")
    if prior_file is not None:
        from plugins.xiaoqing_agent.tasks import AgentTask, Outcome

        done = AgentTask(
            "a1b2c3",
            chat,
            "画张图",
            "chat",
            status      = "done",
            finished_at = 1.0,
            outcome=Outcome("好了", files=[str(prior_file)]),
        )
        await runtime.store.save(done)
    context = agent_context(
        tmp_path, ai=FakeAI([ai_response("好了")]), user_id=user_id, **context_fields
    )
    task = runtime.start(
        context,
        AgentConfig(enabled=True),
        chat,
        request_text = "整理一下这个项目",
        source       = "chat",
        admin        = context.capabilities.is_bot_admin,
    )
    await task.runner
    system, *_, turn = context.ai.calls[0][1]
    return system["content"], turn["content"]


async def test_admins_get_an_index_of_skills_without_their_text(tmp_path, user_home):
    own    = _skill(tmp_path / "skills", "tidy-notes", "整理观测笔记", "按日期分目录")
    shared = _skill(user_home / ".agents" / "skills", "review-code", "审查代码", "逐项核对")

    system, turn = await _prompts(tmp_path, ADMIN_ID)

    lines = [
        next(line for line in system.splitlines() if str(path) in line) for path in (own, shared)
    ]
    assert "tidy-notes" in lines[0] and "整理观测笔记" in lines[0] and "[自有]" in lines[0]
    assert "review-code" in lines[1] and "审查代码" in lines[1] and "[系统只读]" in lines[1]
    assert "按日期分目录" not in system and "逐项核对" not in system
    assert sys.executable in system and str(tmp_path / "workspaces") in turn
    # 技能没有变化时，下一个会话的系统提示逐字相同
    assert (await _prompts(tmp_path, ADMIN_ID))[0] == system


@pytest.mark.parametrize(
    ("user_id", "fields"),
    [(MEMBER_ID, {"is_admin": False}), (ADMIN_ID, {"local_tools": None})],
    ids=["member", "admin-without-local-tools"],
)
async def test_tasks_without_local_tools_see_nothing_of_the_host(
    tmp_path, user_home, user_id, fields
):
    """技能、解释器和本机目录（数据、工作目录和主目录都在 ``tmp_path`` 下）都不出现。"""

    _skill(tmp_path / "skills", "tidy-notes", "整理观测笔记")
    _skill(user_home / ".agents" / "skills", "review-code", "审查代码")

    prompt = "\n".join(
        await _prompts(tmp_path, user_id, prior_file=tmp_path / "chart.png", **fields)
    )

    for hidden in ("tidy-notes", "整理观测笔记", "review-code", "审查代码", "SKILL.md", ".agents"):
        assert hidden not in prompt
    assert "chart.png" in prompt
    assert sys.executable not in prompt and str(tmp_path) not in prompt


def test_skill_settings_ignore_values_that_are_not_paths():
    parsed = parse_agent_config(
        {"system_skills": False, "skill_dirs": [" ~/a ", "", 3, None, "/b"]}
    )
    assert (parsed.system_skills, parsed.skill_dirs) == (False, ("~/a", "/b"))
    assert parse_agent_config({"skill_dirs": "~/a"}) == AgentConfig()
