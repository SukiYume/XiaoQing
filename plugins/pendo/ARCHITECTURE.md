# 🏗️ Pendo 架构

你可以在 QQ 中创建一条日程，再到网页上修改，最后由定时任务发出提醒。这三个入口使用相同的业务服务，也读写同一个 SQLite 数据库。

这份文档沿着一条请求的处理过程，说明各部分怎样协作、怎样避免重复写入，以及怎样确认消息已经发送。日常使用方法见[用户操作](README.md)。

> [!TIP]
> 第一次修改 Pendo 时，先看“运行时分层”和“命令路由”。然后根据要修改的内容，查看数据库、提醒、Web 或导入导出章节。

---

## 🏗️ 设计目标

修改代码时，请保持下面的规则：

- 聊天、Web 和定时任务使用相同的数据模型与数据库，不能各自保存一份。
- 每条业务数据都按 `owner_id` 区分用户，用户只能访问自己的数据。
- 时间戳按 UTC 保存，显示时使用用户的 IANA 时区，例如 `Asia/Shanghai`。
- 数据库、配置订阅和 Web 服务由同一个生命周期服务获取和释放。生命周期是指从插件加载到关闭的整个过程。
- 外部输入在路由、数据模型和写入数据库时检查。
- 定时消息先保存到持久化的 outbox，再根据发送回执更新状态。outbox 是数据库中的待发送记录，重启后仍然存在。
- Web 登录 Code 和浏览器会话只保存摘要，不把原文写入业务数据库。Widget Token 只登记编号、有效期和撤销状态，不保存完整 Token。

---

## 🏗️ 运行时分层

一条 QQ 命令先由 Core 找到 Pendo，再由 `main.py` 交给对应的处理器。处理器读取参数后，通过业务服务读写数据库。Web 和定时任务最终也使用同一个数据库：

```mermaid
flowchart TD
    A["Core: Manifest / Context / Scheduler"] --> B["main.py: lifecycle and entrypoints"]
    B --> C["core/router.py: catalog-backed routing"]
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
| `main.py` | 插件的启动和关闭、Core 入口、配置订阅，以及命令和定时任务的连接 |
| `core/` | Pendo 的数据类型、异常、命令路由和 Context 状态 |
| `commands/` | 提醒确认、延后和撤销，个人设置，多轮会话，以及定时任务的处理顺序 |
| `handlers/` | 读取各模块的参数，并调用业务功能 |
| `models/` | 条目的数据类、可选值，以及保存和读取数据的模型 |
| `services/` | 数据库、提醒、日程关系、导出、AI 解析和生命周期资源。`services/runtime.py` 提供 `PendoRuntimeService` |
| `utils/` | 输入检查、格式化、时区、设置和数据库辅助函数 |
| `web/` | FastAPI 路由、登录、统计、Bundle 导入导出、Demo 服务和静态 SPA |

---

## 🏗️ 生命周期所有权

插件加载后，`PendoRuntimeService` 负责管理三项资源：数据库、配置订阅和 Web 服务。三项资源都由它获取，关闭时也由它释放。这样，重载插件时不会继续使用旧数据库，也不会同时启动两个 Web 服务。

### 初始化

1. `main.init()` 通过 `_apply_runtime_config()` 从 Core 读取一份完整的配置快照。快照中的设置来自同一版本，读取过程中不会混入新旧设置。
2. `PendoConfig.configure()` 检查设置，通过后再一起更新。
3. `PendoRuntimeService.open_database()` 打开 `context.data_dir/pendo.db`。
4. `Database` 设置连接，并完成数据库结构升级（schema migration）。
5. `PendoRuntimeService` 登记这个数据库，供当前插件使用。程序中只发布这一个共用的数据库实例（singleton）。
6. 当前插件开始接收配置变化。
7. `web_enabled` 为 `true` 时，启动 Web 线程。

初始化失败时，插件会取消配置订阅，并关闭已经打开的数据库。

`context.state["pendo_runtime"]` 保存当前的生命周期服务和业务服务，供命令和回调使用。模块中的 `_runtime_service` 实际管理这些资源。

### 配置热重载

重载配置时，Pendo 按修订号读取完整快照，忽略比当前更旧的版本。新设置全部通过检查后，才会一起生效。

Web 的 `enabled`、`host` 或 `port` 变化时（对应配置 `web_enabled`、`web_host`、`web_port`），插件会按需要停止旧服务，再启动新服务。数据库不会重新创建，业务请求仍使用同一个数据库实例。

### 关闭

`main.shutdown()` 按下面的顺序关闭资源：

1. 停止 Web 线程。如果没有停止成功，就保留其余资源，等待下次清理，避免仍在运行的 Web 服务使用已经关闭的数据库。
2. 取消配置订阅。
3. 取消发布共用的数据库实例。
4. 关闭这个数据库登记过的所有 SQLite 连接。
5. 清空当前插件的 Context 状态，释放包括提醒服务在内的业务服务。

Web 停止后，其余步骤中某一步出错时，会记录错误，再继续清理其他资源。

---

## ⌨️ 命令路由

例如，你发送 `/pendo todo add 写周报`，Core 先根据 `plugin.json` 找到 Pendo 的 `handle()`。Pendo 再使用 Core 提供的 `CommandCatalogNode` 找到 `todo`，把剩余内容交给 `TaskHandler`。因此，帮助、别名、用法和命令路由都来自同一份 Manifest。

下面展示一条待办命令从发送到返回结果的过程：

```mermaid
sequenceDiagram
    participant U as QQ user
    participant C as Core Router
    participant M as pendo.main
    participant R as CommandRouter
    participant H as Handler
    participant D as Database
    U->>C: /pendo todo add ...
    C->>M: handle(command, args, event, context)
    M->>R: route(todo, owner_id, args)
    R->>H: TaskHandler.handle(...)
    H->>D: transaction / query
    D-->>H: model or result
    H-->>M: CommandMessage
    M-->>C: OneBot segments
    C-->>U: private reply
```

处理器用 `CommandMessage` 返回结果。`main.py` 再把它转换成 Core 可以发送的消息，并通过 Pendo 的错误处理返回适合公开显示的内容。

快捷命令 `/日程`、`/待办` 和 `/日记` 使用 `TRIGGER_SUBCOMMAND_MAP` 找到对应模块。例如，`/待办 list` 会转换为 `todo list`。

---

## 💬 Session 流程

如果你只发送 `/pendo todo add`，Pendo 会依次询问内容和计划日期。待办、账本和日记等多步操作都使用 Core Session（多轮会话）：

1. 处理器创建 Session，并设置 `plugin_name=pendo`。
2. Session 保存正在进行的操作、当前步骤和已经填写的内容。
3. 同一用户在同一聊天中的后续消息，由 Core 按顺序处理。
4. `main.handle_session()` 把消息交给 `commands/session.py`。
5. 对应模块检查这一步的输入，并更新会话。
6. 操作完成、用户退出、会话超时或状态无法使用时，结束 Session。

一行命令和多步会话最终使用相同的数据检查和写入代码。

---

## 🔄 业务处理器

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

---

## 📌 SQLite 存储

`Database` 集中管理业务数据、搜索、缓存和事务。它组合了 `WebAuthRepositoryMixin` 和 `ReminderRepositoryMixin`，前者保存登录信息，后者保存提醒和领取状态。

### 连接与事务

数据库事务会把相关修改放在一起。例如，修改日程时间和更新提醒要么一起完成，要么都不生效。数据库连接按下面的规则使用：

- 每个工作线程使用自己的 SQLite 连接，不与其他线程共用。
- 所有连接启用 WAL、`synchronous=NORMAL` 和外键检查。WAL 允许读取数据时进行写入。数据库忙碌时，使用 Python `sqlite3` 默认的 5 秒 busy timeout（等待锁的时间）。
- `Database` 登记打开过的连接。关闭插件时，`PendoRuntimeService` 会逐个关闭这些连接。
- 写入使用显式事务和数据库锁，避免只完成一部分修改。
- 条目和用户设置都有 `version` 字段。保存时检查版本，可以发现其他人已经修改了数据，这称为乐观并发控制。

查询缓存在内存中最多保留 30 秒，最多保存 1024 项，空间不足时先清除最久没有使用的内容（LRU）。相关数据写入后，会清除受影响的缓存。

读取数据库需要时间，数据可能在这期间变化。因此，读取开始时会记录缓存版本号，也就是缓存代数。查询完成后，只有版本没有变化，才把结果放入缓存。这样不会把写入前读到的旧数据重新放回缓存。批量查询集合时直接返回结果，不会再单独填充一次缓存。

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
| `schema_migrations` | 已经执行的数据库结构升级 |

`services/db_schema.py` 创建基础表，并按版本增加新列。启动时，数据库结构变化和升级记录会在同一个事务中提交。失败时会一起撤销。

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

---

## 📅 日程图

单次日程是 `items` 中的一条记录。需要安排每周会议，或把报名、提交和参会放在一起时，就需要日程集合：

- `event_collections` 保存整个重复日程或多节点日程。
- `items` 保存其中每一次日程或每个节点，这条记录称为 leaf。
- leaf 通过 `event_collection_id` 找到所属集合，还会保存角色、顺序、节点标识和来源条目。

`services/event_graph.py` 把这些记录组织成日程图，创建集合，检查节点之间的关系，并处理其中某一次日程。它还负责检查不同集合之间是否一致。聊天、Web API、导出和提醒都使用这套关系。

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

模型不可用时，会使用本地规则解析。这时无法保证用 JSON 完整保存原结果，因此不提供 `event record`，而是使用普通确认流程。

`event record` 只按已经确定的结构化字段写入。没有 `force` 且发现冲突时，也会返回带有 `force` 的确认命令。只有用户明确同意安排重叠后，才能执行。

---

## ⏰ 提醒与定时投递

提醒不能只靠内存保存。例如，Bot 刚领取提醒就重启了，原来的进程无法继续发送。因此，Pendo 在数据库中记录谁领取了提醒，以及什么时候可以重新领取。

一条提醒按下面四步处理：

1. 查找到时间的提醒。每分钟运行的 `scheduled` 和聊天命令使用 Context 中的同一个提醒服务。
2. 在 `reminder_logs` 中领取提醒（claim）。claim 有时间限制，防止其他任务同时领取。过期后，其他任务可以再次处理。
3. 使用条目所有者的数值 QQ 号创建 `send_private_msg`，只发送给这个用户。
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

首次提醒通过 Core 的 `targeted` 模式私聊发送给所有者。然后把 `ReminderService._material` 生成的素材交给他的主动素材账本。账本还可以通过只读服务 `pendo.day_summary`，查询当天的日程数、未完成的待办、`busy_now` 和 `next_event_in_minutes`。

`commands/scheduled.py` 也负责顺延待办和清理数据。清理日志与 Demo 数据时使用 `silent`，不发送消息。`pendo_prune_operation_logs` 每天调用 `scheduled_prune_operation_logs`，清理过期的操作日志和撤销记录。

---

## 🔐 Web 服务边界

Pendo Web 与 Bot 在同一个进程中运行，由 `web/server.py` 启动一个后台 uvicorn 线程。模块中的状态锁防止当前进程同时启动两个服务线程，`PendoRuntimeService` 负责启动和停止。因此，重启 Bot 或重载插件时，Pendo Web 也会重新启动。

FastAPI 后端和网页文件按下面的目录分工：

| 目录 | 负责什么 |
| --- | --- |
| `web/api/` | 检查请求内容和登录状态，并提供 HTTP 路由。`xiaoqing.py` 负责“小青”页面。它使用 `deps.get_web_person()`，从登录会话读取 QQ 号，再调用 Agent、账本和记忆的服务。这个函数返回 `init` 时绑定的 Core `web_person` 能力 |
| `web/analytics/` | 为 Dashboard 和其他页面查询统计数据 |
| `web/services/` | 导入导出 Bundle，并管理 Demo 空间 |
| `web/static/` | 使用原生 JavaScript 的单页应用（SPA） |
| `web/deps.py` | 提供数据库、登录状态和权限检查 |
| `web/auth.py` | 处理登录 Code、浏览器 Cookie 会话和 Widget JWT |

API 的 JSON 响应使用统一的 `ok` 和 `message`，出错时还会返回 `error_code`。文件下载和日历订阅返回对应的文件内容。安全响应头包括 CSP、`X-Content-Type-Options` 和 `Referrer-Policy`。CSP 用来限制网页可以加载的脚本和其他资源。

> [!WARNING]
> 从局域网或公网访问时，必须通过提供 TLS 加密的反向代理，并启用 Secure Cookie。只设置 `web_session_cookie_secure=true` 不会自动提供 HTTPS。没有启用 Secure Cookie 时，Pendo 会拒绝监听非本机地址。

---

## 🌐 Web 认证流

浏览器使用登录 Code 换取 Cookie 会话，Scriptable 使用单独的 Widget Token。两者的用途和权限不同，不能互相代替。

### 浏览器会话

1. 用户在 QQ 私聊中获取随机登录 Code。
2. 服务端把 Code 的摘要保存在 `login_code_registry`，有效期为 7 天。
3. 用户在浏览器中提交 Code。
4. 服务端先在事务中使用 Code，再创建有效期为 7 天的随机 Session。每个 Code 只能使用一次。
5. 浏览器收到 HttpOnly Cookie，网页脚本不能直接读取它。
6. 后续请求根据 Session 的摘要查询 `web_session_registry`，确认是否仍然有效。
7. 退出登录或撤销设备时，删除对应的登录记录。

### Widget Token

1. 用户在 QQ 私聊中获取有效期为 365 天的 JWT。
2. JWT 包含用户、token ID、签发时间、到期时间和 widget scope。scope 把它限制为只能读取小组件数据。
3. `widget_token_registry` 保存 token ID、用户、有效期和撤销状态。
4. `/api/widget/*` 检查 JWT 签名、scope、有效期和数据库中的状态。
5. 撤销时，更新当前用户所有仍有效的记录。

两种凭据都按秒计算有效期，但使用不同的登录检查和权限。

---

## 📱 Scriptable 日历同步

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

---

## 📌 Bundle 导入与导出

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
5. 按用户选择处理冲突：
   - **隔离导入或生成副本**：创建新的内部 ID。
   - **跳过**：跳过当前用户同类型的同 ID 记录，以及以前从同一来源导入的记录。
   - **覆盖**：只更新以前从同一来源导入的记录。文件中的外部 ID 不能作为数据库主键，也不能指定覆盖其他记录。
6. 在同一事务中保存业务数据和已经导入的 Bundle。
7. 在 `transfer_logs` 中记录结果。

在聊天中导出时，`ExporterService` 创建 Markdown 文件，再通过 Core 的文件发送功能交给用户。Markdown 用来阅读，不能作为 Bundle 导入。

---

## 🔐 并发边界

两个请求可能同时修改数据，定时任务也可能在上一次尚未结束时再次启动。下面的机制分别防止这些情况造成数据错误：

- Core 根据插件 Manifest 安排 Pendo 命令的执行方式。
- 同一用户在同一聊天中的会话消息，由 Core Session 按顺序处理。
- SQLite 写入事务保护不同线程同时修改的数据。
- 设置、缓存和连接登记分别使用自己的锁。
- Web 服务使用模块级可重入锁，同一线程可以多次获取，但其他线程必须等待。它保护服务的启动和停止状态。
- 提醒领取、outbox 和数据库约束一起避免重复处理定时任务。
- `PendoRuntimeService` 统一管理数据库、配置订阅和 Web，避免重复启动或重复释放。

---

## 🔄 扩展流程

### 扩展业务命令

例如，要给待办增加一个操作，按下面的步骤修改：

1. 在 `plugin.json` 中加入命令、别名、用法和例子。
2. 在对应的 handler 中读取参数，并实现操作。
3. 增加新的顶层模块时，在 `main.py` 的处理器映射中登记它。
4. 使用已有的数据检查、时区转换和数据库事务，不另写一套规则。
5. 更新 README 中的用户命令。
6. 为正常操作、边界条件、权限、错误和并发修改添加测试。

### 扩展数据字段

增加字段时，要让聊天、Web、搜索和导入导出都能正确处理它：

1. 更新 `models/item.py`。
2. 在 `services/db_schema.py` 中增加按版本执行的 migration，也就是升级旧数据库的代码。
3. 更新数据库怎样保存和读取这个字段。
4. 更新聊天命令、Web API、搜索与 Bundle。
5. 测试旧数据库升级、保存后重新读取，以及同时更新时是否正确。

### 扩展 Web 能力

增加 Web 功能时，后端和页面都要更新：

1. 在 `web/api/` 中定义请求内容、检查规则和路由。
2. 使用 `web/deps.py` 获取数据库和登录会话，不在请求参数中指定用户身份。
3. 多步操作放入 `web/services/`，或使用已有的共用业务服务。
4. 在 `web/static/js/pages/` 中增加页面代码。在 `web/static/css/` 中增加同名样式文件，并在 `index.html` 中加载。颜色、边框、字体和共用组件使用 `css/app.css` 中已有的定义。
5. 测试 API、权限、不同用户的数据隔离，以及浏览器中的实际操作。

---

## ✅ 验证

Pendo 的自动测试位于 `tests/plugins/pendo/`。它们检查：

- 聊天命令和多轮会话。
- 数据库与提醒领取。
- Web 登录和 API。
- Bundle 与 Demo。
- 时区以及插件的启动和关闭。

修改后，按 [README.md](README.md) 的“开发验证”运行检查。修改页面时，还要在浏览器中完成受影响的操作。
