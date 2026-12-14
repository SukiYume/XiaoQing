# Pendo 架构

你可以在聊天窗口中创建一条日程，再到网页上修改，最后由定时任务发出提醒。这三个入口使用相同的业务服务，也读写同一个 SQLite 数据库。

这份文档沿着一条请求的处理过程，说明各部分怎样协作、怎样避免重复写入，以及怎样确认消息已经发送。日常使用方法见[用户操作](README.md)。

> [!TIP]
> 第一次修改 Pendo 时，先看“运行时分层”和“命令路由”。然后根据要修改的内容，查看数据库、提醒、Web 或导入导出章节。


## 设计目标

修改代码时，请保持下面的规则：

- 聊天、Web 和定时任务使用相同的数据模型与数据库，不能各自保存一份。
- 每条业务数据都按 `owner_id` 区分用户，用户只能访问自己的数据。
- 时间戳按 UTC 保存，显示时使用用户的 IANA 时区，例如 `Asia/Shanghai`。
- 数据库和 Web 服务由同一个生命周期服务获取和释放。生命周期是指从插件加载到关闭的整个过程。
- 外部输入在路由、数据模型和写入数据库时检查。
- 定时消息先保存到持久化的 outbox，再根据发送回执更新状态。outbox 是数据库中的待发送记录，重启后仍然存在。
- Web 登录 Code 和浏览器会话只保存摘要，不把原文写入业务数据库。Widget Token 只登记编号、有效期和撤销状态，不保存完整 Token。


## 运行时分层

一条聊天命令先由 Core 找到 Pendo，再由 `main.py` 交给对应的处理器。处理器读取参数后，通过业务服务读写数据库。Web 和定时任务最终也使用同一个数据库：

```mermaid
flowchart TD
    A["Core: Manifest / Context / Scheduler"] --> B["main.py: lifecycle and entrypoints"]
    B --> C["core/sdk/router.py: catalog-backed routing"]
    C --> D["handlers: event / task / note / diary / ledger / search / web"]
    D --> E["services: database / reminder / exporter / AI / event graph"]
    E --> F["SQLite: data/pendo/pendo.db"]
    B --> G["commands/scheduled.py"]
    G --> E
    B --> H["web/server.py: FastAPI + uvicorn thread"]
    H --> I["web/api and web/services"]
    I --> E
```

修改功能时，根据下表找到对应代码：

| 层 | 负责什么 |
| --- | --- |
| `main.py` | 插件的启动和关闭、Core 入口、启动配置，以及命令和定时任务的连接 |
| `core/` | Pendo 的数据类型、异常和命令路由 |
| `commands/` | 提醒确认、延后和撤销，个人设置，多轮会话，以及定时任务的处理顺序 |
| `handlers/` | 解析各模块的命令，调用业务功能，组织回复 |
| `models/` | 条目的数据类、可选值，以及保存和读取数据的模型 |
| `services/` | 条目的新建、修改和删除，以及数据库、提醒、日程关系、导出、AI 解析和生命周期资源。`services/runtime.py` 提供 `PendoRuntimeService` |
| `utils/` | 输入检查、格式化、时区、设置和数据库辅助函数 |
| `web/` | FastAPI 路由、登录、统计、Bundle 导入导出、Demo 服务和静态 SPA |


## 生命周期所有权

插件加载后，`PendoRuntimeService` 负责打开数据库，并按配置启动 Web 服务。关闭时由同一服务释放资源。

### 初始化

1. `main.init()` 从 Core 读取 `plugins.pendo` 的设置。
2. `PendoConfig.configure()` 检查设置，写错时插件加载失败。
3. `PendoRuntimeService.open_database()` 打开 `context.data_dir/pendo.db`。
4. `Database` 设置连接，并创建缺少的表、索引和触发器。
5. `PendoRuntimeService` 登记这个数据库，供当前插件使用。程序中只发布这一个共用的数据库实例（singleton），已有实例时登记失败。
6. `web_enabled` 为 `true` 时，启动 Web 线程。

初始化失败时，插件关闭已经打开的数据库。

模块中的 `_runtime_service` 管理数据库和 Web 服务。`context.state["pendo_services"]` 保存当前插件上下文的业务服务，供命令和回调使用。

### 配置生效

Pendo 启动时从 Core 的快照读取设置。修改部署配置中的 Web 开关、监听地址或端口后，重启小青，Web 服务使用新的设置。

### 关闭

`main.shutdown()` 按下面的顺序关闭资源：

1. 停止 Web 线程。如果没有停止成功，就保留其余资源，等待下次清理，避免仍在运行的 Web 服务使用已经关闭的数据库。
2. 取消发布共用的数据库实例，并关闭这个数据库登记过的所有 SQLite 连接。
3. 清除当前插件 Context 中的业务服务，释放包括提醒服务在内的实例。

Web 停止后，关闭数据库出错时会记录错误，再继续清除业务服务。


## 命令路由

例如，你发送 `/pendo todo add 写周报`，Core 先根据 `plugin.json` 找到 Pendo 的 `handle()`。Pendo 再使用 Core 提供的 `CommandCatalogNode` 找到 `todo`，把剩余内容交给 `TaskHandler`。因此，帮助、别名、用法和命令路由都来自同一份 Manifest。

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
    M-->>C: OneBot segments
    C-->>U: private reply
```

处理器返回 `CommandMessage`。`main.handle(request, context)` 把业务结果转成带 `CommandOutcome` 的消息段。成功创建记录时，`record_id` 取自处理器返回的 `item_id`。Pendo 提供业务错误的公开说明，Core 为意外错误记录诊断和请求号。

快捷命令 `/日程`、`/待办` 和 `/日记` 使用 `TRIGGER_SUBCOMMAND_MAP` 找到对应模块。例如，`/待办 list` 会转换为 `todo list`。


## Session 流程

如果你只发送 `/pendo todo add`，Pendo 会依次询问内容和计划日期。待办、账本和日记等多步操作都使用 Core Session（多轮会话）：

1. 处理器创建 Session，并设置 `plugin_name=pendo`。
2. Session 保存正在进行的操作、当前步骤和已经填写的内容。
3. 同一用户在同一聊天中的后续消息，由 Core 按顺序处理。
4. `main.handle_session()` 把消息交给 `commands/session.py`。
5. 对应模块检查这一步的输入，并更新会话。
6. 操作完成、用户退出、会话超时或状态无法使用时，结束 Session。

一行命令、多步会话和网页最终使用相同的数据检查和写入代码。


## 条目的写入

`services/item_operations.py` 是条目和日程集合唯一的写入入口，聊天命令和网页接口都调用它：

| 函数 | 负责什么 |
| --- | --- |
| `create_item`、`create_collection` | 补全没写的字段，校验后写入 |
| `update_item`、`update_collection` | 合并修改，带上受影响的字段，检查版本并记录撤销内容 |
| `delete_item` | 软删除并记录撤销内容 |
| `new_item_defaults` | 给网页的新建表单提供默认的计划日期和分类 |

处理器只解析文字和组织回复，网页接口只核对请求字段和返回 JSON。新的默认值或联动规则加在这个文件里，两边会一起生效。

默认值和联动规则如下：

- 日程和笔记没写分类时，使用设置里的默认分类。笔记没写标题时，从正文取标题。
- 待办没写计划日期时默认当天，用户时区 20:00 起默认第二天。明确写成空值表示还没安排。
- 日记没写心情时按本地规则判断。聊天里用户允许把日记交给 AI 时，由模型判断。
- 只改日程的开始时间时，保持原来的时长和提前提醒。
- 账目在转账和收支之间切换时，换掉不再适用的分类和转入账户。
- 修改笔记的关联时，只核对新加的条目，已经删除的旧关联会保留。


## 业务处理器

需要修改某个模块时，先找到对应的处理器：

| 处理器 | 负责什么 |
| --- | --- |
| `EventHandler` | 日程、集合、节点、重复规则和提醒 |
| `TaskHandler` | 添加、查看、修改和删除待办，也处理状态、计划日期、截止时间和多步添加 |
| `NoteHandler` | 笔记、分类、标签、引用和关联条目 |
| `DiaryHandler` | 日记、模板回答、心情、评分和收藏 |
| `LedgerHandler` | 收入、支出、转账、账户、以分保存的金额和统计 |
| `SearchHandler` | 全文搜索，以及按类型等条件筛选 |
| `WebHandler` | 启动和停止 Web、登录 Code，以及 Widget Token |

日程功能较多，分成四个文件：

- `event.py`：命令入口、列表、删除、集合修改、提醒操作，以及协调其他模块。
- `event_editing.py`：修改单条日程和其中的字段。
- `event_views.py`：查询和显示日程详情。
- `event_support.py`：其他日程模块共用的解析和格式化。


## SQLite 存储

`Database` 集中管理业务数据、搜索和事务。它组合了 `WebAuthRepositoryMixin` 和 `ReminderRepositoryMixin`，前者保存登录信息，后者保存提醒和领取状态。

### 连接与事务

数据库事务会把相关修改放在一起。例如，修改日程时间和更新提醒要么一起完成，要么都不生效。数据库连接按下面的规则使用：

- 每个工作线程使用自己的 SQLite 连接，不与其他线程共用。
- 所有连接使用磁盘回滚日志（`journal_mode=DELETE`）和外键检查。合并账号时，身份库和 Pendo 库要在同一个事务里提交，SQLite 需要两边都用这种日志。读取和写入会互相等待，使用 Python `sqlite3` 默认的 5 秒 busy timeout（等待锁的时间）。
- `Database` 登记打开过的连接。关闭插件时，`PendoRuntimeService` 会逐个关闭这些连接。
- 写入使用显式事务和数据库锁，避免只完成一部分修改。
- 条目和用户设置都有 `version` 字段。保存时检查版本，可以发现其他人已经修改了数据，这称为乐观并发控制。

### Schema

Schema 是数据库的表结构。主要表如下：

| 表 | 保存什么 |
| --- | --- |
| `items` | 日程 leaf、待办、笔记、日记和账本的主要记录。leaf 指一次日程或一个节点 |
| `event_collections` | 重复日程和多节点日程的集合，一个集合包含多个日程 leaf |
| `reminder_logs` | 待发送的提醒、领取和重试信息，以及发送与确认记录 |
| `scheduled_delivery_outbox` | 简报、日记提醒和财务总结的待发送记录，以及每位用户的发送结果 |
| `scheduler_heartbeats` | 上次检查提醒的时间 |
| `operation_logs` | 编辑和删除操作的审计记录，以及撤销需要的旧数据 |
| `user_settings` | 每位用户的时区、静默时间、简报、日记提醒和 AI 授权等设置，以及版本号 |
| `transfer_logs`、`imported_bundles` | Bundle 导入导出记录，以及已经导入的 Bundle |
| `login_code_registry` | 一次性 Code 的摘要和有效期 |
| `web_session_registry` | 浏览器会话的摘要、设备信息和有效期 |
| `calendar_subscriptions` | 每个账户的私有日历订阅密钥摘要 |
| `widget_token_registry` | Widget Token 的 ID、有效期和撤销状态 |

`services/db_schema.py` 定义完整的表结构。启动时在一个事务中创建缺少的表、索引和触发器，失败时一起撤销。运行时只读写当前结构。

### 时间与金额

完整时间使用标准 UTC 字符串。`plan_date`、`diary_date` 和 `ledger_date` 只表示日期，不包含时间。命令和 API 使用 `TimezoneHelper` 转换用户本地时间。

用户说“明天 9 点”时，AI 只负责提取日期和钟点。即使 AI 自己添加了时区偏移，也会先删除。然后根据用户或日程的 IANA 时区确定实际时间，避免把上海时间误当作 UTC。

Markdown 导出使用当前用户的时区。筛选日期和显示内容时使用同一个时区，具体时间会写出偏移。Widget 日历使用带有偏移的 ISO 时间，显示日期时仍按用户所在时区计算。

账本用整数字段 `amount_cents` 保存以分为单位的金额，统计时也使用它。`amount` 只用来显示。导入数据时，会统一这两个字段。

`utils/currency.py` 负责统一货币代码、名称和分组。聊天统计、定时总结和 Web 都先按货币分组，再分别计算收支和分类，不会直接把人民币和美元相加。如果以后增加汇率换算，要另外确定汇率来源和换算规则。

### 更新与恢复契约

例如，你在两个浏览器窗口中打开同一条待办。第一个窗口保存后，第二个窗口的 `version` 已经过时。此时服务端会返回 409，前端保留第二个窗口中的输入，不会直接覆盖第一次修改。

Web 的完整编辑请求必须带上 `version`。服务端先检查读取数据时的版本，写入前再在事务中检查一次。没有提供版本时返回 422。

`remind_times` 是指定了具体时间的提醒：

- 请求中明确提交 `remind_times` 时，先清除以前的规则，再检查并统一时间。
- 同时提交提醒规则时，使用新的规则计算时间。
- 修改截止时间时，按当前规则重新计算并更新提醒队列。

软删除会保留记录并标记为已删除，再清除待发送的提醒。已经发送和确认的提醒记录会保留。撤销删除时，在同一事务中恢复条目、全文搜索索引和提醒队列。已经完成的提醒有唯一标识，不会因为恢复条目而再次进行第一次发送。

重复日程始终根据最初的 `DTSTART`（开始时间）和 `COUNT`（重复次数）计算。过去的日程会从展开结果中去掉。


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
| 分类和时区 | 更新所有节点 |
| 地点、标签和内容 | 只更新仍与集合旧值相同的节点，保留单独修改过的内容 |
| 重复日程的标题和备注 | 只更新仍与集合旧值相同的每次日程 |
| 多节点日程的标题和备注 | 只更新集合，每个节点的名称和备注保持独立 |

### 确认时间冲突

`event add` 发现冲突后，会使用刚刚解析并显示的结果，生成 `/pendo event record <JSON>`，其中带有 `force`。这条命令通过 Core 的通用命令结果交给调用方。用户确认后，按照这份结果创建日程，不再请模型解析。

模型不可用时，本地规则负责解析。此时由多轮会话完成冲突确认。

`event record` 只按已经确定的结构化字段写入。没有 `force` 且发现冲突时，也会返回带有 `force` 的确认命令。只有用户明确同意安排重叠后，才能执行。


## 提醒与定时投递

提醒不能只靠内存保存。例如，Bot 刚领取提醒就重启了，原来的进程无法继续发送。因此，Pendo 在数据库中记录谁领取了提醒，以及什么时候可以重新领取。Core 调用清单对应插件的命名回执，Pendo 用数据库租约令牌核对每一笔结果。

一条提醒按下面四步处理：

1. 查找到时间的提醒。每分钟运行的 `scheduled` 和聊天命令使用 Context 中的同一个提醒服务。
2. 在 `reminder_logs` 中领取提醒（claim）。claim 有时间限制，防止其他任务同时领取。过期后，其他任务可以再次处理。
3. 返回以条目所有者用户标识为目标的 `ScheduledDelivery`。Core 在发送前通过已加载的插件复核租约。
4. 根据 OneBot 回执处理领取状态。发送成功就完成这次领取，明确失败就释放它，按时间安排重试。结果未知时，保留到领取时间结束，避免立即重复发送。

### 判断哪些提醒可以补发

`scheduler_heartbeats` 保存上次检查提醒的时间。例如，上次在 09:00 检查，Bot 停机后在 11:00 恢复，10:00 的提醒就是停机时错过的：

- **上次检查后到时间**：恢复后，在 `REMINDER_CATCH_UP_SECONDS`（6 小时）内仍可以发送。消息会说明晚了多久。
- **上次检查前到时间，但没有发送**：说明创建时已经过期。超过 `REMINDER_CHECK_WINDOW_SECONDS`（2 分钟）后，标记为 `expired`。

聊天中把 `expired` 显示为“已过期（未发送）”。Web 使用 `missed` 字段，显示为“已过期”。

每次领取都会保存随机 token、到期时间、下次可尝试时间和失败次数。保存条目时，`_sync_reminder_logs` 会同步 `items.remind_times` 与 `reminder_logs`，并把触发时间写成标准格式的 `fire_at_utc`。数据库结构初始化只创建表、列和索引。查找到期提醒时，始终使用精确到秒的 UTC 时间。

因此，即使每分钟的任务重叠运行，或 Bot 中途重启，也可以继续处理。

### 提前确认或重新开启

Web 日程详情可以提前确认某个提醒，也可以重新开启它，但只能在提醒到时间前操作。`ReminderRepositoryMixin` 在即时事务中同时检查所有者、条目类型、提醒是否属于该日程，以及是否到时间。即时事务会在开始时取得写锁，避免检查后被其他写入修改。

- **提前确认**：把 `state` 设为 `confirmed`，并把 `user_action` 记录为 `preconfirmed`。清除已有领取信息，不再发送这个提醒。
- **重新开启**：把同一条记录的 `state` 恢复为 `pending`，并清除以前的确认、发送、重复次数和领取信息，让它按原时间发送。

是否到时间始终由服务端的 UTC 时间决定。提醒到时间后，网页按钮也会停用。

### 简报、日记提醒和财务总结

这些消息的日期或周期，以及发送结果保存在 `scheduled_delivery_outbox` 中。用户的本地设置时间到达后，只能在 120 分钟内第一次加入队列，并且不能超过当天结束。

加入队列后，租约会保存到数据库。租约与提醒的 claim 一样，是有时间限制的领取记录。进程中断或发送失败后，下次任务会在 24 小时内继续处理同一个日期或周期。日记提醒发送前，还会再次检查当天是否已经写了日记。

每日简报先交给 `companion.offer`：

- 账本接受，或返回 `duplicate` 表示已经有同一份内容时，完成当天的领取，不再直接发送。
- 账本返回其他结果时，直接发送简报，再根据发送回执更新状态。
- 放入账本的简报在设置时间两小时后过期。

首次提醒通过 Core 的 `targeted` 模式私聊发送给所有者。同一轮领取的 `ReminderService._material` 素材交给该用户的主动素材账本。账本还可以通过只读服务 `pendo.day_summary`，查询当天的日程数、未完成的待办、`busy_now` 和 `next_event_in_minutes`。

`commands/scheduled.py` 也负责顺延待办和清理数据。清理日志与 Demo 数据时使用 `silent`，不发送消息。`pendo_prune_operation_logs` 每天调用 `scheduled_prune_operation_logs`，清理过期的操作日志、撤销记录、已确认提醒历史和未收到回执的导出副本。


## Web 服务边界

Pendo Web 与 Bot 在同一个进程中运行，由 `web/server.py` 启动一个后台 uvicorn 线程。模块中的状态锁防止当前进程同时启动两个服务线程，`PendoRuntimeService` 负责启动和停止。重启 Bot 时，Pendo Web 随进程重新启动。

FastAPI 后端和网页文件按下面的目录分工：

| 目录 | 负责什么 |
| --- | --- |
| `web/api/` | 检查请求内容和登录状态，并提供 HTTP 路由。`xiaoqing.py` 负责“小青”页面。它使用 `deps.get_web_person()`，从登录会话读取用户标识，再调用 Agent、账本和记忆的服务。这个函数返回 `init` 时绑定的 Core `web_person` 能力 |
| `web/analytics/` | 为 Dashboard 和其他页面查询统计数据 |
| `web/services/` | 导入导出 Bundle，并管理 Demo 空间 |
| `web/static/` | 使用原生 JavaScript 的单页应用（SPA） |
| `web/deps.py` | 提供数据库、登录状态和权限检查 |
| `web/auth.py` | 处理登录 Code、浏览器 Cookie 会话和 Widget JWT |

API 的 JSON 响应使用统一的 `ok` 和 `message`，出错时还会返回 `error_code`。文件下载和日历订阅返回对应的文件内容。安全响应头包括 CSP、`X-Content-Type-Options` 和 `Referrer-Policy`。CSP 用来限制网页可以加载的脚本和其他资源。

> [!WARNING]
> 从局域网或公网访问时，必须通过提供 TLS 加密的反向代理，并启用 Secure Cookie。只设置 `web_session_cookie_secure=true` 不会自动提供 HTTPS。没有启用 Secure Cookie 时，Pendo 会拒绝监听非本机地址。


## Web 认证流

浏览器使用登录 Code 换取 Cookie 会话，Scriptable 使用单独的 Widget Token。两者的用途和权限不同，不能互相代替。

### 浏览器会话

1. 用户在私聊中获取随机登录 Code。
2. 服务端把 Code 的摘要保存在 `login_code_registry`，有效期为 7 天。
3. 用户在浏览器中提交 Code。
4. 服务端先在事务中使用 Code，再创建有效期为 7 天的随机 Session。每个 Code 只能使用一次。
5. 浏览器收到 HttpOnly Cookie，网页脚本不能直接读取它。
6. 后续请求根据 Session 的摘要查询 `web_session_registry`，确认是否仍然有效。
7. 退出登录时，删除对应的登录记录。

### Widget Token

1. 用户在私聊中获取有效期为 365 天的 JWT。
2. JWT 包含用户、token ID、签发时间、到期时间和 widget scope。scope 把它限制为只能读取小组件数据。
3. `widget_token_registry` 保存 token ID、用户、有效期和撤销状态。
4. `/api/widget/*` 检查 JWT 签名、scope、有效期和数据库中的状态。
5. 撤销时，更新当前用户所有仍有效的记录。

两种凭据都按秒计算有效期，但使用不同的登录检查和权限。


## Scriptable 日历同步

Scriptable 默认只显示小组件，不会修改 iPhone 日历。想查看所有日程时，推荐使用日历订阅。旧版日历同步可以直接更新手机日历，默认关闭。

### 私有日历订阅

用户可以在 Web 设置中创建新链接或撤销链接。请求必须有浏览器登录会话和 CSRF Token，用来防止其他网站冒用用户的登录发送请求。创建新链接后，旧链接会立即失效。

`calendar_subscriptions` 为每个账户只保存一个密钥摘要。`/api/calendar/pendo.ics` 使用链接中的密钥确认身份，返回所有有有效开始时间、没有删除的日程。每条日程使用条目 ID 生成稳定的 UID，方便日历识别以后更新的是同一条日程。

> [!WARNING]
> 拿到私有日历链接的人可以查看你的所有日程。不要公开链接。泄露后，在 Web 设置中撤销链接或创建新链接。

### 小组件和日历同步

`/api/widget/summary` 返回最多 5 条日程和主屏幕显示的内容。`/api/widget/calendar` 返回指定日期内的完整日程，开始和结束日期都包含在内，最长 3660 天。

Scriptable 从脚本顶部读取 Web 地址与 Widget Token。Keychain（iPhone 的钥匙串）只保存日历同步日期，不保存 Token。

启用 `SYNC_CALENDAR_ENABLED` 后，手动运行脚本或使用专用同步 URL 都会更新 iPhone 日历：

1. Keychain 保存上次成功运行的日期。
2. 每次至少检查过去 30 天，以及未来 30 天。
3. 如果上次成功的日期更早，就从那一天开始，补上中间遗漏的内容，也会重新检查最近的修改和删除。
4. 脚本使用 Pendo 条目 ID 添加或更新日程，并清理检查范围内带有同步标记、由脚本管理的旧日程。
5. 全部检查成功后，才更新上次成功的日期。失败时，下次仍从原来的位置继续。


## Bundle 导入与导出

Bundle 是以 `.pendo.zip` 结尾的文件，用来在 Pendo 之间备份和迁移数据。每类数据使用 NDJSON 保存，也就是每行一条 JSON，以 LF 换行。JSON 字符串中的 U+2028、U+2029 等 Unicode 字符会保持不变。

每个数据文件和全部六类数据的上限见 [README.md](README.md) 的“数据一致性与恢复”，导入和导出使用相同的上限。上传文件时，文件名先经过 UTF-8 百分号编码，再通过 `X-Transfer-Filename` 请求头发送。服务端解码后，把原文件名写入操作记录。

导入导出由三个模块处理：

- `web/services/transfer_bundle.py` 创建和读取带版本的 `.pendo.zip`。
- `web/services/bundle_import.py` 检查内容，并提供样例预览。
- `web/api/transfer.py` 使用事务执行导入。

导入 Bundle 时，依次完成：

1. 检查 ZIP 中的文件、大小、路径和 manifest。manifest 记录 Bundle 包含哪些数据。
2. 检查每个文件的 SHA-256 和 JSON 结构。SHA-256 用来确认文件内容没有改变。
3. 把所有数据的所有者改为当前登录用户，不信任文件中的用户身份。
4. 处理条目之间的引用，以及需要更换的 ID。
5. 按当前所有者和类型匹配既有 ID 或历史导入来源，返回跳过清单；给新记录分配内部 ID，并映射其引用。
6. 在同一事务中写入集合、条目、索引、提醒、Bundle 导入标记与迁移日志。事务失败时回滚本次导入。

在聊天中导出时，`ExporterService` 创建 Markdown 文件，再通过 Core 的文件发送功能交给用户。Markdown 用来阅读，不能作为 Bundle 导入。


## 并发边界

两个请求可能同时修改数据，定时任务也可能在上一次尚未结束时再次启动。下面的机制分别防止这些情况造成数据错误：

- Core 根据插件 Manifest 安排 Pendo 命令的执行方式。
- 同一用户在同一聊天中的会话消息，由 Core Session 按顺序处理。
- SQLite 写入事务保护不同线程同时修改的数据。
- 设置和连接登记分别使用自己的锁。
- Web 服务使用模块级可重入锁，同一线程可以多次获取，但其他线程必须等待。它保护服务的启动和停止状态。
- 提醒领取、outbox 和数据库约束一起避免重复处理定时任务。
- `PendoRuntimeService` 统一管理数据库和 Web 服务，避免重复启动或重复释放。


## 扩展与验证

增加聊天命令时，在 `plugin.json` 声明路径、别名、用法和示例，在对应处理器解析参数和组织回复，写入放在 `services/item_operations.py`。新增顶层模块还需登记到 `main.py` 的处理器映射。

增加持久字段时，同步修改 `models/item.py`、`services/db_schema.py` 的表结构、读写映射、搜索和 Bundle，并给已有数据库补列。验证写后读取、并发更新及导入导出。

Web 路由从 `web/deps.py` 读取登录身份和数据库。页面模块位于 `web/static/js/pages/`，样式在 `web/static/css/`，由 `index.html` 加载。页面验证覆盖授权、跨用户隔离和浏览器实际操作。[开发验证](README.md#开发验证)
