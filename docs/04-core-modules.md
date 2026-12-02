# 04 - Core 模块

中文 | [English](en/04-core-modules.md)

当你要改 Core 代码或定位一条报错、却不确定该打开哪个文件时，从本章入手。你可以把它当作一份按职责分层的源码地图：端口绑定失败先看网络接入，定时消息发出后状态没更新先看调度与投递。表中未标目录的 `.py` 文件都位于 `core/` 下。

> [!TIP]
> 阅读本章前，建议先看 [系统架构](02-architecture.md) 了解各层的协作方式；如果你已经在排查具体现象，可以直接跳到文末的 [排障定位](#排障定位)；只查插件公开接口请看 [API 参考](05-api-reference.md)。

---

## 应用装配与生命周期

你启动小青后，最先接触的就是这一层：它把所有组件装配成 `XiaoQingApp`，并管好配置发布、端口切换、范围遗忘和有序关闭。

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

如果你要排查 `/xc 重置` 后某些数据为什么还在，直接打开 `app_forget.py`。它会先删掉私聊范围的用户定时任务，再找出磁盘上每个声明了 `forget` 的插件：

- 已加载的插件立即调用。
- 没加载且数据目录里存过东西的，或清理失败的，记进 `data_root/forget_pending.json`。
- 已加载的插件按定时任务重试，没加载的等下次加载时重试。

换言之，`XiaoQingApp` 本身只做总装配，具体工作按主题拆在对应的 `app_*` 模块里。你想顺着启动到退出的完整顺序读代码，从 `app_lifecycle.py` 开始最省事。

---

## 消息分发与命令

当你发现消息进了错误的插件、命令没匹配上，或权限拦截不符合预期时，直接从这一组文件排查：

| 模块 | 职责 |
|---|---|
| `message.py` | 统一 OneBot 消息段，提取文字和发送者显示名，判断名称、@、图片等信息 |
| `dispatcher.py` | 创建 `MessageContext`，依次执行 A–G 步骤，调用 Session 与插件。`run_command_text` 替 agent 执行命令 |
| `router.py` | 根据 Manifest 建立命令树和触发词索引，解析子命令并检查冲突。`command_access` 是全项目唯一的命令权限判断 |
| `args.py` | 用 `ParsedArgs` 解析文字参数与选项 |
| `models.py` | 定义 OneBot、Manifest、命令和服务的数据结构 |
| `auth.py` | 检查 Inbound Bearer 凭据；用恒定时间比较，避免响应时间泄露 token 匹配了多少 |
| `public_errors.py` | 处理插件没有预料到的异常：给用户返回可公开的提示，并写一行 `public_error` 日志。它根据异常链判断原因，日志带异常类型、位置和 request ID，不含异常消息 |

你追一条消息的去向时，记住 `dispatcher.py` 的固定顺序就行：处理门控、URL、Bot 名称、会话、命令、命令兜底、闲聊。`router.py` 根据校验通过的 Manifest 建立只读命令目录，并把匹配到的命令节点放进插件 Context。

---

## 插件管理

当你遇到插件没加载、热重载失败、服务权限被拒或执行超时时，打开下面这些文件：

| 模块 | 职责 |
|---|---|
| `plugin_manager.py` | 提供插件管理的总入口，并把下面几部分组合起来 |
| `plugin_manager_support.py` | 定义插件信息、加载记录和 Manifest 使用的数据类型，也包含共用工具 |
| `plugin_watcher.py` | 查找插件目录，检查 Manifest，读取稳定的源码快照，并让文件改动生效 |
| `plugin_generation.py` | 创建、启用和停止插件代；加载失败时撤回新代并尝试恢复旧代 |
| `plugin_runtime.py` | 管理插件声明的服务，检查调用权限，并阻止外部继续调用已停用的插件代 |
| `plugin_execution.py` | 限制每个插件的并发、排队、等待时间和同步任务；连续失败时暂停调用，并让插件轮流使用同步线程 |
| `plugin_data.py` | 创建并核对插件数据目录 `data_root/<插件名>/`，管理谁能使用这些路径 |

各模块的分工可以按加载顺序记：插件按目录规范名排序加载，`plugin_watcher.py` 拿到稳定的文件内容，`plugin_generation.py` 同时启用同一代的命令和服务，`plugin_runtime.py` 检查服务调用权限，`plugin_execution.py` 负责并发、排队和熔断限制。完整机制见 [系统架构的插件运行时](02-architecture.md#插件运行时)。

在 `plugin_execution.py` 里，Manifest 的 `concurrency` 决定入口能否并发：

- `parallel`：最多同时运行该插件配置的并发上限。
- `sequential`：同一时刻只运行一个插件入口。

必需的 Python 模块在导入插件代码前就会检查；命令触发词冲突在启用新命令目录前检查并报错。

---

## 插件公开能力

你写插件时，几乎所有框架能力都从 `context` 拿到。想看发消息、读写配置或调用其他插件在 Core 里怎么实现，查这四个文件：

| 模块 | 职责 |
|---|---|
| `context.py` | 实现 `PluginContext`，让插件只看到自己的配置和 secret，并提供常用方法 |
| `interfaces.py` | 定义 Protocol（插件可调用对象的接口）、principal、capability 和模块间共用的接口 |
| `capabilities.py` | 实现 Core 提供给插件的能力，包括 agent 命令执行、本机工具权限，以及连接 Codex、SSH 的入口 |
| `plugin_base.py` | 提供消息段、Action、同步任务、文件和长消息拆分工具。`file://` URI 与本地路径可以互相转换 |

Core 会按当前插件名、用户、群、request ID 和 principal 创建 Context。插件配置只暴露公共设置和它自己的命名空间，secret 只暴露它自己的内容；Manifest 里声明的 capability 会对应成受限对象，能不能调用还会结合当前调用者身份二次核对。

---

## 会话、调度与投递

当你要查多轮对话状态丢失、定时任务没触发，或回复发出后业务状态没落盘时，看这一组模块：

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

你可以按交互模式把它们对应起来：由用户一步步推动的多轮交互走 `session.py`；按时间触发的任务由 `scheduler.py` 唤醒，再交给 `app_scheduling.py` 按广播、目标化、回复原会话或静默方式投递；需要确认送达后再写状态时走 `delivery.py`；要给多个目标发通知且重启不重发时走 `durable_fanout.py`。

---

## OneBot 与网络

收不到消息、发不出回复，或者下载远程图片和网页失败时，你直接从这六个文件找原因：

| 模块 | 职责 |
|---|---|
| `onebot.py` | 通过 HTTP Action 发送消息；管理主动 WebSocket 连接，断开后逐次延长重连等待时间 |
| `server.py` | 提供 HTTP `/event`、WebSocket `/ws`、`/health`、`/metrics`，并管理 Inbound 排队 |
| `inbound_policy.py` | 检查监听地址、本机回环地址（loopback）和代理设置。Inbound 是否需要 token 由 `server.py` 检查 |
| `safe_http.py` | 请求前检查 URL、DNS、目标网段和每次重定向，阻止不允许的目标 |
| `bounded_http.py` | 分段读取响应，检查状态码和内容类型，并限制响应大小 |
| `image_validation.py` | 检查图片类型、尺寸、像素和解码时需要的资源 |

注意 `safe_http.py` 和 `bounded_http.py` 的分工：只要 URL 来自聊天内容或外部不可信输入，先过 `safe_http.py` 校验目标地址，再过 `bounded_http.py` 限制响应体；如果是固定服务或管理员配置的地址，可以直接用 `bounded_http.py` 限制读取量，它不负责判断地址是否可信。

---

## 配置、AI 与安全

当配置热重载没生效、模型路由选错，或你要处理凭据文件与外部子进程时，看这里：

| 模块 | 职责 |
|---|---|
| `config.py` | 读取并检查 JSON，记录文件状态，创建带 revision 的只读快照，并监视文件变化 |
| `ai.py` | 选择 Provider、模型 profile 和插件 route，处理重试、换用后备模型和总时间限制 |
| `ai_images.py` | 按模型声明的模态缩放并编码图片，或为文本模型提供图片描述 |
| `atomic_store.py` | 完整替换 JSON 或字节文件，防止只写一半；需要时从 JSON 备份恢复 |
| `private_files.py` | 创建只给当前本机用户使用的文件，收紧目录权限，并以 0600 权限安全写入凭据 JSON |
| `process_tree.py`、`windows_job.py` | 让插件执行外部命令。每条命令都有独立进程树，在 Windows 使用 Job 对象，在 POSIX 使用进程组。stdout 与 stderr 共用输出上限；超时或取消时，结束整个进程树。`/shell` 和小青 agent 共用这些功能 |
| `bounded_file_cache.py` | 管理磁盘缓存。按过期时间（TTL）、最近使用情况（LRU）、条目数和总字节数清理文件 |

公开配置和凭据分开存放，应用按 `revision` 推进快照。每次 AI 调用都会从同一个 `revision` 读取 provider、模型、插件 route 和凭据，避免一次请求里混入新旧配置。

---

## 基础设施

下面这些公共模块被 Core 和插件共同复用：

| 模块 | 职责 |
|---|---|
| `log.py` | 记录和输出日志，保护敏感内容，并关联同一次请求的日志，详见下文 |
| `metrics.py` | 按插件、命令和全局统计调用次数、耗时、慢调用、错误、取消次数和成功率 |
| `clock.py` | 按配置时区取当前时间 |
| `constants.py` | 保存 Core 各部分共用的默认值和限制 |
| `exceptions.py` | 定义 Core 使用的异常类型 |
| `version.py` | 从项目信息或已安装 wheel 的信息中读取当前版本 |
| `__init__.py` | 标记 Core 包，开头的说明按用途列出各模块 |

排查日志格式或脱敏规则时，重点看 `log.py`。它完成五件事：

- 生成 `LogEvent` 日志，并用长度加进程内 HMAC 指纹代替敏感文字。
- 整理异常摘要，写出不含异常消息的回溯，并隐藏第三方库日志参数里的敏感内容。
- 关联同一 request ID 的日志。
- 读取 `logging` 配置块，设置日志级别和格式，输出到控制台与 `logs/xiaoqing.log`，并按天轮转文件。
- 记录日志无法输出时的故障，以及没有捕获的异常和事件循环异常。

---

## 关键所有权

如果你发现退出时有资源泄露，或准备在 Core 里新增一个常驻资源，先对照下表明确它的创建者与关闭者：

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

原则很简单：每种资源都要有唯一明确的关闭者；退出时先停掉还在使用它的任务，再回收资源本身。`DeliveryReceipt` 的暂存、拆条和回执细节见 [消息处理流程的回执](08-message-flow.md#回执)。

---

## 排障定位

对照最接近的故障现象，先打开“首要模块”，需要上下文再看右侧的关联模块：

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

## 下一步

- 公开接口签名：[API 参考](05-api-reference.md)
- 完整消息阶段：[消息处理流程](08-message-flow.md)
- 配置字段：[配置详解](06-configuration.md)
