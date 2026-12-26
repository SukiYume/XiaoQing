"""读取 ``config.plugins.xiaoqing_agent``；数值越界时钳制到边界，类型错误时回退到默认值。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from core.sdk.ai import declare_route_defaults
from core.sdk.plugin_base import config_bool, config_float, config_int

PLUGIN_NAME = "xiaoqing_agent"

# 三条 route 各自的调用参数；主配置里只需要给每条 route 指定模型。
declare_route_defaults(
    PLUGIN_NAME,
    {
        # 执行：带着工具和整段办事会话，单次调用可能较久。一件事要连续调用几十次，中途一次失败整件事
        # 就停下，所以同一个模型隔 2、4、8 秒重试三次。四次各 180 秒的尝试加等待约 734 秒，
        # 总时限再留出备用模型的一次尝试。
        "agent": {
            "temperature"           : 0.2,
            "timeout_seconds"       : 180,
            "total_timeout_seconds" : 900,
            "max_retry"             : 3,
            "retry_interval_seconds": 2.0,
        },
        # 分流：每句明确对她说的话都要过一遍，要快；聊天侧最多等 25 秒。
        "triage": {
            "temperature"          : 0.1,
            "timeout_seconds"      : 15,
            "total_timeout_seconds": 20,
            "max_retry"            : 1,
        },
        # read_image 读本地图片。
        "vision": {
            "temperature"          : 0.2,
            "max_tokens"           : 800,
            "timeout_seconds"      : 20,
            "total_timeout_seconds": 60,
            "max_retry"            : 1,
        },
    },
)


@dataclass(frozen=True, slots=True)
class AgentConfig:
    # 总开关；关闭时 xiaoqing_chat 完全保持原有聊天行为。
    enabled: bool = False
    # 单个任务执行阶段最多调用模型的轮数；用完后另有一次不带工具的收尾调用，用来交代结果。
    max_steps: int = 80
    # 单个任务从开始到交付的总时长上限。
    task_timeout_seconds: float = 1800.0
    # 工具未指定超时时的默认值，以及模型可以申请的上限。
    tool_timeout_seconds    : float = 120.0
    max_tool_timeout_seconds: float = 900.0
    # 收到任务后最多等这么久；做完直接回复，超时转入后台，执行阶段按需提供进度。
    # 上限 25 秒：加上判断的 20 秒仍短于聊天侧 50 秒的等待和插件 60 秒的执行预算。
    inline_wait_seconds: float = 12.0
    # 名额分两份：Bot 管理员的任务和其他人的任务各算各的，别人再多也挤不掉管理员。
    # Bot 管理员同时运行的任务数。
    max_admin_tasks: int = 3
    # 其他人合计同时运行的任务数，以及每个人同时运行的任务数（不同会话合计）。
    max_member_tasks    : int = 4
    max_tasks_per_member: int = 1
    # 每次工具输出交给模型前的字符上限。
    max_tool_output_chars: int = 12000
    # 发给模型的上下文超过这么多字符时，较早的对话压成一份进度摘要。系统提示和本轮请求照原样留着，
    # 余下的额度里保留最近四分之一的原文；下限要远大于系统提示加一轮请求的长度（常见 1–4 万字）。
    context_chars: int = 160_000
    # 判断与开新会话时附带的本会话最近任务数。
    history_tasks: int = 5
    # 发起人隔多久没说话就开新的办事会话（分钟，0 表示每句话都从头开始），以及会话保留的轮数。
    session_idle_minutes: float = 120.0
    session_max_turns   : int   = 20
    # 开新办事会话时从统一记忆取发起人的记忆，办完写一条办事经过；统一记忆不在时没有影响。
    use_memory: bool = True
    # 定时任务没人在场时记下的待批准项，过了这么多小时还没回答就作废。
    approval_hours: float = 24.0
    # Bot 管理员的任务除了小青自己的技能，还能看到哪些目录里的：各种 agent 共用的
    # ~/.agents/skills 和 ~/.agent/skills 要不要，另外再加哪些目录（可以用 ~ 开头）。
    system_skills: bool            = True
    skill_dirs   : tuple[str, ...] = ()
    # 留空时：Python 用 Bot 自身解释器；Shell 在 Windows 优先 Git Bash，否则 PowerShell。
    python: str = ""
    shell : str = ""


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _texts(value: Any) -> tuple[str, ...]:
    # 配置快照里的列表是元组
    return tuple(filter(None, map(_text, value if isinstance(value, (list, tuple)) else ())))


def parse_agent_config(raw: Any) -> AgentConfig:
    options  = raw if isinstance(raw, Mapping) else {}
    defaults = AgentConfig()
    tool_max = config_float(
        options.get("max_tool_timeout_seconds"),
        defaults.max_tool_timeout_seconds,
        minimum = 5.0,
        maximum = 7200.0,
    )
    return AgentConfig(
        enabled=config_bool(options.get("enabled"), defaults.enabled),
        max_steps=config_int(options.get("max_steps"), defaults.max_steps, minimum=1, maximum=200),
        task_timeout_seconds=config_float(
            options.get("task_timeout_seconds"),
            defaults.task_timeout_seconds,
            minimum = 30.0,
            maximum = 86400.0,
        ),
        tool_timeout_seconds=config_float(
            options.get("tool_timeout_seconds"),
            defaults.tool_timeout_seconds,
            minimum = 5.0,
            maximum = tool_max,
        ),
        max_tool_timeout_seconds = tool_max,
        inline_wait_seconds      = config_float(
            options.get("inline_wait_seconds"),
            defaults.inline_wait_seconds,
            minimum = 0.0,
            maximum = 25.0,
        ),
        max_admin_tasks=config_int(
            options.get("max_admin_tasks"), defaults.max_admin_tasks, minimum=1, maximum=20
        ),
        max_member_tasks=config_int(
            options.get("max_member_tasks"), defaults.max_member_tasks, minimum=0, maximum=50
        ),
        max_tasks_per_member=config_int(
            options.get("max_tasks_per_member"),
            defaults.max_tasks_per_member,
            minimum = 1,
            maximum = 20,
        ),
        max_tool_output_chars=config_int(
            options.get("max_tool_output_chars"),
            defaults.max_tool_output_chars,
            minimum = 1000,
            maximum = 100000,
        ),
        context_chars=config_int(
            options.get("context_chars"),
            defaults.context_chars,
            minimum = 80_000,
            maximum = 2_000_000,
        ),
        history_tasks=config_int(
            options.get("history_tasks"), defaults.history_tasks, minimum=0, maximum=20
        ),
        session_idle_minutes=config_float(
            options.get("session_idle_minutes"),
            defaults.session_idle_minutes,
            minimum = 0.0,
            maximum = 1440.0,
        ),
        session_max_turns=config_int(
            options.get("session_max_turns"), defaults.session_max_turns, minimum=1, maximum=50
        ),
        use_memory     = config_bool(options.get("use_memory"), defaults.use_memory),
        approval_hours = config_float(
            options.get("approval_hours"), defaults.approval_hours, minimum=1.0, maximum=168.0
        ),
        system_skills = config_bool(options.get("system_skills"), defaults.system_skills),
        skill_dirs    = _texts(options.get("skill_dirs")),
        python        = _text(options.get("python")),
        shell         = _text(options.get("shell")),
    )


def load_agent_config(context: Any) -> AgentConfig:
    """``plugins.xiaoqing_agent`` 的设置。修改 ``config.json`` 后重启生效。"""

    return parse_agent_config(context.get_settings_snapshot().plugin_config(PLUGIN_NAME))
