"""Jupyter 插件的执行、输出、图片和会话硬预算。"""

DEFAULT_TIMEOUT       = 30.0
MIN_EXECUTION_TIMEOUT = 0.1
MAX_EXECUTION_TIMEOUT = 600.0

# 启动内核的总时限：进程就绪和首次初始化 matplotlib 共用。首次导入 matplotlib 要建字体缓存，
# 机器繁忙时这一步比空闲时慢几倍，不另设更短的时限。
KERNEL_START_TIMEOUT = 60.0

# 内核空闲约 5 分钟关闭；REPL 编辑会话独立保留 10 分钟。
AUTO_SHUTDOWN_TIMEOUT = 300.0
CHECK_INTERVAL        = 60.0
REPL_SESSION_TIMEOUT  = 600.0

MAX_CODE_CHARS         = 16_000
MAX_CODE_BYTES         = 32 * 1024
MAX_REPL_LINES         = 64
MAX_REPL_LINE_CHARS    = 3_000
MAX_REPL_PREVIEW_CHARS = 2_400

MAX_OUTPUT_LENGTH = 2_000
MAX_OUTPUT_BYTES  = 64 * 1024

MAX_IMAGES            = 5
MAX_IMAGE_BYTES       = 5 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS      = 20_000_000

# 每个隔离内核都是独立进程；实例总数必须有硬上限，常规空闲回收再负责关闭不活跃会话。
MAX_KERNEL_INSTANCES = 64
