"""Pendo 的帮助文本和渲染，以及把顶层子命令交给处理函数的路由。"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final, cast

from core.sdk.router import CommandCatalogNode, resolve_catalog_invocation
from core.shared.log import LogEvent

from ..config import DIARY_TEMPLATES, PendoConfig
from ..utils.settings_utils import PLUGIN_SETTINGS_HELP_LINES
from .types import CommandMessage

log = logging.getLogger(__name__)

CommandHandler = Callable[[str, str, Any], Awaitable[CommandMessage]]

# 用户误把顶层操作写进业务子模块时，返回唯一正确入口。
TOP_LEVEL_REDIRECTS: Final[dict[str, str]] = {
    "confirm": "/pendo confirm <id>",
    "snooze" : "/pendo snooze <id> <时间>",
    "undo"   : "/pendo undo",
}

# /pendo import 的说明页和 /pendo help import 共用的三句话。
IMPORT_NO_PATH_TEXT = "聊天命令不接收本地文件路径，避免误读服务器文件或路径穿越风险"
IMPORT_TYPES_TEXT   = (
    "支持类型: event、task/todo、note、diary、ledger，以及多节点/重复日程的 event_collection"
)
IMPORT_STRATEGY_TEXT = (
    "已有同 ID 或同来源的记录会跳过，原记录不动，重复导入同一个文件也不会多出记录；"
    "预检发现无效记录时，可以选择中止或跳过这些记录"
)
# confirm/snooze 共用“提醒操作”一节，undo 的说明在“其他操作”里；其余命令的帮助节与命令同名。
_HELP_SECTION_BY_COMMAND = {"confirm": "reminder", "snooze": "reminder", "undo": "common"}

# 记录类模块的帮助在标题下列出 plugin.json 里的命令别名。
_ALIASED_SECTIONS = frozenset({"event", "todo", "note", "diary", "ledger"})
_HELP_HEADER      = "🗓️ Pendo · 个人时间与信息管理中枢"
# 日记模板的编号和名称，例如“1.三件好事 2.今日总结 3.情绪记录”
_DIARY_TEMPLATE_CHOICES = " ".join(
    f"{index}.{template['name']}" for index, template in enumerate(DIARY_TEMPLATES.values(), 1)
)

HELP_MAP = {
    "event": [
        "🗓️ 日程管理 (Event)",
        "• /pendo event add <内容> [--force] - 添加日程(AI解析单次/重复/多节点；--force 时间冲突也直接创建)",
        "  - 例: /pendo event add 3月8日下午两点，国自然截止，提前一周和一天提醒",
        "  - 例: /pendo event add 每月18号上午十点，公积金提取，重复7个月",
        "  - 例: /pendo event add 5月1日9点出发、14点入住、5月3日18点返程，杭州团建，提前2小时提醒",
        "  - 多节点事件会生成一个日程集合和多个可单独查看/编辑/删除的节点",
        "• /pendo event view <id> - 查看日程详情；集合ID显示整体，节点ID显示单个节点",
        "• /pendo event list [范围] [cat:分类] [#标签] - 查看日程",
        "  - 范围: today, tomorrow, week(本周), month(本月), year(今年), YYYY-MM-DD, YYYY-MM, last7d/last30d, start..end",
        "  - 例: /pendo event list week cat:工作",
        "  - 例: /pendo event list 2026-05-01..2026-05-07 #会议",
        "• /pendo event delete <id> - 删除单个日程/节点；传集合ID会删除整组",
        "• /pendo event edit <id> <内容> - 编辑日程",
        "  - 节点ID可像单次日程一样改标题、时间、地点、备注；提醒建议用 reminders set/delete",
        "  - 多节点/重复日程先用 view 集合ID 查看节点ID，再编辑具体节点",
        "  - 集合ID只编辑整体标题、分类、地点、备注，不修改某个节点时间",
        "  - 例: /pendo event edit a1b2c3d4 改到4月22日12:43",
        "  - 例: /pendo event edit a1b2c3d4 备注为从北京南坐G123去会场",
        "  - 例: /pendo event edit a1b2c3d4 地点改到北京南",
        "  - 例: /pendo event edit 80efbef6 标题改为FAST会议行程",
        "• /pendo event reminders [id|范围] - 查看提醒",
        "• /pendo event reminders list [范围] - 按范围查看提醒",
        "  - id 可为单次日程、重复/多节点集合ID，或单个节点ID",
        "• /pendo event reminders set <id> <描述> - 重置单个日程/节点或整组集合的提醒",
        "• /pendo event reminders delete <id> <all|today|future|提醒时间> - 删除某个或某些提醒",
        "• /pendo event reminders confirm <id> [today|future|all|提醒时间] - 提前确认某个或某些提醒",
        "  - 提醒时间支持 YYYY-MM-DD HH:MM、MM-DD HH:MM、M月D日 HH:MM",
        "  - 例: /pendo event reminders list week",
        "  - 例: /pendo event reminders set abc12345 提前1天和2小时提醒",
        "  - 例: /pendo event reminders delete abc12345 2030-06-01 09:00",
        "  - 例: /pendo event reminders delete abc12345 all",
        "  - 例: /pendo event reminders confirm abc12345 today",
    ],
    "todo": [
        "✅ 待办事项 (Todo)",
        "• /pendo todo add - 交互式添加待办，只询问内容和计划日期",
        "• /pendo todo add <内容> [plan:YYYY-MM-DD] [deadline:YYYY-MM-DDTHH:MM] [remind:YYYY-MM-DDTHH:MM[,YYYY-MM-DDTHH:MM]] [cat:分类] [p:1-5] [#标签] - 快捷添加待办，可带高级参数",
        "  - 默认计划到今天，晚上8点后自动计划到明天",
        "  - cat: 只表示文字分类，不再作为日期桶",
        "  - p:1(紧急) p:2(高) p:3(中) p:4(低) p:5(最低)",
        "  - 例: /pendo todo add 写项目周报 cat:工作 p:2 plan:2026-05-01 deadline:2026-05-01T18:00 #周报",
        "  - 例: /pendo todo add 交材料 remind:2026-05-01T09:00,2026-05-01T17:00",
        "• /pendo todo view <id> - 查看待办详情",
        "• /pendo todo list [范围|状态|分类|cat:分类|#标签] [open|done|cancelled] [p:1-5] [all|page:n] - 查看待办",
        "  - 范围: today, tomorrow, week(本周), month(本月), year(今年), YYYY-MM-DD, YYYY-MM, last7d/last30d, start..end",
        "  - /pendo todo list today - 今日待办",
        "  - /pendo todo list 2026-05-01 - 指定日期待办",
        "  - /pendo todo list cat:工作 #周报 - 工作分类下的周报标签待办",
        "  - /pendo todo list 工作 done - 工作分类已完成",
        "  - /pendo todo list 工作 p:1 - 工作分类紧急待办",
        "  - /pendo todo list cancelled - 所有分类已取消",
        "  - /pendo todo list done all - 所有分类已完成(全部)",
        "  - /pendo todo list 工作 page:2 - 工作分类第2页",
        "• /pendo todo done <id> - 完成待办",
        "• /pendo todo cancel <id> - 取消待办",
        "• /pendo todo undone <id> - 重开待办",
        "• /pendo todo delete <id|cat:分类> - 删除待办",
        "  - 例: /pendo todo delete cat:临时",
        "• /pendo todo edit <id> <内容> [plan:/deadline:/remind:/cat:/p:/#标签] - 编辑待办",
        "  - 例: /pendo todo edit abc12345 标题改为写项目周报",
        "  - 例: /pendo todo edit abc12345 deadline:2026-05-01T24:00",
    ],
    "note": [
        "📝 笔记 (Note)",
        "• /pendo note add <内容> [cat:分类] [#标签] [ref:条目ID] - 记录笔记",
        "  - 例: /pendo note add 直接折叠找脉冲星 cat:工作 #文章",
        "• /pendo note add title:<标题> content <正文> [cat:分类] [#标签] - 指定标题和正文",
        "• /pendo note add title:<标题> 后回车输入正文，再写 cat:/#标签 - 标题后直接换行写正文",
        "  - 例: /pendo note add title:我的标题 content 这里是详细正文 cat:工作 #学习",
        "  - 多行示例: /pendo note add title:会议纪要",
        "    1. 事项A",
        "    2. 事项B",
        "    cat:其他 #记录",
        "  - 例: /pendo note add 这条关联到日程 ref:80efbef6 cat:工作 #关联",
        "  - ref:条目ID 会保存为结构化 references，支持关联日程/待办/笔记/日记/账目",
        "• /pendo note list [范围|since:范围] [分类名|cat:分类] [#标签] [all|page:n] - 查看笔记",
        "  - /pendo note list - 显示所有分类概览",
        "  - 范围: today, week(本周), month(本月), year(今年), YYYY-MM, last7d/last30d, start..end",
        '  - /pendo note list 工作 - 查看"工作"分类(直接用分类名)',
        "  - /pendo note list month cat:密钥 #rustdesk - 查看本月密钥分类下的 RustDesk 笔记",
        "  - /pendo note list cat:工作 #文章 since:last30d - 查看最近30天工作文章",
        '  - /pendo note list 工作 all - 显示"工作"分类全部笔记',
        '  - /pendo note list 工作 page:2 - 显示"工作"分类第2页',
        "• /pendo note view <id> - 查看笔记详情",
        "• /pendo note edit <id> <新内容> [cat:分类] [#标签] - 编辑笔记",
        "  - 也支持 title:xxx content yyy 或 title:xxx 后换行正文 的方式重命名和修改大段内容",
        "  - 例: /pendo note edit abc12345 title:新标题 content 新正文 cat:工作 #复盘",
        "• /pendo note append <id> <追加内容> - 追加内容",
        "  - 例: /pendo note append abc12345 补充一条结论",
        "• /pendo note tag <id> #标签 - 添加标签，可一次写多个",
        "  - 例: /pendo note tag abc12345 #论文 #想法",
        "• /pendo note untag <id> #标签 - 移除标签，可一次写多个",
        "  - 例: /pendo note untag abc12345 #想法",
        "• /pendo note link <id> <关联条目ID> - 关联日程/待办/笔记等条目",
        "  - 例: /pendo note link abc12345 80efbef6",
        "• /pendo note delete <id|cat:分类> - 删除笔记",
        "  - 例: /pendo note delete cat:临时",
    ],
    "diary": [
        "📔 日记 (Diary)",
        "• /pendo diary add [日期] <内容> [weather:xxx] [location:xxx] [mood:happy] [score:1-10] [tags:a,b] [favorite:true]",
        "  - 无日期则写今天；同一天可写多篇独立条目，按记录时间排序",
        "  - 心情可用: happy/calm/excited/sad/angry/tired/anxious/grateful/neutral",
        "  - weather/location 可加引号写空格；favorite 也可写 fav",
        "  - 例: /pendo diary add 2026-05-01 今天跑步5公里 weather:晴 location:操场 mood:happy score:8 tags:运动,复盘 favorite:true",
        "• /pendo diary template [编号|名称] - 模板引导写日记",
        f"  - {_DIARY_TEMPLATE_CHOICES}",
        "• /pendo diary list [范围] [mood:情绪] [cat:分类] [#标签] - 查看日记列表(默认本月)",
        "  - 范围: today, tomorrow, week(本周), month(本月), year(今年), YYYY-MM, last7d/last30d, start..end",
        "  - 例: /pendo diary list 2026-05 mood:happy",
        "  - 例: /pendo diary list 2026-05 cat:日记 #复盘",
        "• /pendo diary view [日期|ID] - 日期查看当天所有条目，ID查看单篇",
        "• /pendo diary delete <日期|ID> - 当天多篇时需按ID删除，避免误删",
        "  - 例: /pendo diary view 2026-05-01",
        "  - 例: /pendo diary delete abc12345",
    ],
    "ledger": [
        "💰 记账 (Ledger)",
        "• /pendo ledger add - 交互式记账；金额和描述手动输入，类型/账户/分类可选编号",
        "• /pendo ledger add <金额> <描述> [cat:分类] [in|out|transfer|type:expense/income/transfer] [account:账户] [to:账户] [merchant:商户] [date:YYYY-MM-DD] [remark:备注] [currency:币种] - 快捷记账",
        "• /pendo ledger quick <金额> <描述> [cat:分类] [in|out|transfer|type:expense/income/transfer] [account:账户] [to:账户] [merchant:商户] [date:YYYY-MM-DD] [remark:备注] [currency:币种] - 快速记账",
        "  - 默认支出、分类其他、账户现金、币种CNY、日期为用户时区今天；in 标记收入，out/expense 标记支出，transfer 标记账户间转账",
        "  - account/from 表示账户，to/counter 表示转入账户，merchant/payee 表示商户",
        '  - 带空格的值可加英文双引号，例如 merchant:"星巴克 人民广场店"',
        "  - 例: /pendo ledger quick 35.5 午饭 cat:餐饮 account:微信 merchant:食堂",
        "  - 例: /pendo ledger quick 5000 工资 cat:工资 in account:招行",
        "  - 例: /pendo ledger quick 1000 还款 transfer account:微信 to:招行 date:2026-05-01",
        "• /pendo ledger list [范围] [筛选] - 查看账目",
        "  - 范围: today, week(本周), month(本月), year(今年), YYYY-MM, last7d/last30d, start..end",
        "  - 筛选: type:expense/income/transfer account:账户 to:账户 merchant:商户 cat:分类 amount:N或N..M ex all page:N",
        "  - 例: /pendo ledger list 2026-03 type:expense cat:餐饮 amount:20..100 ex",
        "  - 例: /pendo ledger list month account:微信 page:2",
        "• /pendo ledger record <JSON> - JSON 结构化记账，一次保存一笔（amount_cents 为金额的分，title 必填）",
        '  - 例: /pendo ledger record {"amount_cents":1250,"title":"早餐","category":"餐饮","account":"微信"}',
        "• /pendo ledger view <id> - 查看账目详情",
        "• /pendo ledger edit <id> <字段:值> ... - 编辑账目",
        "  - 字段: amount: title: cat/category: type: account/from: to/counter: merchant/payee: date: remark: currency:",
        "  - 例: /pendo ledger edit abc123 amount:50 cat:交通 account:微信",
        "• /pendo ledger delete <id> - 删除账目",
        "• /pendo ledger summary [范围] - 收支汇总统计",
        "  - 例: /pendo ledger summary 2026-03",
    ],
    "search": [
        "🔎 搜索 (Search)",
        "• /pendo search <关键词> [#标签] - 全文搜索(标题/内容/备注/分类)",
        "• 筛选: type=event/task/note/diary/ledger range=today/week(本周)/month(本月)/year(今年)/last7d/last30d/YYYY-MM/start..end",
        "• 待办筛选: status=open/done/cancelled",
        "• 记账筛选: transaction_type=income/expense/transfer account=<账户> merchant=<商户>",
        "• 通用筛选: category=<分类> tag=<标签>；type=ledger 时 category 按账目分类筛选",
        "  - 例: /pendo search 组会 type=event range=last30d",
        "  - 例: /pendo search 午饭 type=ledger transaction_type=expense account=微信",
        "  - 例: /pendo search 周报 type=task status=open category=工作",
        "  - 例: /pendo search 周报 #复盘",
    ],
    "reminder": [
        "⏰ 提醒操作",
        "• /pendo confirm <id> - 确认刚收到的那条提醒",
        "• /pendo snooze <id> <时间> - 延后刚收到的提醒",
        "  - 时间格式: 10m, 10min, 30分钟, 1h, 2小时, 1d, 19:00",
        "  - 例: /pendo confirm abc12345",
        "  - 例: /pendo snooze abc12345 10m",
        "• 管理未来提醒: /pendo event reminders set/delete/confirm <id> ...",
    ],
    "export": [
        "📤 导出 (Export)",
        "• /pendo export <文件名> [范围] [类型] - 导出 Markdown 并私聊发送文件",
        "  - 范围: all, today, tomorrow, week(本周), month(本月), year(今年), YYYY, YYYY-MM, YYYY-MM-DD, last7d/last30d, start..end",
        "  - 类型: all, event, todo/task, note, ledger, diary，可用逗号组合",
        "  - 文件名会自动加 .md；含空格请加英文引号",
        "  - 例: /pendo export 我的档案",
        "  - 例: /pendo export 工作回顾 last30d event,todo",
        '  - 例: /pendo export "三月 账本" 2026-03 ledger',
        "  - 例: /pendo export 账本快照 2026-03 ledger",
    ],
    "import": [
        "📥 导入 (Import)",
        "• /pendo import - 查看 Web 导入入口和支持格式",
        f"  - {IMPORT_NO_PATH_TEXT}",
        "  - 请使用 Web 数据迁移页上传 .pendo.zip，页面会先做预检再写入数据库",
        f"  - {IMPORT_TYPES_TEXT}",
        f"  - {IMPORT_STRATEGY_TEXT}",
        "  - 例: /pendo import",
        "  - 例: /pendo web token",
    ],
    "settings": ["⚙️ 设置 (Settings)", *PLUGIN_SETTINGS_HELP_LINES],
    "web"     : [
        "🌐 网页 (Web)",
        "• /pendo web token  - 生成一次性登录 Code（Code 单独发送）",
        "• /pendo web widget-token - 生成 Scriptable 小组件令牌",
        "• /pendo web widget-revoke - 吊销自己的全部小组件令牌",
        "• /pendo web status - 查看网页地址和状态",
        "  - 例: /pendo web status",
    ],
    "common": [
        "↩️ 其他操作",
        f"• /pendo undo [分钟] - 撤销最近一次删除或编辑 (最多{PendoConfig.UNDO_WINDOW_MINUTES}分钟)",
        "  - 例: /pendo undo",
        "  - 例: /pendo undo 3",
    ],
}


def help_section(name: str) -> str:
    """``HELP_MAP`` 里一节的标题和正文；处理器回复用法错误时附上它。"""
    return "\n".join(HELP_MAP[name])


def _show_help_overview(root: CommandCatalogNode) -> str:
    lines = [_HELP_HEADER, "", "🧭 可用命令"]
    lines.extend(f"• /pendo {command.name} - {command.help_text}" for command in root.children)
    lines.extend(
        [
            "",
            "💡 查看详细用法：/pendo help <命令>；完整命令码：/help pendo",
            "例: /pendo event、/pendo todo、/pendo export",
        ]
    )
    return "\n".join(lines)


def render_help(root: CommandCatalogNode, subcommand: str = "") -> str:
    """显示帮助信息；``subcommand`` 非空时显示对应命令或操作的帮助。"""

    subcommand = subcommand.lower().strip()
    invocation = resolve_catalog_invocation(root, subcommand)
    if len(invocation.chain) > 2 and not invocation.arguments:
        node = invocation.node
        return "\n".join((node.usage, node.help_text, "", "示例：", *node.examples))

    # 命令别名（calendar、task、记账…）先按命令目录换成规范命令名，再找对应的帮助节。
    is_command = len(invocation.chain) == 2 and not invocation.arguments
    command    = invocation.chain[1].name if is_command else subcommand
    name       = _HELP_SECTION_BY_COMMAND.get(command, command)
    section    = HELP_MAP.get(name)

    if section is not None:
        title, *body = section
        if name in _ALIASED_SECTIONS:
            aliases = cast(CommandCatalogNode, root.resolve_child(name)).aliases
            body    = [f"  - 别名: {', '.join(aliases)}", *body]
        return "\n".join(
            [
                _HELP_HEADER,
                "",
                "🧭 /pendo 查看总览；/pendo help <模块> 查看模块；/pendo help <模块> <操作> 查看完整参数",
                "",
                f"━━ {title.rstrip(':')}",
                *body,
            ]
        )

    if subcommand:
        return f"❌ 未知命令: {subcommand}\n\n使用 /pendo help 查看所有命令"

    return _show_help_overview(root)


class CommandRouter:
    """把规范命令名路由到对应的异步处理函数，处理函数表和命令目录一一对应。"""

    def __init__(self, root: CommandCatalogNode, handlers: Mapping[str, CommandHandler]) -> None:
        self.root     = root
        self.commands = {**handlers, "help": self._handle_help}
        catalog       = {child.name for child in root.children}
        if self.commands.keys() != catalog:
            raise ValueError(
                f"Pendo handlers and command catalog disagree: {sorted(self.commands.keys() ^ catalog)}"
            )

    async def route(self, subcommand: str, user_id: str, args: str, context: Any) -> CommandMessage:
        """执行规范名为 ``subcommand`` 的命令。"""
        log.info(LogEvent("command.route", command_name=subcommand, user_id=user_id))
        return await self.commands[subcommand](user_id, args, context)

    async def _handle_help(self, _user_id: str, args: str, _context: Any) -> CommandMessage:
        """把 help 也作为普通命令返回统一消息结构。"""
        return {"status": "success", "message": self.get_help_message(args)}

    def get_help_message(self, args: str = "") -> str:
        return render_help(self.root, args.strip())
