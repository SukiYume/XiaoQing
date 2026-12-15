"""XiaoQing 各运行模块共享的稳定常量。"""

from __future__ import annotations

from pathlib import Path

BUNDLED_PERSONA_FILE = Path(__file__).resolve().parents[1] / "persona.md"

# 运行时默认值
DEFAULT_SESSION_TIMEOUT_SEC                  = 300.0
DEFAULT_MAX_CONCURRENCY                      = 5
DEFAULT_INBOUND_WS_MAX_WORKERS               = 8
DEFAULT_INBOUND_WS_QUEUE_SIZE                = 200
DEFAULT_INBOUND_WS_BROADCAST_TIMEOUT_SECONDS = 5.0
DEFAULT_HTTP_TIMEOUT_SECONDS                 = 30.0
DEFAULT_HTTP_CONNECT_TIMEOUT_SECONDS         = 10.0
# 空闲连接保留时长。aiohttp 默认 15 秒；经代理到模型服务重新握手约多 1–1.5 秒，
# 两分钟内的连续对话和 agent 多轮调用都能复用连接。传输错误仍按 AI route 重试。
DEFAULT_HTTP_KEEPALIVE_SECONDS  = 120.0
INBOUND_EVENT_DEDUP_TTL_SECONDS = 300.0
MAX_INBOUND_EVENT_DEDUP_KEYS    = 10000

# 时间换算
SECONDS_PER_MINUTE = 60

# 会话交互
EXIT_COMMANDS_SET               = frozenset({"退出", "取消", "exit", "quit", "q"})
DEFAULT_BOT_NAME                = "小青"
DEFAULT_COMMAND_PREFIX          = "/"
DEFAULT_BOT_NAME_RESPONSES_LIST = ["叫我干嘛", "嗯？", "在的~", "有事吗？"]

# 插件安全边界
PLUGIN_INIT_TIMEOUT_SECONDS = 30.0  # 插件 init、shutdown 单次回调的时限

# 消息长度与发送节奏
MAX_MESSAGE_TEXT_LENGTH = 3000  # 单条消息最大文本长度（通道默认值）
MESSAGE_SPLIT_DELAY     = 0.3  # 分段发送间隔（秒）

# 时区与日期
DEFAULT_CONFIG_TIMEZONE = "Asia/Shanghai"  # 没配 timezone 时用的时区
# 按 ``datetime.weekday()`` 取：“周” / “星期”后面的那个字。
WEEKDAY_NAMES = "一二三四五六日"
