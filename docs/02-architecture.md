# 02 - 系统架构

`core.shared` 提供配置校验、快照读取和存储工具。`core.sdk` 使用这些工具，定义消息、地址和插件接口。`core.channels` 按接口适配各平台协议，管理入站准入和排队。`core.runtime` 分发消息、执行插件，账号认领和主体签发在 `core.runtime.identity`。`core.app` 装配这些组件并管理启停，通道配置由 `core.app.config` 读取和校验。插件只依赖 `core.sdk` 和 `core.shared`。

协议转换和认证由通道适配器负责。插件按 `context.principal.scope` 读写私聊资料与群聊历史，按 `context.principal.conversation_scope` 确定实际会话。回复要同时保存 `channel_id`、目标标识和消息 ID。范围由 `core.sdk.address` 的 `format_scope` 和 `parse_scope` 编解码，所有通道使用同一套编码。账号写作 `channel_id:peer_id`。要查询其他参与者当前的主身份，用 `core.sdk.address.scoped_owner(channel_id, user_id)`，它在命令、定时任务、服务和清除回调里都可用。

中文 | [English](en/02-architecture.md)

一条通道消息要经过四步：从网络进来，找到处理它的插件，由插件执行，再把回复发出去。读完本章，你会知道每一步由谁负责、数据归谁管、哪里出错会影响什么，以及五个小青插件怎样配合。想找具体源码，看 [Core 模块索引](04-core-modules.md)；想查插件能调用的接口，看 [插件 API](05-api-reference.md)。

> [!TIP]
> 第一次读代码时，可以先看 [消息处理流程](08-message-flow.md) 里的一条完整消息，再回来看各部分怎样配合。

---

## 架构总览

```mermaid
flowchart TD
    OB["OneBot v11\n(HTTP / WS)"]
    TG["Telegram Bot API"]
    BR["Generic Bridge"]
    subgraph Core["XiaoQing Core (XiaoQingApp)"]
        CM["ChannelManager"]
        CFG["Config +\nsecrets snapshot"]
        DR["Dispatcher +\nRouter"]
        PM["PluginManager\n(startup load)"]
        SCH["Scheduler\n(fan-out)"]
    end
    PL["Plugins\ncommands / services\nsessions / web / jobs"]
    OB <--> CM
    TG <--> CM
    BR <--> CM
    CM <--> DR
    Core -->|"capabilities"| PL
```

### 开发新通道

`channels` 下的键是稳定的实例名 `channel_id`。例如 `work` 和 `home` 可以同为 `"type": "telegram"`，分别使用自己的凭据。`config.json` 和 `secrets.json` 使用相同的实例名。改名会改变会话、历史数据和投递目标的地址。

所有协议共用 `core/sdk/types.py`。入站时，适配器鉴权并把协议报文转成 `CanonicalEvent`。出站时，适配器拆分并发送 `CanonicalAction`。两者都带 `channel_id`。账号认领后，私聊资料按主身份读取，回复仍使用本次消息的原通道和收件人。

`segments` 是后端解析的标准消息段。只传 `raw_text` 时，Core 将它补成一个文字段。缺少 `raw_text` 时，Core 按顺序拼接所有文字段。两者齐全时保留原值。

`XiaoQingApp` 向 `ChannelManager` 注入事件处理、动作发送、队列和停机参数。适配器只拿到 `ChannelRuntime`，身份规则由 `core/runtime/identity.py` 管理。宿主和适配器在同一进程内运行。

1. 内置协议放在 `core/channels/<type>/`。每个目录的 `adapter.py` 导出 `Adapter`，声明 `platform`、`config_model` 和 `capabilities`。可以参考 `generic/adapter.py`。
2. 按 `base.py` 中的 `ChannelAdapter` 实现接口。构造参数统一为 `(channel_id, config, secrets, runtime)`。`ChannelRuntime` 提供共享 HTTP 会话与回调。校验后的事件交给 `runtime.receive`，由它排队、去重和记录处理失败，并返回可以等待的任务。`inline=True` 把回复动作交还适配器执行，`require_ack=True` 要求每条回复都确认送达，`waiting_limit` 限制这个会话排队的条数。
3. 在 `core/channels/__init__.py` 的 `BUILTINS` 登记类型，在 `pyproject.toml` 登记包名。`ChannelManager` 按配置顺序启动各实例。关闭时先排空已接纳事件，再逆序关闭实例。
4. 外部集成可从 `core.channels.registry` 导入 `ChannelRegistration`，通过 `XiaoQingApp(root, channel_types={"custom": ChannelRegistration(ConfigModel, Adapter)})` 注册。工厂采用相同的构造参数。扩展类型名须与内置类型区分。

处理消息时会用到两个概念。

- **gate（执行闸门）**：插件被调用前要先经过这里。它控制同时能运行几个、排队多少个，以及最多等多久。
- **capability（能力）**：Core 交给插件的一组受限操作，例如发送消息、调用 AI、查询排队中的消息。

Core 在一个进程里用异步方式处理所有工作，插件也在这个进程里运行。

> [!WARNING]
> 插件是受信任的 Python 代码，和 Core 共享进程与系统权限。执行闸门、代和 capability 用来保持服务可用、管理加载过程和整理接口，不能隔离恶意代码。只安装你信任的插件。

---

## 应用门面与内部服务

`core/app/__init__.py` 装配 `XiaoQingApp`。配套模块分工如下。

| 模块 | 职责 |
|---|---|
| `app/config.py` | `ConfigManager` 读取配置和凭据，按通道注册的模型校验并发布快照，持久化插件密钥更新 |
| `app/lifecycle.py` | 按配置版本发布凭据和运行参数，依次启动组件；停机时先停入口，再停调度、插件和 HTTP 会话，某一步失败时记录下来并继续收尾其余部分 |
| `app/plugin_context.py` | 签发插件上下文和受限的服务能力，协调个人或群范围的数据清除与重试 |
| `app/delivery.py` | 按通道分发标准动作，汇总分片回执并通知观察者 |
| `runtime/identity.py` | `IdentityRegistry` 保存认领关系。`AppIdentityService` 签发主体，按主身份核对管理员权限。 |
| `app/scheduling.py` | 登记和撤下插件定时任务 |
| `app/web.py` | 提供网页端口和登录，各插件只交出自己的页面，见[插件网页](07-advanced.md#插件网页) |

插件之间的服务由提供方在自己的 `plugin.json` 里声明，包括哪些插件能调用、要以什么身份调用，Core 在每次调用前核对。任何一个插件都可以单独停用，对应的服务随之不可用。另一个插件声明同名服务就能接替它，两个插件同时声明时后一个加载失败。Core 自己的特权能力另在 `core/runtime/models.py` 中写明发给哪些插件。

这些模块属于同一个 `XiaoQingApp` 实例，一起启动和关闭。拆成不同文件后，你可以单独测试一部分，也更容易找到是谁创建或关闭了某个资源。

---

## 配置发布

Core 启动时读取公开配置和凭据，校验后创建配置快照。插件从 `context.get_settings_snapshot()` 读取属于自己的配置和密钥。插件通过 `set_secret` 或 `delete_secret` 写入自己的密钥。手工修改部署文件后重启进程；管理员的 `/reload` 命令会显示重启提示。

## 网络接入与发送

### OneBot Inbound Server

`channels/onebot/server.py` 提供四个入口。前两个接收消息，后两个查看运行状态：

- `POST /event`
- `WebSocket /ws`
- `GET /health`
- `GET /metrics`

HTTP 与 WebSocket Inbound 使用同一套 token 检查、会话键、等待队列和排序规则。也就是说，同一会话的消息无论走哪个入口，都按到达队列的顺序依次处理。

两个入口还共用一份排队消息登记（`sdk/message.py` 中的 `InboundBacklog`）。消息到达后、开始处理前，会按发送者登记在这里。插件可以通过 `inbound_backlog` capability 查询当前发送者后面还有哪些消息。例如，聊天插件能借此判断对方是不是还在接着说。

修改监听地址、端口或凭据后，重启应用以重新绑定入口。

标准 HTTP 上报的回复由 OneBot action API 发送，收到实际确认后返回 `{}`。开发客户端可以用 `X-XiaoQing-Response-Mode: actions`，直接取得要执行的动作列表。入站 Bearer token 和出站 OneBot token 分别管理。

### OneBot 主动 WebSocket Client

`channels/onebot/transport.py` 的 WebSocket Client 主动连接 OneBot，在同一条连接上接收事件和发送 Action。

断线后按 5 秒起步的指数退避重新连接，最长 60 秒。连接稳定至少 30 秒后，等待时间重置为 5 秒。

刚连上时，XiaoQing 可能要发上线通知，并等待 OneBot 用同一个 `echo` 编号返回结果。接收消息与发送通知会同时进行，否则通知会一直等不到结果。连接关闭时，Core 会取消这条连接的通知任务，并等它结束。

### 出站发送

无论是插件回复还是主动消息，都先经过应用的发送层：

```mermaid
flowchart LR
    A["插件消息段"] --> B["Delivery"]
    B --> C["按 channel_id 选择适配器"]
    C --> D["发送结果 / 回执"]
```

插件不能在生成文字后就认定消息已经送达。例如，一条提醒要等通道确认发出，插件才把它标记为“已提醒”。发送回执用来把真实结果告诉插件，让它选择合适的处理方式：

| 结果 | 回执怎么做 |
|---|---|
| 全部发送成功 | 调用提交回调，保存完成状态 |
| 有任何一条明确发送失败 | 调用回滚回调，撤销预留的状态 |
| 可能已经发出，但没收到结果 | 调用未知结果回调，由插件避免贸然重发 |

长消息会拆成几条发送。所有物理消息都确认后，回执才提交，并按发送顺序把每条消息 ID 放进 `message_ids`。插件可以在提交回调里把业务记录和真实消息对应起来。

Core 会检查消息段结构，并拆分过长的文字。图片和文件的路径、大小、类型、读取量等检查由生成它们的插件负责，可以使用 `core.shared.image_validation` 等共用工具。

处理事件时，插件可能产生多条回复。Core 先把它们放进这次事件的暂存队列。**放进队列不算发出**，回执要等队列中的动作实际发送后，才会提交、回滚或记为未知。

---

## 消息分发

Dispatcher 负责决定一条消息该由谁处理。它把适配器提供的标准事件整理成 `MessageContext`，再按固定的 A–G 顺序检查：

- A. 处理门控：这条消息要不要继续处理？
- B. URL 解析：是不是单独发来的一条链接？
- C. Bot 名称回应：是不是只在叫小青？
- D. 活跃会话：这个人是不是正在和插件进行多轮对话？
- E. 命令：有没有匹配的命令？
- F. 命令兜底提示：像命令但没有找到时，给出提示。
- G. Smalltalk Provider：把普通聊天交给配置的聊天插件。

前面的步骤已经处理了消息，后面的通常不再执行。例如，正在进行的会话先于全局命令。若会话明确返回 `None`，消息还可以继续匹配命令。

Router 根据 Manifest 建立只读命令目录，用它匹配触发词和子命令。Manifest 就是插件的 `plugin.json`。两个插件在同一优先级使用相同触发词时，后发布的一个会加载失败，并记录冲突。

调用命令前，Dispatcher 用 `command_access` 检查“这个人此刻能不能在这里用”。整个项目只用这一个函数判断命令权限：执行命令、继续会话、使用由命令授权的能力，以及向 agent 展示可用命令时，都用它来判断。插件不用再写一套管理员判断。

[消息处理流程](08-message-flow.md) 用实际消息说明每一步的输入、何时停止和怎样排查。

---

## 插件运行时

启动时，`PluginManager.load_all()` 按目录顺序读取清单，核验依赖、包和入口来源，导入模块并构建命令和服务。异步 `init(context)` 成功后发布入口；加载错误记入日志。更新插件代码、清单或资源后重启应用。

`runtime/plugin_execution.py` 为插件执行设置并发与排队上限。`parallel` 使用配置的并发数，`sequential` 每次运行一个入口。排队和执行共享截止时刻；队列满会立即拒绝。`sdk/execution.py` 提供共享线程池，同步函数在线程中运行。取消或超时后，它继续占用名额直到返回。关闭时先停止接纳，再等待或取消在途调用，最后调用 `shutdown(context)`。

## 插件 Context 与能力

插件不用自己找管理员、数据目录或网络连接。每次调用时，Core 会传入只包含所需内容的 Context。主要内容有：

- 当前插件的公开配置与 secret 快照
- 插件自己的私有数据目录，以及属于本次进程运行的状态。进程重启后重新初始化。
- 指标和 HTTP Session
- Session API
- 主动发送与回执
- AI route
- 声明式服务调用
- 调度相关操作与静音查询。具体操作由当前插件和调用身份拥有的 capability 决定。

日志不通过 Context 传递。插件用标准库 logger 加 `core.shared.log.LogEvent` 记录，request ID、脱敏、格式和级别由 Core 的日志系统统一处理。

Context 里的身份叫 principal，说明这次是谁发起的，是用户还是系统，以及发生在私聊还是群聊。Core 创建它时会在内存中登记。插件自己造一个样子相同的对象，Core 不会承认。

Core 再根据身份、插件声明和当前权限，决定提供哪些 capability。公开视图只让插件读到自己的配置和 secret，管理员名单等状态仍由 Core 管理。有些能力沿用命令的权限，并在每次使用前按当前配置重新检查：

| 能力 | 跟随哪条命令的权限 |
|---|---|
| 密钥管理 | `/set_secret` |
| 用户发起的 arXiv Codex 摘要 | `/codex` |
| agent 的本机工具 | `/shell` |
| agent 的 SSH | `/ssh` |
| agent 的 Codex | `/codex` |

由系统发起的 arXiv 推荐不检查用户的 `/codex` 权限，但 Core 仍会核对系统身份和允许调用这项服务的插件。

---

## 会话管理

有些操作需要连续问答，例如填写账号后再确认。`SessionManager` 会记住这类多轮对话进行到哪一步，并按以下方式分开不同用户：

- 私聊：用户 ID
- 群聊：群 ID + 用户 ID

同一个会话的消息按到达队列的顺序处理。插件先读取会话副本，再通过回调修改。回调正常结束后，Core 一次保存全部改动；如果出错或中途取消，就不保存这次改到一半的内容，之前已经保存的仍然有效。处理会话的函数抛出普通异常时，Core 会向用户说明，并尝试关闭出错的会话。

每次继续前，Dispatcher 都用 `command_access` 重新检查。对于提供命令的插件，这个人此刻在这里必须还能使用至少一条顶层命令。权限被撤销或当前场景不再允许时，会话会关闭。

Session 适合由用户一步步推进的短对话。Codex、XiaoQing Agent 等耗时任务使用插件自己的队列，完成后再主动发送结果。

---

## 调度与持久投递

`SchedulerManager` 按 Manifest `schedule` 中的 cron 时间运行任务，并将任务关联到启动时加载的插件。到时间后，`app/scheduling.py` 检查目标，再按任务的投递方式处理：

| 投递方式 | 用途 |
|---|---|
| `broadcast` | 把返回的同一条消息发给每个目标群 |
| `targeted` | 把不同内容发给各自的目标。群必须在允许的目标群列表中，也可以返回私聊目标 |
| `reply` | 私聊保存原端和 `reply_owner`，按请求时归属复核。群回复发回原群。任务通过返回值交付 |
| `silent` | 只运行任务，不发送它返回的内容，也不允许任务的 Context 主动发送 |

目标群的配置方法见 [调度字段](03-plugin-development.md#调度字段)。

CHIME 和地震快讯使用 `sdk/delivery.py` 保存各个群的通知进度。明确送达或结果未知的群记为完成，明确失败的群留到下次重试。Bot 重启后，Core 先从持久记录恢复尚待结算的结果，插件继续处理余下的群。


---

## 插件内嵌服务

有些插件不只提供命令，还带网页、数据库或后台任务。这类插件可以在 `init(context)` 中启动内部服务，在 `shutdown(context)` 中关闭。Pendo 就用这种方式同时提供 FastAPI、SQLite、前端资源、提醒调度和聊天命令。

各部分按下面的规则管理：

- 插件生命周期负责启动和停止服务。
- 插件数据目录保存数据库与持久文件。
- Core Context 提供配置、密钥和发送能力。
- 服务内部把数据库、认证、API、任务和前端资源放在各自的模块里。

---

## 小青运行时

`xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life`、`xiaoqing_memory` 和 `xiaoqing_companion` 都是普通插件，也按前面的规则加载和调用。它们合起来构成小青这个角色：有人负责聊天，有人负责办事，有人记录她的网上生活，还有人保管记忆和适合主动说的素材。

小青可以通过命令目录使用其他插件。其他插件也可以把值得说的事放进 `xiaoqing_companion` 的账本。五个插件需要配合时，使用 Core 提供的服务调用和 capability。

这一节只说明它们怎样分工、数据放在哪里、彼此提供什么服务。各插件怎么开启、有哪些命令和配置、具体怎么表现，见 [插件使用手册的智能聊天与语音](09-plugins.md#智能聊天与语音) 和各插件自己的 README、ARCHITECTURE。

| 插件 | 拥有 | 提供的服务 | 关闭或不在时 |
|---|---|---|---|
| `xiaoqing_chat` | 聊天记录、回复时机、人设和主动开口的节律 | `core.observe_outgoing_action`、`chat.history`、`chat.rhythm`、`chat.ledger_switched`、`chat.urgent_offer`；以 `smalltalk_provider` 的身份接收消息 | 角色不参与聊天 |
| `xiaoqing_agent` | 任务、工作目录、任务记录、待批准项和免问清单 | `agent.handle_turn`、`agent.report_delivery`、`agent.schedules`；给 Core 的 `agent.run_schedule`；给本人的 `agent.overview`、`agent.decide_approval`、`agent.cancel_schedule`；给账本状态快照的 `agent.summary` | 聊天保持原有行为，不办事；排着的定时任务到点不跑 |
| `xiaoqing_life` | 经历、词条、表达、小课题、作品、档案和梗图 | `life.turn_context`、`life.export_memes` | 聊天的提示词与没装时一致 |
| `xiaoqing_memory` | 原始记录、笔记和页面 | `memory.record`、`memory.recall`、`memory.search`、`memory.page` | 三个插件照常工作，只是没有长期记忆 |
| `xiaoqing_companion` | 每个人、每个群一本账：开关、还没说的素材、在途的认领、说过的素材和结局统计 | `companion.offer`、`companion.retract`（开放）、`companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` | 私聊主动联系没有人，群聊主动开口照常、只是没有递来的素材 |

### 聊天与 agent

你叫小青帮忙时，聊天插件会问 agent：这句话是在闲聊，还是真的要动手做事？agent 判断时，聊天插件也在生成普通回复。若 agent 接手，就使用 agent 的结果。

下图展示它们之间的调用。agent 通过 Core 提供的能力使用工具，工具名后的命令表示它沿用哪条命令的权限：

```mermaid
flowchart LR
    CHAT["xiaoqing_chat"] -->|"agent.handle_turn\n(decide / act)"| AGENT["xiaoqing_agent"]
    CHAT -->|"agent.report_delivery"| AGENT
    AGENT --> CR["command_runner\nrun_command_text"]
    AGENT --> LT["local_tools\n(/shell)"]
    AGENT --> SSH["qingssh\nagent_command (/ssh)"]
    AGENT --> CDX["codex\nagent_task (/codex)"]
```

- 明确召唤小青时，聊天插件会把这一轮，以及人设和说话方式交给 agent。判断与聊天生成同时进行，agent 也按同一份人设写回复。接手后的当轮回复仍由聊天插件发送并记录，再把投递结果告诉 agent。
- agent 能做的就是发起人自己能做的。`command_runner` 以发起人身份运行命令阶段，并使用单独的一次性会话空间，不会占用这个人原有的会话。命令返回的发送回执原样交回 agent，等附件实际发出后再确认。每次调用都有不同的操作标识。
- Codex 与 QingSSH 的长时间工作不会一直占着插件的执行名额。因此，串行插件执行一条长命令时，仍能处理其他调用。

### 定时任务与待批准项

你可以在私聊里让小青以后再办事，例如“明天上午帮我查…”或“每周一早上看看…”。任务也可以过一阵自己醒来，再接着做：

```mermaid
flowchart LR
    subgraph Create["私聊创建任务"]
        A1["xiaoqing_agent"] -->|"user_schedules\n.create"| J["data_root/\nuser_schedules.json"]
    end
    subgraph Due["任务到点"]
        S["Core scheduler"] -->|"agent.run_schedule"| A2["xiaoqing_agent"]
        A2 --> R1["发回用户私聊"]
        A2 -->|"companion.offer"| R2["个人账本"]
    end
    subgraph Query["私聊回复前查询"]
        C["xiaoqing_chat"] -->|"agent.schedules"| A3["xiaoqing_agent"]
    end
```

聊天插件在私聊回复前通过 `agent.schedules` 查看已经排好的任务，再决定能不能答应稍后办理。

任务由 Core 负责排定和执行：

- Core 只在私聊里提供创建任务的能力，并把任务绑定给当前用户。每人的任务数、最短间隔和所有人每天合计运行次数都有限制。
- Bot 重启后会重新登记任务。停机错过的一次仍在允许时间内时会补跑。到时间时，如果 agent 没有加载，Core 会保留任务，等 agent 回来后重新安排。
- 到时间后，Core 创建这个人在私聊中的用户主体，并把 `unattended` 设为真，表示他没有亲自在场。能做什么取决于他**此刻**的身份，和他现在亲自发消息时一样。创建任务时是不是 Bot 管理员不算数。

没有人在场时，只有查询可以直接执行。以下操作需要先由本人同意：

- 写入、删除、以小青的身份向外发送，以及没有声明性质的命令。
- 执行参数中代码的 `execute` 命令、本机代码或文件写入、服务器命令和 Codex。

遇到这些操作时，agent 会原样记下完整调用，列为待批准项。任务结果发出后，再把完整的调用单独发给他。一条消息放不下的调用，不会记录，也不会执行。他当面回答后，真正执行的就是之前存下的那一次调用。

批准时有两条规则：

- 用私聊回复时，会有一次独立判断，只看他这句原话和待批准项。判断摘出的话必须与原话中的文字完全一致，执行任务的模型不能替他做决定。
- `/agent approve`、`/agent reject` 和“小青”页上的按钮都不经过模型。

没人在场的任务不能批准自己记下的操作。他同意执行，并说以后不用再问时，免问范围如下：

| 操作 | 后续可以免问什么 |
|---|---|
| 写入命令 | 同一串定时任务中相同命令码的写入命令 |
| `execute` 命令 | 命令文本一字不差的同一条命令 |
| 本机工具、服务器工具和 Codex | 参数完全相同的那一次调用 |
| 删除、对外发送和没有声明性质的命令 | 不提供免问 |

待批准项和免问清单由 agent 自己保存。

### 聊天与网上生活

`xiaoqing_life` 负责替小青上网和保存经历，`xiaoqing_chat` 只读取可以用在聊天里的结果：

```mermaid
flowchart LR
    SCH["Core scheduler"] -->|"xiaoqing_life.tick"| LIFE["xiaoqing_life"]
    SCH -->|"xiaoqing_life.travel"| LIFE
    LIFE -->|"后台 GET"| HOSTS["固定域名"]
    LIFE -->|"codex.travel_\npostcards"| CDX["codex"]
    CHAT["xiaoqing_chat"] -->|"life.turn_context\nlife.export_memes"| LIFE
    BR["浏览器"] -->|"127.0.0.1:12002"| OBS["观测站"]
```

Core 每 15 分钟检查一次要不要上网，并按北京时间在每个整点检查旅行明信片。聊天插件每轮回复前，通过 `life.turn_context` 读取内存中的内容；每小时的第 07、37 分，再通过 `life.export_memes` 读取梗图。观测站展示已经保存的生活记录和人设作息。

- 每轮回复前，聊天插件会挑一两点和话题相关的经历，放进给模型的提示词。超时、报错、功能关闭或插件不在时，就当作没有。
- 请求不含用户 ID 与群号。数据只和小青自己有关，所以不按用户身份限制，系统主体也可以使用。只有调用方在 `uses_services` 中声明需要这项服务，Core 才提供 `capabilities.life_context`。
- 小青观测站是 `xiaoqing_life` 在本机回环地址上提供的只读网站。插件加载时启动，卸载时释放端口。即使关闭生活模拟，网站仍会展示已有记录。
- 旅行明信片由定时任务通过 `codex.travel_postcards` 交给 Codex 绘制。定时入口只登记后台任务，等待 Codex 时，不会一直占用两个插件的执行名额。

### 统一记忆

聊天、办事和网上生活都通过同一套服务，在 `xiaoqing_memory` 中读写记忆：

```mermaid
flowchart LR
    subgraph Write["写入 (memory.record)"]
        W1["xiaoqing_chat\n消息落盘 / 回复后"]
        W2["xiaoqing_agent\n办事结束时"]
        W3["xiaoqing_life\n定时检查后"]
    end
    subgraph Consolidate["整理 (memory.tick)"]
        EV["事件"] --> NT["笔记"] --> PG["页面"]
    end
    subgraph Read["读取"]
        R1["xiaoqing_chat\nrecall / search"]
        R2["xiaoqing_agent\nmemory.recall"]
        R3["companion / pendo\nmemory.page"]
    end
    W1 --> EV
    W2 --> EV
    W3 --> NT
    PG --> R1
    PG --> R2
    PG --> R3
```

Core 每 30 分钟检查一次，夜间或积压达到阈值时整理记忆。人物画像、私聊回复和 Agent 的新会话共用当前有效的依据。本人私聊通过 `pendo.current_items` 读取 Pendo 的日程和待办。Pendo Web 展示各条的来源和核实时间。

- 记忆有三个范围：`global` 是小青自己的事，`g-2-qq-gq2tm` 是一个群的事，`u-2-qq-gezdg` 是一个人的事。私聊的事不进群，一个群的事不进另一个群。一个人在群里说过的自己的事，可以带进和他本人的私聊。谁能看到什么，统一由记忆插件判断。
- 提供 `capabilities.memory` 时，Core 会在请求内容里写入调用方名字、主体类型和用户主体所在的会话。调用方自己填写同名字段也不会生效。用户发起的调用只能处理他当前所在会话的记忆。每个调用方能写哪些类型，也由记忆插件规定。
- 如果一条内容的来源中包含网页文字，就不会交给 `xiaoqing_agent`。
- 每轮聊天用到的网上经历由 `life.turn_context` 选择，不通过记忆读取。小青自我页由记忆整理，也会写到网上看过的东西。如果两边说到同一条经历、查明白的事或日记，聊天按 life 的条目键核对，只保留 life 提供的细节。记忆整理时还会记录群里这两三天的话题词，由聊天转交给 life，作为上网查找的方向。

### 主动开口与账本

假设一个插件发现了适合跟某人提起的新消息，它会先把素材放进 `xiaoqing_companion` 的账本。什么时候说、怎么说，由 `xiaoqing_chat` 决定：

```mermaid
flowchart LR
    SRC["来源插件"] -->|"companion.offer\ncompanion.retract"| COMP["xiaoqing_companion"]
    COMP -->|"chat.urgent_offer"| CHAT["xiaoqing_chat"]
    SCH["Core scheduler"] -->|"proactive /\nurgent_proactive"| CHAT
    CHAT -->|"enabled_scopes / material\nclaim / report_outcome"| COMP
    CHAT -->|"companion.context"| COMP
    COMP --> P["pendo.day_summary"]
    COMP --> AX["arxiv.feedback"]
    COMP --> AG["agent.summary"]
```

来源插件可以提交素材，原条目变了也可以撤回。聊天插件先查看哪些账本开着，再为每个会话挑选素材。在私聊中起草主动消息或回复前，还会读取当前状态。交给发送层之前先认领素材，最后再根据发送结果更新账本。

**素材可以用在哪里**

- 账本和记忆使用相同的个人、群范围：`u-2-qq-gezdg` 或 `g-2-qq-gq2tm`。个人账本只用于和他的私聊，群账本只用于这个群。素材不会用到其他范围。
- 私聊主动联系只面向账本已经打开的人。群账本关闭时，群聊仍会按没有这个插件时的规则主动开口，只是不使用账本素材。
- 素材来自工具，只能用于给当前会话起草，不写进记忆。

定时主动联系先检查安静时段、近期对话和本会话的每日上限。群聊还要满足群冷却间隔。一次检查最多起草一次。发送前再次核对目标和配额，会话重置或用户新发言都可能使草稿失效。

**说过以后怎样更新**

- 聊天把实际使用的素材记下来，投递确认后告诉账本。
- 确认送达后如果账本暂时不可用，聊天保存素材编号，在下次检查这个会话时补报。
- 聊天认领素材后，素材处于**在途**状态，不会再次交给聊天，也不会因数量上限被移除。发送确认后，聊天报告已经说出；发送被拒绝或结果未知时，就把素材放回去。如果一直没有结果，两分钟后自动放回收件箱。
- 素材过期后，来源插件可以再次提交同一件事。返回结果会说明它已经说过、正在处理还是已经过期，来源据此判断小青有没有说过。

**怎样判断现在适合说什么**

`companion.context` 返回某个会话此刻的状态快照。私聊时，账本会同时查询以下三项，每项最多等 2 秒，取不到就留空：

- `pendo.day_summary`：今天的日程，以及此刻是否忙碌。
- `arxiv.feedback`：论文反馈。
- `agent.summary`：定时任务和待批准项的数量。

快照还包括近 30 天对方是否愿意互动；群聊快照只包括这一项。聊天的定时任务没有这个人的主体，所以 Core 用他**此刻**在私聊中的无人值守主体查询后两项。

对方正忙时，私聊主动联系只说会在 `private_min_interval_minutes` 指定的间隔内到期的素材。私聊回复会把快照摘要的前 3 行加入有关这个人的事实。

**紧急素材怎样更早处理**

账本收到重要度至少 0.9，或在 30 分钟之内到期的素材时，通过 `chat.urgent_offer` 唤醒对应会话。聊天会先在内存中记下来，同一会话 5 分钟内只记一次。每分钟运行的 `xiaoqing_chat.urgent_proactive` 只检查被唤醒的会话，处理步骤与普通定时检查相同。万一没有唤醒，20 分钟一次的定时检查仍会处理。

**哪些插件能调用这些服务**

| 服务 | 谁能调用 |
|---|---|
| `companion.offer`、`companion.retract` | 声明了 `uses_services` 的插件。Core 把调用插件的名字写进请求 |
| `companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` | `xiaoqing_chat` |
| `chat.ledger_switched`、`chat.urgent_offer`、`agent.summary` | `xiaoqing_companion` |

### 忘掉一个范围

一个人或一个群的数据分别存放在多个插件里。因此，重置时需要通知每个存有这些数据的插件：

```mermaid
flowchart LR
    CMD["/xc 重置"] --> CHAT["xiaoqing_chat"]
    CHAT -->|"capabilities\n.scope_forget"| CORE["Core 清理\n当前会话范围"]
    CORE -->|"私聊"| US["删除用户定时任务"]
    CORE -->|"已加载插件"| FG["forget(scope)"]
    CORE -->|"待重试"| PEND["持久记录\nforget_pending.json"]
```

Core 会同时调用已加载插件声明的 `forget`，每个调用最多等 10 秒。

> [!WARNING]
> 重置会删除当前范围的记忆和相关数据。私聊中，每个人只能重置自己的数据。群里需要群主、群管理员或 Bot 管理员发送 `/xc 重置 确认`。权限与执行 `/xc 重置` 时相同。

范围写法与记忆、账本一致：私聊是 `u-2-qq-gezdg`，群是 `g-2-qq-gq2tm`。

以下插件声明了 `forget`，重置时会删除对应的数据：

| 插件 | 会清理什么 |
|---|---|
| `xiaoqing_chat` | 会话状态和节律 |
| `xiaoqing_memory` | 这个范围的记忆 |
| `xiaoqing_companion` | 这本账 |
| `arxiv_filter` | 论文反馈 |
| `chime`、`earthquake` | 待发公告中属于本会话的目标、投递占用和完成记录 |
| `ads_paper` | 作者身份和研究兴趣 |
| `xiaoqing_agent` | 这个会话的任务记录、执行记录、办事会话和工作目录；私聊还包括这个人的待批准项和免问清单 |
| `codex` | agent 在这个会话用的 Codex 会话 |
| `xiaoqing_life` | 从这个会话发起的 `/life watch` 任务和进度记录 |
| `example_source`（默认不加载） | 带给这个人的话 |

只存一个范围的文件直接删除；多个范围共用的文件，去掉这个范围的内容后整份重写。Core 自己的任务列表和 `forget_pending.json` 也这样处理。插件开发规则见 [`forget()`](03-plugin-development.md#forget)。

Core 核对插件目录、已加载清单和已有数据目录。在调用 `forget` 前写入待清项，每个范围只在清理成功后销账。清单损坏或读取失败时，Core 记录插件名和错误，保留待处理的范围。待清期间，这个账号作为主账号或副账号的认领都会被阻止。

- **插件未加载**　已有数据的插件在重新加载后处理待清项。空目录会跳过。
- **插件已加载，但清理失败**：出错、超时或正在关闭都算失败。Core 会记下来，每 5 分钟重试一次，直到成功。Bot 启动或时区改变时，也会马上重试。
- **已移除插件**　Core 保留待清项，待插件恢复并加载后再处理。

### 看她记着的：/companion status 与“小青”页

一个人或一个群可以查看小青记着的相关内容。每次查看时，系统直接向保存数据的插件查询，不另存副本：

```mermaid
flowchart LR
    ST["/companion status"] --> M1["memory.page"]
    ST --> AX["arxiv.feedback"]
    ST --> RH["chat.rhythm"]
    ST -->|"私聊另查"| AO1["agent.overview"]
    ST -->|"私聊另查"| PD["pendo.day_summary"]
    BR["浏览器"] --> HOST["Core 网页服务\n登录与 CSRF"]
    HOST --> PG["小青页\n(xiaoqing_companion)"]
    PG -->|"visitor.run"| AO2["agent.overview\ndecide_approval\ncancel_schedule"]
    PG -->|"visitor.run"| CL["自己的主动素材账本"]
    PG -->|"visitor.run"| M2["memory.page"]
```

- 保存数据的插件根据 Core 创建的主体判断查询范围，调用方不能要求查看其他范围。私聊只看本人的内容，群聊只看这个群的内容。
- 网页上是谁，只从 Core 的登录会话确定。一次性登录码会私聊发给他，所有修改请求还要检查 CSRF 令牌，防止其他网站冒用他的登录状态提交修改。
- 每次网页请求，Core 都会创建他在私聊中的当面主体。权限与他此刻亲自私聊小青时相同，所以他在网页上能做的事，就是他能在私聊里做的事。网页可以同意或拒绝待批准项；同意后，按保存的内容原样执行一次，但不能设置以后免问。

---

## 启动与关闭顺序

应用创建共享 HTTP 会话、加载已启用的插件、打开网页端口、启动调度器并登记任务，然后启动会话清理和已配置通道。启动失败时，Core 收回已创建的资源。

关闭时，Core 停止会话维护和网页，排空入站和主动 WebSocket，停止调度，关闭插件与同步工作线程，最后关闭共享 HTTP 会话。入口尚在使用下游资源时，收尾会保留这些资源供随后重试。

## 数据所有权

备份、同步或恢复前，先用这张表确认每类数据由谁管理、放在哪里：

| 数据 | 所有者 | 默认位置 |
|---|---|---|
| 公开运行配置 | ConfigManager | `config/config.json` |
| 敏感配置 | ConfigManager | `config/secrets.json` |
| 插件源码 | PluginManager | `plugins/<name>/` |
| 插件运行数据 | 对应插件 | `data/<name>/` |
| 账号绑定、网页登录码和会话（只存摘要） | IdentityRegistry | `data/identity.sqlite3` |
| 多轮会话 | SessionManager | 进程内状态 |
| 运行日志 | 日志系统 | `logs/` |
| UAT 报告 | UAT Runner | `test_reports/` |

这些数据分开存放，所以同步代码时可以保留生产数据，也可以分别备份和恢复。多轮会话只在内存里，进程重启后不会保留。`data_root` 会改变插件数据的位置，相对路径从运行目录算起。使用 `--root` 或 wheel 前，先看 [安装 wheel 后启动](01-getting-started.md#安装-wheel-后启动) 里的提醒。

---

## 下一步

- 逐模块职责：[Core 模块](04-core-modules.md)
- 事件阶段：[消息处理流程](08-message-flow.md)
- 插件契约：[插件开发指南](03-plugin-development.md)

## 消息通道与 Bridge 协议

每个通道拥有稳定的 `channel_id`、独立的凭据和传输实例。OneBot、Telegram 和 Generic 适配器共用入站准入与分发。会话、静音、积压、去重和持久化投递都按通道区分。Core 按签发主体检查权限，即时回复回到原通道，个人定时推送发往主账号。所有者统一写作 `channel_id:peer_id`。私聊与群聊范围键采用可逆的文件名安全编码。每次发送产生确认送达、明确失败或结果未知三态回执；全部分片成功后才提交逻辑回复。

Generic Bridge 使用 `Authorization: Bearer <inbound_token>` 向 `POST /event` 或 `/ws` 发送事件。

队列满或入口停收时，HTTP 返回 503。WebSocket 返回 `{"accepted":false,"message_id":"m1","retryable":true}`，其中 `message_id` 沿用入站编号。客户端可以稍后用原编号重试。`retryable:false` 表示处理结果需要核对。连接仍可接收出站动作的 `echo` 回执。

```json
{
  "channel_id": "bridge",
  "platform": "generic",
  "chat_type": "private",
  "user_id": "123@chatroom",
  "message_id": "m1",
  "segments": [
    {
      "type": "text",
      "data": {
        "text": "/help"
      }
    }
  ]
}
```

Core 通过同一 WebSocket 发送动作并生成唯一 `echo`。

```json
{
  "channel_id": "bridge",
  "kind": "send_message",
  "target": {
    "channel_id": "bridge",
    "kind": "private",
    "target_id": "123@chatroom"
  },
  "segments": [
    {
      "type": "text",
      "data": {
        "text": "Hello"
      }
    }
  ],
  "echo": "opaque-id"
}
```

Bridge 完成投递后返回相同的 `echo` 和布尔结果。投递成功时可返回平台消息 ID。连接中断或确认超时产生未知结果。

```json
{
  "echo": "opaque-id",
  "delivered": true,
  "message_id": "out-1"
}
```

纯 HTTP Bridge 可在通道配置中设置 HTTPS 或本机 HTTP 的 `action_url`，并在通道密钥设置 `outbound_token`。Core 使用 Bearer 凭据 POST 同格式动作并读取同格式回执。入站 HTTP 返回的 `accepted` 表示事件已受理。公开监听须配置可信 TLS 反向代理。媒体段使用 `image`、`audio`、`file` 和 `sticker`，提及使用 `mention.data.user_id`，引用使用 `reply.data.message_id`。
