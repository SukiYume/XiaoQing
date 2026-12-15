# Pendo

Pendo 在私聊里帮你记录日程、待办、笔记、日记和账目，也会在合适的时间提醒你。日常记录和搜索直接在聊天中完成。需要集中编辑、查看统计或导入导出数据时，使用 Web 控制台。在 iPhone 上，可以用 Scriptable 小组件在主屏幕查看摘要，也可以把日程订阅到系统日历。

所有聊天命令都只能在私聊中使用，每个人只能访问自己的数据。

---

## 快速开始

先发送 `/pendo` 查看可用模块。然后添加一条日程，例如 `/pendo event add 明天9点组会，提前30分钟提醒`。添加成功后，Pendo 会显示日程 ID、时间和提醒。你可以用这个 ID 查看、修改或删除日程。ID 是 8 位十六进制短标识，多个条目的开头相同时，Pendo 会列出候选的完整 ID，请改用完整 ID。

下面是各模块的常用例子：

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

`/日程`、`/待办` 和 `/日记` 是三个快捷命令，分别使用 `event`、`todo` 和 `diary` 模块。例如，`/待办 list today` 等于 `/pendo todo list today`。

待办、账本、日记模板和日程的补充信息会分几步问你。5 分钟没有回复，这次对话会超时。发送 `退出`、`exit`、`quit`、`cancel` 或 `取消` 可以随时结束。

---

## 帮助入口

不确定怎样写命令时，从下面几个入口开始：

| 用法 | 内容 |
| --- | --- |
| `/pendo` | 显示所有模块 |
| `/pendo help <模块>` | 显示指定模块的命令和例子 |
| `/pendo help <模块> <操作>` | 显示一条命令的完整用法和示例，例如 `/pendo help ledger add` |
| `/help pendo` | 显示 Core 根据插件命令生成的完整列表 |

可以查看的模块有 `event`、`todo`、`note`、`diary`、`ledger`、`search`、`settings`、`web`、`export` 和 `import`。`confirm`、`snooze` 和 `undo` 也有帮助。`help` 也可以写成 `h`、`帮助` 或 `?`。

### 时间范围

日程、待办、笔记、日记、账本、搜索和导出的 `范围` 参数使用同一套写法，按你所在时区计算：

| 写法 | 含义 |
| --- | --- |
| `today`、`tomorrow`、`week`、`month`、`year` | 今天、明天、本周（周一到周日）、本月、本年。也可以写 `今天`、`明天`、`本周`、`本月`、`今年` |
| `last7d`、`last30d` | 从现在向前推 7 天、30 天，数字可以换成别的整数 |
| `YYYY`、`YYYY-MM`、`YYYY-MM-DD` | 某一年、某个月、某一天 |
| `MM-DD` | 今年的这一天 |
| `起..止` | 起止日期或月份，例如 `2026-05-01..2026-05-07` |

---

## 多个账号

用 `/link` 绑定的账号共用同一份 Pendo 数据，数据属于主账号。绑定方法见[绑定同一人的账号](../../docs/06-configuration.md#绑定同一人的账号)。

- 命令的回复和 `/pendo web token` 的登录码回到你发命令的账号。
- 日程和待办提醒、每日简报、日记提醒、财务总结发到主账号的私聊。
- 副账号已有的日程、待办、笔记、日记、账目并入主账号。两边都有设置时，保留主账号的。
- 副账号绑定前签发的 Widget Token 和日历订阅链接在绑定时作废，需要在绑定后重新生成。换主账号时，这些凭据照常可用。
- 有提醒或简报正在发送时，绑定会失败，等发送结束后再试一次。
- 解绑后，已经并入主账号的数据留在主账号。

---

## 日程

你可以用一句话创建日程，也可以查看、修改日程和管理提醒：

```text
/pendo event add <内容> [--force]
/pendo event record <JSON> [--force]
/pendo event list [范围] [cat:分类] [#标签]
/pendo event view <id>
/pendo event edit <id> <内容>
/pendo event delete <id>
/pendo event reminders [id|范围]
/pendo event reminders list [范围]
/pendo event reminders set <id> <提醒描述>
/pendo event reminders delete <id> <all|today|future|提醒时间>
/pendo event reminders confirm <id> [today|future|all|提醒时间]
```

`event` 也可以写成 `e`、`calendar`、`日程` 或 `事件`。`reminders delete` 中的 `delete` 可以换成 `remove` 或 `rm`。`event list` 不写范围时列出今天的日程。把 ID 写在 `list` 后面，会显示这条日程的详情。只发送 `/pendo event` 会显示日程模块的帮助。

### 单次、重复和多节点日程

日程有三种：

- **单次日程**只有一条记录。
- **重复日程**会按日期生成多次日程，每一次称为一个 occurrence。一次最多生成 365 次，已经过去的日期不会创建。
- **多节点日程**把几个时间点放在一起，例如一场会议的报名、提交材料和参会。

具体的一次日程或一个节点在数据中称为 leaf。重复日程和多节点日程用 `event_collections` 把相关 leaf 组织在一起，这组记录称为集合。集合 ID 用来操作整个集合，leaf ID 用来操作其中一次日程或一个节点。

查看 `event list` 时，节点 ID 后面会显示它所属的集合，例如 `（集合 xxxxxxxx）`。需要修改或删除整组日程时，可以直接使用这个集合 ID。日程跨越多天时，结束时间会显示日期。创建多节点日程后，Pendo 会逐行显示每个节点的 ID。

### 创建和修改

创建日程时，请使用 `event add`。Pendo 会请解析模型判断这是单次、重复还是多节点日程，并读取标题、时间、节点名称和提醒。写了日期但没有写钟点时，默认设为 09:00。没有写日期时，Pendo 会问你开始时间，直接回复即可。

模型不可用、没有配置，或者你在 1 分钟内解析超过 20 次时，会使用本地规则。

修改时，使用 `event edit <id> <原话中的修改>`，例如 `标题设为会议开始` 或 `推迟到两周后的同一时间`：

- **修改单次日程或节点**：会直接修改这条记录，保留 ID、所属集合和提醒规则。只改开始时间时，结束时间和提醒会一起移动，时长不变。如果同时写了“提前 N 提醒”，会换成新的提醒规则。
- **修改集合**：用集合 ID 可以统一修改标题、分类、地点和备注。分类会更新到所有节点，即使节点使用了其他分类。地点和标签只更新到仍使用集合原值的节点。重复日程的标题和备注也按这条规则更新到每次日程，单独修改过的内容会保留。多节点日程的集合标题和备注只改集合本身，节点名称和节点备注保持独立。

检查多节点日程是否与其他日程冲突时，会分别检查每个节点占用的时间。没有写结束时间的日程按 1 小时计算。

你还可以给已有集合增加节点，例如：

```text
/pendo event edit <集合ID> 添加一个节点，12月9日下午三点验收，提前30分钟提醒
```

必须使用多节点集合的 ID。使用节点 ID 时，Pendo 会提醒你改用集合 ID。AI 解析新节点后，插件会把新节点和提醒一起加入集合，更新集合的时间范围，并显示新节点的 ID。

新节点会使用集合的提醒规则。如果这次写了提前多久提醒，只替换新增节点的规则。每个节点始终会在开始时提醒一次，已有节点不受影响。增加节点后，可以在 5 分钟内使用 `/pendo undo` 撤销。如果新节点后来又被修改过，需要先处理后面的修改。

### 处理时间冲突

`event add` 发现时间冲突时，会列出最多 3 条冲突的日程，等你确认后再创建。回复 `yes`、`y`、`是` 或 `确认` 创建日程，回复 `no`、`n` 或 `否` 放弃。5 分钟没有回复，这次确认会超时。如果你已经知道有冲突，可以在命令末尾加上 `--force` 直接创建。

模型解析出结果时，Pendo 还会给出 `/pendo event record <JSON>`，其中已经带有 `force`。执行它会按这份结果创建日程，不再请模型解析。只有你明确同意安排重叠后，才能执行这条命令，Agent 代你操作时也一样。JSON 的字段有 `kind`（`single`、`multi_node` 或 `recurring`）、`title`、`start_time`、`end_time`、`nodes`、`rrule`、`remind_offsets`、`location`、`notes`、`category` 和 `force`，时间写成你所在时区的 `YYYY-MM-DDTHH:MM`。

如果结果来自本地规则，Pendo 无法用 JSON 完整保存原结果，就不会提供这条命令，请回复 `yes` 确认。`event record` 只用来确认冲突，创建日程时请使用 `event add`。

> [!WARNING]
> 使用集合 ID 删除日程，会删除集合中的所有节点，没有二次确认。只想删除其中一次日程或一个节点时，请使用节点 ID。删除多节点日程的最后一个节点时，集合也会一起删除。误删后请立即使用 `/pendo undo`，最多只能在 5 分钟内恢复。

---

## 待办

待办可以设置计划日期、截止时间、提醒和优先级。例如，`/pendo todo add 写周报 plan:2030-05-01 p:2` 会添加一条计划在 2030 年 5 月 1 日完成的待办：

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

`todo` 也可以写成 `task`、`t`、`待办` 或 `任务`。状态分为未完成 `open`、已完成 `done` 和已取消 `cancelled`。优先级从 1 到 5，1 最紧急，默认是 3。`undone` 会把待办恢复为未完成。`todo list` 不写参数时显示各分类的概览，`all` 显示全部匹配项，`page:n` 查看第 n 页，每页 10 条。

只发送 `todo add` 时，Pendo 会先问你要做什么，再问计划日期。回答日期时：

- 写具体日期，使用你指定的日期。
- 写 `0`，使用默认日期。按照你的时区，在 20:00 前默认为当天，从 20:00 起默认为第二天。
- 写 `无`，不设置计划日期。

截止时间、提醒、分类、优先级和标签可以在一行中直接添加，也可以以后用 `todo edit` 设置。待办用固定规则解析，不请 AI 参与。

> [!WARNING]
> `/pendo todo delete cat:分类` 会删除这个分类下的所有待办，没有二次确认。执行前先用 `/pendo todo list <分类>` 查看内容。误删后，在 5 分钟内使用 `/pendo undo`。

---

## 笔记

笔记适合保存想法或会议记录，还可以关联其他条目：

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

`note` 也可以写成 `n`、`idea`、`笔记`、`想法` 或 `灵感`。没写标题时，从正文取标题。想增加正文时使用 `append`，原有内容会保留。想关联其他条目时，可以在添加时写 `ref:条目ID`，也可以以后使用 `link`。`note list` 不写参数时显示各分类的概览。

关联内容保存在 `references` 与 `related_items` 中。查看笔记时，会列出它关联的条目，以及关联到它的笔记。聊天、Web、搜索和 Bundle（Pendo 数据的导入导出文件）都使用同样的关联信息。笔记不能关联自己，也不能关联不存在的条目。

> [!WARNING]
> `/pendo note delete cat:分类` 会删除这个分类下的所有笔记，没有二次确认。执行前先用 `/pendo note list cat:分类` 查看内容。误删后，在 5 分钟内使用 `/pendo undo`。

---

## 日记

你可以直接写日记，也可以选择模板，按问题逐步回答：

```text
/pendo diary add [日期] <内容> [weather:天气] [location:地点] [mood:心情] [score:1-10] [tags:a,b] [favorite:true]
/pendo diary template [编号|名称|模板ID]
/pendo diary list [范围] [mood:心情] [cat:分类] [#标签]
/pendo diary view [日期|ID]
/pendo diary delete <日期|ID>
```

`diary` 也可以写成 `d`、`journal` 或 `日记`。同一天可以写多篇。如果当天有多篇，按日期删除时会列出各篇日记的 ID，让你选择，不会一次全部删除。`diary list` 不写范围时列出本月。心情可以写 `happy`、`calm`、`excited`、`sad`、`angry`、`tired`、`anxious`、`grateful` 或 `neutral`。

`diary_date` 是日记属于哪一天，`entry_time` 是实际记录的时间。开头写“明天”或“后天”时，会作为正文，不会把日记记到未来。写明具体日期时，会使用你指定的日期。

没写心情时，Pendo 会根据正文判断心情和分数。在聊天里写日记，并且 `ai_consent` 为 `on` 时，由模型判断，其余情况用本地关键词规则判断，在 Web 里写日记总是用本地规则。

模板有“三件好事”“今日总结”和“情绪记录”三个，回答保存在 `template_answers` 中。如果回答完最后一题却保存失败，Pendo 会停在最后一题，并保留前面的回答，方便你再试一次。

---

## 账本

平时记账可以用 `ledger quick`。例如，`/pendo ledger quick 35.5 午饭 cat:餐饮 account:微信` 会记录一笔支出：

```text
/pendo ledger add
/pendo ledger add <金额> <描述> [cat:分类] [in|out|transfer|type:] [account:账户] [to:账户] [merchant:商户] [date:日期] [remark:备注] [currency:CNY]
/pendo ledger quick <金额> <描述> [字段...]
/pendo ledger record <JSON>
/pendo ledger list [范围] [type:] [account:] [to:] [merchant:] [cat:] [amount:min..max] [all|page:n] [ex]
/pendo ledger view <id>
/pendo ledger edit <id> <字段:值>...
/pendo ledger delete <id>
/pendo ledger summary [范围]
```

`ledger` 也可以写成 `bill`、`finance`、`记账` 或 `账单`。`ledger list` 和 `ledger summary` 不写范围时使用本月。`ledger list` 里的 `ex` 会额外显示各分类的最大单笔，`amount:20..100` 表示金额在 20 到 100 元之间。

只发送 `ledger add` 时，Pendo 会依次询问金额、描述、交易类型、账户、分类和商户。交易类型、账户和分类可以用编号选择，回复 `0`、`跳过` 或 `默认` 使用默认值。转账写 `transfer`（`type:transfer`），并用 `to:账户` 指定转入账户。金额按整数分保存在 `amount_cents` 中，统计也使用这个字段。`amount` 只用来显示金额。

`ledger record <JSON>` 用来一次保存一笔结构化账目，例如由 Agent 调用。必须填写 `amount_cents` 和 `title`，其中 `amount_cents` 是以分为单位的正整数。其他字段按下面的规则处理：

| 字段 | 规则 |
| --- | --- |
| `transaction_type` | 默认 `expense`，也就是支出 |
| `category`、`account` | 默认分别为“其他”和“现金” |
| `date` | 默认今天 |
| `currency` | 默认 CNY |
| `to_account` | 转账时必须填写，不能与转出账户相同。转账的分类默认为“转账” |
| `category_from`、`account_from` | 填写你自己已有账目的 ID，可以沿用它的分类或账户。分别不能与 `category`、`account` 同时填写 |

---

## 搜索、提醒和设置

这些命令用来查找记录、处理提醒、撤销操作和调整个人设置：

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

| 命令 | 别名 |
| --- | --- |
| `search` | `s`、`搜索`、`查找` |
| `confirm`、`snooze`、`undo` | 分别为 `确认`、`延后`、`撤销` |
| `settings` | `setting`、`config`、`设置` |
| `settings view` | `show` |
| `settings ai_consent` | `ai_privacy` |

### 搜索

筛选条件写成 `key=value` 或 `key:value`。`type` 可以是 `event`、`task`、`note`、`diary` 或 `ledger`。`status` 用于待办，取 `open`、`done` 或 `cancelled`。`transaction_type`、`account` 和 `merchant` 用于账目，`transaction_type` 取 `income`、`expense` 或 `transfer`。写了 `status` 时只搜索待办，写了 `transaction_type`、`account` 或 `merchant` 时只搜索账目，这两类条件不能同时使用。写了 `type=ledger` 时，`category` 按账目分类筛选。每次最多显示 15 条结果，重复日程只显示一条，还有更多结果时请添加条件缩小范围。

### 提醒

日程和待办提醒只会通过私聊发送给它们的所有者。收到提醒后，用 `/pendo confirm <id>` 确认，或用 `/pendo snooze <id> 10m` 延后 10 分钟。延后的时间可以写 `10m`、`30分钟`、`2小时`、`1d` 这类时长，最长 366 天，也可以写当天的 `19:00`，已经过了就算第二天。

没有确认时，插件每 5 分钟再提醒一次，最多再提醒 3 次。最后一次发送后过 10 分钟仍没有确认，就会自动结束这次提醒。距离上一次发送超过 24 小时仍没有确认的提醒，也会自动结束。

默认静默时间是 23:00～07:00。普通提醒会等到静默时间结束。优先级为 1 或 2 的待办、带有“重要”“紧急”`important` 或 `urgent` 标签的条目，以及标题里有“重要”“紧急”“会议”“截止”或 `deadline` 的条目，仍会发送。日程本身在静默时间开始时，提醒也会照常发送，避免错过。

`/pendo event reminders` 用 ⏳ 表示待发送，📩 表示已发送但没有确认，✅ 表示已确认，⌛ 表示已过期没有发送。

### 撤销

Pendo 会保留删除和编辑的撤销记录 5 分钟，但每次编辑能否恢复，还取决于记录是否完整。`/pendo undo` 默认查找最近 5 分钟内的操作，也可以写 `/pendo undo 2`，只查找最近 2 分钟。参数必须是 1～5。它一次只撤销最近一次删除或编辑，包括完成、取消待办和修改提醒，在网页中做的修改也算在内。超过 5 分钟的操作不能撤销。

### 个人设置

聊天里的 `/pendo settings` 和 Web 的“设置”页修改同一份设置。只发送 `/pendo settings` 会显示当前值。

| 设置 | 默认值 | 聊天命令 | Web |
| --- | --- | --- | --- |
| 提醒总开关 | 开 | `reminder on\|off` | 提醒通知 |
| 时区 | `Asia/Shanghai` | `timezone <IANA 时区>` | 时区 |
| 静默时段 | `23:00` 到 `07:00` | `quiet_hours <开始>-<结束>` | 静默开始、静默结束 |
| 每日简报开关 | 开 | `daily_briefing on\|off` | 每日简报 |
| 每日简报时间 | `08:00` | `daily_report <HH:MM>` | 日报时间 |
| 日记提醒时间 | `21:30` | `diary_remind <HH:MM>` | 日记提醒 |
| 日记交给外部 AI 分析 | 关 | `ai_consent on\|off` | 没有 |
| 默认分类 | `未分类` | 没有 | 默认分类 |

开关可以写 `on`、`off`、`开`、`关`、`true`、`false`、`1` 或 `0`。日程和笔记没写分类时使用默认分类。

时区是 Pendo 唯一使用的时区，日程和集合没有各自的时区。改了时区以后，已有的记录按新时区显示，时刻本身不变；之后输入的时间、“今天”、日期范围、重复日程、提醒、简报、统计、Widget 和导出也都按新时区计算。

### 隐私设置

默认 `ai_consent` 为 `off`，不会把日记正文发送给外部 AI 分析，但可以使用本地规则。发送 `/pendo settings ai_consent on`，表示允许把日记正文发送给你配置的外部 AI 服务。以后可以随时关闭。

> [!WARNING]
> `ai_consent` 只控制日记正文。日程等内容进行自然语言解析时，也可能使用已配置的外部 AI。输入敏感内容前，请了解所用 AI 服务怎样处理数据。

---

## Web 控制台

Web 控制台适合查看统计、批量编辑和导入导出数据。网页由 Core 统一提供，每个人用自己的登录码登录，只能看到自己的数据。

### 登录

```text
/pendo web status
/pendo web token
/pendo web widget-token
/pendo web widget-revoke
```

`web` 也可以写成 `webui` 或 `网页`。`widget-token` 和 `widget-revoke` 分别可以写成 `widget_token` 和 `widget_revoke`。

这些命令只会生成或撤销你自己的登录码和 Widget Token。`status` 显示网页地址和服务有没有启动。

第一次使用时：

1. 发送 `/pendo web status`，记下网页地址。
2. 发送 `/pendo web token`，从私聊中复制一次性登录码。
3. 打开网页地址，粘贴登录码。看到“总览”页就表示登录成功。

监听地址、端口和 HTTPS Cookie 在[网页服务](../../docs/06-configuration.md#网页服务)中设置，默认网址是 `http://127.0.0.1:12001`，只能在运行 Bot 的设备上打开。网页服务关闭时，`/pendo web` 的命令会提示你开启 `web.enabled`。

### 登录码与浏览器会话

`/pendo web token` 会把一次性登录码（Code）私聊发送给你。Code 在 7 天内有效，只能使用一次。登录后，会创建有效期为 7 天的浏览器会话。会话使用 HttpOnly Cookie，网页脚本不能直接读取它。

不要把 Code 交给别人，拿到它的人可以用你的身份登录。Code 和浏览器会话由 Core 只保存摘要，重启后仍在有效期内的可以继续使用。同一次登录也能打开[“小青”页](../xiaoqing_companion/README.md#小青页)，它排在侧栏工作区的最后，和日记一样在 Pendo 的内容区里打开。

在网页中退出登录会撤销当前浏览器的会话，其他浏览器不受影响。

### Widget Token

`/pendo web widget-token` 会为 Scriptable 小组件生成有效期为 365 天的 Bearer JWT。它只能读取 `/api/widget/*` 的 GET 接口，不能修改数据。接口、小组件布局和 iPhone 上的设置步骤见 [Scriptable 小组件指南](../../docs/pendo-scriptable-widget.md)。

> [!WARNING]
> 拿到 Widget Token 的人可以读取小组件接口中的个人数据，例如日程、账目和笔记。不要把它发到群里或写进公开脚本。泄露后立即发送 `/pendo web widget-revoke`，它会撤销你用当前账号签发、仍然有效的所有 Widget Token。然后重新生成 Token。

Token 记在签发它的账号名下，读取数据时再换算成这个账号当前的主账号。绑定了多个账号时，在哪个账号签发的 Token，就在哪个账号撤销。

浏览器登录和 Widget Token 都按秒计算有效期，但各自使用不同的凭据和权限。签名密钥怎样设置，见“插件设置”。

### 日历订阅

Scriptable 默认只显示小组件摘要。想在 iPhone 日历中查看所有年份的日程，请在 Web 的“设置”页的“私有日历订阅”中生成自己的链接，再添加到 iPhone 日历。这个链接能够读取日程，请不要公开。订阅链接和 Widget Token 都记在你登录或签发时使用的账号名下，解绑后读不到主账号的日程。

如果确实要把日程直接写入可编辑的日历，可以在脚本顶部开启“写入日历”方式。设置方法和清理已写入日程的方法见 [Scriptable 小组件指南](../../docs/pendo-scriptable-widget.md)。

### 演示空间

`plugins.pendo.web_demo_enabled` 设为 `true` 后，登录页的 Demo 按钮会创建一份样例数据，不用登录就能试用。每份演示数据 6 小时后清除，同时最多保留 20 份。演示空间没有日历订阅。默认关闭。

### 页面

登录后，可以使用下面的页面：

| 页面 | 可以做什么 |
| --- | --- |
| 总览 | 查看本月日程、进行中的待办、本月支出和近 30 天的日记 |
| 日程 | 管理日程、集合和提醒，可以新建单次和多节点日程。多节点日程的详情列出全部节点，重复日程的详情列出之后的 12 次。每个提醒到时间前，可以“提前确认”，停止它第一次和后续的发送，也可以“重新开启”，让它按原时间发送 |
| 待办 | 用列表和双栏总览管理待办、筛选和更改状态 |
| 记账 | 记账、管理账户、筛选账目和查看统计 |
| 笔记 | 管理笔记、分类、标签和关联条目 |
| 日记 | 按时间查看日记，编辑心情和模板回答 |
| 搜索 | 搜索所有模块 |
| 统计 | 按时段看各模块的图表，排成瀑布流：收支的走势、分类、来源、账户、单笔金额、星期分布和近 6 个月的同比环比，待办的结果、新增与收口、优先级、计划和分类，日程的密度、时段、周内热力图和分类，笔记的节奏、分类和标签，日记的字数、心情走势、心情分布和模板。上面是读数、关键洞察和全年活动日历。有多个币种时可以切换。没有数据的模块只占一行 |
| 设置 | 修改个人设置，管理日历订阅，退出登录 |
| 数据迁移 | 在“设置”页打开，导出和导入 Bundle，预览内容，查看跳过的记录和操作记录 |

重复日程只能在聊天里创建。在网页上编辑或删除重复日程的一次实例，只作用于这一次。

所有会修改数据的 Web 请求都需要 Cookie 会话和 `X-CSRF-Token`。CSRF Token 用来防止其他网站冒用你的登录发送请求。你的身份只从登录会话读取，请求中不能指定用户。

在手机上，页面使用单列布局。日程和日记的月历用紧凑的七列显示，账本的明细保持横向排列，详情窗口的操作按钮每行显示两个，并避开手机底部的安全区。

---

## 导入与导出

### 在聊天中导出

在聊天中导出时，Pendo 会生成 Markdown 档案，并通过私聊把文件发给你：

```text
/pendo export <文件名> [范围] [类型]
/pendo export 我的档案
/pendo export 工作回顾 last30d event,todo
/pendo export 账本快照 2026-03 ledger
/pendo export 本月随笔 month note,diary
```

`export` 和 `import` 也可以写成 `导出` 和 `导入`。不写范围时导出全部时间，范围除了[时间范围](#时间范围)里的写法，还可以写 `all`。类型有 `event`、`todo`（或 `task`）、`note`、`ledger` 和 `diary`，用逗号组合，不写时导出全部类型。文件名会自动加 `.md`，含空格时加英文引号。

同一个用户再次使用同一个文件名，会更新本地档案。每次文件上传读取本次导出时的内容。收到成功或失败回执后，Pendo 会释放上传副本。进程中断或收不到回执时，每日清理作业会回收已保留 24 小时的副本。

Markdown 档案适合阅读，不能直接导回 Pendo。需要备份或迁移数据时，请登录 Web，在“数据迁移”页使用 `.pendo.zip` 格式的 Bundle。发送 `/pendo import` 也会告诉你怎样打开这个页面。

### 用 Bundle 备份和迁移

“数据迁移”页的“导出”标签可以选择类别（日程、待办、笔记、日记、账本）和时间范围，预览数量后下载 `pendo-export-YYYY-MM-DD.pendo.zip`。时间范围有本周至今、本月至今、本季至今、今年至今、去年、自定义和全部时间。

Bundle 是一个 ZIP，里面有 `manifest.json` 和 `data/` 下按类型分开的 NDJSON 数据文件（每行一条 JSON，用 LF 换行）。`manifest.json` 记录格式名 `pendo-bundle`、格式版本、包的编号 `bundle_id`、导出时间、来源时区和导出范围。Bundle 没有校验和。缺少 `bundle_id` 的包会被拒绝，格式或版本不对、数据文件名不在固定列表里、有重复或加密的文件，也会被拒绝。

### 导入前先预览

在“导入”标签上传 `.pendo.zip` 后，先点“预检文件”，核对预览中的类型、数量和样例。预检会列出带文件名和行号的错误，也会提示这个备份已经导入过。确认导入前，可以勾选要导入的类别。有校验错误时，默认不允许导入，勾选“跳过校验错误的记录”后，只导入通过校验的记录。

确认导入后，页面显示本次新增、跳过和失败的记录。当前账户已有同类型 ID 或已导入同一来源时，已有记录优先，这些记录会被跳过。分批恢复时，先导入被引用的条目，再导入引用它的笔记；也可以一次勾选两类。Pendo 将关联映射到当前账户里的对应记录。包内来源 ID 重复时，预检会标出冲突文件和行号，请修正后重新上传。

服务端检查文件名、大小、条数和每条记录的字段，并在一个数据库事务中保存条目、提醒、索引与导入记录，失败时整次回滚。导入的数据都归当前登录的账户，不使用文件里的用户信息。“操作记录”标签保留最近 50 次导入和导出。

### 上限

导入与导出使用相同的上限：

| 项目 | 上限 |
| --- | --- |
| 每类数据的记录数 | 100,000 条 |
| 五类条目和日程集合共六类数据的总记录数 | 600,000 条 |
| 解压后的单个数据文件 | 50 MiB |
| 解压后的全部文件 | 100 MiB |
| 上传的 `.pendo.zip` | 100 MiB |
| `manifest.json` | 1 MiB |

Unicode 正文，以及带有中文或表情的文件名都能正常导入和导出。

---

## 备份与恢复

个人数据的备份用上面的 Bundle。整个实例的备份先停止小青，再复制 `data/pendo/` 目录。恢复时把目录放回原处再启动。目录里的文件见“数据文件”。

---

## 数据一致性

这里说明同时编辑、时间变化、提醒和字段长度怎样处理：

- **同时编辑**：在 Web 中打开完整编辑窗口时，会记录当时的版本号。如果另一个窗口先保存，旧窗口会提示冲突并保留你输入的内容。重新读取最新数据后，可以继续编辑。
- **时区**：所有时间都按你设置的时区读和显示。Markdown 按你的时区筛选日期和显示时间，具体时间会带上 UTC 偏移。Widget 日历的时间也带有偏移，手机切换时区后，日程的实际时间仍然正确。
- **提醒**：修改待办的截止时间后，会重新计算相对截止时间设置的提醒。明确清空提醒时，也会清除提醒规则。撤销删除后，条目和等待发送的提醒会一起恢复，已经发送或确认的记录会保留。
- **多种货币**：账目使用三个字母的货币代码，默认是 CNY。账本页可以输入其他三位代码，统计页可以在有账目的币种之间切换。收支、结余、分类和账户都按货币分别统计，不会直接相加。当前不支持汇率换算。总览页默认显示 CNY 走势，同时列出其他货币的汇总。Widget 的账目明细带有币种标识，摘要只算 CNY 的支出。
- **字段长度**：标题最多 200 字，分类最多 50 字，标签最多 20 字，地点最多 200 字，正文、备注和日记回答最多 50,000 字，笔记最多关联 100 个条目。

## 数据模型

Pendo 使用 SQLite，所有数据查询都按 `owner_id` 区分用户，不能读取其他用户的数据。

例如，你的时区是 `Asia/Shanghai`，输入“明天 9 点”时，Pendo 会先把它当作上海时间，再转换为 UTC 保存。显示时，再转换回你设置的时区。这里使用 `Asia/Shanghai` 这类 IANA 时区名称，能够处理夏令时等变化。

数据表、数据库连接和模块划分，见 [ARCHITECTURE.md](ARCHITECTURE.md)。

### 数据文件

Pendo 的文件都在 `data/pendo/` 下：

| 文件 | 内容 |
| --- | --- |
| `pendo.db` | 全部业务数据、Widget Token 登记和日历订阅密钥的摘要 |
| `web_token_secret.txt` | Widget Token 的签名密钥，设置了环境变量 `PENDO_WEB_TOKEN_SECRET` 时不生成 |
| `exports/<范围键>/<文件名>.md` | 聊天里导出的 Markdown 档案，每个用户一个子目录 |
| `exports/.uploads/` | 发送文件时的临时副本 |

登录码和浏览器会话不在这里，由 Core 保存。

---

## 定时任务

Pendo 按下表检查提醒、生成简报与财务总结、顺延待办和清理记录。定向消息由 Core 私聊投递。确认送达时，Pendo 将领取记录标记为完成。发送明确失败时安排重试，回执未知时等待租约到期。

| Manifest ID | 时间 | Core 投递 | 任务 |
| --- | --- | --- | --- |
| `pendo_reminders` | 每分钟 | `targeted` 私聊 | 检查日程和待办提醒 |
| `pendo_daily_briefing` | 每分钟 | `targeted` 私聊 | 检查是否到了每位用户设置的简报时间 |
| `pendo_diary_reminder` | 每分钟 | `targeted` 私聊 | 检查是否到了每位用户设置的日记提醒时间 |
| `pendo_migrate_todos` | 每小时的 05 分 | `targeted` 私聊 | 用户所在时区进入新的一天后，顺延前一天状态为 `open` 的计划待办并通知所有者。同一天不会重复顺延 |
| `pendo_prune_operation_logs` | 每天 00:15 | `silent` | 删除 90 天前的操作日志和已确认的提醒历史，清除超过 5 分钟的撤销快照，回收没有收到回执的导出副本 |
| `pendo_weekly_finance_summary` | 每分钟 | `targeted` 私聊 | 在用户所在时区的周日 21:00，发送一周财务总结 |
| `pendo_month_end_finance_summary` | 每分钟 | `targeted` 私聊 | 在用户所在时区每月最后一天的 21:00，发送当月财务总结 |
| `pendo_cleanup_demo_data` | 每 6 小时的 15 分 | `silent` | 清理过期的 Demo 数据 |

`targeted` 会把消息私聊发送给对应用户的主账号，`silent` 只处理数据，不发送消息。

简报、日记提醒和财务总结使用每位用户自己的时区。插件每分钟检查一次，到时间后处理这一天或这一周、这个月的内容。如果刚好因重启或延迟错过设定时间，之后 2 小时内仍会补发，但不会超过当天零点。设定时间在上次检查时就已经过了的，当天不补发，例如 21:30 以后才开始用 Pendo，或者把时间改成已经过去的钟点。已经加入发送队列、却因中断或失败没有发出的内容，会在 24 小时内继续按这一期的日期处理。再次发送日记提醒前，还会检查当天是否已经写了日记。财务总结在这段周期内没有账目时不发送。

每日简报列出今天的日程和待办各最多 5 项，超出的写“还有 N 项”，并列出最多 3 项逾期待办。

日程和待办提醒会记录上次检查的时间。如果 Bot 停机或处理延迟期间错过提醒，恢复后 6 小时内仍会补发，并说明晚了多久。下面两种提醒不会补发，在提醒列表中显示为“已过期（未发送）”：

- 创建时已经过期超过 2 分钟。
- 超过补发期限。

### 交给小青的主动素材

小青可以根据 Pendo 的日程、待办、每日简报和日记提醒，在私聊中主动提起相关事情。这些主动素材进入所有者的私聊账本。跨平台绑定的账号共享同一本账，Web Demo 使用独立的演示空间，不递素材。

账本关闭或没有安装 `xiaoqing_companion` 时，提醒、简报和日记提醒仍会直接发送。

- **到时间的日程和待办**：一个提醒点第一次到时间时，Pendo 会私聊发送提醒，也会把这件事交给账本。每条素材按下面的规则保存：
  - 类型使用 `event` 或 `task`，标签是 `schedule`，标题与原条目相同。
  - `detail` 包含时间、提醒点、地点和备注。如果日程与其他安排重叠，也会写明。不会包含确认命令。
  - `due_at` 是日程开始时间或待办截止时间。没有具体截止时间的待办，使用提醒时间。到期 2 小时后，素材失效，这个时间由 `COMPANION_ITEM_KEEP_SECONDS` 设置。
  - 去重键由条目和到期时间组成。同一件事有多个提醒时，只提交一次。改变到期时间后，会再次提交。未确认时的重复提醒不会再次提交。
- **每日简报**：按用户和日期去重，同一天不会重复保存。账本保存成功，或确认已经有这份简报时，Pendo 会把当天简报标记为已处理。小青可以在设置时间后的两小时内选择是否提起，时间过后就会失效。账本关闭、拒绝保存或不可用时，Pendo 直接发送简报。素材种类和标签都使用 `briefing`。
- **日记提醒**：到了日记提醒时间、当天还没写日记时，和每日简报一样交给账本，按用户和日期去重，两小时后失效。账本关闭、拒绝保存或不可用时，Pendo 直接发送日记提醒。素材种类和标签都使用 `diary`。

### 提供给其他插件的服务

- `pendo.current_items` 只给 `xiaoqing_memory` 调用，要求发起人在私聊里。它返回发起人未来两周的日程和当前的待办，供记忆整理写入“近期安排”。
- `pendo.day_summary` 只给 `xiaoqing_companion` 调用。它返回今天的日程总数、还没有开始的日程、未完成和逾期的待办，还有 `busy_now` 和 `next_event_in_minutes`，前者表示此刻是否忙碌，后者表示还有几分钟开始下一项日程。正在进行日程，或下一项会在 30 分钟内开始时，`busy_now` 为真。没有结束时间的日程按一小时计算。

---

## 插件设置

Pendo 自己的设置写在 `config.json` 的 `plugins.pendo` 下，这两项都可以不写：

| 设置 | 默认值 | 说明 |
| --- | --- | --- |
| `plugins.pendo.web_demo_enabled` | `false` | 设为 `true` 时开放[演示空间](#演示空间) |
| `plugins.pendo.ai.routes.parse` | 无 | 自然语言解析和日记情绪分析使用的模型，写模型名、链名或列表。没有配置，或者调用失败时，Pendo 用本地规则 |

模型链按顺序列出可以使用的模型，示例配置是 `deepseek-flash → glm-5.2`。是否允许外部 AI 分析日记正文，由每个用户的 `ai_consent` 设置决定。字段的完整写法见[配置参考](../../docs/06-configuration.md)。

Pendo 使用签名密钥来确认 Widget JWT 没有被修改。插件会优先读取环境变量 `PENDO_WEB_TOKEN_SECRET`，长度至少为 32 字节。没有设置时，会在数据目录的 `web_token_secret.txt` 中生成并保存一个随机密钥，重启后继续使用。改变密钥后，所有已签发的 Widget Token 会失效，需要重新生成。请保护好密钥，不要公开或提交到 Git。

Pendo 需要 `python-dateutil`、`fastapi`、`pydantic`、`PyJWT` 和 `icalendar`。按照项目说明正常安装时，这些依赖会一起安装。

---

## 排障

| 现象 | 怎么处理 |
| --- | --- |
| 只显示模块目录 | 使用 `/pendo help <模块>`，查看要使用的完整命令 |
| 没有收到提醒 | 检查提醒开关、用户时区和静默时间，确认通道能给主账号发送私聊。用 `/pendo event reminders <id>` 查看提醒的状态，⌛ 表示创建时已经过期，没有发送 |
| 日程时间不对 | 用 `/pendo settings` 核对时区。所有时间都按你的时区设置解释和显示 |
| `/pendo web` 提示网页服务没有开启 | 在 `config.json` 里把 `web.enabled` 设为 `true`，然后重启 |
| `/pendo web status` 显示没能启动 | 端口被占用时，只有网页打不开，原因写在日志的 `web.start_failed` 里。检查端口和监听地址 |
| 登录 Code 无法使用 | 重新生成 Code，并确认打开的是生成它的同一个 Pendo Web。Code 只能用一次 |
| 浏览器再次要求登录 | 会话 7 天后到期。检查浏览器有没有拦截 Cookie，以及 `web.secure_cookie` 是否与 HTTP 或 HTTPS 的访问方式一致 |
| Widget 返回 401 | 检查 Token 是否已撤销，签名密钥是否更换，以及系统时间是否正确。然后重新生成 Token |
| Bundle 导入失败 | 先检查文件并查看样例预览，再打开“数据迁移”页的“操作记录”查看原因 |
| 解析日程不准确 | 写明日期和钟点。模型不可用时 Pendo 用本地规则，能识别的说法比较少 |

---

## 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/pendo
python -m ruff check plugins/pendo
python -m mypy plugins/pendo
```

各部分怎样协作以及怎样修改代码，见 [ARCHITECTURE.md](ARCHITECTURE.md)。
