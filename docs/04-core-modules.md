# 04 - Core 模块

中文 | [English](en/04-core-modules.md)

本章按目录列出 `core/` 里每个源文件的职责，帮你从一个现象找到对应的源码。想了解各部分怎样配合，读[系统架构](02-architecture.md)；想跟着一条消息走一遍，读[消息处理流程](08-message-flow.md)。

表中路径相对 `core/`。将路径分隔符换成点、去掉 `.py`，即可得到 `core` 下的导入路径。插件入口常用 `from core.sdk.plugin_base import segments`。除表中列出的以外，每个包的 `__init__.py` 只是包标记。

| 模块 | 职责 |
|---|---|
| `__init__.py` | 提供 `VERSION`：在源码目录读取 `pyproject.toml`，安装后读取发行元数据 |
| `persona.md` | 随包提供的人设卡 |
| `app/__init__.py` | `XiaoQingApp`：创建配置、身份、插件管理、调度、会话、分发器、通道管理和网页服务，并把它们连起来 |
| `app/config.py` | `ConfigManager` 读取并校验 `config.json` 和 `secrets.json`（通道按各自注册的模型校验），发布只读快照，持久化插件密钥更新 |
| `app/lifecycle.py` | 依次启动共享 HTTP 会话、插件、网页、调度和通道；停机时先停会话清理和网页，再停通道、调度、插件和 HTTP 会话，某一步失败时记录下来并继续其余步骤 |
| `app/plugin_context.py` | 为每次回调创建插件上下文，按清单和当前主体签发能力与服务入口，处理账号绑定、用户定时任务，协调范围遗忘与失败重试 |
| `app/delivery.py` | 把分发结果变成标准动作，按通道发送，拆分后逐段结算回执，发送成功后通知出站观察者 |
| `app/scheduling.py` | 登记插件和用户的定时任务，到点签发主体并按投递方式发送结果，持久化并重放待结算的回执 |
| `app/web.py` | 监听网页端口，挂上各插件的站点，处理登录会话、CSRF 和安全响应头 |
| `channels/__init__.py`、`channels/base.py` | 按类型名加载内置通道（`onebot`、`telegram`、`generic`），定义 `ChannelAdapter`、`ChannelRuntime`、`ChannelConfig`、`ChannelCapabilities` 和入站接纳的异常 |
| `channels/registry.py` | `ChannelManager`：按配置顺序启动、逆序停止适配器，接纳标准事件：限制总容量，保持同一会话里同一个人的顺序，去重，按来源通道回发 |
| `channels/onebot/adapter.py` | 一个 OneBot 通道：组装入站服务、主动 WebSocket 和 HTTP 发送器，发送时依次尝试主动连接、反向连接和 HTTP |
| `channels/onebot/codec.py` | OneBot v11 报文与标准事件、动作的互相转换 |
| `channels/onebot/server.py` | HTTP 与 WebSocket 入站入口：鉴权、过载响应、向已连接的客户端广播动作、`/health` 和 `/metrics` |
| `channels/onebot/transport.py` | OneBot 的 HTTP 发送器和主动 WebSocket 客户端：断线重连，按 `echo` 匹配动作回执 |
| `channels/onebot/stickers.json` | OneBot 内置表情的名称表 |
| `channels/telegram/adapter.py` | 轮询、Webhook、消息转换、媒体和 Bot API 投递 |
| `channels/generic/adapter.py` | 面向外部 Bridge：接收经过鉴权的 JSON 事件，经 WebSocket 或 `action_url` 发送动作，按 `echo` 对应回执 |
| `runtime/config.py` | `ConfigSnapshot`、冻结配置的 `freeze_config_mapping`，以及 `plugin_execution` 的设置模型 |
| `runtime/context.py` | `PluginContext`：只含本插件配置与密钥的视图，会话、静音和密钥读写接口 |
| `runtime/dispatcher.py` | `Dispatcher`：按门控、URL、Bot 名称、活动会话、命令、未知命令提示和闲聊的顺序分发事件，管理群静音，提供 `run_command_text` |
| `runtime/identity.py` | `IdentityRegistry` 保存账号绑定并在同一事务里迁移数据；`AppIdentityService` 解析主账号、保存管理员名单、签发并核对主体 |
| `runtime/models.py` | 校验 `plugin.json`：命令、定时任务、服务、网页和能力声明 |
| `runtime/plugin_execution.py` | `PluginExecutionGate`：按插件限制并发、排队和总时限，并负责关停 |
| `runtime/plugin_manager.py` | `PluginManager`：读取清单，检查依赖，导入入口，发布命令和服务；停止时卸载插件并关闭同步线程池 |
| `runtime/scheduler.py` | `SchedulerManager`：登记 cron 任务和一次性任务，停机时等待运行中的任务退出 |
| `runtime/user_schedules.py` | 用户定时任务的日程表：保存、上限检查、下次运行时刻，以及停机错过后的补跑 |
| `runtime/web_login.py` | 签发和兑换一次性登录码，保存、核对和撤销浏览器会话 |
| `sdk/address.py` | 通道名、账号 `channel_id:peer_id`、主账号解析和会话范围的编解码 |
| `sdk/ai.py` | 解析模型 route 配置，执行有界的补全、音频转写和向量请求，读取图片证据 |
| `sdk/args.py` | 命令参数的分词、选项和整数解析 |
| `sdk/capabilities.py` | 密钥管理 `SecretAdminService`、通道原始操作、服务调用结算、按人读取摘要和 `AIService`，以及权限复核 |
| `sdk/delivery.py` | `DeliveryReceipt`、`DeliverySegments`、`ScheduledDelivery`，定时目标解析，多目标投递进度的持久化 |
| `sdk/execution.py` | 共享同步线程池、回调作用域、执行异常和 `offload_plugin_sync` |
| `sdk/interfaces.py` | `PluginPrincipal`、`DeliveryTarget`、`PluginCapabilities`、`PluginContextProtocol` 和账号迁移钩子 `OwnerMigration` |
| `sdk/message.py` | `PluginRequest`，消息段扫描，命令前缀与 Bot 名称解析，排队消息登记 `InboundBacklog` |
| `sdk/persona.py` | 读取人设卡，按〔聊天〕〔办事〕〔心境〕〔作息〕〔手头〕取出人设文字、每天带浮动的作息安排和手头的事 |
| `sdk/plugin_base.py` | 插件共用的函数：消息段构建、动作构造、`run_sync`、有界并发、主动素材递交、配置取值、原子文件读写和长消息拆分 |
| `sdk/public_errors.py` | 把内部异常转换为可公开的错误回复，并记录脱敏的诊断信息 |
| `sdk/router.py` | `CommandRouter` 匹配触发词和子命令的快捷词，建立只读命令目录，解析别名和子命令，`command_access` 判断场景与权限 |
| `sdk/session.py` | `SessionManager`：按通道、用户和群保存会话，在副本上执行事务，串行调用，处理取消和过期 |
| `sdk/types.py` | `CanonicalEvent`、`CanonicalAction`、`Sender` 和 `CanonicalSegment` |
| `sdk/web.py` | 插件网页用到的登录者 `WebVisitor`、CSRF 检查和共用响应头 |
| `sdk/web_assets/` | 各网页共用的字体 `fusion-pixel.woff2`、样式 `theme.css` 和字体许可证 |
| `shared/atomic_store.py` | 原子写文件，按路径加锁，读写 JSON，有界文件缓存 |
| `shared/bounded_http.py` | 限制响应和解压大小，验证公开地址、DNS 解析和重定向 |
| `shared/config.py` | 校验监听地址与 Bearer 凭据，读取配置快照，解析密钥路径 |
| `shared/constants.py` | 运行默认值、限制和时区辅助函数 |
| `shared/exceptions.py` | `PluginLoadError` 和 `ConfigLoadError` |
| `shared/image_validation.py` | 检查图像格式、像素数与动画帧数 |
| `shared/lifecycle.py` | 取消时仍要做完的收尾工作、后台任务登记和按键互斥锁 |
| `shared/log.py` | 结构化日志、request ID 关联、脱敏和运行指标 |
| `shared/process_tree.py` | 运行外部命令，限制输出，超时或取消时回收整个进程树；也能启动一条持续运行的命令，把整棵进程树交给调用方管理 |
| `shared/text.py` | 检查控制字符，清洗和截断外部文字，核对摘录，隐去记录里的凭据 |
| `shared/windows_job.py` | 使用 Windows Job Object 约束和关闭进程树 |

---

## 排障定位

命令被拒时，沿 `runtime/dispatcher.py`、`sdk/router.py` 和 `app/plugin_context.py` 核对路由与主体权限。定时消息缺少确认时，沿 `app/scheduling.py`、`app/delivery.py` 和 `sdk/delivery.py` 核对目标与回执。事件入站过载返回 HTTP 503，OneBot 的入口位于 `channels/onebot/server.py`，Generic 和 Telegram Webhook 在各自的 `adapter.py` 里。

[系统架构](02-architecture.md) · [插件开发](03-plugin-development.md) · [API 参考](05-api-reference.md)
