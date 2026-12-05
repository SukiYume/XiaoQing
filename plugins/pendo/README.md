# Pendo

Pendo 可以在 QQ 私聊里帮你记录日程、待办、笔记、日记和账目，也会在合适的时间提醒你。日常记录和搜索可以直接在聊天中完成。需要集中编辑、查看统计或导入导出数据时，可以使用 Web 控制台。在 iPhone 上，还可以用 Scriptable 小组件在主屏幕查看摘要。

所有聊天命令都只能在私聊中使用。每个人只能访问自己的数据。

---

## 快速开始

先发送 `/pendo` 查看可用模块。然后添加一条日程，例如 `/pendo event add 明天9点组会，提前30分钟提醒`。添加成功后，Pendo 会显示日程 ID、时间和提醒。你可以用这个 ID 查看、修改或删除日程。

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

Manifest（插件的 `plugin.json`）还提供三个私聊快捷命令。`/日程`、`/待办` 和 `/日记` 分别使用 `event`、`todo` 和 `diary` 模块。例如，`/待办 list today` 等于 `/pendo todo list today`。

---

## 帮助入口

不确定怎样写命令时，从下面三个入口开始：

| 用法 | 内容 |
| --- | --- |
| `/pendo` | 显示所有模块 |
| `/pendo help <模块>` | 显示指定模块的命令和例子 |
| `/help pendo` | 显示 Core 根据插件命令生成的完整列表 |

可以查看的模块有 `event`、`todo`、`note`、`diary`、`ledger`、`search`、`settings`、`web`、`export` 和 `import`。`help` 也可以写成 `h`、`帮助` 或 `?`。

---

## 日程

你可以用一句话创建日程，也可以查看、修改日程和管理提醒：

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

`event` 也可以写成 `e`、`calendar`、`日程` 或 `事件`。`reminders` 也可以写成 `reminder`。`reminders delete` 中的 `delete` 可以换成 `remove` 或 `rm`。

### 单次、重复和多节点日程

日程有三种：

- **单次日程**只有一条记录。
- **重复日程**会按日期生成多次日程，每一次称为一个 occurrence。
- **多节点日程**把几个时间点放在一起，例如一场会议的报名、提交材料和参会。

具体的一次日程或一个节点在数据中称为 leaf。重复日程和多节点日程用 `event_collections` 把相关 leaf 组织在一起，这组记录称为集合。集合 ID 用来操作整个集合，leaf ID 用来操作其中一次日程或一个节点。

查看 `event list` 时，节点 ID 后面会显示它所属的集合，例如 `（集合 xxxxxxxx）`。需要修改或删除整组日程时，可以直接使用这个集合 ID。日程跨越多天时，结束时间会显示日期。创建多节点日程后，Pendo 会逐行显示每个节点的 ID。

### 创建和修改

创建日程时，请使用 `event add`。插件会请解析模型判断这是单次、重复还是多节点日程，并读取标题、时间、节点名称和提醒。模型不可用时，会使用本地规则。没有写具体时间时，默认设为 09:00。

修改时，使用 `event edit <id> <原话中的修改>`，例如 `标题改为会议开始` 或 `推迟到两周后的同一时间`：

- **修改单次日程或节点**：会直接修改原来的记录，保留 ID、所属集合和提醒规则。改变开始时间时，提醒也会一起移动。如果同时写了“提前 N 提醒”，会换成新的提醒规则。
- **修改集合**：用集合 ID 可以统一修改标题、分类、地点和备注。分类会更新到所有节点，即使节点以前使用了其他分类。地点和标签只更新到仍使用集合原值的节点。重复日程的标题和备注也按这条规则更新到每次日程，单独修改过的内容会保留。

检查多节点日程是否与其他日程冲突时，会分别检查每个节点占用的时间。

你还可以给已有集合增加节点，例如：

```text
/pendo event edit <集合ID> 添加一个节点，12月9日下午三点验收，提前30分钟提醒
```

必须使用多节点集合的 ID。使用节点 ID 时，会提醒你改用集合 ID。AI 解析新节点后，插件会把新节点和提醒一起加入集合，更新集合的时间范围，并显示新节点的 ID。

新节点会使用集合的提醒规则。如果这次写了提前多久提醒，只改变新增节点的规则。每个节点始终会在开始时提醒一次，原有节点不受影响。增加节点后，可以在 5 分钟内使用 `/pendo undo` 撤销。如果新节点后来又被修改过，需要先处理后面的修改。

### 处理时间冲突

`event add` 发现时间冲突时，会先显示冲突，等你确认后再创建。如果你已经知道有冲突，可以在命令末尾加上 `--force` 直接创建。

能够完整保存解析结果时，插件会给出 `/pendo event record <JSON>`，其中已经带有 `force`。确认时会按这份结果创建日程，不再请模型解析。只有你明确同意安排重叠后，才能执行这条命令，Agent 代你操作时也一样。

如果结果来自本地规则，插件无法保证用 JSON 完整保存原结果，就不会提供这条命令，请按回复提示确认。`event record` 只用来确认冲突，创建日程时请使用 `event add`。

> [!WARNING]
> 使用集合 ID 删除日程，会删除集合中的所有节点，没有二次确认。只想删除其中一次日程或一个节点时，请使用节点 ID。误删后请立即使用 `/pendo undo`，最多只能在 5 分钟内恢复。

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

`todo` 也可以写成 `task`、`t`、`待办` 或 `任务`。状态分为未完成 `open`、已完成 `done` 和已取消 `cancelled`。优先级从 1 到 5，1 最紧急。`undone` 会把待办恢复为未完成。

只发送 `todo add` 时，Pendo 会先问你要做什么，再问计划日期。回答日期时：

- 写具体日期，使用你指定的日期。
- 写 `0`，使用默认日期。按照你的时区，在 20:00 前默认为当天，从 20:00 起默认为第二天。
- 写 `无`，不设置计划日期。

截止时间、提醒、分类、优先级和标签可以在一行中直接添加，也可以以后用 `todo edit` 设置。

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

`note` 也可以写成 `n`、`idea`、`笔记`、`想法` 或 `灵感`。想增加正文时使用 `append`，原有内容会保留。想关联其他条目时，可以在添加时写 `ref:条目ID`，也可以以后使用 `link`。

关联内容保存在 `references` 与 `related_items` 中。聊天、Web、搜索和 Bundle（Pendo 数据的导入导出文件）都使用同样的关联信息。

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

`diary` 也可以写成 `d`、`journal` 或 `日记`。同一天可以写多篇。如果当天有多篇，按日期删除时会列出各篇日记的 ID，让你选择，不会一次全部删除。

`diary_date` 是日记属于哪一天，`entry_time` 是实际记录的时间。开头写“明天”或“后天”时，会作为正文，不会把日记记到未来。写明具体日期时，会使用你指定的日期。

模板的回答保存在 `template_answers` 中。如果回答完最后一题却保存失败，Pendo 会停在最后一题，并保留前面的回答，方便你再试一次。

---

## 账本

平时记账可以用 `ledger quick`。例如，`/pendo ledger quick 35.5 午饭 cat:餐饮 account:微信` 会记录一笔支出：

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

`ledger` 也可以写成 `bill`、`finance`、`记账` 或 `账单`。

只发送 `ledger add` 时，Pendo 会一步步询问。你需要填写金额和描述，交易类型、账户和分类可以用编号选择。转账使用 `transaction_type=transfer`。金额按整数分保存在 `amount_cents` 中，统计也使用这个字段。`amount` 只用来显示金额。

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

### 提醒

日程和待办提醒只会通过 OneBot 私聊发送给它们的所有者。收到提醒后，用 `/pendo confirm <id>` 确认，或用 `/pendo snooze <id> 10m` 延后 10 分钟。

没有确认时，插件每 5 分钟再提醒一次，最多再提醒 3 次。最后一次发送后过 10 分钟仍没有确认，就会自动结束这次提醒。

默认静默时间是 23:00～07:00。普通提醒会等到静默时间结束。优先级为 1 或 2，或带有“重要”等标记的提醒仍会发送。日程本身在静默时间开始时，提醒也会照常发送，避免错过。

### 撤销

Pendo 会保留删除和编辑的撤销记录 5 分钟，但每次编辑能否恢复，还取决于记录是否完整。`/pendo undo` 默认查找最近 5 分钟内的操作，也可以写 `/pendo undo 2`，只查找最近 2 分钟。参数必须是 1～5。它一次只撤销最近一次删除或编辑，不能撤销很久以前的操作。

### 隐私设置

默认 `ai_consent` 为 `off`，不会把日记正文发送给外部 AI 分析，但仍可使用本地规则。发送 `/pendo settings ai_consent on`，表示允许把日记正文发送给你配置的外部 AI 服务。以后可以随时关闭。

> [!WARNING]
> `ai_consent` 只控制日记正文。日程等内容进行自然语言解析时，仍可能使用已配置的外部 AI。输入敏感内容前，请了解所用 AI 服务怎样处理数据。

---

## Web 控制台

Web 控制台适合查看统计、批量编辑和导入导出数据。机器人管理员启动服务后，普通用户可以用自己的登录码登录。

### 启动与状态

```text
/pendo web start
/pendo web status
/pendo web stop
/pendo web token
/pendo web widget-token
/pendo web widget-revoke
```

`web` 也可以写成 `webui` 或 `网页`。`widget-token` 和 `widget-revoke` 分别可以写成 `widget_token` 和 `widget_revoke`。

`start` 和 `stop` 控制所有人共用的 Web 服务，只有机器人管理员能使用。其他命令普通用户也能使用，只会生成或撤销自己的登录码和 Widget Token。Token 用来让小组件读取你的数据。

第一次使用时：

1. 由机器人管理员发送 `/pendo web start`。看到“服务已启动”或“服务已在运行”后继续。
2. 发送 `/pendo web token`，从私聊中复制一次性登录码。
3. 打开回复中的网址，粘贴登录码。看到 Dashboard 就表示登录成功。

Web 设置位于 `config/config.json`：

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

默认网址是 `http://127.0.0.1:12001`，只能在运行 Bot 的设备上打开。`web_enabled` 为 `true` 时，插件加载后会自动启动 Web。Demo 模式用来在本机演示，默认关闭，不要在公开环境中使用。

> [!WARNING]
> 需要从局域网或公网访问时，必须使用提供 TLS 加密的反向代理，再把 `web_session_cookie_secure` 设为 `true`。只开启这个选项不会自动提供 HTTPS。没有开启时，插件会拒绝在非本机地址启动 Web。

### 登录 Code 与浏览器会话

`/pendo web token` 会把一次性登录码（Code）私聊发送给你。Code 在 7 天内有效，只能使用一次。登录后，会创建有效期为 7 天的浏览器会话。会话使用 HttpOnly Cookie，网页脚本不能直接读取它。

不要把 Code 交给别人，拿到它的人可以用你的身份登录。Code 和浏览器会话都只把摘要保存在 `pendo.db`，Bot 或 Web 服务重启后，仍在有效期内的记录可以继续使用。

你可以查看已登录的设备，退出当前设备，也可以撤销其他设备的登录。服务端会保存会话摘要、所有者、设备标识、创建时间、到期时间和最后使用时间。

### Widget Token

`/pendo web widget-token` 会为 Scriptable 生成有效期为 365 天的 Bearer JWT。请求接口时，需要在请求头中带上这个 Token。它只能读取 `/api/widget/*` 的 GET 接口，不能修改数据。

> [!WARNING]
> 拿到 Widget Token 的人可以读取小组件接口中的个人数据，例如日程、账目和笔记。不要把它发到群里或写进公开脚本。泄露后立即发送 `/pendo web widget-revoke`，它会撤销你所有仍有效的 Widget Token。然后重新生成 Token。

浏览器登录和 Widget Token 都按秒计算有效期，但各自使用不同的凭据和权限。签名密钥怎样设置，见“依赖与配置”。

小组件使用下面两个接口：

```text
GET /api/widget/summary?section=tasks|ledger|notes|all|auto
GET /api/widget/calendar?start_date=YYYY-MM-DD&end_date=YYYY-MM-DD
Authorization: Bearer <widget_token>
```

Scriptable 默认只显示小组件摘要。想在 iPhone 日历中查看所有年份的日程，请在 Web 的「设置 → 私有日历订阅」中获取自己的链接，再添加到 iPhone 日历。这个链接能够读取日程，请不要公开。

如果确实要把日程直接写入可编辑的日历，可以在脚本顶部开启旧版同步方式。手机设置和清理旧日程的方法，见 [Scriptable 小组件指南](../../docs/pendo-scriptable-widget.md)。

### 页面

登录后，可以使用下面的页面：

| 页面 | 可以做什么 |
| --- | --- |
| Dashboard | 查看主要信息 |
| Events | 管理日程、集合和提醒。每个提醒到时间前，可以“提前确认”，停止它第一次和后续的发送。也可以“重新开启”，让它按原时间发送 |
| Tasks | 用看板管理待办、筛选和更改状态 |
| Ledger | 记账、管理账户、筛选账目和查看统计 |
| Notes | 管理笔记、分类、标签和关联条目 |
| Diary | 按时间查看日记，编辑心情和模板回答 |
| Search | 搜索所有模块 |
| Stats | 查看日程、待办、账本、笔记和日记的图表。点击全年热力图或输入日期，可以查看当天各模块的记录数 |
| Settings | 修改个人设置，管理已登录的设备 |
| Transfer | 导入和导出 Bundle，预览内容，选择冲突处理方式，查看操作记录 |
| 小青 | 查看自己的 Agent 任务、等待批准的操作和定时任务，也可以批准或拒绝操作、删除定时任务。还能查看和开关主动素材账本，查看其中的内容和处理结果，以及小青记得的关于你的信息 |

“小青”页只支持通过 QQ 登录的用户。它会使用 Core 的 `web_person` 能力，根据浏览器登录会话中的 QQ 号，查询你自己的 Agent、主动素材账本和记忆。网页操作使用你在私聊中的权限。

> [!WARNING]
> 批准操作后，Agent 会立即按照当前权限，执行之前保存的内容。批准前，请检查操作及其影响。重复批准或批准已经过期的操作时，会返回 HTTP 404。

某项服务暂时无法使用时，只会影响页面中对应的部分。这个页面需要用户的 Cookie 会话，Demo 空间和 Widget Token 使用其他权限，不能访问它。

“小青”页面使用下面的接口：

| 路由 | 方法 | 做什么 |
| --- | --- | --- |
| `/api/xiaoqing` | GET | 返回 `{"agent", "ledger", "memory"}`。某个插件没有启用或服务已关闭时，对应内容是 `null` |
| `/api/xiaoqing/approvals/{编号}` | POST | 请求体为 `{"approve": true\|false}`，返回 `{"state", "text"}`。操作不属于你、已经处理或过期时，返回 404 |
| `/api/xiaoqing/schedules/{编号}` | DELETE | 删除你的一个定时任务。任务不属于你时，返回 404 |
| `/api/xiaoqing/ledger` | PUT | 请求体为 `{"enabled": true\|false}`，返回更新后的账本 |

所有会修改数据的 Web 请求都需要 Cookie 会话和 `X-CSRF-Token`。CSRF Token 用来防止其他网站冒用你的登录发送请求。插件只从登录会话读取你的身份，请求中不能指定用户。

在手机上，页面使用单列布局。Events 和 Diary 的月历用紧凑的七列显示，Ledger 的明细保持横向排列，分类标签和账户信息对齐。详情窗口的操作按钮每行显示两个，并避开手机底部的安全区。

Web 后端使用 FastAPI 与 uvicorn，所有 API 地址以 `/api` 开头。静态前端文件位于 `plugins/pendo/web/static/`。

#### 修改页面外观

管理台与 [小青观测站](../xiaoqing_life/README.md#小青观测站) 使用同一种视觉风格：夜色背景、Fusion Pixel 像素标题、直角边框和硬投影。金色表示当前选择和主要操作。

- 管理台用带边框的面板显示内容，用数字卡片显示摘要。日程使用紫色，待办使用青色，账本使用红色，笔记使用蓝色，日记使用粉色。日记正文和置顶笔记显示在米色纸张上。
- `css/app.css` 保存共用的颜色、外观设置、页面框架和组件。每个页面的布局写在单独的 `css/<页面>.css` 中。
- 图表从 `js/utils/palette.js` 获取颜色，与页面使用同一组颜色设置。
- 模块、时间和地点、编辑和删除、优先级、心情、天气等界面图标都使用 12×12 像素图案。修改 `plugins/pendo/scripts/build_pixel_icons.py` 后，运行它生成 `css/icons.css`。

---

## 导入与导出

在聊天中导出时，Pendo 会生成 Markdown 档案，并通过 OneBot 私聊发送文件：

同一用户再次使用同一个文件名会更新本地档案。每次 QQ 上传读取本次导出时的内容。收到成功或失败回执后，Pendo 会释放上传副本。进程中断或收不到回执时，每日清理作业会回收已保留 24 小时的副本。

```text
/pendo export 我的档案
/pendo export 工作回顾 last30d event,todo
/pendo export 账本快照 2026-03 ledger
/pendo export 本月随笔 month note,diary
```

`export` 和 `import` 也可以分别写成 `导出` 和 `导入`。Markdown 档案适合阅读，不能直接导回 Pendo。需要备份或迁移数据时，请登录 Web，在 Transfer 页面使用 `.pendo.zip` 格式的 Bundle。发送 `/pendo import` 也会告诉你怎样打开这个页面。

### 导入前先预览

在 Transfer 页面中，先上传 Bundle 进行检查，再查看样例预览。确认数据正确后，选择冲突处理方式并开始导入。完成后，可以在操作记录中查看结果。

Bundle 包含格式版本、校验和与结构化数据文件。校验和用来检查文件内容是否完整。再次导入同一个 Bundle 时，默认会拒绝。确认需要重新导入后，再勾选“强制重新导入”。

导入时可以选择怎样处理冲突：

| 处理方式 | 结果 |
| --- | --- |
| 隔离导入（默认） | 为所有导入记录创建新的 ID，与原有记录分开，不会覆盖 |
| 跳过已有 | 如果账户中有相同类型、相同 ID 的记录，或之前从同一来源导入过，就跳过。原记录保持不变，重新导入自己的备份时不会重复 |
| 覆盖 | 只更新以前从同一来源导入过的记录。导入文件中的外部 ID 不能用来指定覆盖哪一条原有记录 |
| 生成副本 | 为导入的记录创建新的 ID，生成另一份数据 |

> [!WARNING]
> 选择“覆盖”会更新以前从同一来源导入的记录，导入操作不能使用 `/pendo undo` 撤销。开始前，请先导出当前数据作为备份，并检查样例和处理方式。

---

## 数据一致性与恢复

这里说明同时编辑、时间变化、提醒和大文件怎样处理：

- **同时编辑**：在 Web 中打开完整编辑窗口时，会记录当时的版本号。如果另一个窗口先保存，旧窗口会提示冲突并保留你输入的内容。重新读取最新数据后，可以继续编辑。
- **时区**：没有写时区的日程使用你的时区设置。Markdown 按你的时区筛选日期和显示时间，具体时间会带上 UTC 偏移。Widget 日历的时间也带有偏移，手机切换时区后，日程的实际时间仍然正确。
- **提醒**：修改待办的截止时间后，会重新计算相对截止时间设置的提醒。明确清空提醒时，也会清除提醒规则。撤销删除后，条目和等待发送的提醒会一起恢复，已经发送或确认的记录会保留。
- **多种货币**：账目使用三个字母的货币代码，默认是 CNY。Ledger 和 Stats 可以输入其他三位代码。收支、结余、分类和账户都按货币分别统计，不会直接相加。当前不支持汇率换算。Dashboard 默认显示 CNY 走势，同时列出其他货币的汇总。Widget 的明细和摘要也会标明货币。
- **大文件和特殊文字**：导入与导出使用相同的上限。每类数据最多 100,000 条，五类条目和日程集合共六类数据，总数最多 600,000 条。每个解压后的数据文件最多 50 MiB，全部解压后最多 100 MiB，上传文件最多 100 MiB。Unicode 正文，以及带有中文或表情的文件名都能正常导入和导出。

## 数据模型

Pendo 使用 SQLite，数据保存在 `data/pendo/pendo.db`。所有数据查询都按 `owner_id` 区分 QQ 用户，不能读取其他用户的数据。

例如，你的时区是 `Asia/Shanghai`，输入“明天 9 点”时，Pendo 会先把它当作上海时间，再转换为 UTC 保存。显示时，再转换回你设置的时区。某条日程单独设置了时区时，会使用它自己的时区。这里使用 `Asia/Shanghai` 这类 IANA 时区名称，能够处理夏令时等变化。

数据表、数据库连接和结构升级，见 [ARCHITECTURE.md](ARCHITECTURE.md)。

---

## 定时任务

Pendo 按下表检查提醒、生成简报与财务总结、顺延待办和清理记录。定向消息由 Core 私聊投递。确认送达时，Pendo 将领取记录标记为完成。发送明确失败时安排重试，回执未知时等待租约到期。

| Manifest ID | 时间 | Core 投递 | 任务 |
| --- | --- | --- | --- |
| `pendo_reminders` | 每分钟 | `targeted` 私聊 | 检查日程和待办提醒 |
| `pendo_daily_briefing` | 每分钟 | `targeted` 私聊 | 检查是否到了每位用户设置的简报时间 |
| `pendo_diary_reminder` | 每分钟 | `targeted` 私聊 | 检查是否到了每位用户设置的日记提醒时间 |
| `pendo_migrate_todos` | 每小时的 05 分 | `targeted` 私聊 | 用户所在时区进入新的一天后，顺延前一天状态为 `open` 的计划待办并通知所有者。同一天不会重复顺延 |
| `pendo_prune_operation_logs` | 每天 00:15 | `silent` | 清理过期的操作日志和撤销记录 |
| `pendo_weekly_finance_summary` | 每分钟 | `targeted` 私聊 | 在用户所在时区的周日 21:00，发送一周财务总结 |
| `pendo_month_end_finance_summary` | 每分钟 | `targeted` 私聊 | 在用户所在时区每月最后一天的 21:00，发送当月财务总结 |
| `pendo_cleanup_demo_data` | 每 6 小时的 15 分 | `silent` | 清理过期的 Demo 数据 |

`targeted` 会把消息私聊发送给对应用户，`silent` 只处理数据，不发送消息。

简报、日记提醒和财务总结使用每位用户自己的时区。插件每分钟检查一次，到时间后处理这一天或这一周、这个月的内容。如果刚好因重启或延迟错过设定时间，之后 2 小时内仍会补发，但不会超过当天零点。已经加入发送队列、却因中断或失败没有发出的内容，会在 24 小时内继续按照原来的日期处理。再次发送日记提醒前，还会检查当天是否已经写了日记。

日程和待办提醒会记录上次检查的时间。如果 Bot 停机或处理延迟期间错过提醒，恢复后 6 小时内仍会补发，并说明晚了多久。下面两种提醒不会补发，在提醒列表中显示为“已过期（未发送）”：

- 创建时已经过期超过 2 分钟。
- 超过补发期限。

### 交给小青的主动素材

小青可以根据 Pendo 的日程、待办和每日简报，在私聊中主动提起相关事情。这些内容称为主动素材，只放入所有者自己的 `xiaoqing_companion` 账本 `u<QQ号>`，不会放入群账本。不是以 QQ 号登录的用户没有这个账本，例如 Web Demo 用户。

账本关闭或没有安装 `xiaoqing_companion` 时，提醒和简报仍会直接发送。

- **到时间的日程和待办**：一个提醒点第一次到时间时，Pendo 会私聊发送提醒，也会把这件事交给账本。每条素材按下面的规则保存：
  - 类型使用 `event` 或 `task`，标签是 `schedule`，标题与原条目相同。
  - `detail` 包含时间、提醒点、地点和备注。如果日程与其他安排重叠，也会写明。不会包含确认命令。
  - `due_at` 是日程开始时间或待办截止时间。没有具体截止时间的待办，使用提醒时间。到期 2 小时后，素材失效，这个时间由 `COMPANION_ITEM_KEEP_SECONDS` 设置。
  - 去重键由条目和到期时间组成。同一件事有多个提醒时，只提交一次。改变到期时间后，会再次提交。未确认时的重复提醒不会再次提交。
- **每日简报**：按用户和日期去重，同一天不会重复保存。账本保存成功，或确认已经有这份简报时，Pendo 会把当天简报标记为已处理。小青可以在设置时间后的两小时内选择是否提起，时间过后就会失效。账本关闭、拒绝保存或不可用时，Pendo 直接发送简报。素材种类和标签都使用 `briefing`。
- **查询今天是否忙碌**：`xiaoqing_companion` 整理用户当前状态时，会通过只读服务 `pendo.day_summary` 查询日程总数、还没有开始的日程、未完成和逾期的待办。它还会返回 `busy_now` 和 `next_event_in_minutes`，前者表示此刻是否忙碌，后者表示还有几分钟开始下一项日程。正在进行日程，或下一项会在 30 分钟内开始时，`busy_now` 为真。没有结束时间的日程按一小时计算。

---

## 依赖与配置

Pendo 需要 `python-dateutil`、`fastapi`、`uvicorn`、`PyJWT`、`pydantic`、`starlette` 和 `icalendar`。按照项目说明正常安装时，这些依赖会一起安装。

Pendo 使用签名密钥来确认 Widget JWT 没有被修改。插件会优先读取环境变量 `PENDO_WEB_TOKEN_SECRET`，长度至少为 32 字节。没有设置时，会在数据目录的 `web_token_secret.txt` 中生成并保存一个随机密钥，重启后继续使用。改变密钥后，以前的 Widget Token 会失效，需要重新生成。请保护好密钥，不要公开或提交到 Git。

自然语言解析和日记分析使用 Core AI 中的 `plugins.pendo.ai.routes.parse` 模型链。模型链按顺序列出可以使用的模型，发行配置是 `deepseek-flash → glm-5.2`。是否允许外部 AI 分析日记正文，由每个用户的 `ai_consent` 设置决定。

---

## 排障

| 现象 | 怎么处理 |
| --- | --- |
| 只显示模块目录 | 使用 `/pendo help <模块>`，查看要使用的完整命令 |
| 没有收到提醒 | 检查提醒开关、用户时区和静默时间，确认 OneBot 能给这个用户发送私聊。仍没有收到时，查看 `reminder_logs` 和发送日志 |
| Web 启动失败 | 查看回复中的原因，再检查依赖、端口、监听地址和 Cookie 安全设置 |
| 登录 Code 无法使用 | 重新生成 Code，并确认打开的是生成它的同一个 Pendo Web |
| 浏览器再次要求登录 | 检查 Cookie、`pendo.db` 的访问权限、服务器时间和登录有效期 |
| Widget 返回 401 | 检查 Token 是否已撤销，签名密钥是否更换，以及系统时间是否正确。然后重新生成 Token |
| Bundle 导入失败 | 先检查文件并查看样例预览，再打开 Transfer 的操作记录查看原因 |

---

## 开发验证

在仓库根目录运行：

```bash
python -m pytest -q tests/plugins/pendo
python -m ruff check plugins/pendo
python -m mypy plugins/pendo
```

各部分怎样协作以及怎样修改代码，见 [ARCHITECTURE.md](ARCHITECTURE.md)。
