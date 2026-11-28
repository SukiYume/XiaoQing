# 📅 Pendo

Pendo 是 XiaoQing 的个人时间与信息管理插件，统一管理日程、待办、笔记、日记、账本、提醒、搜索和数据导入导出。聊天命令适合快速记录与查询，Web 控制台适合集中编辑、统计和批量传输，Scriptable 小组件适合展示 iPhone 主屏摘要。

全部 Pendo 命令限定为私聊场景。

---

## 🚀 快速开始

```text
/pendo
/pendo help event
/pendo event add 明天9点组会，提前30分钟提醒
/pendo todo add 写周报 plan:2030-05-01 cat:工作 p:2
/pendo note add title:会议纪要 content 讨论部署方案 cat:工作 #复盘
/pendo diary add 今天完成了项目复盘 mood:happy score:8
/pendo ledger quick 35.5 午饭 cat:餐饮 account:微信
/pendo search 组会 type=event range=last30d
```

Manifest 还提供 `/日程`、`/待办` 和 `/日记` 三个私聊快捷入口，它们分别转发到 `event`、`todo` 和 `diary` 模块。

---

## ⌨️ 帮助入口

| 用法 | 内容 |
| --- | --- |
| `/pendo` | 模块目录 |
| `/pendo help <模块>` | 指定模块的命令与示例 |
| `/help pendo` | Core 生成的 Pendo 插件目录 |

模块名包括 `event`、`todo`、`note`、`diary`、`ledger`、`search`、`settings`、`web`、`export` 和 `import`。`h`、`帮助`、`?` 是 `help` 的别名。

---

## 📅 日程

```text
/pendo event add <内容>
/pendo event record <JSON> [--force]
/pendo event list [today|tomorrow|week|month|year|YYYY-MM|start..end] [cat:分类] [#标签]
/pendo event view <id>
/pendo event edit <id> <内容>
/pendo event delete <id>
/pendo event reminders [id|范围]
/pendo event reminders list [范围]
/pendo event reminders set <id> <提醒描述>
/pendo event reminders delete <id> <all|today|future|提醒时间>
/pendo event reminders confirm <id> [today|future|all|提醒时间]
```

`e`、`calendar`、`日程`、`事件` 是 `event` 的别名，`reminder` 是 `reminders` 的别名，`remove`、`rm` 是 `reminders delete` 的别名。单次日程对应一个 leaf。重复日程和多节点日程由 `event_collections` 组织多个 leaf。集合 ID 面向整体操作，leaf ID 面向 occurrence 或单个节点。`event list` 的节点行在节点 ID 后标出所属集合 ID（`（集合 xxxxxxxx）`），整组修改或删除可以直接使用；跨天日程的结束时间带上日期。多节点创建回报逐行列出节点 ID。

新建日程统一走 `event add`：由插件的解析模型判断单次、重复还是多节点，并给出标题、时间、节点名称和提醒。只提供日期时默认 09:00。修改同样交给解析器：`event edit <id> <原话中的修改>` 按节点或单次日程 ID 原地修改（比如 `标题改为会议开始`、`推迟到两周后的同一时间`），保留节点 ID、所属集合和提醒规则，改开始时间会同步移动提醒，修改里同时写了“提前 N 提醒”时提醒规则一并换成新的；集合 ID 修改整体标题、分类、地点和备注。集合的分类、地点和标签会同步到仍沿用集合原值的节点，重复日程的标题和备注也同步到各次实例；单独改过的节点保持不变。多节点日程按每个节点自己的时间段检查冲突。

多节点集合支持追加一个或多个节点，例如 `/pendo event edit <集合ID> 添加一个节点，12月9日下午三点验收，提前30分钟提醒`。AI 解析本次新增节点，插件将节点和提醒一起写入原集合，返回新增节点 ID，并更新集合时间范围。新增节点默认继承集合的提醒规则，指令指定的提前提醒只作用于本次新增节点；准点提醒始终保留。原有节点保持原值。追加操作支持 `/pendo undo`；节点已有后续修改时会提示先处理后续操作。追加使用多节点集合 ID，单个节点 ID 会返回集合 ID 提示。

`event add` 遇到时间冲突时先返回冲突说明，等你确认后再创建；已知冲突时可在命令末尾加 `--force` 直接创建。确认时执行的是插件给出的续执行命令 `/pendo event record <JSON>`（带 `force`），按已解析好的结构化字段写入，不再调用解析模型。该命令只在你明确同意重叠安排后执行，Agent 代为操作时同样如此；`event record` 不用于手工新建日程。

---

## 📅 待办

```text
/pendo todo add
/pendo todo add <内容> [plan:YYYY-MM-DD] [deadline:YYYY-MM-DDTHH:MM] [remind:时间列表] [cat:分类] [p:1-5] [#标签]
/pendo todo list [today|open|done|cancelled|overdue|upcoming|inbox|分类] [open|done|cancelled] [p:1-5] [all|page:n]
/pendo todo view <id>
/pendo todo done <id>
/pendo todo cancel <id>
/pendo todo undone <id>
/pendo todo edit <id> <内容与字段>
/pendo todo delete <id|cat:分类>
```

`task`、`t`、`待办`、`任务` 是 `todo` 的别名。状态值为 `open`、`done` 和 `cancelled`。

空内容的 `todo add` 会启动轻量会话，依次收集待办内容与计划日期。计划日期接受具体日期、`0` 默认值或 `无`。默认日期在用户本地时间 20:00 前取当天，20:00 起取次日。截止、提醒、分类、优先级和标签可通过一行添加或 `todo edit` 设置。

---

## 📅 笔记

```text
/pendo note add <内容> [cat:分类] [#标签] [ref:条目ID]
/pendo note add title:<标题> content <正文> [cat:分类] [#标签]
/pendo note list [分类|cat:分类] [#标签] [since:范围] [all|page:n]
/pendo note view <id>
/pendo note edit <id> <新内容与字段>
/pendo note append <id> <追加内容>
/pendo note tag <id> #标签
/pendo note untag <id> #标签
/pendo note link <id> <关联条目ID>
/pendo note delete <id|cat:分类>
```

`n`、`idea`、`笔记`、`想法`、`灵感` 是 `note` 的别名。`references` 与 `related_items` 在聊天命令、Web、搜索和 Bundle 中使用同一模型。

---

## 📅 日记

```text
/pendo diary add [日期] <内容> [weather:天气] [location:地点] [mood:心情] [score:1-10] [tags:a,b] [favorite:true]
/pendo diary template [编号|名称|模板ID]
/pendo diary list [范围] [mood:心情] [cat:分类] [#标签]
/pendo diary view [日期|ID]
/pendo diary delete <日期|ID>
```

`d`、`journal`、`日记` 是 `diary` 的别名。同一天可以保存多篇日记。`diary_date` 表示归属日期，`entry_time` 表示记录时刻，模板回答保存在 `template_answers`。开头的“明天”“后天”这类词算正文，不会把日记记到未来的日期；写明的日期照用。模板日记最后一步保存失败时会话停在最后一题，前面的回答保留。

---

## 📅 账本

```text
/pendo ledger add
/pendo ledger add <金额> <描述> [cat:分类] [in|out|transfer|type:] [account:账户] [to:账户] [merchant:商户] [date:日期] [remark:备注]
/pendo ledger quick <金额> <描述> [字段...]
/pendo ledger record <JSON>
/pendo ledger list [范围] [type:] [account:] [to:] [merchant:] [cat:] [amount:min..max] [all|page:n] [ex]
/pendo ledger view <id>
/pendo ledger edit <id> <字段:值>...
/pendo ledger delete <id>
/pendo ledger summary [范围]
```

`bill`、`finance`、`记账`、`账单` 是 `ledger` 的别名。空参数的 `ledger add` 会启动多轮会话。金额和描述由用户填写，交易类型、账户和分类可按编号选择。`amount_cents` 是统计主字段，`amount` 是展示镜像。转账使用 `transaction_type=transfer`。

`ledger record <JSON>` 一次保存一笔结构化账目，供 Agent 这类调用方使用：必填 `amount_cents`（金额的分，正整数）和 `title`；`transaction_type` 默认 `expense`，`category` 默认其他，`account` 默认现金，`date` 默认今天，`currency` 默认 CNY。转账的分类默认是转账，`to_account` 必填且与转出账户不同。`category_from`、`account_from` 填本人已有账目的 ID，沿用那笔的分类、账户，与 `category`、`account` 分别二选一。

---

## ⏰ 搜索、提醒和设置

```text
/pendo search <关键词> [#标签|tag=] [type=] [range=] [status=] [category=] [transaction_type=] [account=] [merchant=]
/pendo confirm <id>
/pendo snooze <id> <10m|30分钟|1h|1d|19:00>
/pendo undo [1..5]
/pendo settings
/pendo settings reminder on|off
/pendo settings timezone Asia/Shanghai
/pendo settings quiet_hours 23:00-07:00
/pendo settings daily_report 08:30
/pendo settings daily_briefing on|off
/pendo settings diary_remind 21:30
/pendo settings ai_consent on|off
```

`s`、`搜索`、`查找` 是 `search` 的别名；`确认`、`延后`、`撤销` 分别是 `confirm`、`snooze`、`undo` 的别名；`setting`、`config`、`设置` 是 `settings` 的别名，`view` 的别名是 `show`，`ai_consent` 的别名是 `ai_privacy`。操作快照保留 5 分钟，`undo` 可将查询窗口缩小到 1～5 分钟。`ai_consent` 控制日记正文向已配置外部 AI 的发送授权，默认值为 `off`。本地规则始终可用。

日程与待办提醒通过 OneBot 私聊发送给条目所有者。

---

## 🌐 Web 控制台

### 启动与状态

```text
/pendo web start
/pendo web status
/pendo web stop
/pendo web token
/pendo web widget-token
/pendo web widget-revoke
```

`webui`、`网页` 是 `web` 的别名，`widget_token`、`widget_revoke` 是 `widget-token`、`widget-revoke` 的别名。`start` 和 `stop` 控制所有用户共享的 Web 服务，需要机器人管理员权限；其余命令普通用户可用，签发和吊销的都是自己的登录码与 Widget Token。

运行参数位于 `config/config.json`：

```json
{
  "plugins": {
    "pendo": {
      "web_enabled": true,
      "web_host": "127.0.0.1",
      "web_port": 12001,
      "web_session_cookie_secure": false,
      "web_demo_enabled": false
    }
  }
}
```

默认地址为 `http://127.0.0.1:12001`。局域网或公网监听需要 TLS 反向代理，并把 `web_session_cookie_secure` 设为 `true`。Demo 模式适用于受控的本地演示环境。

### 登录 Code 与浏览器会话

`/pendo web token` 返回一次性登录码（Code）。Code 有效期为 7 天。成功兑换后创建 7 天 HttpOnly Cookie 会话。Code 摘要与浏览器会话摘要均保存在现有 `pendo.db`，Bot 与 Web 服务重启会继续使用有效记录。

浏览器会话支持设备列表、指定设备撤销和当前会话退出。服务端保存摘要、所有者、设备标识、创建时间、到期时间与最近使用时间。

### Widget Token

`/pendo web widget-token` 返回 365 天 Bearer JWT，权限范围限定为 `/api/widget/*` 的 GET 接口。`/pendo web widget-revoke` 撤销当前用户的有效 Widget Token。浏览器会话与 Widget Token 共享秒级时间计算，分别使用独立凭据类型和权限范围。签名密钥见下文“依赖与配置”。

Widget 接口：

```text
GET /api/widget/summary?section=tasks|ledger|notes|all|auto
GET /api/widget/calendar?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD
Authorization: Bearer <widget_token>
```

摘要接口返回最多 5 条近期日程，日历接口返回最长 3660 天闭区间内的完整日程。Scriptable 脚本位于 `plugins/pendo/web/scriptable/pendo_widget.js`，在源码顶部填写 Web 地址与 Widget Token；它展示主屏摘要，并在 Scriptable App 内直接运行时把日程同步到 iOS 日历。配置方式见 [Scriptable 小组件指南](../../docs/pendo-scriptable-widget.md)，同步窗口与对账规则见 [ARCHITECTURE.md](ARCHITECTURE.md)。

### 页面

| 页面 | 主要功能 |
| --- | --- |
| Dashboard | 核心摘要 |
| Events | 日程、集合和提醒；日程详情按提醒点提供“提前确认”和“重新开启”，仅在提醒触发前可用：提前确认停止该提醒的首次与重复投递，重新开启恢复原触发时刻的待发送状态 |
| Tasks | 待办看板、筛选和状态切换 |
| Ledger | 记账、账户、筛选和统计 |
| Notes | 笔记、分类、标签和关联 |
| Diary | 日记时间线、心情和模板字段 |
| Search | 跨模块搜索 |
| Stats | 按日程、待办、账本、笔记和日记查看图表。点选全年热力图或输入日期，可查看当天各模块的记录数。 |
| Settings | 用户设置和登录设备 |
| Transfer | Bundle 导入导出、预览、冲突策略和日志 |
| 小青 | 用 QQ 登录的人自己的：私聊里在跑的和最近的 agent 任务，等他点头的待批准项（同意或不要），排着的定时任务（删除），主动素材账本的开关、收件箱和结局，她记着的关于他的那一页记忆 |

“小青”页的数据不在 Pendo 里。Pendo 在 `init` 里拿到 Core 的 `web_person` 能力，`/api/xiaoqing` 的每次请求都以浏览器会话里的 QQ 号经它调用：Core 签发这个人此刻在私聊里的当面主体，按它算出 Pendo 的能力，再经服务调用 `xiaoqing_agent`（`agent.overview`、`agent.decide_approval`、`agent.cancel_schedule`）、`xiaoqing_companion`（`companion.ledger`、`companion.switch`）和 `xiaoqing_memory`（`memory.page`）。网页上能做的就是他在私聊里能做的：同意一条待批准项时照存下来的那一次调用原样执行一次，权限按他此刻的身份，再点一次或者过期了都是 404；不提供“以后不用问”。哪个插件不在或关着，那一块显示不可用。演示空间和 Widget 令牌没有这一页。

| 路由 | 方法 | 做什么 |
| --- | --- | --- |
| `/api/xiaoqing` | GET | `{"agent", "ledger", "memory"}`，插件不在或关着的那一项是 `null` |
| `/api/xiaoqing/approvals/{编号}` | POST | 请求体 `{"approve": true\|false}`；返回 `{"state", "text"}`；不是他的、用过的、过期的 404 |
| `/api/xiaoqing/schedules/{编号}` | DELETE | 删掉他的一条定时任务；不是他的 404 |
| `/api/xiaoqing/ledger` | PUT | 请求体 `{"enabled": true\|false}`；返回开关后的账本 |

写请求和别的 Web 写请求一样要 Cookie 会话和 `X-CSRF-Token`；人只从会话取，请求里不带身份。

手机端页面保持单列内容流。Events 与 Diary 月历使用七列紧凑视图。Ledger 明细保持横向紧凑排列，分类标签与账户信息对齐。详情弹窗的操作栏按两列换行，并在底部安全区内完整显示。

Web 后端使用 FastAPI 与 uvicorn，API 前缀为 `/api`，静态前端位于 `plugins/pendo/web/static/`。

界面与 [小青观测站](../xiaoqing_life/README.md#小青观测站) 是同一套视觉：夜色底、Fusion Pixel 像素标题字、金色表示当前选择和主操作、方角与硬投影。管理台在这套视觉上使用带边框的窗口面板、读数卡和模块色标（日程紫、待办青、账本红、笔记蓝、日记粉），日记正文与置顶笔记写在米色纸页上。`css/app.css` 存放设计令牌、外壳和共用组件，每个页面另有一份 `css/<页面>.css` 只写自己的布局；图表配色由 `js/utils/palette.js` 从同一组色相令牌取值。界面里的图标（模块、时间地点标记、编辑删除、任务优先级旗标、心情和天气）都是 12×12 的像素图标，位图写在 `plugins/pendo/scripts/build_pixel_icons.py`，运行该脚本生成 `css/icons.css`。

---

## 📅 导入与导出

聊天端导出 Markdown 档案，并通过 OneBot 私聊文件消息发送：

```text
/pendo export 我的档案
/pendo export 工作回顾 last30d event,todo
/pendo export 账本快照 2026-03 ledger
/pendo export 本月随笔 month note,diary
```

`导出`、`导入` 是 `export`、`import` 的别名。`/pendo import` 返回 Web Transfer 入口说明。Transfer 页面处理 `.pendo.zip` Bundle，提供检查、样例预览、执行、跳过、覆盖、生成副本和操作日志。默认隔离导入；“跳过已有”会认本账号同类型的同 ID 记录和此前导入过的同来源记录（原记录不动），把自己的备份导回来不会重复；“覆盖”只匹配此前导入过的同来源记录，外部 ID 不能指定覆盖哪条原有记录。Bundle 包含版本化 manifest、校验和与结构化数据文件。

---

## 💾 数据一致性与恢复

- Web 完整编辑携带打开表单时的版本号。另一个窗口先保存时，旧窗口收到冲突提示并保留输入，重新读取后可继续编辑。
- 日程省略时区时使用用户设置。Markdown 日期范围与时间显示使用用户时区，具体时间保留 UTC 偏移。Widget 日历同步也保留偏移，手机改变时区后真实时刻保持一致。
- 修改任务截止时间会重算相对提醒。明确清空提醒会同步清除规则。撤销删除会一并恢复条目与待发提醒，已发送或已确认历史继续保留。
- 账目支持三字母币种代码。收支、结余、分类与账户统计按币种分组，各币种金额独立展示。系统当前没有汇率换算功能。Ledger 与 Stats 支持输入三位币种代码，默认 CNY。Dashboard 默认展示 CNY 走势，并列出其他币种汇总。Widget 按币种标注明细与摘要。
- `.pendo.zip` 每类数据最多 100,000 条，五类条目与日程集合共六类成员合计最多 600,000 条。导入与导出采用相同记录容量。单个解压成员最多 50 MiB，全部解压成员合计最多 100 MiB，上传最多 100 MiB。Unicode 正文和中文、表情文件名支持往返。

## 💾 数据模型

运行数据位于 `data/pendo/pendo.db`（SQLite）。所有业务查询按 `owner_id`（所属 QQ 用户）隔离。自然语言中的日程钟点先按用户或日程 IANA 时区解释，时间戳按 UTC 保存，展示时转换回对应 IANA 时区。表结构、连接与 schema migration 见 [ARCHITECTURE.md](ARCHITECTURE.md)。

---

## ⏰ 定时任务

| Manifest ID | 时间 | Core 投递 | 任务 |
| --- | --- | --- | --- |
| `pendo_reminders` | 每分钟 | `targeted` 私聊 | 日程与待办提醒 |
| `pendo_daily_briefing` | 每分钟 | `targeted` 私聊 | 检查用户本地每日简报时间 |
| `pendo_diary_reminder` | 每分钟 | `targeted` 私聊 | 检查用户本地日记提醒时间 |
| `pendo_migrate_todos` | 每小时的 05 分 | `targeted` 私聊 | 用户本地跨天后顺延昨日 open 计划待办并通知所有者（按日幂等） |
| `pendo_prune_operation_logs` | 每天 00:15 | `silent` | 清理过期操作日志与撤销快照 |
| `pendo_weekly_finance_summary` | 每分钟 | `targeted` 私聊 | 用户本地时区周日 21:00 的财务周报 |
| `pendo_month_end_finance_summary` | 每分钟 | `targeted` 私聊 | 用户本地时区月末 21:00 的财务月报 |
| `pendo_cleanup_demo_data` | 每 6 小时的 15 分 | `silent` | 清理过期 Demo 数据 |

每日简报、日记提醒和财务总结按每位用户自己的时区判断到期：任务每分钟运行一次，用户本地时刻一到就投递该周期。设定时刻那一分钟没跑到（重启、卡顿）时，之后 2 小时内仍会补发当天这一次，不跨零点；进程中断或投递失败后按原周期日期继续投递，日记提醒还会检查当天是否已经补写。

日程与待办提醒记录上次检查到的时刻：停机或卡顿期间到点的提醒在恢复后 6 小时内照常补发，并在消息里注明晚了多久。创建时就已过期超过 2 分钟的提醒、以及超过补发期限的提醒不再发送，在提醒列表里显示为“已过期（未发送）”。

静默任务不向任何人发送消息。

### 交给小青的主动素材

Pendo 的条目只属于所有者，素材只递进所有者私聊的 `xiaoqing_companion` 账本 `u<QQ号>`，不递进群；Web Demo 这类不是 QQ 号的所有者没有账本。账本关着或没装 `xiaoqing_companion` 时，下面的提醒和简报照常直接发出。

- **到点的日程和待办**：一个提醒点首次到点时，提醒照常私聊发出，同时把这件事递进账本：种类是条目类型（`event`、`task`），标题是条目标题，`detail` 是提醒里的事实行（时间、提醒点、地点、备注；日程和别的日程时间重叠时另写一行），不含确认命令。`due_at` 是日程开始或待办截止（没有具体时刻的待办按提醒点），过了 2 小时（`COMPANION_ITEM_KEEP_SECONDS`）就过期。去重键是条目加到期时刻：同一件事的几个提醒点只递一次，改了时间的再递一次。未确认的重复提醒不再递。
- **每日简报**：所有者的账本开着时，简报不直接发，先递进账本（种类 `briefing`，`detail` 是简报正文，`due_at` 是设定的简报时刻，所以她不受开口间隔限制），由小青用自己的口吻说。设定时刻后 2 小时（`COMPANION_BRIEFING_WAIT_MINUTES`）再看一次：她说过了，这天的简报就算发过，她说完之后本人关上账本也不补发；她正在发（聊天认领着这份简报，投递还没有结局），每分钟（`COMPANION_BRIEFING_RECHECK_SECONDS`）再看一次，直到送达确认或者认领放开；她没说（作息、预算、自检都可能拦下，发送被拒或结果未知也算），就发模板简报。账本没收下（关着、到了上限、插件不在）时，模板简报当场发出。`xiaoqing_companion` 装着、这次没答上来（超时、出错）时不当场发：她可能已经说了，每分钟再看一次；从该递的时点（设定时刻第一次递，2 小时后再递）起 5 分钟（`COMPANION_BRIEFING_GRACE_MINUTES`）仍答不上来，就发模板简报，所以账本坏了时简报最多晚 5 分钟。

---

## ⚙️ 依赖与配置

Pendo 依赖 `python-dateutil`、`fastapi`、`uvicorn`、`PyJWT`、`pydantic` 和 `starlette`。项目常规安装会包含这些运行依赖。

Web 签名 secret（用于保持 Widget JWT 签名密钥稳定）优先读取环境变量 `PENDO_WEB_TOKEN_SECRET`。未设置时，Pendo 在自己的数据目录生成并保存一个随机密钥。重启后继续使用同一密钥。自然语言解析和日记分析使用 Core AI 注册表中的 `plugins.pendo.ai.routes.parse` 模型链（发行配置为 `deepseek-flash → glm-5.2`），日记正文的外部分析受用户 `ai_consent` 设置控制。

---

## 🩺 排障

| 现象 | 检查项 |
| --- | --- |
| 命令进入模块目录 | 使用 `/pendo help <模块>` 查看完整子命令 |
| 提醒持续待办 | 检查用户设置、默认发送目标和 outbox 状态 |
| Web 启动失败 | 检查依赖、端口占用、监听地址和 Cookie 安全配置 |
| 登录 Code 校验失败 | 生成新 Code，并核对浏览器访问的 Web 实例 |
| 浏览器再次显示登录页 | 检查 Cookie、`pendo.db` 权限、服务时钟和会话期限 |
| Widget 返回 401 | 生成新 Token，或检查撤销状态与系统时间 |
| Bundle 导入失败 | 先执行检查与样例预览，再查看 Transfer 日志 |

---

## ✅ 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/pendo
python -m ruff check plugins/pendo
python -m mypy plugins/pendo
```

工程边界与数据流见 [ARCHITECTURE.md](ARCHITECTURE.md)。
