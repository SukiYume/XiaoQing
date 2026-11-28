# 🏗️ Pendo 架构

本文面向 Pendo 维护者，说明插件的运行时所有权、命令路由、业务服务、SQLite 存储、调度、Web API 和扩展流程。用户操作见 [README.md](README.md)。

---

## 🏗️ 设计目标

- 聊天端、Web 端和定时任务共享同一业务模型与数据库。
- 每条业务数据按 `owner_id` 隔离。
- 时间戳按 UTC 存储。显示时使用用户 IANA 时区。
- 生命周期资源由单一服务获取和释放。
- 外部输入在路由、模型和存储边界逐层校验。
- 发送任务通过持久化 outbox 与确认回执推进。
- Web 身份凭据以摘要形式保存在业务数据库中。

---

## 🏗️ 运行时分层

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

| 层 | 职责 |
| --- | --- |
| `main.py` | 生命周期、Core 入口、配置订阅、命令与调度适配 |
| `core/` | Pendo 类型、异常、目录驱动路由和上下文状态 |
| `commands/` | 顶层操作、设置、Session 续步和定时业务编排 |
| `handlers/` | 各业务模块的参数解析与用例编排 |
| `models/` | 条目数据类、枚举和序列化模型 |
| `services/` | 存储、提醒、日程图、导出、AI 解析和生命周期资源。`services/runtime.py` 提供 `PendoRuntimeService` |
| `utils/` | 校验、格式化、时区、设置与数据库辅助函数 |
| `web/` | FastAPI 路由、认证、分析、Bundle 传输、Demo 服务和静态 SPA |

---

## 🏗️ 生命周期所有权

`PendoRuntimeService` 是数据库、配置订阅和 Web 服务的内部 service boundary。

### 初始化

1. `main.init()` 从 Core 取得原子配置快照。
2. `PendoConfig.configure()` 校验并发布运行设置。
3. `PendoRuntimeService.open_database()` 解析 `context.data_dir/pendo.db`。
4. `Database` 初始化连接配置与 schema migration。
5. runtime service 取得数据库 singleton 所有权。
6. 配置订阅回调绑定到当前插件代。
7. `web_enabled` 为真时启动 Web 线程。

`context.state["pendo_runtime"]` 保存当前上下文可见的 lifecycle service 与业务服务集合。模块级 runtime service 负责资源所有权，Context 状态负责将所有权发布给入口和回调。

### 配置热重载

配置回调按修订号读取完整快照。新设置校验成功后一次发布。Web 的 `enabled`、`host` 或 `port` 变化会触发有序停止与启动。数据库实例和业务请求继续使用同一代已发布设置。

### 关闭

`main.shutdown()` 按以下顺序收敛资源：

1. 停止 Web 线程；停不下来时保留其余资源，留待下次清理。
2. 取消配置订阅。
3. 摘除数据库 singleton。
4. 关闭 runtime service 登记的全部 SQLite 连接。
5. 清空当前插件代 Context 状态，业务服务集合（含提醒服务）随之释放。

清理步骤会汇总组件级异常，并继续处理其余已拥有资源。

---

## ⌨️ 命令路由

Core 根据 `plugin.json` 识别 `/pendo` 和快捷入口。Pendo 再从 Core `CommandCatalogNode` 构建本地路由表，使帮助、别名、用法与 Manifest 保持同源。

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

`CommandMessage` 是处理器与入口之间的统一结果结构。`main.py` 负责转换为 Core 消息段，并把异常交给 Pendo 错误映射和公开错误边界。

快捷入口 `/日程`、`/待办`、`/日记` 通过 `TRIGGER_SUBCOMMAND_MAP` 映射到相应规范模块。

---

## 💬 Session 流程

待办、账本和日记等多轮交互使用 Core Session：

1. handler 创建带 `plugin_name=pendo` 的 Session。
2. Session 数据保存操作类型、当前步骤和已收集字段。
3. Core 按用户与聊天作用域串行提交后续消息。
4. `main.handle_session()` 委托 `commands/session.py`。
5. 模块 handler 校验本步输入并更新状态。
6. 完成、退出、超时或状态校验异常时结束 Session。

一行命令与多轮会话最终调用同一模型校验和数据库写入路径。

---

## 🔄 业务处理器

| 处理器 | 主要职责 |
| --- | --- |
| `EventHandler` | 日程、集合、节点、重复规则和提醒管理 |
| `TaskHandler` | 待办 CRUD、状态、计划日期、截止和交互式添加 |
| `NoteHandler` | 笔记、分类、标签、引用和关联条目 |
| `DiaryHandler` | 日记、模板回答、心情、评分和收藏 |
| `LedgerHandler` | 收入、支出、转账、账户、金额分和统计 |
| `SearchHandler` | 跨类型全文检索与结构化筛选 |
| `WebHandler` | Web 生命周期、登录 Code 和 Widget Token |

日程处理器内部按职责分为：

- `event.py`：入口、列表、删除、集合修改、提醒操作和跨模块编排。
- `event_editing.py`：单条日程编辑及其字段处理。
- `event_views.py`：详情和展示查询。
- `event_support.py`：共享解析和格式化辅助。

---

## 📌 SQLite 存储

`Database` 组合 `WebAuthRepositoryMixin` 与 `ReminderRepositoryMixin`，集中提供业务 CRUD、搜索、缓存、事务、认证注册表和提醒租约。

### 连接与事务

- 每个工作线程使用独立 SQLite 连接。
- 连接统一启用 WAL、`synchronous=NORMAL`、外键与 busy timeout。
- runtime service 登记连接对象，关闭阶段逐个回收。
- 写操作通过显式事务和数据库锁保持一致性。
- 条目和用户设置包含 `version` 字段，用于乐观并发控制。
- 查询缓存采用 30 秒 TTL、1024 项 LRU，并在相关写入后失效。读取开始时记录缓存代数。数据库查询完成后，回填校验代数，避免写入后被旧查询覆盖。批量集合查询直接返回查询结果，避免重复缓存预热。

### Schema

| 表 | 关系 |
| --- | --- |
| `items` | 日程 leaf、待办、笔记、日记和账本主记录 |
| `event_collections` | 重复日程与多节点日程集合，一对多组织日程 leaf |
| `reminder_logs` | 提醒队列、投递租约、重试信息以及发送与确认历史 |
| `scheduled_delivery_outbox` | 定时消息与逐目标确认 |
| `scheduler_heartbeats` | 提醒检查上次运行到的时刻 |
| `operation_logs` | 编辑、删除的操作审计和撤销快照 |
| `user_settings` | 每用户设置（时区、静默时段、简报、日记提醒、AI 授权）与版本号 |
| `transfer_logs`、`imported_bundles` | Bundle 导入审计与身份 |
| `login_code_registry` | 一次性 Code 摘要和期限 |
| `web_session_registry` | 浏览器会话摘要、设备信息和期限 |
| `widget_token_registry` | Widget Token ID、期限与撤销状态 |
| `schema_migrations` | 已应用 migration 记录 |

`services/db_schema.py` 创建基础表，并按版本应用增量列 migration。启动事务会把 schema 变更与版本记录一起提交。

### 时间与金额

完整时刻采用规范 UTC 字符串。`plan_date`、`diary_date` 和 `ledger_date` 使用日期值。API 与命令边界通过 `TimezoneHelper` 转换用户本地时间。自然语言解析结果中的年月日和钟点属于本地墙钟字段，AI 输出进入业务模型时清除自行附加的时区偏移。随后由用户或日程 IANA 时区解析为唯一时刻。

Markdown 导出使用调用用户的时区上下文。日期范围与渲染采用同一时区，时间字符串包含偏移。Widget 日历字段提供带偏移的 ISO 时间，展示日期仍使用用户自然日。

账本以 `amount_cents` 作为整数统计字段，`amount` 用于展示。导入流程会规范化两个字段。`utils/currency.py` 提供币种标准化、标签与分组函数。聊天统计、定时摘要和 Web 聚合先按币种分组，再计算收支和分类指标。各币种保留独立计量，汇率转换需要单独的数据来源与业务契约。

### 更新与恢复契约

Web 完整编辑表单携带 `version`。服务端先校验读取版本，再在存储事务中检查版本。冲突返回 409，遗漏完整编辑版本返回 422。前端失败分支保留弹窗输入。绝对提醒 `remind_times` 被显式提交时清除存量规则，再执行完整规范化。同时提交规则时按显式规则计算。截止时间修改合并当前规则后重建队列。

软删除清除待发队列并保留已发送、已确认历史。撤销删除在同一事务恢复条目、全文索引和提醒队列。已完成历史的唯一键避免重复初次投递。重复日程持续使用原始 `DTSTART` 和 `COUNT`，历史实例在展开结果中过滤。

---

## 📅 日程图

`event_collections` 表示重复日程和多节点日程，`items` 中的 event leaf 通过 `event_collection_id` 关联集合。leaf 还保存角色、索引、节点键和来源条目。

`services/event_graph.py` 负责集合创建、节点一致性、occurrence 操作和跨集合校验。聊天端、Web API、导出与提醒查询均复用这一图模型。创建时的冲突检查把全部时间段（重复日程的每次实例、多节点的每个节点）一次交给 `ReminderService.detect_conflicts`，候选日程只按首尾范围读取一次。

集合元信息的修改由 `services/event_collection_mutations.py` 在一个事务里完成。节点创建时从集合抄来的字段跟着集合改：分类和时区下发到全部节点；地点、标签和内容只下发到仍等于集合旧值的节点；重复日程的实例与集合同名同备注，这两项按同一规则下发，多节点日程的节点名和节点备注归节点自己。受影响节点的旧值写入同一条撤销快照。

时间冲突待确认时，`event add` 由这次已解析、已展示的结果还原出结构化命令 `/pendo event record <JSON>`（带 `force`），通过通用命令结果交给调用方，确认时不再调用解析模型；规则兜底解析的结果无法无损还原时不提供该命令，确认交回普通流程。`event record` 只按已确定的结构化字段写入；它不带 `force` 遇到冲突时同样返回这条带 `force` 的确认命令。

---

## ⏰ 提醒与定时投递

提醒处理分为发现、声明、发送和确认四个阶段：

1. 查询到期提醒；每分钟的 `scheduled` 任务与聊天命令共用 Context 状态里的同一个提醒服务实例。
2. 在 `reminder_logs` 中取得有期限的 claim。
3. 按条目所有者构造 `send_private_msg`，目标固定为数值 QQ 用户。
4. 根据 OneBot 回执完成或释放 claim。

到期判断以 `scheduler_heartbeats` 里上次检查的时刻为界：之后才到点的提醒属于停机或卡顿期间错过的，在 `REMINDER_CATCH_UP_SECONDS`（6 小时）内照常领取，消息注明晚了多久；早于上次检查仍未发出的提醒是创建时就已过期的，超过 `REMINDER_CHECK_WINDOW_SECONDS`（2 分钟）即标为 `expired`。`expired` 行在聊天端显示“已过期（未发送）”，Web 详情通过 `missed` 字段显示“已过期”。

claim 记录 token、到期时刻、下一次尝试时刻和失败次数。条目写入边界通过 `_sync_reminder_logs` 同步 `items.remind_times` 与 `reminder_logs`，并写入规范 `fire_at_utc`。Schema 初始化负责表、列与查询索引，调度查询严格使用秒级 UTC。该模型支持多个调度 tick 与进程重启。

Web 日程详情通过单条提醒确认端点切换未到期提醒。`ReminderRepositoryMixin` 在即时事务中同时校验所有者、日程类型、提醒归属和触发时刻。提前确认写入 `preconfirmed` 状态并清理 claim，重新开启恢复同一提醒行为 `pending`。到期时刻由服务端 UTC 判断，浏览器按钮同步进入禁用状态。

每日简报、日记提示和财务摘要使用 `scheduled_delivery_outbox` 保存周期 claim 与回执状态。首次入队的条件是用户本地时间落在设定时刻起 `SCHEDULED_DELIVERY_GRACE_MINUTES`（120 分钟）内且当天尚未发送，窗口不跨零点；设定时刻那一分钟没跑到时当天仍能补发一次。已入队周期持有持久租约，进程中断或投递失败后按原周期日期继续投递，日记提示按所属日期检查是否已经补写。每日简报的 `compose` 先经 `_hand_over_briefing` 把简报递进所有者的 `xiaoqing_companion` 账本：账本收下时 `_deliver_periodic` 释放租约并把下一次尝试定在设定时刻后 `COMPANION_BRIEFING_WAIT_MINUTES`；到时同一件事再递一次，账本回不在途的 `duplicate`（她说过了，账本关着时也这样回）就完成租约、写入已发标记，其余回答（包括账本插件不在）发模板简报。有两种情况再释放租约，`COMPANION_BRIEFING_RECHECK_SECONDS` 之后从持久化的投递记录恢复再看：账本回在途的 `duplicate`（聊天正在发）；`has_companion` 为真而账本这次没答上来（`offer_material` 返回 `None`），这种最多看到这一轮该递的时点（过期之前是设定时刻，之后是过期时刻）之后 `COMPANION_BRIEFING_GRACE_MINUTES`。首次提醒的投递载荷带着 `ReminderService._material` 组好的素材，`check_reminders` 发出提醒之后把它递进所有者的账本。Core 使用 `targeted` 模式向用户私聊投递。`commands/scheduled.py` 还编排待办顺延、日志清理和 Demo 数据回收。日志与 Demo 清理使用 Core `silent` 模式。Manifest 的 `pendo_prune_operation_logs` 绑定 `scheduled_prune_operation_logs`。该任务每日清理过期操作日志与撤销快照。

---

## 🔐 Web 服务边界

`web/server.py` 在 Bot 进程内运行一个 uvicorn 后台线程。模块状态锁保证当前进程持有一个服务线程，`PendoRuntimeService` 负责其生命周期。Bot 重启、插件重载和 Pendo Web 生命周期保持同步。

FastAPI 应用按以下层次组织：

| 目录 | 职责 |
| --- | --- |
| `web/api/` | 请求模型、认证依赖和 HTTP 路由；`xiaoqing.py` 是“小青”页，经 `deps.get_web_person()`（`init` 绑定的 Core `web_person` 能力）以会话里的 QQ 号调用 agent、账本和记忆的服务 |
| `web/analytics/` | Dashboard 与统计查询组合 |
| `web/services/` | Bundle 导入导出与 Demo 空间用例 |
| `web/static/` | 原生 JavaScript SPA |
| `web/deps.py` | 数据库与会话依赖 |
| `web/auth.py` | Code、Cookie Session 和 Widget JWT |

API 返回统一 `ok`、`message`、`error_code` 结构。安全头包括 CSP、`X-Content-Type-Options` 和 `Referrer-Policy`。局域网或公网监听要求 Secure Cookie 配置，并由 TLS 反向代理提供传输保护。

---

## 🌐 Web 认证流

### 浏览器会话

1. QQ 私聊生成随机登录 Code。
2. 服务端在 `login_code_registry` 保存 Code 摘要和 7 天期限。
3. 浏览器提交 Code。
4. 事务消费 Code 并创建 7 天随机 Session。
5. 浏览器收到 HttpOnly Cookie。
6. 后续请求按 Session 摘要查询 `web_session_registry`。
7. 退出或设备撤销会删除对应注册记录。

### Widget Token

1. QQ 私聊生成 365 天 JWT。
2. JWT 包含 owner、token ID、签发时间、到期时间和 widget scope。
3. `widget_token_registry` 保存 token ID、owner、期限和撤销状态。
4. `/api/widget/*` 同时校验 JWT 签名、scope、期限和注册表状态。
5. 撤销操作更新当前 owner 的有效记录。

两类凭据使用相同的秒级期限计算约定，并拥有独立的认证依赖和权限范围。

---

## 📱 Scriptable 日历同步

`/api/widget/summary` 提供最多 5 条日程和主屏面板。`/api/widget/calendar` 提供最长 3660 天闭区间内的完整日程。Scriptable 从源码顶部读取 Web 地址与 Widget Token。

同步仅在 Scriptable App 内直接运行脚本时触发，小组件渲染时不执行。Keychain 保存上次成功运行日。每次至少回看过去 30 天，并查询未来 30 天；游标更早时，脚本从游标续传，补齐间隔并重新对账近期的修改和删除。每次读取一个服务端窗口和一个 iOS 目标日历窗口，不遍历或删除窗口外的日历事件。脚本以 Pendo 条目 ID 原地新增、更新和清理带同步标记的托管事件，全部对账成功后推进游标。

---

## 📌 Bundle 导入与导出

传输包按 LF 分隔 NDJSON 记录，JSON 字符串中的 U+2028、U+2029 等 Unicode 字符保留原值。每个数据文件和六类成员合计的容量上限见 [README.md](README.md) 的“数据一致性与恢复”，导入与导出共享同一容量。上传文件名通过 UTF-8 百分号编码进入 `X-Transfer-Filename`，服务端解码后写入审计。

`web/services/transfer_bundle.py` 负责导出版本化 `.pendo.zip`，`bundle_import.py` 负责检查和样例预览，`web/api/transfer.py` 编排事务执行。导入过程包括：

1. 校验 ZIP 条目、大小、路径和 manifest。
2. 校验文件 SHA-256 与 JSON 结构。
3. 将所有 owner 字段绑定到当前会话用户。
4. 解析引用关系与跨条目 ID。
5. 应用隔离、跳过、覆盖或副本策略。跳过把当前所有者同类型的同 ID 记录和此前导入过的同来源记录都算已存在；覆盖只认后者，外部 ID 不充当数据库主键。
6. 在事务中写入业务表与 Bundle 身份。
7. 记录 `transfer_logs`。

聊天端 `ExporterService` 生成 Markdown 档案，并通过 Core 文件发送能力投递。

---

## 🔐 并发边界

- Core 按插件 Manifest 执行 Pendo 命令。
- Core Session 对同一用户与聊天作用域串行提交。
- SQLite 写事务保护跨线程一致性。
- Database 为设置、缓存和连接登记使用独立锁。
- Web server 状态由模块级重入锁保护。
- 调度任务依靠提醒 claim、outbox 和数据库约束协调。
- runtime service 控制数据库、订阅和 Web 的单一所有者。

---

## 🔄 扩展流程

### 扩展业务命令

1. 在 `plugin.json` 增加命令目录节点。
2. 在对应 handler 实现参数解析与业务用例。
3. 在 `main.py` 的 handler 映射中注册顶层模块。
4. 复用模型校验、时区和数据库事务。
5. 更新 README 的用户命令。
6. 添加正常、边界、权限、错误和并发测试。

### 扩展数据字段

1. 更新 `models/item.py`。
2. 在 `services/db_schema.py` 增加版本化 migration。
3. 更新数据库序列化与反序列化。
4. 更新命令、Web API、搜索与 Bundle。
5. 覆盖 schema migration、往返序列化和并发更新测试。

### 扩展 Web 能力

1. 在 `web/api/` 定义严格请求模型与路由。
2. 从 `web/deps.py` 取得数据库和认证会话。
3. 把复合用例放入 `web/services/` 或共享业务 service。
4. 在 `web/static/js/pages/` 增加页面模块，在 `web/static/css/` 增加同名样式表并在 `index.html` 引入；颜色、边框和字体取 `css/app.css` 的令牌与共用组件。
5. 添加 API、权限、租户隔离和浏览器行为测试。

---

## ✅ 验证

Pendo 回归测试位于 `tests/plugins/pendo/`，覆盖聊天命令、Session、数据库、提醒租约、Web 认证、API、Bundle、Demo、时区和生命周期。运行命令见 [README.md](README.md) 的“开发验证”。
