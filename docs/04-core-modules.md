# 04 - Core 模块

中文 | [English](en/04-core-modules.md)

下表列出 `core/` 中的运行模块。包入口为 `__init__.py`。

| 模块 | 职责 |
|---|---|
| `app.py` | 装配应用、配置、路由和插件服务 |
| `app_lifecycle.py` | 启动监听和调度，依序关闭入口、插件、线程池与 HTTP 会话 |
| `app_plugin_context.py` | 按清单和当前主体签发能力，协调范围遗忘与失败重试 |
| `capabilities.py` | 创建与核对主体，执行命令、本机工具和 OneBot 动作授权 |
| `context.py` | 构造 PluginContext，隔离配置与密钥，为服务请求绑定调用方身份 |
| `interfaces.py` | 定义插件请求边界使用的身份、投递目标和能力接口 |
| `plugin_manager.py` | 核验目录、依赖和导入来源，加载插件、登记命令和服务并关闭插件 |
| `plugin_execution.py` | 限制执行时间和排队人数，管理同步线程池和取消后的资源释放 |
| `plugin_base.py` | 提供插件共用的消息段、动作、文件操作、同步任务和投递帮助函数 |
| `models.py` | 校验配置、插件清单及 OneBot 数据结构 |
| `message.py` | 解析消息段、发送者和正文，构造 PluginRequest |
| `router.py` | 建立命令目录、解析别名和子命令，检查场景与权限 |
| `args.py` | 解析命令参数和选项 |
| `dispatcher.py` | 按门控、链接、呼名、会话、命令和闲聊的顺序分发事件 |
| `session.py` | 管理用户会话的所属插件、串行调用、取消和超时 |
| `app_delivery.py` | 连接应用的 OneBot 入站、发送、去重与动作回执 |
| `server.py` | 提供 HTTP 与 WebSocket 入口、鉴权、入站排序、过载响应及健康检查 |
| `onebot.py` | 实现 OneBot HTTP 动作、主动 WebSocket 连接和动作响应匹配 |
| `app_scheduling.py` | 启动时登记任务，签发执行主体，投递并重试待结算结果 |
| `scheduler.py` | 运行 APScheduler 任务 |
| `delivery.py` | 表示消息交付结果与回执，持久化多目标投递进度 |
| `user_schedules.py` | 按所有者保存、查询和取消用户定时任务 |
| `config.py` | 读取配置和凭据，创建配置快照并处理插件密钥的持久更新 |
| `ai.py` | 选择模型路由、适配输入并执行有界模型请求 |
| `bounded_http.py` | 限制响应和解压大小，验证公开地址、DNS 解析和重定向 |
| `image_validation.py` | 检查图像格式、像素数与动画帧数 |
| `atomic_store.py` | 提供原子文件更新、备份及路径锁 |
| `lifecycle.py` | 提供异步资源初始化与收尾工具 |
| `log.py` | 配置结构化日志、请求关联与运行指标 |
| `constants.py` | 集中定义运行默认值、限制和时区辅助函数 |
| `public_errors.py` | 将内部异常转换为可公开的错误，并记录脱敏诊断信息 |
| `exceptions.py` | 定义 Core 的异常类型 |
| `process_tree.py` | 管理子进程树的生命周期 |
| `windows_job.py` | 使用 Windows Job Object 约束和关闭进程树 |

## 排障定位

命令被拒时，沿 `dispatcher.py`、`router.py` 和 `app_plugin_context.py` 核对路由与主体权限。定时消息缺少确认时，沿 `app_scheduling.py`、`app_delivery.py` 和 `delivery.py` 核对目标与回执。事件入站过载返回 HTTP 503，入口位于 `server.py`。

[系统架构](02-architecture.md) · [插件开发](03-plugin-development.md) · [API 参考](05-api-reference.md)
