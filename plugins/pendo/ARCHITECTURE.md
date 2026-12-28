# Pendo 架构

Pendo 是一个内置插件，位于 `plugins/pendo/`，由 Core 按 `plugin.json` 加载。这份文档面向要修改它的人，说明目录、命令和网页怎样共用同一套业务代码，以及数据库、提醒投递、账号绑定迁移和 Web 接口的实现。命令、设置和数据上限见[用户操作](README.md)，这里不重复。

你可以在聊天窗口中创建一条日程，再到网页上修改，最后由定时任务发出提醒。这三个入口使用相同的业务服务，也读写同一个 SQLite 数据库。下面沿着一条请求的处理过程，说明各部分怎样协作、怎样避免重复写入，以及怎样确认消息已经发送。

> [!TIP]
> 第一次修改 Pendo 时，先看“目录结构”“运行时分层”和“命令路由”。然后根据要修改的内容，查看数据库、提醒、Web 或导入导出章节。

## 目录结构

```text
plugins/pendo/
├── plugin.json              插件清单：命令、定时任务、网页入口、服务和依赖
├── main.py                  生命周期、命令入口、定时任务入口、对外服务和账号迁移入口
├── config.py                静态默认值、日记模板、心情词典、记账分类
├── commands/
│   ├── operations.py        /pendo confirm、snooze、undo
│   ├── scheduled.py         提醒投递、简报、日记提醒、财务总结、待办顺延、数据清理
│   ├── session.py           多轮会话的分发
│   └── settings.py          /pendo settings
├── core/
│   ├── router.py            帮助文本，把子命令路由到处理函数，校验与命令目录一致
│   ├── types.py             CommandMessage 和 PendoServices
│   └── exceptions.py        业务异常
├── handlers/
│   ├── event.py             日程命令
│   ├── event_editing.py     日程编辑指令的解析
│   ├── event_views.py       日程和集合的详情文本
│   ├── event_support.py     提醒状态和消息的格式化
│   ├── task.py              待办命令
│   ├── note.py              笔记命令
│   ├── diary.py             日记命令和模板会话
│   ├── ledger.py            账本命令
│   ├── search.py            搜索命令
│   └── web.py               /pendo web
├── models/
│   ├── item.py              五类条目的数据类
│   └── event_record.py      event record 的 JSON 输入模型
├── services/
│   ├── item_operations.py   条目和日程集合的新建、修改、删除
│   ├── db.py                Database：连接、事务、查询、全文索引、撤销
│   ├── db_schema.py         建表、索引、触发器
│   ├── db_reminders.py      提醒队列、租约、周期投递 outbox
│   ├── db_auth.py           账号绑定迁移和 Widget Token 登记
│   ├── event_graph.py       读取日程及其集合
│   ├── event_collection_mutations.py  集合编辑和撤销的事务
│   ├── reminder.py          领取提醒、静默时段、冲突检测
│   ├── ai_parser.py         模型解析日程和日记情绪
│   ├── rule_parser.py       本地规则解析
│   └── exporter.py          Markdown 导出
├── utils/                   db_ops、error_handlers、formatters、identifiers、settings_utils、time_utils、validators
├── scripts/
│   └── build_pixel_icons.py 生成 Web 图标样式表
└── web/
    ├── server.py            create_app：FastAPI 应用
    ├── deps.py              数据库和当前用户
    ├── auth.py              Widget JWT 的签发和核对
    ├── utils.py             接口共用的查询校验和日期换算
    ├── api/                 HTTP 路由
    ├── analytics/           各页面的统计和概览
    ├── services/            Bundle 读写、导入规范化、演示空间
    ├── scriptable/
    │   └── pendo_widget.js  iPhone 的 Scriptable 脚本
    └── static/              单页应用的页面、样式和脚本
```

## 设计目标

修改代码时，请保持下面的规则：

- 聊天、Web 和定时任务使用相同的数据模型与数据库，不能各自保存一份。
- 每条业务数据都按 `owner_id` 区分用户，用户只能访问自己的数据。
- 用户设置里的 IANA 时区（默认 `Asia/Shanghai`）是唯一的时区。时间戳按 UTC 保存，输入、显示和日期边界都按用户时区计算。
- 数据库在插件加载时打开，在关闭时释放。网页的监听端口和登录由 Core 负责。
- 外部输入在路由、数据模型和写入数据库时检查。
- 定时消息先保存到持久化的 outbox，再根据发送回执更新状态。outbox 是数据库中的待发送记录，重启后仍然存在。
- Widget Token 只登记编号、有效期和撤销状态，不保存完整 Token。

## 运行时分层

一条聊天命令先由 Core 找到 Pendo，再由 `main.py` 交给对应的处理器。处理器读取参数后，通过业务服务读写数据库。Web 和定时任务最终也使用同一个数据库：

```mermaid
flowchart TD
    A["Core: plugin.json / Context / Scheduler"] --> B["main.py: lifecycle and entrypoints"]
    B --> C["CommandRouter: catalog-backed routing"]
    C --> D["handlers: event / task / note / diary / ledger / search / web"]
    D --> E["services: database / reminder / exporter / AI / event graph"]
    E --> F["SQLite: data/pendo/pendo.db"]
    B --> G["commands/scheduled.py"]
    G --> E
    A --> H["web/server.py: FastAPI app on the Core web service"]
    H --> I["web/api and web/services"]
    I --> E
```

修改功能时，根据下表找到对应代码：

| 层 | 负责什么 |
| --- | --- |
| `main.py` | 插件的启动和关闭、Core 入口，以及命令和定时任务的连接 |
| `core/` | Pendo 的数据类型、异常、帮助文本和命令路由 |
| `commands/` | 提醒确认、延后和撤销，个人设置，多轮会话，以及定时任务的处理顺序 |
| `handlers/` | 解析各模块的命令，调用业务功能，组织回复 |
| `models/` | 条目的数据类和可选值，以及结构化日程的输入模型 |
| `services/` | 条目的新建、修改和删除，以及数据库、提醒、日程关系、导出、AI 解析 |
| `utils/` | 输入检查、格式化、时区、设置和数据库辅助函数 |
| `web/` | FastAPI 路由、Widget 令牌、统计、Bundle 导入导出、演示空间和静态单页应用 |

## 生命周期所有权

`main.init()` 打开 `context.data_dir/pendo.db`，数据目录是 Core 分配的 `data/pendo/`。`Database` 设置连接，并按“Schema”一节初始化表结构。程序中只发布这一个共用的数据库实例，已有实例时加载失败，并关闭刚打开的数据库。

业务服务在第一次使用时创建，保存在 `context.state["pendo_services"]` 中，供命令和回调使用。`PendoServices` 列出这些服务：数据库、AI 解析器、提醒服务、导出服务和各个处理器。

关闭小青时，Core 先停网页服务，再调用 `main.shutdown()`。它取消发布共用的数据库实例，关闭这个数据库登记过的所有 SQLite 连接，再清除 Context 中的业务服务。

## 命令路由

例如，你发送 `/pendo todo add 写周报`，Core 先根据 `plugin.json` 找到 Pendo 的 `handle()`。Pendo 再用 Core 的 `resolve_context_subcommand` 按命令目录找到 `todo`，把剩余内容交给 `TaskHandler`。命令目录里没有的词，Pendo 回复未知命令的固定提示。因此，帮助、别名、用法和命令路由都来自同一份 `plugin.json`。

下面展示一条待办命令从发送到返回结果的过程：

```mermaid
sequenceDiagram
    participant U as user
    participant C as Core Router
    participant M as pendo.main
    participant R as CommandRouter
    participant H as Handler
    participant D as Database
    U->>C: /pendo todo add ...
    C->>M: handle(request, context)
    M->>R: route(todo, owner_id, args)
    R->>H: TaskHandler.handle(...)
    H->>D: transaction / query
    D-->>H: model or result
    H-->>M: CommandMessage
    M-->>C: message segments
    C-->>U: private reply
```

`main._build_command_router()` 为每次请求建立 `CommandRouter`，处理函数表里的顶层命令必须与命令目录的子命令一一对应，不一致时 `CommandRouter` 在构造时抛出错误。Core 按命令目录解析别名，处理器收到的是命令词之后的原文，所以更深一层的别名要在 `plugin.json` 和处理器里同时处理。

处理器返回 `CommandMessage`。`main.handle(request, context)` 把业务结果转成带 `CommandOutcome` 的消息段。成功创建记录时，`record_id` 取自处理器返回的 `item_id`。Pendo 提供业务错误的公开说明，Core 为意外错误记录诊断和请求号。

快捷命令 `/日程`、`/待办` 和 `/日记` 是 `plugin.json` 里 `event`、`todo`、`diary` 三个节点声明的快捷词（`shortcuts`）。Core 匹配到快捷词时，把到这个节点的路径补在参数前面再交给 `handle()`，所以 `/待办 list` 和 `/pendo todo list` 走同一个节点，子命令、别名和 `effect` 只声明一份：`/待办 list` 是查询、`/待办 delete` 是删除。用户再次发送明确的 `/pendo` 或快捷命令时，`handle()` 会先结束正在进行的 Pendo 会话，哪些词算快捷命令从命令目录里读。

帮助文本集中在 `core/router.py` 的 `HELP_MAP`，`confirm` 和 `snooze` 共用 `reminder` 一节，`undo` 在 `common` 一节。日程、待办、笔记、日记和账本几节在标题下列出 `plugin.json` 里这条命令的别名，声明了快捷词的再列出快捷入口。`/pendo help <模块> <操作>` 直接读取命令目录里该节点的用法和示例。

## Session 流程

如果你只发送 `/pendo todo add`，Pendo 会依次询问内容和计划日期。待办、账本、日记模板和日程补充信息等多步操作都使用 Core Session（多轮会话）：

1. 处理器创建 Session，并设置 `plugin_name=pendo`，超时是 `SESSION_TIMEOUT_SECONDS`（300 秒）。
2. Session 保存正在进行的操作、当前步骤和已经填写的内容。会话类型有 `diary_template`、`event_conflict`、`event_info`、`task_add` 和 `ledger_add`。
3. 同一用户在同一聊天中的后续消息，由 Core 按顺序处理。
4. `main.handle_session()` 先处理退出词（`SESSION_EXIT_COMMANDS`），再把消息交给 `commands/session.py`。
5. 对应模块检查这一步的输入，并更新会话。
6. 操作完成、用户退出、会话超时或状态无法使用时，结束 Session。

一行命令、多步会话和网页最终使用相同的数据检查和写入代码。

## 条目的写入

`services/item_operations.py` 统一处理条目和日程集合的新建、修改和删除，聊天命令和网页接口都调用它：

| 函数 | 负责什么 |
| --- | --- |
| `create_item`、`create_collection` | 补全没写的字段，校验后写入 |
| `update_item`、`update_collection` | 合并修改，带上受影响的字段，检查版本并记录撤销内容 |
| `delete_item` | 软删除并记录撤销内容。删除多节点日程的最后一个节点时，集合一起删除 |
| `new_item_defaults` | 给网页的新建表单提供默认的计划日期和分类 |
| `derive_title` | 从正文得到笔记标题 |

处理器只解析文字和组织回复，网页接口只核对请求字段和返回 JSON。新的默认值或联动规则加在这个文件里，两边会一起生效。传进来的时间字段先在这里换成 UTC（见“时间与金额”），之后的合并、联动和写库都用 UTC。

有几处直接调用 `Database`：删除整个集合、按分类删除待办和笔记、提醒的确认和延后、按选择删除提醒、`/pendo undo` 恢复快照、笔记的查看时间、Bundle 导入和待办顺延。它们各自在数据库事务里完成，需要撤销的操作自己写操作日志。

默认值和联动规则如下：

- 日程和笔记没写分类时，使用设置里的默认分类。笔记没写标题时，从正文取标题。
- 待办没写计划日期时默认当天，用户时区 20:00 起默认第二天。明确写成空值表示还没安排。
- 日记没写心情时按本地规则判断。聊天里用户允许把日记交给 AI 时，`DiaryHandler` 先请模型判断，失败时退到本地规则。
- 只改日程的开始时间时，保持时长和提前提醒。
- 新建账目没写分类时，沿用所有者同方向、同摘要（`title` 完全相同）的账目里用得最多的分类，记成“其他”的不算，次数相同取账目日期最近的一笔用的，由 `Database.usual_ledger_category` 查询。没有这样的账目时，取调用方随账目字段另带的 `category_guess`（聊天命令的 `guess:`，不入库），也没有就记为“其他”。
- 账目的方向和分类独立编辑，清空分类记为“其他”。修改金额时，整数分和元值在同一次写入中更新。
- 修改笔记的关联时，只核对新加的条目。引用过已删除条目的笔记仍能编辑。

## 业务处理器

需要修改某个模块时，先找到对应的处理器：

| 处理器 | 负责什么 |
| --- | --- |
| `EventHandler` | 日程、集合、节点、重复规则和提醒 |
| `TaskHandler` | 添加、查看、修改和删除待办，也处理状态、计划日期、截止时间和多步添加 |
| `NoteHandler` | 笔记、分类、标签、引用和关联条目 |
| `DiaryHandler` | 日记、模板回答、心情、评分和收藏 |
| `LedgerHandler` | 方向、金额、摘要、分类、日期和收支统计 |
| `SearchHandler` | 全文搜索，以及按类型等条件筛选 |
| `WebHandler` | 签发一次性登录 Code 和 Widget Token，撤销 Widget Token，显示网页地址和状态 |

日程用模型解析，日记情绪在用户授权后请模型判断，待办、笔记、账本和搜索用固定规则解析命令。处理器共用 `utils/db_ops.py` 的 `DbOpsMixin`，它读取用户时区和条目、核对类型和所有者，并转交 `item_operations` 写入。时间范围的写法由 `utils/time_utils.py` 的 `parse_time_range` 统一解析，`looks_like_time_range` 判断一个词是不是范围的写法。

日程功能较多，分成四个文件：

- `event.py`：命令入口、列表、删除、集合修改、提醒操作，以及协调其他模块。
- `event_editing.py`：修改单条日程和其中的字段。
- `event_views.py`：查询和显示日程详情。
- `event_support.py`：创建、修改、冲突和提醒列表的回复文字，以及提醒状态，其他日程模块共用。

## SQLite 存储

`Database` 集中管理业务数据、搜索和事务。它组合了 `WebAuthRepositoryMixin` 和 `ReminderRepositoryMixin`，前者登记和核对 Widget Token，后者保存提醒和周期投递的领取状态。

### 连接与事务

数据库事务会把相关修改放在一起。例如，修改日程时间和更新提醒要么一起完成，要么都不生效。数据库连接按下面的规则使用：

- 每个工作线程使用自己的 SQLite 连接，不与其他线程共用。
- 所有连接使用磁盘回滚日志（`journal_mode=DELETE`）和外键检查。合并账号时，身份库和 Pendo 库要在同一个事务里提交，SQLite 需要两边都用这种日志。读取和写入会互相等待，使用 Python `sqlite3` 默认的 5 秒 busy timeout（等待锁的时间）。
- `Database` 登记打开过的连接。关闭插件时逐个关闭这些连接。
- 写入使用显式事务和数据库锁，避免只完成一部分修改。嵌套事务用 SAVEPOINT。
- 条目、日程集合和用户设置都有 `version` 字段。保存时检查版本，可以发现其他人已经修改了数据，这称为乐观并发控制。

### Schema

Schema 是数据库的表结构。主要表如下：

| 表 | 保存什么 |
| --- | --- |
| `items` | 日程 leaf、待办、笔记、日记和账本的主要记录。leaf 指一次日程或一个节点 |
| `items_fts` | `items` 的全文索引（FTS5），索引标题、正文、标签和分类 |
| `event_collections` | 重复日程和多节点日程的集合，一个集合包含多个日程 leaf |
| `reminder_logs` | 每个提醒点一行：待发送、领取、重试、发送和确认记录 |
| `scheduled_delivery_outbox` | 简报、日记提醒和财务总结的待发送记录，以及每位用户的发送结果 |
| `scheduler_heartbeats` | 上次检查提醒、简报、日记提醒和财务总结的时间 |
| `operation_logs` | 编辑和删除操作的审计记录，以及撤销需要的旧数据 |
| `user_settings` | 每位用户的时区、静默时间、简报、日记提醒和默认分类，`settings_json` 保存开关和 AI 授权，另有版本号 |
| `transfer_logs`、`imported_bundles` | Bundle 导入导出记录，以及已经导入的 Bundle |
| `calendar_subscriptions` | 每个账户的私有日历订阅密钥摘要 |
| `widget_token_registry` | Widget Token 的 ID、有效期和撤销状态 |

`services/db_schema.py` 定义完整的表结构。启动时在一个事务中创建缺少的表和索引，并按当前定义重建触发器，失败时一起撤销。初始化不会给已有的表补列，运行时只读写当前结构。

四个触发器保持集合头与节点一致：节点插入、删除或移动时，重新计算集合的 `start_time` 和 `end_time`；节点的其他字段变化时，集合的版本加一，让旧的编辑窗口收到冲突。

### 时间与金额

库里的完整时间是精确到秒、偏移为 `+00:00` 的 ISO 字符串，`Database` 写入前用 `require_canonical_utc_storage` 核对，不接受别的写法。`plan_date`、`diary_date` 和 `ledger_date` 只表示日期，不包含时间。

`user_settings.timezone` 是唯一的时区，`TimezoneHelper.get_user_timezone` 读取它，没设置过的用户是 `Asia/Shanghai`。日程和集合不保存时区。用户改了时区，库里的时刻不变，之后的显示、输入、“今天”和日期边界、重复日程展开、提醒、简报、统计分桶、Widget 和导出都按新时区计算。

- 输入：不带偏移的时间是用户时区的墙钟时间。`item_operations` 用 `normalize_item_datetimes_for_storage` 把它们换成 UTC；夏令时缺口里不存在、回拨重叠里对应两个时刻的墙钟时间直接报错。带偏移的时间按那个时刻保存，偏移本身不保存。
- 用户说“明天 9 点”时，AI 只负责提取日期和钟点，模型自己加上的偏移先删掉，再按用户时区读，避免把上海时间误当作 UTC。规则解析直接按用户时区得出带偏移的时刻。
- 重复日程按用户时区的墙钟时间展开：夏令时前后都是同一个钟点，`UNTIL` 不带 `Z` 时也按用户时区读。
- SQL 按用户日期分组或筛选时用连接上注册的 `pendo_local_date(时间戳, 时区名)`，时区名由查询绑定为用户时区。
- Markdown 导出按用户时区筛选日期和显示内容，具体时间写出偏移。日历订阅写 UTC 时刻，`X-WR-TIMEZONE` 是用户时区。网页和 Widget 的写法见“时间格式”。

账目包含方向 `transaction_type`（`expense` 或 `income`）、金额、摘要 `title`、分类 `ledger_category` 和日期 `ledger_date`。金额以整数分 `amount_cents` 为准，`amount` 是元值镜像。`Database.aggregate_ledger` 按筛选返回 `income`、`expense`、`balance`、`count`。看板的 `ledger_summary` 使用本月至今的同一组指标。

### 更新与恢复契约

例如，你在两个浏览器窗口中打开同一条笔记。第一个窗口保存后，第二个窗口的 `version` 已经过时。此时服务端会返回 409，前端保留第二个窗口中的输入，不会直接覆盖第一次修改。

请求带了 `version` 时，服务端先检查读取数据时的版本，写入前再在事务中检查一次，不一致时返回 409。下面这些完整编辑请求必须带上 `version`，没有提供时返回 422：

- `PUT /api/items/{id}` 修改笔记时同时提交 `title` 和 `content`，修改日记时同时提交 `diary_date` 和 `content`，修改日程时同时提交 `title` 和 `start_time`，修改账目时同时提交 `title` 和金额（`amount` 或 `amount_cents`）。待办不在要求之列，网页的待办编辑器仍会带上 `version`。
- `PUT /api/events/collections/{id}` 一次修改至少 3 个字段。

`remind_times` 是指定了具体时间的提醒：

- 请求中明确提交 `remind_times` 时，先清除已有的提前规则，再检查并统一时间。
- 同时提交提醒规则时，使用新的规则计算时间。
- 修改截止时间时，按当前规则重新计算并更新提醒队列。

软删除会保留记录并标记为已删除，再清除待发送的提醒。已经发送和确认的提醒记录会保留。撤销删除时，在同一事务中恢复条目、全文搜索索引和提醒队列。已经完成的提醒有唯一标识，不会因为恢复条目而再次进行第一次发送。

重复日程始终根据最初的 `DTSTART`（开始时间）和 `COUNT`（重复次数）计算。过去的日程会从展开结果中去掉，一次最多展开 `EVENT_MAX_RRULE_COUNT` 个。

## 日程图

单次日程是 `items` 中的一条记录。需要安排每周会议，或把报名、提交和参会放在一起时，就需要日程集合：

- `event_collections` 保存整个重复日程或多节点日程。
- `items` 保存其中每一次日程或每个节点，这条记录称为 leaf。
- leaf 通过 `event_collection_id` 找到所属集合，还会保存角色、顺序、节点标识和来源条目。

`services/event_graph.py` 按所有者和标识读取单次日程、集合或节点，供聊天和 Web 详情使用。集合的创建、编辑、版本校验和撤销各在一个数据库事务中完成。

检查时间冲突时，会把重复日程的每次时间或多节点日程的每个节点一次交给 `ReminderService.detect_conflicts`。程序先根据最早和最晚时间，只读取一次可能冲突的日程，再分别比较每个时间段。

### 修改集合

`services/event_collection_mutations.py` 在一个事务中修改集合和受影响的节点，并把节点的旧值写入同一条撤销记录：

| 修改的字段 | 更新哪些节点 |
| --- | --- |
| 分类 | 更新所有节点 |
| 地点、标签和内容 | 只更新仍与集合旧值相同的节点，保留单独修改过的内容 |
| 重复日程的标题和备注 | 只更新仍与集合旧值相同的每次日程 |
| 多节点日程的标题和备注 | 只更新集合，每个节点的名称和备注保持独立 |

追加节点只用于多节点集合。新节点的序号接在已有序号之后，包括已删除的节点，集合的起止时间按节点重新计算。撤销时，新增的节点被软删除，其余节点恢复旧值。恢复前核对集合和每个受影响节点的版本，有后续修改就拒绝。

### 确认时间冲突

`event add` 发现冲突后，总是打开一个 `event_conflict` 会话，用户回复 `yes` 或 `no` 决定。如果解析结果来自模型，`EventRecord.from_parsed()` 还会把这次已解析、已展示的结果还原成结构化记录，生成带有 `force` 的 `/pendo event record <JSON>`，通过 `CommandOutcome.confirmation_command` 交给调用方。执行它会按这份结果创建日程，不再请模型解析。

规则解析的时间带有程序补上的时区偏移，无法无损还原，`from_parsed()` 返回 `None`，只剩会话这一条确认路径。

`event record` 只按已经确定的结构化字段写入。没有 `force` 且发现冲突时，也会返回带有 `force` 的确认命令。只有用户明确同意安排重叠后，才能执行。

## 提醒与定时投递

提醒不能只靠内存保存。例如，Bot 刚领取提醒就重启了，重启前的进程无法继续发送。因此，Pendo 在数据库中记录谁领取了提醒，以及什么时候可以重新领取。Core 调用清单对应插件的命名回执，Pendo 用数据库租约令牌核对每一笔结果。

一条提醒按下面四步处理：

1. 查找到时间的提醒。每分钟运行的 `scheduled` 和聊天命令使用 Context 中的同一个提醒服务。
2. 在 `reminder_logs` 中领取提醒（claim）。claim 有 120 秒的租约，防止其他任务同时领取。过期后，其他任务可以再次处理。
3. 返回以条目所有者用户标识为目标的 `ScheduledDelivery`，载荷里带有提醒点和租约令牌。Core 在发送前调用 `confirm_delivery`，用当前数据库复核租约。
4. 发送后 Core 调用 `settle_delivery`，带上通道回执。发送成功就完成这次领取，明确失败就释放它，5 分钟后再试。结果未知时，保留到租约结束，避免立即重复发送。

### 可以补发的提醒

`scheduler_heartbeats` 保存上次检查提醒的时间。例如，上次在 09:00 检查，Bot 停机后在 11:00 恢复，10:00 的提醒就是停机时错过的：

- **上次检查后到时间**：恢复后，在 `REMINDER_CATCH_UP_SECONDS`（6 小时）内可以发送。消息会说明晚了多久。
- **上次检查前到时间，但没有发送**：说明创建时已经过期。超过 `REMINDER_CHECK_WINDOW_SECONDS`（2 分钟）后，标记为 `expired`。

还没有检查记录时，当作刚检查过，库里已经过了的提醒不补发。这条规则由 `db_reminders.py` 的 `catch_up_start` 计算，简报、日记提醒和财务总结也用它。

聊天中把 `expired` 显示为“已过期（未发送）”。Web 的提醒行有 `missed` 字段，显示为“已过期”。

每次领取都会保存随机 token、到期时间、下次可尝试时间和失败次数。保存条目时，`_sync_reminder_logs` 会同步 `items.remind_times` 与 `reminder_logs`，并把触发时间写成标准格式的 `fire_at_utc`。查找到期提醒时，始终使用精确到秒的 UTC 时间。投递失败或已领取的提醒，最多在 `REMINDER_STALE_AFTER_SECONDS`（24 小时）内重试。

因此，即使每分钟的任务重叠运行，或 Bot 中途重启，也可以继续处理。

未确认的提醒由 `ReminderService` 重复发送：间隔 `REMINDER_REPEAT_INTERVAL_SECONDS`（5 分钟），最多 `REMINDER_MAX_REPEATS`（3）次。发满之后 `REMINDER_AUTO_CONFIRM_AFTER_FINAL_SEND_SECONDS`（10 分钟）自动确认。静默时段由 `_should_suppress` 判断：条目是优先级 1 或 2 的待办、带有重要标签或标题含重要关键词时不抑制，日程本身开始在静默时段内时也不抑制。抑制时释放租约，重试时间设为静默时段结束。

### 提前确认或重新开启

Web 日程详情可以提前确认某个提醒，也可以重新开启它，但只能在提醒到时间前操作。`ReminderRepositoryMixin` 在即时事务中同时检查所有者、条目类型、提醒是否属于该日程，以及是否到时间。即时事务会在开始时取得写锁，避免检查后被其他写入修改。

- **提前确认**：把 `state` 设为 `confirmed`，并把 `user_action` 记录为 `preconfirmed`。清除已有领取信息，不再发送这个提醒。
- **重新开启**：把同一条记录的 `state` 恢复为 `pending`，并清除确认、发送、重复次数和领取信息，让它按原时间发送。

是否到时间始终由服务端的 UTC 时间决定。提醒到时间后，网页按钮也会停用。

### 简报、日记提醒和财务总结

这些消息的日期或周期，以及发送结果保存在 `scheduled_delivery_outbox` 中。

什么时候第一次加入队列，和提醒的补发一样由 `catch_up_start` 按上次检查的时间区分。`scheduler_heartbeats` 按任务（`daily_briefing`、`diary_reminder`、`weekly_finance`、`monthly_finance`）保存上次检查的时间，用户当天的本地设置时间：

- **上次检查后才到**：说明是停机或卡顿时错过的，在 `SCHEDULED_DELIVERY_GRACE_MINUTES`（120 分钟）内加入队列，不跨过当天结束。
- **上次检查时已经过了**：例如用户这时才开始用 Pendo，或者刚把时间改到已经过去的钟点。当天不再加入队列。

还没有检查记录时，按停机处理。

一轮检查中有用户出错时，这一轮不记为检查过，下一轮仍从之前的时间算起，出错的用户不会因此错过当天。

加入队列后，租约会保存到数据库。租约与提醒的 claim 一样，是有时间限制的领取记录。进程中断或发送失败后，下次任务会在 24 小时内继续处理同一个日期或周期。日记提醒发送前，还会再次检查当天是否已经写了日记。周期内没有内容可发时，直接把这一期标记为完成。

`scheduled_delivery_key(task, owner, period)` 为每次逻辑投递生成唯一键，`task_name`、`owner_id` 和 `period_key` 是主键。

每日简报先交给 `companion.offer`：

- 账本接受，或返回 `duplicate` 表示已经有同一份内容时，完成当天的领取，不再直接发送。
- 账本返回其他结果时，直接发送简报，再根据发送回执更新状态。
- 放入账本的简报在设置时间两小时后过期。

首次提醒通过 Core 的 `targeted` 模式私聊发送给所有者。同一轮领取的 `ReminderService._material` 素材交给该用户的主动素材账本。

`commands/scheduled.py` 也负责顺延待办和清理数据。清理日志与 Demo 数据时使用 `silent`，不发送消息。`pendo_prune_operation_logs` 每天调用 `scheduled_prune_operation_logs`，清理过期的操作日志、撤销记录、已确认提醒历史和未收到回执的导出副本。

## 对其他插件的服务

`plugin.json` 的 `services` 声明了三个服务，前两个只读，`uses_services` 声明了 `companion.offer`：

| 服务 | 调用方 | 返回 |
| --- | --- | --- |
| `pendo.current_items` | `xiaoqing_memory`，要求发起人在私聊范围 | 未来两周的日程（最多 16 条）和当前的待办，由 `commands/scheduled.current_agenda` 读取。不在私聊范围时返回 `private_scope_required` |
| `pendo.day_summary` | `xiaoqing_companion` | 指定私聊范围今天的日程总数、还没有开始的日程、未完成和逾期的待办，以及 `busy_now` 和 `next_event_in_minutes`。由 `summarize_day` 计算，与每日简报共用读取规则 |
| `pendo.secretary_capture` | `wechat_secretary`，要求系统主体 | 给指定的私聊范围查忙闲、记待办或排日程，返回 `status` 和一句说明。查重、查冲突和写入在同一个事务里 |
| `companion.offer`（调用别人） | 提醒和简报调用 | 把到点的日程、待办和每日简报交给所有者私聊的主动素材账本 |

## 账号绑定迁移

`plugin.json` 的 `owner_data` 指向 `main.migrate_owner`，它转交 `services/db_auth.migrate_database`。用 `/link` 绑定账号、解绑后换主账号时，Core 调用它，把副账号（`alias`）的数据交给主账号（`primary`）：

1. 用 `migration.attach` 把 Pendo 的库接入 Core 的身份库连接。两边都使用磁盘回滚日志，才能在同一个事务里提交。
2. 统计 `alias` 在 `items`、`event_collections`、`user_settings`、`operation_logs`、`transfer_logs`、`imported_bundles`、`scheduled_delivery_outbox`、`widget_token_registry` 和 `calendar_subscriptions` 里的行数。预检（`migration.merge` 为假）只返回行数，不修改数据。
3. 合并前先调用 `_merge_periods`。`alias` 有未过期的提醒租约，或两边同一周期的投递记录有未过期的租约时，抛出 `ValueError`，绑定失败，等发送结束后重试。同一个 `(task_name, period_key)` 两边都有记录时，保留已经送达的那条，其余沿用主账号的重试进度。没有冲突的周期记录转给主账号，并按主账号重新计算 `delivery_key`。
4. `items`、`event_collections`、`transfer_logs` 和 `operation_logs` 的所有者改成 `primary`，`reminder_logs` 按 `item_id` 跟着条目走。
5. `user_settings` 和 `imported_bundles` 用 `UPDATE OR IGNORE`，主账号已有的行保留，`alias` 剩下的行删除。
6. `widget_token_registry` 和 `calendar_subscriptions` 里 `alias` 的行删除，因为绑定前签发的凭据不能读到主账号的数据。换主账号（`migration.switching` 为真）时两个账号属于同一个人，凭据保留，读取时由 `resolve_owner` 换算到新的主账号。

解绑不移动数据。已经并入主账号的日程留在主账号，后续提醒也发到主账号。Pendo 没有声明 `forget`，会话重置不清除它的数据。

## Web 服务边界

`plugin.json` 的 `web` 声明了 `main.create_web()`。Core 把它返回的 FastAPI 应用挂到登录站点的根路径，端口、登录、CSRF 检查和安全响应头都由 Core 负责，规则见[插件网页](../../docs/07-advanced.md#插件网页)。`create_web` 读取 `plugins.pendo.web_demo_enabled`，把数据库、`WebAccess` 和演示开关交给 `web/server.py` 的 `create_app`。`create_app` 挂载 `/api` 下的路由，再把 `web/static/` 挂在根路径，目录请求回落到 `index.html`。

FastAPI 后端和网页文件按下面的目录分工：

| 目录 | 负责什么 |
| --- | --- |
| `web/api/` | 检查请求内容和登录状态，并提供 HTTP 路由 |
| `web/analytics/` | 为总览和其他页面查询统计数据 |
| `web/services/` | 导入导出 Bundle，并管理演示空间 |
| `web/static/` | 使用原生 JavaScript 的单页应用（SPA） |
| `web/deps.py` | 提供数据库，并从登录会话、演示空间或 Widget 令牌判断当前用户 |
| `web/auth.py` | 签发和核对 Widget JWT |
| `web/utils.py` | 日期范围和查询参数的校验、换算，接口时间的写法 |

API 的 JSON 响应使用统一的 `ok` 和 `message`，成功时数据放在 `data`，出错时还会返回 `error_code`。演示空间接口 `/api/demo` 成功时只返回 `ok` 和 `data`。业务异常返回 400，短标识匹配到多个条目返回 409，请求字段校验失败返回 422 和 `validation_error`。文件下载和日历订阅返回对应的文件内容。安全响应头由 Core 统一加上。

### 接口

除另有说明外，都需要登录会话：

| 路径 | 方法 | 文件 | 作用 |
| --- | --- | --- | --- |
| `/api/items`、`/api/items/{id}` | GET、POST、PUT、DELETE | `items.py` | 五类条目的查询、新建、修改和删除 |
| `/api/items/aggregate`、`/api/items/defaults`、`/api/items/categories`、`/api/items/date-bounds` | GET | `items.py` | 收支汇总、新建表单默认值、分类和日期边界 |
| `/api/events/overview` | GET | `events.py` | 日程页概览 |
| `/api/events/collections`、`/api/events/collections/{id}` | POST、PUT、DELETE | `events.py` | 新建多节点日程，修改和删除集合 |
| `/api/events/collections/{id}/detail`、`/api/events/{id}/detail` | GET | `events.py` | 集合和单条日程的详情 |
| `/api/events/{id}/reminders/confirmation` | PUT | `events.py` | 提前确认或重新开启一个提醒 |
| `/api/dashboard` | GET | `stats.py` | 总览页数据 |
| `/api/stats/overview` | GET | `stats.py` | 统计页的整组数据（`analytics/stats_overview.py`）：所选时段内各模块的走势、分布和排行，全年活动，近 6 个月收支对比。时段由 `start_date` 和 `end_date` 给出，`range=all` 从最早一条记录算到最晚一条；45 天以内按日、210 天以内按周、更长按月分桶 |
| `/api/stats/ledger/insights`、`/api/stats/tasks/overview`、`/api/stats/notes/overview`、`/api/stats/diary/overview` | GET | `stats.py` | 记账、待办、笔记和日记页的统计 |
| `/api/search` | GET | `search.py` | 跨类型全文搜索 |
| `/api/settings` | GET、PUT | `settings.py` | 读取和修改个人设置 |
| `/api/config/diary/templates` | GET | `settings.py` | 日记模板 |
| `/api/settings/calendar-subscription` | POST、DELETE | `calendar.py` | 生成或更换、撤销日历订阅链接 |
| `/api/calendar/pendo.ics` | GET | `calendar.py` | 用链接里的 `key` 认证，返回 iCalendar |
| `/api/transfer/export/preview`、`/api/transfer/export/download` | POST | `transfer.py` | 预览和下载 Bundle |
| `/api/transfer/import/inspect`、`/api/transfer/import/execute` | POST | `transfer.py` | 预检和执行导入 |
| `/api/transfer/logs` | GET | `transfer.py` | 导入导出记录，每次最多 100 条 |
| `/api/widget/summary`、`/api/widget/calendar` | GET | `widget.py` | Scriptable 的摘要和日历范围，接受 Widget Token |
| `/api/demo` | GET、POST、DELETE | `demo.py` | 演示空间的会话，不需要登录 |

### 时间格式

接口和网页之间的时间只有用户时区这一种写法，网页不需要自己换算时区：

- 接口发出的时间戳都是用户时区、带偏移、精确到秒的 ISO 字符串，例如 `2026-12-15T14:00:00+08:00`。网页用 `slice(0, 10)` 取日期，用 `web/static/js/utils/timezone.js` 的 `formatClock`、`formatDateTime` 和 `formatMonthDay` 写出钟点、日期时间和月日；要和当前时刻比较时用 `Date.parse`。`web/utils.py` 的 `zoned_iso` 统一写出这种字符串，`item_to_dict` 和 `item_fields` 用它处理条目的时间字段；日程时间轴和 Widget 日历窗口这类单独拼出的时间，由用户时区的 `datetime` 直接写成同样的字符串。没有值的字段仍是 `null` 或空字符串。
- 网页发来的新时间是用户时区的墙钟时间 `YYYY-MM-DDTHH:MM`（秒可以带上），不带偏移，条目和集合里的时间由 `item_operations` 按用户时区读。指向已有时刻的值原样发回接口给出的字符串，读出的是同一时刻：`PUT /api/events/{id}/reminders/confirmation` 的 `remind_time` 用详情里那条提醒的 `time`，路由用 `normalize_datetime_for_storage` 换成 UTC 后按这个时刻找提醒；表单只显示到分钟，没改的时间字段由 `web/static/js/utils/timezone.js` 的 `fromFormTime` 换回这个字段的原值发回。重新拼成只到分钟的墙钟时间会丢掉秒数，延后过的提醒因此对不上，夏令时回拨那一小时的钟点还会因为对应两个时刻被拒绝。
- 日程编辑器把提醒时间换成相对开始时间的提前量 `reminder_rules` 再提交。提醒和开始时间都是接口给出的时刻时按真实时刻相减；只要有一边是新输入的墙钟时间，就按墙钟相减。所以在有夏令时的时区里，两者隔着夏令时切换、其中一边又是新输入的时（只改开始时间也算），提前量会差一小时。
- 只表示日期的字段和参数是 `YYYY-MM-DD`：`plan_date`、`diary_date`、`ledger_date`，日程概览、统计和 Widget 日历的 `start_date`、`end_date`，以及按日期分组的键。`GET /api/items` 按时间戳字段筛选时，`start_date` 和 `end_date` 可以写日期，取用户时区这一天的 0 点到 23:59:59，也可以写墙钟时间（按用户时区读）或带偏移的时间（就是那个时刻），两端写法可以不同。
- 用户时区的名字在 `GET /api/settings` 的 `timezone`。网页只在需要“现在”时用到它，例如新建表单的默认日期和标出今天，这时用 `Intl.DateTimeFormat` 按这个时区取当前日期和钟点。
- Scriptable 读取的 `generated_at`、日程的 `start_time` 和 `end_time`、日历同步的 `window_start` 和 `window_end` 也是这种写法。
- Bundle 文件和日历订阅是对外的文件格式，不用这套写法：Bundle 里的时间照库里的 UTC 写出，清单的 `exported_at` 带导出用户时区的偏移，`source.timezone` 是这个时区，导入时不带偏移的值按它读；iCalendar 写 UTC 时刻。

## Web 认证流

登录走 Core 的 `session`：`GET session` 返回当前登录的账号和 CSRF Token，`POST session` 用登录码换会话，`DELETE session` 退出，页面请求用 `X-CSRF-Token` 带上令牌。网页的 `api.js` 先请求 `session`，没有登录时再请求 `api/demo` 进入演示空间。

一个接口请求可能来自三种凭据，`deps.get_current_user()` 依次判断。它们的用途和权限不同，不能互相代替：

| 凭据 | 谁在用 | 数据归谁 |
| --- | --- | --- |
| `Authorization` 里的 Widget Token | Scriptable | 令牌登记的账号现在绑定到的主账号 |
| Core 的登录会话 | 登录的浏览器 | 登录账号现在绑定到的主账号 |
| `pendo_demo` Cookie | 进入 Demo 的浏览器 | Cookie 里随机编号的演示空间，6 小时后过期 |

三种都没有时返回 401。日历订阅按登录账号签发，用 `get_account()` 取得账号，Demo 空间不能使用。Core 的会话在写请求到达插件前核对 CSRF，演示空间的 CSRF 由 `deps.py` 自己核对。

### Widget Token

1. 用户在私聊中获取有效期为 365 天的 JWT，由发命令的账号签发。
2. JWT 包含 `owner_id`、`jti`、签发时间 `iat`、到期时间 `exp` 和 `iss`。算法是 HS256，密钥见 `web/auth.py` 的 `_signing_secret`。
3. `widget_token_registry` 保存 `jti`、`owner_id`、签发和到期时间、撤销时间，签发前先登记。
4. `verify_widget_token` 核对签名、签发者、必需的声明、有效期和数据库中的状态。令牌只能读取小组件数据，这个限制由 `deps._widget_owner` 执行：请求方法必须是 GET，路径必须以 `/api/widget/` 开头，否则返回 403。
5. 撤销时，更新这个账号所有仍有效的记录。其他账号签发的 Token 不受影响。

## Scriptable 与日历订阅

Scriptable 脚本 `web/scriptable/pendo_widget.js` 默认只读取摘要，不会修改 iPhone 日历。想查看所有日程时，推荐使用日历订阅。脚本的“写入日历”方式可以直接更新手机日历，默认关闭。脚本顶部的常量、接口参数和 iPhone 上的步骤见 [Scriptable 小组件指南](../../docs/pendo-scriptable-widget.md)。

### 私有日历订阅

用户可以在 Web 设置中创建新链接或撤销链接。请求必须有浏览器登录会话和 CSRF Token，用来防止其他网站冒用用户的登录发送请求。创建新链接后，已有链接会立即失效。

`calendar_subscriptions` 为每个账户只保存一个密钥摘要。`/api/calendar/pendo.ics` 使用链接中的密钥确认身份，读取时用 `resolve_owner` 换算成主账号，返回所有有开始时间、没有删除的日程。每条日程使用条目 ID 生成稳定的 UID，方便日历识别以后更新的是同一条日程。

> [!WARNING]
> 拿到私有日历链接的人可以查看你的所有日程。不要公开链接。泄露后，在 Web 设置中撤销链接或创建新链接。

### 小组件接口

`/api/widget/summary` 返回最多 5 条日程和主屏幕显示的内容。`/api/widget/calendar` 返回指定日期内的完整日程，开始和结束日期都包含在内，最长 3660 天。同一条跨天日程在日历接口里只返回一次，按条目 ID 去重。

写入日历时，脚本用 Keychain（iPhone 的钥匙串）保存上次成功运行的日期，每次至少检查过去 30 天和未来 30 天，游标更早时从游标开始，补上遗漏的内容。脚本用 Pendo 条目 ID 添加或更新日程。检查范围内同时带同步标记和 `Pendo-ID`、但这次接口结果里已经没有的事件会被删除，同一 ID 的多余副本也会删除，只带旧标记或没有标记的事件保持不变。全部成功后才更新游标。Token 保存在脚本顶部，不进入 Keychain。

## Bundle 导入与导出

Bundle 是以 `.pendo.zip` 结尾的文件，用来在 Pendo 之间备份和迁移数据。每类数据使用 NDJSON 保存，也就是每行一条 JSON，以 LF 换行。JSON 字符串中的 U+2028、U+2029 等 Unicode 字符会保持不变。

每个数据文件和全部六类数据的上限见 [README.md](README.md) 的“上限”，导入和导出使用相同的上限。上传文件时，文件名先经过 UTF-8 百分号编码，再通过 `X-Transfer-Filename` 请求头发送，导入选项（`types` 和 `invalid_policy`）放在 `X-Transfer-Options` 请求头里。服务端解码后，把原文件名写入操作记录。

导入导出由三个模块处理：

- `web/services/transfer_bundle.py` 创建和读取带版本的 `.pendo.zip`。
- `web/services/bundle_import.py` 检查内容，并提供样例预览。
- `web/api/transfer.py` 解析请求，调用 `Database.execute_import_bundle` 在一个事务中导入。

导入 Bundle 时，依次完成：

1. 检查 ZIP 里只有 `manifest.json` 和 `data/` 下名字固定的数据文件，没有重复或加密的文件，大小不超过上限。`manifest.json` 必须有格式名 `pendo-bundle`、格式版本 2、非空的包编号 `bundle_id`、有效的来源时区。附件模式写了就只能是 `metadata_only`。缺少 `bundle_id` 的包被拒绝。Bundle 里没有校验和。
2. 逐行检查 JSON 结构、条数上限和业务字段，出错的行带上文件名和行号。条数超限返回 413，格式错误返回 422。
3. 把所有数据的所有者换成当前登录用户，不信任文件中的用户身份。
4. 处理条目之间的引用，以及需要更换的 ID。包内来源 ID 重复时，预检标出冲突，不能导入。
5. 按当前所有者和类型匹配既有 ID 或历史导入来源（`context.import.source_id`，没有 ID 的记录按包编号加行号），返回跳过清单；给新记录分配内部 ID，并映射其引用。引用了没有勾选、当前账户也没有的记录时，抛出 `ImportDependencyError`。
6. 在同一事务中写入集合、条目、索引、提醒、Bundle 导入标记（`imported_bundles`）与迁移日志。事务失败时回滚本次导入。

在聊天中导出时，`ExporterService` 创建 Markdown 文件，再通过 Core 的文件发送功能交给用户。上传用的副本放在 `exports/.uploads/`，收到回执后删除，没有回执的副本由每日清理作业回收。Markdown 用来阅读，不能作为 Bundle 导入。

## 前端

`web/static/` 是不需要构建的单页应用，`index.html` 加载全部样式，页面脚本按路由用动态 `import` 加载：

- `js/app.js` 负责登录引导和路由注册，`js/router.js` 是 hash 路由，`js/api.js` 封装同源请求、会话和下载。
- `js/pages/` 每个页面一个模块：`dashboard`、`events`、`tasks`、`ledger`、`notes`、`diary`、`search`、`stats`、`settings` 和 `transfer`。
- `js/components/` 放侧栏、顶栏、弹窗、表单、分页、提示、确认删除和图表（`charts.js`：时间走势、柱状、排行条、热力格、全年日历和分段条，带悬停提示）等共用部件，`js/utils/` 放日期范围、格式化、图标、图表配色、时区和界面辅助函数。
- 颜色、字体、按钮和页面组件（页面骨架、页头、面板、卡片、读数卡、标签、分段按钮、空状态和开关）来自 Core 提供的 `shared/theme.css`，各插件的网页共用。`css/app.css` 保存管理台的外壳（侧栏、顶栏、弹窗、表单、登录）、各页共用的页面结构（`.page-stack`、`.summary-grid`、`.split-layout`、`.panel-head`、`.panel-body`）、几个页面各自命名但样式相同的部件（视图切换、面板头和副标题、筛选字段、空状态、排行条）和图表样式，每个页面自己的布局写在单独的 `css/<页面>.css` 中。页头由 `js/utils/ui.js` 的 `pageHeader()` 生成。
- 图表从 `js/utils/palette.js` 获取颜色，与页面使用同一组色相。
- 界面图标都是 12×12 像素图案。修改 `plugins/pendo/scripts/build_pixel_icons.py` 里的位图后，运行它，重写 `css/icons.css`。

## 并发边界

两个请求可能同时修改数据，定时任务也可能在上一次尚未结束时再次启动。下面的机制分别防止这些情况造成数据错误：

- Core 根据插件 `plugin.json` 安排 Pendo 命令的执行方式。
- 同一用户在同一聊天中的会话消息，由 Core Session 按顺序处理。
- SQLite 写入事务保护不同线程同时修改的数据。
- 设置和连接登记分别使用自己的锁。
- 提醒领取、outbox 和数据库约束一起避免重复处理定时任务。

## 扩展与验证

增加聊天命令时，在 `plugin.json` 声明路径、别名、用法和示例，在对应处理器解析参数和组织回复，写入放在 `services/item_operations.py`，并在 `core/router.py` 的 `HELP_MAP` 补充帮助。新增顶层命令还需登记到 `main._build_command_router` 的处理函数表。

增加持久字段时，同步修改 `models/item.py`、`services/db_schema.py` 的表结构、读写映射、搜索和 Bundle。初始化不会给已有的表补列，已经存在的数据库需要另外迁移。验证写后读取、并发更新及导入导出。

Web 路由从 `web/deps.py` 读取登录身份和数据库。页面模块位于 `web/static/js/pages/`，样式在 `web/static/css/`，由 `index.html` 加载。页面验证覆盖授权、跨用户隔离和浏览器实际操作。验证命令见[开发验证](README.md#开发验证)。
