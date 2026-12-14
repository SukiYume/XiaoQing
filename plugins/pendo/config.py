"""Pendo 的静态默认值。"""

from typing import ClassVar


class PendoConfig:
    """Pendo插件配置类"""

    # 数据库配置
    DB_FILENAME = "pendo.db"

    # 用户设置默认值
    DEFAULT_TIMEZONE          = "Asia/Shanghai"
    DEFAULT_QUIET_HOURS_START = "23:00"
    DEFAULT_QUIET_HOURS_END   = "07:00"
    DEFAULT_DAILY_REPORT_TIME = "08:00"
    DEFAULT_DIARY_REMIND_TIME = "21:30"
    DEFAULT_CATEGORY          = "未分类"

    # 提醒配置
    REMINDER_CHECK_WINDOW_SECONDS                  = 120  # 提醒检查时间窗口（秒）
    REMINDER_CATCH_UP_SECONDS                      = 6 * 60 * 60  # 停机期间到点的提醒最多补发多久以前的
    REMINDER_CLAIM_LEASE_SECONDS                   = 120  # 原子领取后的 worker lease
    REMINDER_REPEAT_INTERVAL_SECONDS               = 300  # 未确认提醒重复间隔（秒），默认5分钟
    REMINDER_MAX_REPEATS                           = 3  # 未确认提醒最大重复次数
    REMINDER_AUTO_CONFIRM_AFTER_FINAL_SEND_SECONDS = 600
    REMINDER_STALE_AFTER_SECONDS                   = 24 * 60 * 60  # 服务长时间离线后不复活旧提醒
    REMINDER_LOG_RETENTION_DAYS                    = 90  # 已确认提醒历史保留天数
    SCHEDULED_DELIVERY_GRACE_MINUTES               = 120  # 简报、日记提醒、财务总结错过设定时刻后的补发时长

    # 主动素材（递进 xiaoqing_companion 的账本）
    COMPANION_ITEM_KEEP_SECONDS     = 2 * 60 * 60  # 日程开始或待办截止过了多久就不再让小青提
    COMPANION_BRIEFING_WAIT_MINUTES = 120  # 简报交给小青说之后在账本里的有效时长（分钟）

    # 日程配置
    EVENT_MAX_RRULE_COUNT = 365  # 重复日程最大次数

    LOG_OPERATION_RETENTION_DAYS = 90  # 操作日志保留天数
    UNDO_WINDOW_MINUTES          = 5  # 删除与编辑共享的固定可撤销窗口
    UNDO_HINT                    = f"💡 {UNDO_WINDOW_MINUTES}分钟内可用 /pendo undo 撤销"
    # 分页配置
    LIST_PAGE_SIZE = 10  # 列表分页大小

    # 搜索展示配置
    SEARCH_CONTENT_PREVIEW_LENGTH = 50  # 搜索结果内容预览长度

    # 会话配置
    SESSION_TIMEOUT_SECONDS                          = 300.0  # 会话超时时间（秒）
    SESSION_EXIT_COMMANDS: ClassVar[tuple[str, ...]] = (
        "退出",
        "exit",
        "quit",
        "cancel",
        "取消",
    )  # 退出会话的命令

    # 确认命令；“取消”属于 SESSION_EXIT_COMMANDS，会话分发前就已结束会话，不会到这里
    CONFIRM_POSITIVE: ClassVar[tuple[str, ...]] = ("yes", "y", "是", "确认")
    CONFIRM_NEGATIVE: ClassVar[tuple[str, ...]] = ("no", "n", "否")

    # 会话类型常量
    SESSION_TYPE_DIARY_TEMPLATE = "diary_template"
    SESSION_TYPE_EVENT_CONFLICT = "event_conflict"
    SESSION_TYPE_EVENT_INFO     = "event_info"
    SESSION_TYPE_TASK_ADD       = "task_add"
    SESSION_TYPE_LEDGER_ADD     = "ledger_add"

    # Web UI
    WEB_WIDGET_TOKEN_EXPIRE_SECONDS = 365 * 24 * 60 * 60
    WEB_DEMO_EXPIRE_HOURS           = 6
    WEB_DEMO_MAX_ACTIVE_SESSIONS    = 20
    WEB_DEMO_REQUESTS_PER_HOUR      = 3


# 日记模板配置
DIARY_TEMPLATES = {
    "three_good": {
        "name"   : "三件好事",
        "prompts": ["今天发生的第一件好事:", "今天发生的第二件好事:", "今天发生的第三件好事:"],
    },
    "summary": {
        "name"   : "今日总结",
        "prompts": ["今天做了什么:", "今天学到了什么:", "有什么可以改进:", "明天最重要的事:"],
    },
    "mood": {
        "name"   : "情绪记录",
        "prompts": ["今天的心情 (1-10):", "为什么会有这样的心情:", "有什么让你开心/难过的事:"],
    },
}

DIARY_MOODS = [
    {"id": "happy", "label": "开心", "emoji": "😊"},
    {"id": "calm", "label": "平静", "emoji": "😌"},
    {"id": "excited", "label": "兴奋", "emoji": "🤩"},
    {"id": "sad", "label": "难过", "emoji": "😢"},
    {"id": "angry", "label": "生气", "emoji": "😠"},
    {"id": "tired", "label": "疲惫", "emoji": "😴"},
    {"id": "anxious", "label": "焦虑", "emoji": "😰"},
    {"id": "grateful", "label": "感恩", "emoji": "🙏"},
    {"id": "neutral", "label": "普通", "emoji": "😐"},
]

MOOD_EMOJIS = {row["id"]: row["emoji"] for row in DIARY_MOODS}
MOOD_WORDS  = {
    "positive": [
        "开心",
        "高兴",
        "快乐",
        "幸福",
        "满足",
        "愉快",
        "兴奋",
        "棒",
        "好",
        "优秀",
        "成功",
        "顺利",
        "喜欢",
        "爱",
        "棒极了",
        "太好了",
        "充满希望",
    ],
    "negative": [
        "难过",
        "伤心",
        "痛苦",
        "失望",
        "焦虑",
        "压力",
        "烦恼",
        "累",
        "差",
        "糟糕",
        "失败",
        "讨厌",
        "愤怒",
        "沮丧",
        "郁闷",
        "崩溃",
        "无助",
    ],
    "calm"    : ["平静", "安宁", "放松", "舒适", "还行", "一般", "平常", "普通", "淡定", "冷静"],
    "excited" : ["激动", "兴奋", "期待", "迫不及待", "热血沸腾"],
    "angry"   : ["生气", "愤怒", "恼火", "不爽", "讨厌", "烦"],
    "tired"   : ["疲惫", "疲劳", "困", "没精神", "累瘫"],
    "anxious" : ["焦虑", "担心", "紧张", "不安", "慌"],
    "grateful": ["感恩", "感谢", "珍惜", "幸运", "被照顾"],
}
MOOD_BASE_SCORES = {
    "happy"   : 6,
    "sad"     : 5,
    "calm"    : 5,
    "excited" : 8,
    "angry"   : 3,
    "tired"   : 4,
    "anxious" : 3,
    "grateful": 7,
    "neutral" : 5,
}

# 记账分类配置
LEDGER_EXPENSE_CATEGORIES = [
    {"id": "food", "name": "餐饮", "icon": "🍜"},
    {"id": "transport", "name": "交通", "icon": "🚌"},
    {"id": "shopping", "name": "购物", "icon": "🛒"},
    {"id": "housing", "name": "居住", "icon": "🏠"},
    {"id": "entertainment", "name": "娱乐", "icon": "🎮"},
    {"id": "medical", "name": "医疗", "icon": "💊"},
    {"id": "education", "name": "教育", "icon": "📚"},
    {"id": "telecom", "name": "通讯", "icon": "📱"},
    {"id": "social", "name": "社交", "icon": "🎁"},
    {"id": "pet", "name": "宠物", "icon": "🐾"},
    {"id": "sport", "name": "运动", "icon": "🏃"},
    {"id": "service", "name": "服务", "icon": "💆"},
    {"id": "travel", "name": "旅行", "icon": "✈️"},
    {"id": "other", "name": "其他", "icon": "📌"},
]

LEDGER_INCOME_CATEGORIES = [
    {"id": "salary", "name": "工资", "icon": "💰"},
    {"id": "parttime", "name": "兼职", "icon": "💼"},
    {"id": "invest", "name": "理财", "icon": "📈"},
    {"id": "hongbao", "name": "红包", "icon": "🧧"},
    {"id": "reimburse", "name": "报销", "icon": "🧾"},
    {"id": "other", "name": "其他", "icon": "📌"},
]
