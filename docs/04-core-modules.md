# 04 - Core 模块

中文 | [English](en/04-core-modules.md)

表中路径相对 `core/`。将路径分隔符换成点、去掉 `.py`，即可得到 `core` 下的导入路径。插件入口常用 `from core.sdk.plugin_base import segments`。

| 模块 | 职责 |
|---|---|
| `app/__init__.py` | 装配应用、配置、路由和插件服务 |
| `app/lifecycle.py` | 启动监听和调度，依序关闭入口、插件、线程池与 HTTP 会话 |
| `app/plugin_context.py` | 按清单和当前主体签发能力，协调范围遗忘与失败重试 |
| `app/delivery.py` | 按通道路由动作、去重并结算分片回执 |
| `app/scheduling.py` | 启动时登记任务，签发执行主体，投递并重试待结算结果 |
| `app/web.py` | 监听网页端口，挂上各插件的站点，处理登录会话、CSRF 和安全响应头 |
| `channels/registry.py` | 启动和停止适配器，接纳标准事件：限制总容量，保持同一会话的顺序，去重，按来源通道回发 |
| `runtime/identity.py` | 通过 `IdentityRegistry` 和 `AppIdentityService` 处理身份认领、资料迁移和主体校验 |
| `runtime/web_login.py` | 签发和兑换一次性登录码，保存、核对和撤销浏览器会话 |
| `channels/__init__.py`、`channels/base.py` | 按需加载已登记的通道，定义 `ChannelAdapter`、`ChannelRuntime` 和能力 |
| `channels/onebot/adapter.py`、`channels/onebot/codec.py` | 在 OneBot v11 报文与标准事件、动作之间转换 |
| `channels/telegram/adapter.py` | 处理轮询、Webhook、媒体和 Bot API 投递 |
| `channels/generic/adapter.py` | 接收经过鉴权的 JSON 事件，关联 HTTP/WS 投递回执 |
| `channels/onebot/server.py` | 提供 HTTP 与 WebSocket 入口、鉴权、过载响应、广播及健康检查 |
| `channels/onebot/transport.py` | 实现 OneBot HTTP 动作、主动 WebSocket 连接和动作响应匹配 |
| `runtime/context.py` | 构造 PluginContext，隔离配置与密钥，为服务请求绑定调用方身份 |
| `runtime/plugin_manager.py` | 核验目录、依赖和导入来源，加载插件、登记命令和服务并关闭插件 |
| `runtime/plugin_execution.py` | 按插件执行并发、排队、超时与关停策略 |
| `runtime/models.py` | 校验插件清单及命令、能力与调度声明 |
| `runtime/dispatcher.py` | 按门控、链接、呼名、会话、命令和闲聊的顺序分发事件 |
| `runtime/scheduler.py` | 注册、执行和停止 APScheduler 任务 |
| `runtime/user_schedules.py` | 按所有者保存、查询和取消用户定时任务 |
| `app/config.py` | `ConfigManager` 读取配置和凭据，按通道注册的模型校验并发布快照，持久化插件密钥更新 |
| `runtime/config.py` | 只读快照、配置树校验与插件执行策略 |
| `sdk/address.py` | 编解码通道账号、主身份和会话范围 |
| `sdk/types.py` | 定义 `CanonicalEvent`、`CanonicalAction`、`Sender` 和 `CanonicalSegment` |
| `sdk/execution.py` | 管理共享线程池、回调作用域和 `offload_plugin_sync` |
| `sdk/capabilities.py` | 提供已授权的服务调用、通道动作、AI 请求和密钥管理 |
| `sdk/interfaces.py` | 定义插件请求边界使用的身份、投递目标 `DeliveryTarget`、迁移钩子和能力接口 |
| `sdk/plugin_base.py` | 提供插件共用的消息段、动作、文件操作、同步任务和投递帮助函数 |
| `sdk/message.py` | 解析消息段、发送者和正文，构造 PluginRequest |
| `sdk/router.py` | 建立命令目录、解析别名和子命令，检查场景与权限 |
| `sdk/args.py` | 解析命令参数和选项 |
| `sdk/session.py` | 管理用户会话的所属插件、串行调用、取消和超时 |
| `sdk/delivery.py` | 解析定时目标，处理交付结果与回执，持久化多目标投递进度 |
| `sdk/ai.py` | 选择模型路由、适配输入并执行有界模型请求 |
| `sdk/web.py` | 给插件网页取得登录的人，提供共用字体和样式 |
| `sdk/public_errors.py` | 将内部异常转换为可公开的错误，并记录脱敏诊断信息 |
| `shared/config.py` | 校验监听地址与 Bearer 凭据，读取配置快照，解析密钥路径 |
| `shared/bounded_http.py` | 限制响应和解压大小，验证公开地址、DNS 解析和重定向 |
| `shared/image_validation.py` | 检查图像格式、像素数与动画帧数 |
| `shared/atomic_store.py` | 原子写文件、按路径加锁、读写 JSON 和有界文件缓存 |
| `shared/lifecycle.py` | 取消时仍要做完的收尾工作、后台任务登记和按键互斥锁 |
| `shared/log.py` | 配置结构化日志、请求关联与运行指标 |
| `shared/constants.py` | 集中定义运行默认值、限制和时区辅助函数 |
| `shared/exceptions.py` | 定义 Core 的异常类型 |
| `shared/process_tree.py` | 管理子进程树的生命周期 |
| `shared/windows_job.py` | 使用 Windows Job Object 约束和关闭进程树 |
| `shared/text.py` | 检查控制字符，清洗和截断外部文字，核对摘录 |

## 排障定位

命令被拒时，沿 `runtime/dispatcher.py`、`sdk/router.py` 和 `app/plugin_context.py` 核对路由与主体权限。定时消息缺少确认时，沿 `app/scheduling.py`、`app/delivery.py` 和 `sdk/delivery.py` 核对目标与回执。事件入站过载返回 HTTP 503，入口位于 `channels/onebot/server.py`。

[系统架构](02-architecture.md) · [插件开发](03-plugin-development.md) · [API 参考](05-api-reference.md)
