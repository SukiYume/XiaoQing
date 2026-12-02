# 00 - 项目概览

中文 | [English](en/00-overview.md)

读完这一篇，你会知道小青由哪些部分组成、能做什么，也会认识后面章节常用的几个概念。

> [!TIP]
> 想先把小青跑起来，可以直接看[快速开始](01-getting-started.md)。遇到不熟悉的概念时，再回来查。

---

## 项目定位

XiaoQingBot 是一个用 Python 写的 QQ 助手。它通过 OneBot v11 收发消息，用插件提供各种功能，异步处理基于 Python 的 `asyncio`。项目分为两部分：

- `core/` 是框架，下文称为 Core。它连接 OneBot，把消息交给合适的插件，并管理插件的加载、会话、定时任务、配置、执行限制和运行指标。
- `plugins/` 里是具体功能，包括聊天、个人管理、科研工具、远程操作、链接解析、外部服务和娱乐。

你在 QQ 里发的消息先到 OneBot，再由 Core 交给插件。回复沿着相反的方向发回：

```mermaid
flowchart LR
    A["QQ"] <--> B["OneBot"]
    B <--> C["XiaoQing Core"]
    C <--> D["插件"]
```

你可以把它放在个人电脑、家庭服务器、NAS、可信内网，或有反向代理保护的私人服务器上，需要 Python 3.11 或更高版本。如果你准备修改代码，请先看[代码与验证约定](03-plugin-development.md#代码与验证约定)，了解格式和测试要求。

---

## 能力版图

| 领域 | 代表插件 | 能力 |
|---|---|---|
| Core 管理 | `bot_core` | 分层帮助、插件列表、重载、群静音、secret 管理、运行指标 |
| 智能聊天 | `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, `xiaoqing_companion`, `smalltalk`, `chat`, `voice` | 多模态聊天、群聊参与、任务代理、角色自己的网上生活、跨聊天与办事的长期记忆、主动素材账本、基础问答、TTS |
| 个人管理 | `pendo` | 日程、待办、笔记、日记、账本、提醒、Web、小组件 |
| 天文科研 | `apod`, `arxiv_filter`, `ads_paper`, `astro_tools`, `dict`, `chime` | 天文图、论文筛选、文献检索、计算、词典、FRB 数据 |
| 执行与运维 | `codex`, `shell`, `qingssh`, `jupyter`, `minecraft` | 后台代理、受控终端、SSH、Python REPL、RCON |
| 内容与服务 | `url_parser`, `github`, `earthquake`, `flickr`, `twitter`, `signin`, `adnmb` | 链接解析、趋势、快讯、公共摄影、媒体提取、签到、社区浏览 |
| 智能家居 | `xiaoai` | 米家设备查询与控制、小爱音箱桥接、天气 |
| 工具与娱乐 | `choice`, `color`, `wolframalpha`, `guess_number`, `qingpet`, `echo` | 随机选择、颜色、计算、游戏、宠物、回显 |
| 接入示例 | `example_source` | 新来源插件接入约定的示例（托小青带话），默认不加载 |

表中共有 36 个插件。想知道某个插件怎么用、怎么配置、数据存在哪里，请看[插件使用手册](09-plugins.md)。手册里还有命令速查表和定时任务总表。

---

## 核心概念

### OneBot

[OneBot v11](https://onebot.dev/) 是小青与 QQ 之间使用的通信协议。它规定了 QQ 事件和消息段的格式，以及程序怎样发送消息。发送消息这类请求叫作 Action。

接收消息有两种方式：

- **被动 Inbound**：OneBot 把事件推送到小青的 HTTP `/event` 或 WebSocket `/ws`。
- **主动 WebSocket**：小青主动连接 OneBot 的 WebSocket 服务。

发送回复时，小青可以使用 HTTP Action 或 WebSocket Action。

### Core

收到消息后，Core 先判断要不要处理，再依次检查：

1. 消息里是不是只有一个链接。
2. 用户是不是只叫了小青的名字。
3. 用户有没有正在进行的会话。
4. 消息是不是命令。
5. 是否交给闲聊插件。

某一步处理完后，后面的步骤可能不再执行，具体条件见[消息处理流程](08-message-flow.md)。Core 还会加载插件、读取配置、运行定时任务、主动发送消息，并在退出时清理资源。

### 插件

每个插件目录里都有一份 `plugin.json` 和一个 Python 入口文件。`plugin.json` 也叫 Manifest，写明插件的名称、命令、权限、可用场景、定时任务、依赖和需要监视的文件。Core 按固定顺序加载插件，并在启动时检查命令是否冲突、依赖是否可用。

插件通过 Core 传来的 `context` 使用自己的配置、密钥和数据目录，也可以用它访问 HTTP、AI、会话、指标和消息发送功能。

> [!WARNING]
> `context` 用来组织插件能调用的功能，不能隔离恶意代码。插件与小青运行在同一个 Python 进程里，拥有相同的系统权限，因此请只安装你信任的插件。

### 命令目录

插件的命令只需在 Manifest 里定义一次，Core 会把它们用于：

- `/help` 里的文字说明
- JSON 格式的命令目录
- 命令匹配
- 权限和使用场景检查
- 正确与错误示例的测试

谁能使用一条命令、能在私聊还是群聊里用，也写在 Manifest 里。Core 统一用 `command_access` 检查，规则见[系统架构的消息分发](02-architecture.md#消息分发)。

在 QQ 里可以一层一层往下查命令，最后一条会显示新增待办的具体用法：

```text
/help
/help pendo
/help pendo todo
/help pendo todo add
```

### 消息段

一条 QQ 消息可以同时包含文字、图片和引用。OneBot 会按原来的顺序，把它们拆成一个个**消息段**。常见类型有 `text`、`image`、`record`、`face`、`mface` 和 `reply`。写插件时，你可以用 `core.plugin_base` 提供的函数生成文字、图片、语音或组合回复。

### 会话与后台任务

需要用户接着输入时，使用 Session（会话），例如填表、猜数字、SSH 和 Jupyter。同一个会话里的消息会按顺序处理。插件先在一份副本上修改会话数据，提交后才会保存。

任务要运行较长时间时，使用插件的后台队列，例如 Codex 和 XiaoQing Agent。任务在后台运行，完成后由插件主动把结果发给用户。如果某项数据必须在消息送达后才能更新，插件会等到发送回执确认成功后再保存。

### 配置与数据

- `config/config.json` 保存一般设置。
- `config/secrets.json` 保存管理员 QQ 号、token 和第三方服务的密钥。
- `data/<plugin_name>/` 保存插件数据。
- `logs/` 保存运行日志。

配置、代码和数据分开存放。部署、备份或恢复时，你可以分别处理它们。

---

## 运行路径

下面是消息经过的主要组件：

```mermaid
flowchart TD
    E["OneBot 事件"] --> I["Inbound Server\n或主动 WS Client"]
    I --> A["XiaoQingApp"]
    A --> D["Dispatcher"]
    D --> R["Router"]
    D --> S["Session"]
    D --> ST["Smalltalk Provider"]
    R --> P["插件入口"]
    S --> P
    ST --> P
    P --> M["OneBot 消息段"]
    M --> O["HTTP 或 WS Action"]
```

想知道处理会在哪一步结束，请看[消息处理流程](08-message-flow.md)。想知道各组件分别负责什么，请看[系统架构](02-architecture.md)。

---

## 项目目录

```text
XiaoQing/
├── main.py  进程入口
├── pyproject.toml  元数据与工具配置
├── requirements.txt  直接依赖
├── config/  示例与本机配置
├── core/  Core 运行时
├── plugins/  插件源码
├── data/  插件数据
├── logs/  运行日志
├── docs/  项目手册
├── scripts/  启动、同步、UAT 与维护
├── tests/  自动化测试
└── test_reports/  本地 UAT 报告
```

Core 的代码按下面几组划分：

| 模块组 | 主要职责 |
|---|---|
| `app.py`, `app_*` | 组装各个组件，处理启动与退出、配置更新、网络连接和定时任务，并决定插件能使用哪些 Core 功能 |
| `dispatcher.py`, `router.py` | 决定消息由谁处理，找到对应的命令 |
| `plugin_manager.py`, `plugin_*` | 查找、加载和重载插件，限制插件的并发与执行时间，监视文件变化 |
| `session.py`, `scheduler.py` | 多轮会话和定时任务 |
| `onebot.py`, `server.py` | `onebot.py` 负责发送消息和主动 WebSocket 连接，`server.py` 接收 OneBot 推送的事件 |
| `context.py`, `interfaces.py`, `plugin_base.py` | 提供插件可以使用的接口和工具函数 |
| `config.py`, `ai.py`, `metrics.py` | 配置、模型路由和运行指标 |

想查看每个模块的作用，请看 [Core 模块详解](04-core-modules.md)。

---

## 设计边界

### 受信任插件

插件与小青运行在同一个进程里、拥有相同的系统权限。Core 负责隔离配置与数据目录、限制调用并发并管理重载，但无法防范恶意代码；部署前请先核对来源并阅读代码，详细执行闸门见 [插件信任模型](03-plugin-development.md#插件信任模型)。

### 有界资源

Core 会限制网络请求、插件执行、同步任务、队列、缓存和退出时的等待，以免它们无限占用资源。网络入口队列满时，标准 HTTP 上报会返回 503（`Inbound event queue overloaded`），主动 WebSocket 队列满时会丢弃该队列最早的一条消息并记录 `ws.queue.full`；插件排队、超时、熔断与重载时的具体回复见 [插件信任模型](03-plugin-development.md#插件信任模型)。

退出时，Core 按依赖关系清理资源。仍在使用的资源会等依赖它的组件停止后再关闭。

### 单一事实来源

修改或核对某项内容时，请以这些位置为准：

- **命令、插件信息、权限和可用场景**：插件的 Manifest。谁能在哪里使用命令，只在这里声明。
- **公开配置的结构**：`config/config.json.example`。
- **插件可以从 `context` 使用的接口**：`PluginContextProtocol`。
- **插件保存的数据**：该插件自己的数据目录。
- **关键接口的实际行为**：对应的自动化测试。

### 平台中立启动

无论使用哪种操作系统，都用 `python main.py` 启动。请先准备好 Python 环境并安装依赖。项目脚本会使用 `PATH` 中能找到的工具。

---

## 下一步

接下来按[快速开始](01-getting-started.md)安装小青，并让她回复第一条消息。
