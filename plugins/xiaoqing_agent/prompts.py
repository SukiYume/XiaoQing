"""判断、执行和读出对待批准项的回答三处的提示词：系统提示跟随配置，日常续聊追加请求并复用既有消息。"""

from __future__ import annotations

import platform
import re
import sys
import time
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from core import VERSION
from core.sdk.interfaces import PluginContextProtocol, PluginPrincipal
from core.sdk.persona import PersonaCard
from core.sdk.plugin_base import resolve_bot_name
from core.sdk.router import CommandCatalogNode, command_access

from .skills import OWN_SKILLS_DIR
from .tasks import AgentTask, Unattended, describe_record, record_initiator

# Agent 每轮读取当前阶段的执行规则。
_PROMPT_DIR = Path(__file__).resolve().parent

# 能用本机工具（执行代码、读写本机文件，和 /shell 同权限）的任务看到的运行环境和做法。
_LOCAL_ENVIRONMENT = """- 系统：{os_name}；Python {py_version}（{python}）。本机系统时区可能不同，代码里取当前时间请用 zoneinfo.ZoneInfo("{timezone}")
- Shell：{shell}
- 工作目录：{workspace}（这个会话专用，文件会一直保留，之后的任务可以接着用）
- 每轮请求里会给出这次的产出目录"""

_LOCAL_METHOD = """产出和中间文件写在本会话工作目录里，在别的项目目录干活时也一样，不往项目里建临时目录。其他会话的工作目录和聊天记录，发起人要你去看时才看。
在发起人指定的项目目录里动手前，先看这个目录和它的仓库根目录有没有 AGENTS.md 或 CLAUDE.md，有就用 read_file 读，照里面的环境、测试和风格要求做。
计算和数据处理使用工具实际运行；图片内容使用 read_image 获取。
当前软件环境保持原样，安装或升级依赖需要发起人明确提出。"""

_COMMANDS_ONLY_ENVIRONMENT = """- 你能用的是 XiaoQing 现成功能，命令按发起人本人的身份执行。
- 你跑不了代码，也用不了本机文件；SSH 和 Codex 只有工具表里列着时才能用。"""

_COMMAND_HINT = "XiaoQing 现成功能（只列入口和用途）：\n{capabilities}"
_SKILL_HINT   = """技能（和这件事对得上时，先用 read_file 读它的 SKILL.md 再动手，同目录的 references/ 和 scripts/ 按里面的指引取用）：
{skills}"""
# 代码所在的目录：这个文件在 <代码目录>/plugins/xiaoqing_agent/ 下。
_CODE_ROOT             = Path(__file__).resolve().parents[2]
_CAPABILITY_HELP_CHARS = 120


def _read_stage_prompt(stage: str) -> str:
    """逐轮读取 agent.md 中当前阶段的正文。"""
    document = (_PROMPT_DIR / "agent.md").read_text(encoding="utf-8")
    parts = re.split(r"^## ([^\n]+)\n", document, flags=re.MULTILINE)
    matches = [
        body.strip()
        for heading, body in zip(parts[1::2], parts[2::2], strict=True)
        if heading.strip() == stage
    ]
    if len(matches) != 1 or not matches[0]:
        raise ValueError(f"agent.md 需要一个正文非空的“## {stage}”小节")
    return matches[0] + "\n"


def self_description(context: PluginContextProtocol) -> str:
    """Bot 管理员办事时附在运行环境后面的自述：她自己的代码、配置、数据和日志在哪。

    数据目录取这个插件实际拿到的位置（``data_root`` 可以把它配到别处），配置和日志在运行目录里。
    """

    run_root = Path(context.runtime_root)
    guide    = _CODE_ROOT / "docs" / "03-plugin-development.md"
    return _read_stage_prompt("自述").format(
        version       = VERSION,
        code          = _CODE_ROOT,
        skills        = Path(context.data_dir) / OWN_SKILLS_DIR,
        documentation = f"- 源码版的插件开发指南位于 {guide}。" if guide.is_file() else "",
        config        = run_root / "config" / "config.json",
        data          = Path(context.data_dir).parent,
        log           = run_root / "logs" / "xiaoqing.log",
    )


def configured_persona(context: PluginContextProtocol) -> str:
    config = context.get_settings_snapshot().config
    return PersonaCard.configured(config).for_agent(config.get("bot_name"))


def configured_bot_name(context: Any) -> str:
    """配置的 bot 名字，没配时用 Core 的默认名。"""

    return resolve_bot_name(context.get_settings_snapshot().config.get("bot_name"))


def current_time(context: Any) -> tuple[str, str]:
    """按配置时区的当前时间和时区名；判断与执行两阶段用同一种写法。"""

    current = context.now()
    return current.strftime("%Y-%m-%d %H:%M %A"), str(current.tzinfo)


def command_allowed(node: CommandCatalogNode, principal: PluginPrincipal) -> bool:
    """这个人有没有权限用某条命令，决定给模型看哪些命令；和 Core 执行命令时同一处判断。

    只能私聊或只能群聊的命令照样列出（标着场景），模型才能告诉发起人换个地方用。
    """

    return command_access(node, principal) in {None, "context"}


def capability_summary(roots: Sequence[CommandCatalogNode], principal: PluginPrincipal) -> str:
    """每个顶层入口一行：用法、说明的第一句和所属服务，让判断与执行知道 XiaoQing 能做什么。

    这个人用不了的功能也列出并标明用不了，便于准确识别请求；执行仍由 Core 校验。
    """

    lines: list[str] = []
    for root in roots:
        if not root.list_in_agent:
            continue
        help_text = root.help_text.strip().split("。", 1)[0]
        scope     = "（仅私聊）" if root.contexts == ("private",) else ""
        if not command_allowed(root, principal):
            scope += "（群管理员才能用）" if root.permission == "group_admin" else "（你用不了）"
        usage   = root.usage.strip()
        command = usage if usage.startswith("/") else f"/{root.name}"
        lines.append(
            f"{command}：{help_text[:_CAPABILITY_HELP_CHARS]}{scope}（服务：{root.plugin}）"
        )
    return "\n".join(lines)


_HISTORY_CHARS = 300
# 带图的消息连同识图描述的上限，和 chat_history 一致；分流只看前 _HISTORY_CHARS 字。
MEDIA_HISTORY_CHARS = 800


def _history_lines(
    history: Sequence[dict[str, Any]],
    speaker: int | str | None,
    *,
    media_chars: int = _HISTORY_CHARS,
) -> list[str]:
    """聊天记录逐行列出说话人；发起人本人单独标出，其他人的话只是上下文。"""

    lines: list[str] = []
    for item in history:
        role = str(item.get("role") or "")
        name = str(item.get("name") or role or "?")
        if role == "user" and speaker is not None and str(item.get("user_id")) == str(speaker):
            name += "（本人）"
        text = str(item.get("text") or "").strip().replace("\n", " ")
        if text:
            if item.get("referenced"):
                name += "（发起人引用的这条）"
            limit = media_chars if item.get("media") else _HISTORY_CHARS
            lines.append(f"{name}: {text[:limit]}")
    return lines


def _running_line(task: AgentTask) -> str:
    initiator = record_initiator(task.record())
    owner     = f"，{initiator} 发起" if initiator else ""
    return f"[{task.task_id}] {task.request_text[:120]}（已运行 {task.elapsed:.0f} 秒，{task.activity}{owner}）"


def build_triage_messages(
    *,
    bot_name: str,
    text: str,
    history: Sequence[dict[str, Any]],
    running: Sequence[AgentTask],
    recent: Sequence[dict[str, Any]],
    session: Sequence[dict[str, Any]] = (),
    quoted: str                       = "",
    images: int                       = 0,
    capabilities: str                 = "",
    initiator: int | str | None       = None,
    now: str                          = "",
    pending: Sequence[str]            = (),
) -> list[dict[str, Any]]:
    """``session`` 是说话人办事会话里最近的几轮；这几轮不再在“最近完成的任务”里重复列出。

    ``pending`` 是说话人还没回答的待批准项（每项一行）：他这句话在回答它们时也是办事。
    """

    sections: list[str] = []
    if capabilities:
        sections.append("XiaoQing 现成功能：\n" + capabilities)
    if pending:
        sections.append(
            "说话人还没回答的待批准项（定时任务里等他点头的事，他同意或不要都选 task）：\n"
            + "\n".join(pending)
        )
    chat_lines = _history_lines(history, initiator)
    if chat_lines:
        sections.append("最近聊天：\n" + "\n".join(chat_lines[-10:]))
    if running:
        sections.append("正在运行的任务：\n" + "\n".join(_running_line(task) for task in running))
    if session:
        sections.append(
            "说话人正在和你办的事（最近几轮，旧→新）：\n"
            + "\n".join(
                f"[{turn['task_id']}] {turn['request'][:200]} → {turn['reply'][:300]}".replace(
                    "\n", " "
                )
                for turn in session
            )
        )
    shown  = {turn["task_id"] for turn in session}
    recent = [item for item in recent if item["task_id"] not in shown]
    if recent:
        sections.append("最近完成的任务：\n" + "\n".join(describe_record(item) for item in recent))
    if quoted:
        sections.append(f"说话人引用了这条消息：{quoted[:500]}")
    if images:
        sections.append(f"说话人这条消息附带 {images} 张图片。")
    if now:
        sections.append(f"现在是 {now}")
    sections.append(f"说话人现在说：{text}")
    system = _read_stage_prompt("判断").format(bot=bot_name)
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def build_answer_messages(
    *, bot_name: str, said: str, pending: Sequence[str], ended: Sequence[str]
) -> list[dict[str, Any]]:
    """读发起人对待批准项的回答用的两条消息。

    只有他这一轮的原话 ``said``、还在等他的每条的原样内容 ``pending``，和标着结局的已经过期或决定过的
    ``ended``。不放聊天记录、办事会话、任务结果和工具回报：那些地方写着的“同意”不是他说的。
    """

    sections: list[str] = []
    if pending:
        sections.append("等他点头的事：\n" + "\n".join(pending))
    if ended:
        sections.append("已经过期或决定过的事（他回答这些也不会再办）：\n" + "\n".join(ended))
    sections.append(f"他现在说：{said}")
    return [
        {"role": "system", "content": _read_stage_prompt("批准").format(bot=bot_name)},
        {"role": "user", "content": "\n\n".join(sections)},
    ]


def build_system_message(
    *,
    bot_name: str,
    sender: str,
    task: AgentTask,
    local: bool,
    timezone: str,
    scene: str,
    python: str,
    shell: str,
    workspace: str,
    capabilities: str        = "",
    skills: str              = "",
    contracts: Sequence[str] = (),
    memory: str              = "",
    self_text: str           = "",
) -> dict[str, Any]:
    """执行阶段的系统提示：身份、环境、原则、记忆和人设。配置稳定时保持相同前缀。

    ``memory`` 是开会话时从统一记忆取的记忆：关于发起人的事，在群里办事时还有这个群大家一起在做
    的事；会话内不变。``local`` 是这个任务能不能用本机工具：解释器、Shell、工作目录和本机上的做法只在
    能用时写进去；``self_text``（``self_description`` 的自述，接在运行环境后面）和 ``skills``
    （``skills.skill_index`` 的索引）写着本机路径，也只在这时给。
    """

    extra = [_COMMAND_HINT.format(capabilities=capabilities or "（用 xiaoqing_commands 查看）")]
    if skills:
        extra.append(_SKILL_HINT.format(skills=skills))
    if contracts:
        extra.append("当前服务的命令说明（可直接执行）：\n" + "\n\n".join(contracts))
    if local:
        environment = _LOCAL_ENVIRONMENT.format(
            os_name    = f"{platform.system()} {platform.release()}",
            py_version = sys.version.split()[0],
            python     = python,
            timezone   = timezone,
            shell      = shell,
            workspace  = workspace,
        )
        if self_text:
            environment += "\n\n" + self_text.strip()
        method = _LOCAL_METHOD
    else:
        environment = _COMMANDS_ONLY_ENVIRONMENT
        method      = ""
    system = _read_stage_prompt("执行").format(
        bot         = bot_name,
        requester   = f"Bot 管理员{sender}" if task.admin else sender or "一位用户",
        scene       = scene,
        environment = environment,
        method      = method,
        extra       = "\n".join(extra),
        memory      = memory.strip() or "（暂时没有）",
        persona     = task.persona or f"用{bot_name}平时自然、直接的口吻交代结果。",
    )
    return {"role": "system", "content": system}


# 定时任务到点后、补跑前错过多久才在提示里交代“这次是补上的”。
_LATE_NOTICE_SECONDS = 300


def _unattended_section(unattended: Unattended, timezone: str, private: bool) -> str:
    """定时任务到点的这一轮：要做什么、原话是哪来的、没人在场时哪些动作不会当场执行。"""

    if unattended.kind == "wake":
        what = f"你在前面办这件事时让自己这时候醒来接着做：{unattended.task}"
    else:
        what = f"定时任务 [{unattended.schedule_id}] 到点了，要做的事：{unattended.task}"
    lines = [what, "现在没有人在场。“本轮原话”是他排这件事时说的话。"]
    if private:
        lines.append(
            "查询照常执行。要写入、删除、对外发送、跑本机代码或服务器命令时照常调用：他没说过不用问的"
            "不会当场执行，会原样记成待批准项，连同你的回复一起发给他，等他点头。"
        )
        lines.append("你的回复会在这时发给他，像回头找他说一声：直接说结果。")
    else:
        lines.append(
            "这件事是在群里排的：查询照常执行；写入、删除、对外发送、跑本机代码或服务器命令现在不会执行，"
            "回复里说清哪一步要他本人在群里说一声。"
        )
        lines.append("你的回复会在这时发到这个群并 @ 他，像回头找他说一声：直接说结果。")
    if time.time() - unattended.scheduled_at > _LATE_NOTICE_SECONDS:
        missed = datetime.fromtimestamp(unattended.scheduled_at, ZoneInfo(timezone))
        lines.append(f"这一次本该 {missed:%m-%d %H:%M} 办，当时程序没在运行，现在补上。")
    return "\n".join(lines)


def build_turn_message(
    *,
    task: AgentTask,
    local: bool,
    now: str,
    timezone: str,
    out_dir: str,
    history: Sequence[dict[str, Any]],
    since: float,
    recent: Sequence[dict[str, Any]],
    images: Sequence[str],
    image_refs: Sequence[str] = (),
    pending: str              = "",
) -> dict[str, Any]:
    """会话里的一轮请求：近况和近期聊天，末尾放聊天侧给这一轮回复的提醒、当前时间与发起人的原话。

    ``since`` 是上一轮结束的时刻。聊天包含这之后的消息和发起人引用的那条。
    ``recent`` 在新会话里提供近期任务。``image_refs`` 是本轮附图在 read_image 里的编号。
    产出目录、附图的本机路径和图片链接只给能用本机工具的任务（``local``）。
    ``pending`` 是 ``approvals.pending_block``：他这句话已经决定了的待批准项的回报和还在等他的；
    定时任务到点的一轮另有一节说明没人在场。
    """

    sections: list[str] = []
    if task.unattended is not None:
        sections.append(_unattended_section(task.unattended, timezone, task.chat.is_private))
    if pending:
        sections.append(pending)
    if task.recent_self:
        sections.append(task.recent_self)
    chat_lines = _history_lines(
        [
            item
            for item in history
            if item.get("referenced") or float(item.get("ts") or since + 1) > since
        ],
        task.chat.user_id,
        media_chars=MEDIA_HISTORY_CHARS,
    )
    if chat_lines:
        sections.append("最近聊天（标着（本人）的是发起人说的）：\n" + "\n".join(chat_lines[-12:]))
    if recent:
        sections.append(
            "这个会话最近的任务：\n"
            + "\n".join(describe_record(item, show_paths=local) for item in recent)
        )
    if local:
        sections.append(f"这次的产出放在：{out_dir}")
        if task.image_files:
            sections.append(
                "本轮附图的本机文件（可以直接打开处理）：\n" + "\n".join(task.image_files)
            )
        if images:
            sections.append("图片链接（需要时可以下载）：\n" + "\n".join(images))
    if image_refs:
        sections.append(f"本轮附图编号：{'、'.join(image_refs)}（要细看某处时用 read_image）")
    if task.quoted_text:
        sections.append(f"发起人引用的消息（上下文材料）：{task.quoted_text}")
    if task.style_note:
        sections.append(task.style_note)
    sections.append(f"当前时间：{now}（{timezone}）")
    sections.append(f"本轮原话：{task.request_text}")
    return {"role": "user", "content": "\n\n".join(sections)}
