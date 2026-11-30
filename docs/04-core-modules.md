# ⚙️ 04 - Core 模块

中文 | [English](en/04-core-modules.md)

要改 Core 或查问题，又不知道该打开哪个文件时，就从本章开始。例如，端口绑定失败先看网络接入；定时消息已经发出，但状态没有更新，先看调度与投递。想了解各部分怎样配合，看 [系统架构](02-architecture.md)；想查插件能用什么接口，看 [插件公开接口](05-api-reference.md)。

已经有明确的问题时，可以直接看后面的 [排障定位](#-排障定位)。表中没有写目录的 `.py` 文件都在 `core/` 里。

---

## ⏰ 应用装配与生命周期

这里的模块负责创建、启动和关闭各个组件：

| 模块 | 职责 |
|---|---|
| `app.py` | 创建 `XiaoQingApp`，把各个组件连起来，并提供公开启动入口 |
| `app_support.py` | 放应用创建时共用的配置解析与辅助函数 |
| `app_config_apply.py` | 按 revision 依次启用配置、凭据状态和运行参数 |
| `app_plugin_context.py` | 为插件创建 Context、调用者身份（principal）、capability 和受限的服务入口 |
| `app_lifecycle.py` | 按顺序启动，失败时撤回已启动的部分；关闭时停止后台任务，并按依赖关系回收资源 |
| `app_ingress.py` | 启动新的 Inbound 监听、切换过去并停止旧监听，失败时尽量恢复旧监听 |
| `app_delivery.py` | 发送 OneBot Action，处理发送回执，收集事件产生的动作，也支持测试客户端的动作列表 |
| `app_identity.py` | 保存管理员名单和身份状态，创建并核对 principal |
| `app_scheduling.py` | 登记、替换和撤下插件定时任务；登记用户任务，到时间后创建“无人值守”的用户身份，并交给 `agent.run_schedule` |
| `app_forget.py` | 忘掉一个范围（`u<QQ号>` / `g<群号>`），并处理没有清理完的插件，详见下文 |
| `app_plugin_watch.py` | 启动和关闭插件 watcher，异常停止后隔一会儿重新启动 |
| `lifecycle.py` | 提供延迟创建的异步锁，以及取消时仍能收尾的通用工具 |

`app_forget.py` 先删掉私聊范围的用户定时任务，再找出磁盘上每个声明了 `forget` 的插件：

- 已加载的插件会被调用。
- 没加载且数据目录里存过东西的，或者没有清理成功的，记进 `data_root/forget_pending.json`。
- 已加载的插件会定时重试，没加载的等加载时重试。

`XiaoQingApp` 协调各种资源的创建和关闭，具体工作放在对应的模块里。想看完整的启动与关闭顺序，从 `app_lifecycle.py` 开始。

---

## ⌨️ 消息分发与命令

消息没有进入正确的插件、命令没有匹配，或者权限判断不符合预期时，从这里查：

| 模块 | 职责 |
|---|---|
| `message.py` | 统一 OneBot 消息段，提取文字和发送者显示名，判断名称、@、图片等信息 |
| `dispatcher.py` | 创建 `MessageContext`，依次执行 A–G 步骤，调用 Session 与插件。`run_command_text` 替 agent 执行命令 |
| `router.py` | 根据 Manifest 建立命令树和触发词索引，解析子命令并检查冲突。`command_access` 是全项目唯一的命令权限判断 |
| `args.py` | 用 `ParsedArgs` 解析文字参数与选项 |
| `models.py` | 定义 OneBot、Manifest、命令和服务的数据结构 |
| `auth.py` | 检查 Inbound Bearer 凭据；用恒定时间比较，避免响应时间泄露 token 匹配了多少 |
| `public_errors.py` | 处理插件没有预料到的异常：给用户返回可公开的提示，并写一行 `public_error` 日志。它根据异常链判断原因，日志带异常类型、位置和 request ID，不含异常消息 |

Dispatcher 按固定顺序检查：处理门控、URL、Bot 名称、会话、命令、命令兜底、闲聊。Router 根据检查过的 Manifest 建立只读命令目录，并把匹配结果放进插件 Context。

---

## 🧩 插件管理

插件加载、重载、权限或执行速度有问题时，从这里找对应的模块：

| 模块 | 职责 |
|---|---|
| `plugin_manager.py` | 提供插件管理的总入口，并把下面几部分组合起来 |
| `plugin_manager_support.py` | 定义插件信息、加载记录和 Manifest 使用的数据类型，也包含共用工具 |
| `plugin_watcher.py` | 查找插件目录，检查 Manifest，读取稳定的源码快照，并让文件改动生效 |
| `plugin_generation.py` | 创建、启用和停止插件代；加载失败时撤回新代并尝试恢复旧代 |
| `plugin_runtime.py` | 管理插件声明的服务，检查调用权限，并阻止外部继续调用已停用的插件代 |
| `plugin_execution.py` | 限制每个插件的并发、排队、等待时间和同步任务；连续失败时暂停调用，并让插件轮流使用同步线程 |
| `plugin_data.py` | 创建并核对插件数据目录 `data_root/<插件名>/`，管理谁能使用这些路径 |

插件按目录的规范名排序加载。`plugin_watcher.py` 取得稳定的文件内容，`plugin_generation.py` 同时启用同一代的命令和服务，`plugin_runtime.py` 检查服务能否调用，`plugin_execution.py` 限制调用使用多少资源。完整过程见 [系统架构](02-architecture.md#-插件运行时)。

`plugin_execution.py` 根据 Manifest 的 `concurrency` 决定插件入口能否同时运行：

- `parallel`：最多同时运行插件配置的数量。
- `sequential`：每次只运行一个插件入口。

必需的 Python 模块在导入插件代码前检查。命令触发词冲突在启用新命令目录前检查，有冲突时会报告错误。

---

## 🧩 插件公开能力

开发插件时，大多数操作从 Context 开始。需要发消息、读写文件或调用 agent 时，可以从这里查看具体实现：

| 模块 | 职责 |
|---|---|
| `context.py` | 实现 `PluginContext`，让插件只看到自己的配置和 secret，并提供常用方法 |
| `interfaces.py` | 定义 Protocol（插件可调用对象的接口）、principal、capability 和模块间共用的接口 |
| `capabilities.py` | 实现 Core 提供给插件的能力，包括 agent 命令执行、本机工具权限，以及连接 Codex、SSH 的入口 |
| `plugin_base.py` | 提供消息段、Action、同步任务、文件和长消息拆分工具。`file://` URI 与本地路径可以互相转换 |

Core 根据当前插件名、用户、群、request ID 和 principal 创建 Context。插件配置只包含共用的公开设置与该插件自己的配置；插件 secret 只包含该插件自己的内容。Manifest 中声明的 capability 会对应 Core 创建的受限对象，能否使用还取决于当前调用身份和权限。

---

## 💬 会话、调度与投递

查多轮对话、定时任务和发送状态时，用下面这张表找到各自的实现：

| 模块 | 职责 |
|---|---|
| `session.py` | 保存会话副本、会话键和超时时间；让同一会话依次修改，并一次保存全部修改 |
| `scheduler.py` | 使用 APScheduler 登记 Manifest cron 和一次性任务，并根据 APScheduler 版本在限定时间内关闭 |
| `scheduled_settlements.py` | 保存定时投递还没执行完的结算回调；恢复后继续执行，成功后删除记录 |
| `user_schedules.py` | 管理 `data_root/user_schedules.json` 中的用户定时任务：创建、列出、删除、计算下次时间、检查数量、间隔和每天次数，并处理停机错过的任务 |
| `delivery.py` | 定义进程内的发送回执和定时任务的目标消息，收到发送确认后再提交状态（commit-after-ack） |
| `durable_fanout.py` | 让使用它的插件保存多目标通知的进度，恢复后继续未完成的目标 |
| `async_keyed_lock.py` | 为每个业务键提供异步锁，让同一个键的操作依次执行 |
| `inbound_backlog.py` | 按发送者分别记录已到达、还没开始处理的消息，供 `inbound_backlog` capability 查询 |

用户推进的多轮对话由 Session 管理。定时任务由 Scheduler 触发，再由 `app_scheduling.py` 按广播、目标化、回复原会话或静默方式处理。Delivery 把真实发送结果交给业务代码。需要保存多目标通知的进度时，插件使用 Durable Fanout。

---

## 🌐 OneBot 与网络

收不到消息、发不出回复，或者远程文件下载失败时，从这里找对应的网络模块：

| 模块 | 职责 |
|---|---|
| `onebot.py` | 通过 HTTP Action 发送消息；管理主动 WebSocket 连接，断开后逐次延长重连等待时间 |
| `server.py` | 提供 HTTP `/event`、WebSocket `/ws`、`/health`、`/metrics`，并管理 Inbound 排队 |
| `inbound_policy.py` | 检查监听地址、本机回环地址（loopback）和代理设置。Inbound 是否需要 token 由 `server.py` 检查 |
| `safe_http.py` | 请求前检查 URL、DNS、目标网段和每次重定向，阻止不允许的目标 |
| `bounded_http.py` | 分段读取响应，检查状态码和内容类型，并限制响应大小 |
| `image_validation.py` | 检查图片类型、尺寸、像素和解码时需要的资源 |

Inbound HTTP 与 WebSocket 使用相同的鉴权和会话排序。聊天内容指定的远程地址，先由 `safe_http.py` 检查，再由 `bounded_http.py` 限制读取大小。固定服务或管理员配置的地址可以直接使用 `bounded_http.py`；它只限制响应，不判断地址是否可信。

---

## 🔐 配置、AI 与安全

配置没有生效、模型无法使用，或者需要处理私有文件和外部进程时，查下面的模块：

| 模块 | 职责 |
|---|---|
| `config.py` | 读取并检查 JSON，记录文件状态，创建带 revision 的只读快照，并监视文件变化 |
| `ai.py` | 选择 Provider、模型 profile 和插件 route，处理重试、换用后备模型和总时间限制 |
| `ai_images.py` | 按模型声明的模态缩放并编码图片，或为文本模型提供图片描述 |
| `atomic_store.py` | 完整替换 JSON 或字节文件，防止只写一半；需要时从 JSON 备份恢复 |
| `private_files.py` | 创建只给当前本机用户使用的文件，收紧目录权限，并以 0600 权限安全写入凭据 JSON |
| `process_tree.py`、`windows_job.py` | 让插件执行外部命令。每条命令都有独立进程树，在 Windows 使用 Job 对象，在 POSIX 使用进程组。stdout 与 stderr 共用输出上限；超时或取消时，结束整个进程树。`/shell` 和小青 agent 共用这些功能 |
| `bounded_file_cache.py` | 管理磁盘缓存。按过期时间（TTL）、最近使用情况（LRU）、条目数和总字节数清理文件 |

公开配置和 secrets 分开保存。应用按 revision 启用新快照。每次 AI 调用都从同一 revision 读取 provider、模型、插件 route 和凭据，避免混用新旧设置。

---

## 📌 基础设施

以下模块供其他部分共用：

| 模块 | 职责 |
|---|---|
| `log.py` | 记录和输出日志，保护敏感内容，并关联同一次请求的日志，详见下文 |
| `metrics.py` | 按插件、命令和全局统计调用次数、耗时、慢调用、错误、取消次数和成功率 |
| `clock.py` | 按配置时区取当前时间 |
| `constants.py` | 保存 Core 各部分共用的默认值和限制 |
| `exceptions.py` | 定义 Core 使用的异常类型 |
| `version.py` | 从项目信息或已安装 wheel 的信息中读取当前版本 |
| `__init__.py` | 标记 Core 包，开头的说明按用途列出各模块 |

`log.py` 负责以下工作：

- 生成 `LogEvent` 日志，并用长度加进程内 HMAC 指纹代替敏感文字。
- 整理异常摘要，写出不含异常消息的回溯，并隐藏第三方库日志参数里的敏感内容。
- 关联同一 request ID 的日志。
- 读取 `logging` 配置块，设置日志级别和格式，输出到控制台与 `logs/xiaoqing.log`，并按天轮转文件。
- 记录日志无法输出时的故障，以及没有捕获的异常和事件循环异常。

---

## 🏗️ 关键所有权

遇到资源没有关闭，或者准备增加一个长期运行的资源时，先用这张表确认谁负责创建和关闭：

| 资源 | 创建者 | 关闭者 |
|---|---|---|
| 共享 HTTP Session | `XiaoQingApp` | `app_lifecycle.py` |
| Inbound Server | `app_ingress.py` | `app_lifecycle.py` |
| 主动 WebSocket Client | `app_ingress.py` | `app_lifecycle.py` |
| Plugin Generation | `plugin_generation.py` | `plugin_generation.py` |
| 插件内嵌服务 | 插件 `init()` | 插件 `shutdown()` |
| Scheduler | `app_lifecycle.py` | `app_lifecycle.py` |
| Config Watcher | `app_lifecycle.py` 调用 `ConfigManager.watch()` | `app_lifecycle.py` |
| Plugin Watcher | `app_plugin_watch.py` | `app_plugin_watch.py`；应用关闭时由 `app_lifecycle.py` 取消并等待任务结束 |

每种资源都要明确由谁关闭。应用关闭时，先停止仍在使用资源的任务，再关闭资源。

`DeliveryReceipt` 跟踪发送一条回复需要的全部物理 Action。全部成功时，它提交状态；明确失败时，它回滚；不确定是否发出时，它记录未知结果。暂存、拆分消息的消息 ID、HTTP 事件确认和主动 WebSocket 通知怎样处理，见 [消息处理流程的回执](08-message-flow.md#回执)。

---

## 🩺 排障定位

找到最接近的现象，先看“首要模块”，再根据需要检查右边的文件：

| 现象 | 首要模块 | 关联模块 |
|---|---|---|
| OneBot 连接与重连 | `onebot.py` | `app_ingress.py`, `app_config_apply.py`, `app_lifecycle.py` |
| Inbound 鉴权与端口 | `server.py` | `inbound_policy.py`, `app_ingress.py` |
| 命令匹配 | `router.py` | `dispatcher.py`, `models.py` |
| 命令或会话被拒（权限、场景） | `router.py` 的 `command_access` | 对应插件 `plugin.json` |
| Core 提供给插件的能力缺失 | `app_plugin_context.py` | 对应命令的 `plugin.json` |
| agent 代为执行命令 | `dispatcher.py` 的 `run_command_text` | `app_plugin_context.py`, `plugins/xiaoqing_agent/tools.py` |
| 聊天取不到网上生活 | `capabilities.py` 的 `LifeContextService` | `app_plugin_context.py`, `plugins/xiaoqing_chat/life/online.py`, `plugins/xiaoqing_life/turn_context.py` |
| 记忆读写被拒或为空 | `capabilities.py` 的 `MemoryService` | `app_plugin_context.py`, `plugins/xiaoqing_memory/scopes.py`, `plugins/xiaoqing_chat/memory/client.py` |
| `/qq` 查群、撤回或 OneBot 动作没有结果 | `capabilities.py` 的 `OneBotActionsService` | `app_plugin_context.py`, `app_delivery.py` 的 `_request_onebot_action`, `plugins/xiaoqing_chat/qq.py` |
| 群聊参与 | `dispatcher.py` | Smalltalk Provider 插件 |
| 插件加载与重载 | `plugin_watcher.py` | `plugin_generation.py`, `plugin_runtime.py` |
| 插件超时与过载 | `plugin_execution.py` | `dispatcher.py` |
| Session 状态 | `session.py` | 对应插件 session handler |
| 定时消息 | `app_scheduling.py` | `scheduler.py`, `durable_fanout.py`, 对应插件 handler |
| AI route | `ai.py` | `config.py`, `context.py` |
| 外部 URL | `safe_http.py` | `bounded_http.py`, 对应插件 |

---

## 🧭 下一步

- 公开接口签名：[API 参考](05-api-reference.md)
- 完整消息阶段：[消息处理流程](08-message-flow.md)
- 配置字段：[配置详解](06-configuration.md)
