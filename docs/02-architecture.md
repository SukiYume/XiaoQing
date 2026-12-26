# 02 - 系统架构

中文 | [English](en/02-architecture.md)

本章讲 Core 由哪些部分组成、各自管什么、彼此怎样配合，以及五个小青插件的分工。一条通道消息要经过四步：从网络进来，找到处理它的插件，由插件执行，再把回复发出去。读完本章，你会知道每一步由谁负责、数据归谁管、哪里出错会影响什么。想找具体源码，看 [Core 模块索引](04-core-modules.md)；想查插件能调用的接口，看[插件 API](05-api-reference.md)。

> [!TIP]
> 第一次读代码时，可以先看[消息处理流程](08-message-flow.md)里的一条完整消息，再回来看各部分怎样配合。

---

## 架构总览

```mermaid
flowchart TD
    OB["OneBot v11\n(HTTP / WS)"]
    TG["Telegram Bot API"]
    BR["Generic Bridge\n(HTTP / WS)"]
    BW["浏览器"]
    subgraph Core["XiaoQing Core (XiaoQingApp)"]
        CM["ChannelManager"]
        DR["Dispatcher +\nRouter"]
        PM["PluginManager\n(启动时加载)"]
        SCH["SchedulerManager"]
        WH["WebHost"]
        CFG["ConfigManager +\n账号身份"]
        PC["PluginContextFactory"]
    end
    PL["插件\n命令 / 服务 / 会话 / 网页 / 定时任务"]
    OB <--> CM
    TG <--> CM
    BR <--> CM
    CM <--> DR
    DR -->|"执行 gate"| PL
    SCH -->|"执行 gate"| PL
    BW <--> WH
    WH --> PL
    PM -->|"加载"| PL
    CFG --> PC
    PC -->|"capabilities"| PL
```

`core.shared` 提供配置校验、快照读取和存储工具。`core.sdk` 使用这些工具，定义消息、地址和插件接口。`core.channels` 按接口适配各平台协议，管理入站准入和排队。`core.runtime` 分发消息、执行插件，账号认领和主体签发在 `core.runtime.identity`。`core.app` 装配这些组件并管理启停，通道配置由 `core.app.config` 读取和校验。插件只依赖 `core.sdk` 和 `core.shared`。

### 账号、范围与回复目标

协议转换和认证由通道适配器负责，账号、范围和回复目标在所有通道里写法相同。

- **账号**写作 `channel_id:peer_id`，例如 `qq:123456789`。`channel_id` 是 `channels` 里的实例名。
- **主账号和副账号**用 `/link`、`/link primary` 和 `/unlink` 管理。一个人绑定的账号里只要有一个写在 `admin_user_ids` 里，整组账号都是 Bot 管理员。
- **会话范围**由 `core.sdk.address` 的 `format_scope` 和 `parse_scope` 编解码。所有通道使用同一套可逆、适合做文件名的编码，私聊范围形如 `u-2-qq-gezdg`，群范围形如 `g-2-qq-gq2tm`。
- **`PluginPrincipal`** 说明这次调用是谁、在哪里。`person_id` 是主账号地址；`scope` 在私聊里是主账号的范围，在群里是群的范围，插件按它读写私聊资料和群聊历史；`conversation_scope` 是这条消息实际所在的会话。
- **回复**要同时保存 `channel_id`、目标标识和消息 ID。即时回复回到原通道和原收件人。定时推送里，`targeted` 的私聊发到主账号，`reply` 带 `reply_owner`，回到发起请求的原通道。
- 要查询其他参与者当前的主账号，用 `core.sdk.address.scoped_owner(channel_id, user_id)`，它在命令、定时任务、服务和清除回调里都可用。
- 会话、静音、排队消息、去重和持久化的投递目标都按通道区分。

### 执行闸门与能力

处理消息时会用到两个概念。

- **gate（执行闸门）**：插件被调用前要先经过这里。它控制同时能运行几个、排队多少个，以及最多等多久。
- **capability（能力）**：Core 交给插件的一组受限操作，例如发送消息、调用 AI、查询排队中的消息。

Core 在一个进程里用异步方式处理所有工作，插件也在这个进程里运行。

> [!WARNING]
> 插件是受信任的 Python 代码，和 Core 共享进程与系统权限。执行闸门和 capability 用来保持服务可用、限定各插件能调用的接口，不能隔离恶意代码。只安装你信任的插件。

### 开发新通道

`channels` 下的键是稳定的实例名 `channel_id`，以小写字母或数字开头，只能用小写字母、数字、下划线和连字符，最长 32 个字符。例如 `work` 和 `home` 可以同为 `"type": "telegram"`，分别使用自己的凭据。`config.json` 和 `secrets.json` 使用相同的实例名。改名会改变会话、历史数据和投递目标的地址。

所有协议共用 `core/sdk/types.py`。入站时，适配器鉴权并把协议报文转成 `CanonicalEvent`。出站时，适配器拆分并发送 `CanonicalAction`。两者都带 `channel_id`。账号认领后，私聊资料按主账号读取，回复仍使用本次消息的原通道和收件人。

`segments` 是后端解析的标准消息段。只传 `raw_text` 时，Core 将它补成一个文字段。缺少 `raw_text` 时，Core 按顺序拼接所有文字段。两者齐全时保留原值。

`XiaoQingApp` 向 `ChannelManager` 注入事件处理、动作发送、队列和停机参数。适配器只拿到 `ChannelRuntime`，身份规则由 `core/runtime/identity.py` 管理。宿主和适配器在同一进程内运行。

1. 内置协议放在 `core/channels/<type>/`。每个目录的 `adapter.py` 导出 `Adapter`，声明 `platform`、`config_model` 和 `capabilities`。可以参考 `generic/adapter.py`。
2. 按 `base.py` 中的 `ChannelAdapter` 实现接口。构造参数统一为 `(channel_id, config, secrets, runtime)`。`ChannelRuntime` 提供共享 HTTP 会话与回调。校验后的事件交给 `runtime.receive`，由它排队、去重和记录处理失败，并返回可以等待的任务。`inline=True` 把回复动作交还适配器执行，`require_ack=True` 要求每条回复都确认送达，`waiting_limit` 限制这个会话排队的条数。
3. 在 `core/channels/__init__.py` 的 `BUILTINS` 登记类型，在 `pyproject.toml` 登记包名。`ChannelManager` 按配置顺序启动各实例。关闭时先排空已接纳事件，再逆序关闭实例。
4. 外部集成可从 `core.channels.registry` 导入 `ChannelRegistration`，通过 `XiaoQingApp(root, channel_types={"custom": ChannelRegistration(ConfigModel, Adapter)})` 注册。工厂采用相同的构造参数。扩展类型名须与内置类型区分。

---

## 应用门面与内部服务

`core/app/__init__.py` 的 `XiaoQingApp` 把下面这些组件连在一起，每个文件的职责见 [Core 模块](04-core-modules.md)：

- `ConfigManager` 发布配置和凭据快照。
- `IdentityRegistry` 和 `AppIdentityService` 保存账号绑定，签发并核对主体。
- `PluginManager` 加载插件，`PluginContextFactory` 为每次回调按清单和主体签发上下文与能力。
- `ChannelManager` 接纳入站事件，`Dispatcher` 分发消息，应用的发送层按通道发出动作并结算回执。
- `SchedulerManager` 和 `app/scheduling.py` 运行定时任务。
- `WebHost` 提供网页服务：登录站点共用 `web.port` 和一套登录，公开站点各用自己的端口，各插件只交出自己的页面，见[插件网页](07-advanced.md#插件网页)。

这些部分属于同一个 `XiaoQingApp` 实例，一起启动和关闭。

插件之间的服务由提供方在自己的 `plugin.json` 里声明，包括哪些插件能调用、要以什么身份调用，Core 在每次调用前核对。任何一个插件都可以单独停用，对应的服务随之不可用。另一个插件声明同名服务就能接替它，两个插件同时声明时后一个加载失败。Core 自己的特权能力另在 `core/runtime/models.py` 中写明发给哪些插件。

---

## 配置发布

Core 启动时读取公开配置和凭据，校验后创建配置快照。插件从 `context.get_settings_snapshot()` 读取属于自己的配置和密钥。插件通过 `set_secret` 或 `delete_secret` 写入自己的密钥，写入后发布新一代快照。`secrets.json` 在启动之后被外部改过时，写入会被拒绝，需要重启才能再改。手工修改部署文件后重启进程；管理员的 `/reload` 命令会显示重启提示。

---

## 网络接入与发送

各通道的入口、排队和发送由对应的适配器完成。这一节说明每个入口是什么、怎样共用队列；一条消息在其中的具体路径、HTTP 状态码和回执见[消息处理流程](08-message-flow.md)。

### OneBot Inbound Server

`channels/onebot/server.py` 提供四个入口，都要带 `Authorization: Bearer <inbound_token>`。前两个接收消息，后两个查看运行状态：

- `POST /event`
- `WebSocket /ws`，路径取自 `inbound_ws_uri`，没写路径时是 `/ws`
- `GET /health`
- `GET /metrics`

HTTP 与 WebSocket 入口使用同一套 token 检查、会话键、等待队列和排序规则。也就是说，同一个人在同一会话里的消息无论走哪个入口，都按进入队列的顺序依次处理。

所有通道的事件进入队列时，都会按发送者登记在排队消息登记 `InboundBacklog`（`sdk/message.py`）里，开始处理时移除。插件可以通过 `inbound_backlog` capability 查询当前发送者后面还有哪些消息。例如，聊天插件能借此判断对方是不是还在接着说。

修改监听地址、端口或凭据后，重启应用以重新绑定入口。标准 HTTP 上报要等回复确认送达才返回 `{}`，开发客户端也可以请求直接取得动作列表，见[出站投递](08-message-flow.md#10-出站投递)。

### OneBot 主动 WebSocket Client

`channels/onebot/transport.py` 的 WebSocket Client 主动连接 OneBot，在同一条连接上接收事件和发送 Action。

断线后按 5 秒起步的指数退避重新连接，最长 60 秒。连接稳定至少 30 秒后，等待时间重置为 5 秒。

刚连上时，XiaoQing 会向通道的 `default_group_ids` 里的群发上线通知，并等待 OneBot 用同一个 `echo` 编号返回结果。通知的内容和最短间隔由 `connect_notification` 与 `connect_notification_min_interval_seconds` 控制。接收消息与发送通知会同时进行，否则通知会一直等不到结果。连接关闭时，Core 会取消这条连接的通知任务，并等它结束。

### Generic Bridge 协议

Generic 通道让外部程序（Bridge）接入 Core。Bridge 把事件发到通道 `listen` 地址上的 `POST /event` 或 `/ws`，Core 把动作发回同一条 WebSocket，或 POST 到通道的 `action_url`。

Bridge 要带 `Authorization: Bearer <inbound_token>`，token 不对返回 401。事件的 `channel_id` 必须等于这个通道的实例名，`platform` 必须是 `generic`，否则 HTTP 返回 400，WebSocket 以 1008 关闭。HTTP 在事件处理结束后返回 `{"accepted": true}`；队列满或入口停收时返回 503，可以稍后重发；处理出错时返回 500，结果要先核对，不要原样重发。WebSocket 同一时间只接受一条连接，再连会得到 409。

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

WebSocket 上的事件没能处理时，Core 回复 `{"accepted": false, "message_id": "m1", "retryable": true}`，其中 `message_id` 沿用入站编号。`retryable` 为 `true` 表示队列满或入口停收，客户端可以稍后用原编号重试；为 `false` 表示处理失败，结果需要核对。同一条连接仍可接收出站动作的 `echo` 回执。

Core 通过同一条 WebSocket 发送动作，并生成唯一的 `echo`。动作的 `kind` 可以是 `send_message`、`upload_file` 或 `recall_message`。

```json
{
  "channel_id": "bridge",
  "kind": "send_message",
  "target": {
    "kind": "private",
    "target_id": "123@chatroom",
    "channel_id": "bridge"
  },
  "segments": [
    {
      "type": "text",
      "data": {
        "text": "Hello"
      }
    }
  ],
  "file_path": "",
  "file_name": "",
  "message_id": null,
  "sensitive": false,
  "source_plugin": "",
  "echo": "opaque-id"
}
```

Bridge 完成投递后返回相同的 `echo` 和布尔的 `delivered`。投递成功时可以带上平台消息 ID。`echo` 对不上、`delivered` 不是布尔值、连接中断或确认超过 `ack_timeout_seconds` 都产生未知结果。没有 WebSocket 连接又没有设置 `action_url` 时，动作按未送达处理。

```json
{
  "echo": "opaque-id",
  "delivered": true,
  "message_id": "out-1"
}
```

纯 HTTP Bridge 可在通道配置中设置 HTTPS 或本机 HTTP 的 `action_url`，并在通道密钥设置 `outbound_token`。没有 WebSocket 连接时，Core 用 Bearer 凭据向 `action_url` POST 同格式动作，并把响应体当作回执。公开监听须配置可信 TLS 反向代理。媒体段使用 `image`、`audio`、`file` 和 `sticker`，提及使用 `mention.data.user_id`，引用使用 `reply.data.message_id`。

### 出站发送

无论是插件回复还是主动消息，都先经过应用的发送层：

```mermaid
flowchart LR
    A["插件消息段"] --> B["应用发送层\n(app/delivery.py)"]
    B --> C["拆分，并按 channel_id 选择适配器"]
    C --> D["发送结果 / 回执"]
```

插件不能在生成文字后就认定消息已经送达。例如，一条提醒要等通道确认发出，插件才把它标记为“已提醒”。回执把真实结果交给插件：全部发送成功时调用提交回调，明确没有发出时调用回滚回调，可能已发出但没收到结果、或拆分后的后几条失败时调用未知结果回调。拆分长消息后怎样结算、`message_ids` 怎么用，见[回执](08-message-flow.md#回执)。

---

## 消息分发

Dispatcher 负责决定一条消息该由谁处理。它把适配器提供的标准事件整理成 `MessageContext`，再依次检查处理门控、URL 解析、Bot 名称回应、活动会话、命令、未知命令提示和闲聊（A–G）。前面的步骤接手后，后面的通常不再执行。每一步的条件、输入和停止点见 [Dispatcher A–G 流程](08-message-flow.md#5-dispatcher-ag-流程)。

Router 根据各插件的 `plugin.json`（Manifest）建立只读命令目录，用它匹配触发词和子命令，见 [Router](08-message-flow.md#6-router)。

调用命令前，Dispatcher 用 `command_access` 检查“这个人此刻能不能在这里用”。整个项目只用这一个函数判断命令权限：执行命令、继续会话、使用由命令授权的能力，以及向 agent 展示可用命令时，都用它来判断。插件不用再写一套管理员判断。

---

## 插件运行时

启动时，`PluginManager.load_all()` 按目录名顺序读取每个插件的 `plugin.json`，核对清单名与目录名、依赖和服务声明，导入入口模块，建出命令和服务。异步的 `init(context)` 在 30 秒内成功后，命令和服务才发布。某个插件加载失败只记入日志，不影响其余插件。更新插件代码、清单或资源后重启应用。

`runtime/plugin_execution.py` 的 `PluginExecutionGate` 为每个插件设置并发与排队上限。`parallel` 插件按 `parallel_limit` 同时运行，`sequential` 插件每次运行一个入口。排队和执行共享一个截止时刻，队列满会立即拒绝。`sdk/execution.py` 提供共享线程池，同步函数通过 `run_sync()` 在线程中运行；调用被取消或超时后，它继续占用名额直到线程返回。关闭时，Core 先停止接纳新调用并收回命令和服务，取消在途调用，所有插件一共最多等待 `drain_timeout_seconds`，然后调用 `shutdown(context)`。字段和默认值见[插件执行配置](06-configuration.md#插件执行配置)，用户在调用被拒绝或超时时看到什么见[插件执行](08-message-flow.md#8-插件执行)。

---

## 插件 Context 与能力

插件不用自己找管理员、数据目录或网络连接。每次调用时，Core 会传入只包含所需内容的 Context。主要内容有：

- 当前插件的公开配置与 secret 快照，外加 `bot_name`、`command_prefixes`、`timezone` 等几项公开的全局设置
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
| 通道原始操作 | `/channel` |
| 忘掉当前范围 | 私聊 `/xc reset`，群里 `/xc reset confirm` |
| 用户发起的 arXiv Codex 摘要 | `/codex` |
| agent 的本机工具 | `/shell` |
| agent 的 SSH | `/ssh` |
| agent 的 Codex | `/codex` |

由系统发起的 arXiv 推荐不检查用户的 `/codex` 权限，但 Core 仍会核对系统身份和允许调用这项服务的插件。

---

## 会话管理

有些操作需要连续问答，例如填写账号后再确认。`SessionManager` 会记住这类多轮对话进行到哪一步，会话键是通道、用户 ID 和群 ID（私聊没有群 ID）。同一个人在不同通道、私聊和不同群里的会话互不干扰。

同一个会话的消息按进入队列的顺序处理。插件读取的是会话副本，改动在回调正常结束后一次保存；出错或中途取消时不保存。会话空闲超过 `session_timeout`（见[运行时与数据](06-configuration.md#运行时与数据)）就会过期，Core 每 60 秒清理一次。Dispatcher 怎样把消息交给会话、每次继续前怎样重新核对权限，见[活跃会话](08-message-flow.md#d-活跃会话)和 [Session 路径](08-message-flow.md#7-session-路径)。

Session 适合由用户一步步推进的短对话。Codex、XiaoQing Agent 等耗时任务使用插件自己的队列，完成后再主动发送结果。

---

## 调度与持久投递

`SchedulerManager` 按 Manifest `schedule` 中的 cron 时间运行任务，并将任务关联到启动时加载的插件。到时间后，`app/scheduling.py` 检查目标，再按任务的投递方式处理：

| 投递方式 | 用途 |
|---|---|
| `broadcast` | 把返回的同一条消息发给每个目标群 |
| `targeted` | 把不同内容发给各自的目标。群必须在允许的目标群列表中，私聊目标发到收件人的主账号 |
| `reply` | 回到发起请求的原通道。私聊要带 `reply_owner`，发送前再核对这个人此刻的主账号仍是它；群回复发回原群。任务通过返回值交付 |
| `silent` | 只运行任务，不发送它返回的内容，也不允许任务的 Context 主动发送 |

目标群的配置方法见[调度字段](03-plugin-development.md#调度字段)。

CHIME 和地震快讯使用 `sdk/delivery.py` 保存各个群的通知进度。明确送达或结果未知的群记为完成，明确失败的群留到下次重试。Bot 重启后，Core 先从持久记录恢复尚待结算的结果，插件继续处理余下的群。

---

## 插件内嵌服务

有些插件不只提供命令，还带网页、数据库或后台任务。这类插件可以在 `init(context)` 中启动数据库和后台任务，在 `shutdown(context)` 中关闭。网页在 `plugin.json` 的 `web` 里声明，由 Core 的网页服务监听和停止。Pendo 就用这种方式同时提供 FastAPI、SQLite、前端资源、提醒调度和聊天命令。

各部分按下面的规则管理：

- 插件生命周期负责启动和停止数据库与后台任务。
- Core 的网页服务负责监听端口、登录和安全响应头。
- 插件数据目录保存数据库与持久文件。
- Core Context 提供配置、密钥和发送能力。
- 服务内部把数据库、认证、API、任务和前端资源放在各自的模块里。

---

## 小青运行时

`xiaoqing_chat`、`xiaoqing_agent`、`xiaoqing_life`、`xiaoqing_memory` 和 `xiaoqing_companion` 都是普通插件，也按前面的规则加载和调用。它们合起来构成小青这个角色：有人负责聊天，有人负责办事，有人记录她的网上生活，还有人保管记忆和适合主动说的素材。

小青可以通过命令目录使用其他插件。其他插件也可以把值得说的事放进 `xiaoqing_companion` 的账本。五个插件需要配合时，使用 Core 提供的服务调用和 capability。

这一节只说明它们怎样分工、数据放在哪里、彼此提供什么服务。各插件怎么开启、有哪些命令和配置、具体怎么表现，见[插件使用手册的智能聊天与语音](09-plugins.md#智能聊天与语音)和各插件自己的 README、ARCHITECTURE。

| 插件 | 拥有 | 提供的服务 | 关闭或不在时 |
|---|---|---|---|
| `xiaoqing_chat` | 聊天记录、回复时机、人设和主动开口的节律 | `core.observe_outgoing_action`、`chat.history`、`chat.finish_text`、`chat.redact`、`chat.rhythm`、`chat.ledger_switched`、`chat.urgent_offer`、`chat.day`；以 `smalltalk_provider` 的身份接收消息 | 角色不参与聊天 |
| `xiaoqing_agent` | 任务、工作目录、任务记录、待批准项和免问清单，以及小青自己的技能 | `agent.handle_turn`、`agent.report_delivery`、`agent.schedules`；给 Core 的 `agent.run_schedule`；给本人的 `agent.overview`、`agent.decide_approval`、`agent.cancel_schedule`；给账本状态快照的 `agent.summary` | 聊天照常，只是不办事；排着的定时任务到点不跑 |
| `xiaoqing_life` | 经历、词条、表达、小课题、作品、档案和梗图 | `life.turn_context`、`life.export_memes` | 聊天的提示词与没装时一致 |
| `xiaoqing_memory` | 原始记录、笔记和页面 | `memory.record`、`memory.recall`、`memory.search`、`memory.page` | 其他四个插件照常工作，只是没有长期记忆 |
| `xiaoqing_companion` | 每个人、每个群一本账：开关、还没说的素材、在途的认领、说过的素材和结局统计 | `companion.offer`、`companion.retract`（开放）、`companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` | 私聊主动联系没有人，群聊主动开口照常、只是没有递来的素材 |

### 聊天与 agent

聊天插件把明确召唤小青的一轮交给 agent 判断，判断与聊天生成同时进行，见 [Smalltalk Provider](08-message-flow.md#g-smalltalk-provider)。

下图展示它们之间的调用。agent 通过 Core 提供的能力使用工具，工具名后的命令表示它沿用哪条命令的权限：

```mermaid
flowchart LR
    CHAT["xiaoqing_chat"] -->|"agent.handle_turn\n(decide / act)"| AGENT["xiaoqing_agent"]
    CHAT -->|"agent.report_delivery"| AGENT
    AGENT -->|"chat.history\nchat.finish_text\nchat.redact"| CHAT
    AGENT --> CR["command_runner\nrun_command_text"]
    AGENT --> LT["local_tools\n(/shell)"]
    AGENT --> SSH["qingssh\nagent_command (/ssh)"]
    AGENT --> CDX["codex\nagent_task (/codex)"]
```

- agent 能做的就是发起人自己能做的。`command_runner` 以发起人的身份运行命令，细节见[命令](08-message-flow.md#e-命令)。
- 办事时说给对方的话和聊天回复走同一个收尾函数：去掉句尾带出来的多余词，收拾 emoji 和波浪号这类装饰，清掉开头误带的“你：”或角色名、首尾引号和落单的【】。当轮回复由聊天插件发送时整理；agent 自己发回会话的话，也就是后台任务的结果、定时任务的回报和进度，发出前经 `chat.finish_text` 整理，只留文字。
- agent 接手的一轮，聊天插件先把这句话记进聊天记录，再让 agent 动手。agent 执行了参数带凭据的命令后，经 `chat.redact` 请聊天把这个会话聊天记录里的凭据隐去，等着推给统一记忆的内容里的也一并隐去，规则见[带凭据的参数](03-plugin-development.md#带凭据的参数)。
- Codex 与 QingSSH 的长时间工作不会一直占着插件的执行名额。因此，串行插件执行一条长命令时，仍能处理其他调用。

### 定时任务与待批准项

你可以在私聊或群里让小青以后再办事，例如“明天上午帮我查…”或“每周一早上看看…”。任务也可以过一阵自己醒来，再接着做：

```mermaid
flowchart LR
    subgraph Create["私聊或群里创建任务"]
        A1["xiaoqing_agent"] -->|"user_schedules\n.create"| J["data_root/\nuser_schedules.json"]
    end
    subgraph Due["任务到点"]
        S["Core scheduler"] -->|"agent.run_schedule"| A2["xiaoqing_agent"]
        A2 --> R1["发回创建任务的会话"]
        A2 -->|"companion.offer"| R2["私聊里创建的：\n他的账本"]
    end
    subgraph Query["聊天查询"]
        C["xiaoqing_chat"] -->|"agent.schedules"| A3["xiaoqing_agent"]
    end
```

聊天插件通过 `agent.schedules` 查看说话人在这个会话里排好的任务。私聊回复前查一次，写进提示词，她据此决定能不能答应稍后办理。办事回复发出后也查一次，私聊和群里都查，核对她答应以后再办的事有没有排上。群里的闲聊回复不查。

任务由 Core 负责排定和执行：

- Core 把任务绑定给当前用户，并记下它是在哪个会话里创建的。他在私聊里能查看和取消自己的全部任务，在群里只能查看和取消他在这个群里创建的。每人的任务数、最短间隔、所有人每天合计的运行次数和补跑时限都有限制，见[用户的定时任务](06-configuration.md#用户的定时任务)。
- Bot 重启后会重新登记任务。停机错过的一次，如果还在补跑时限内，会在恢复约 1 分钟后补跑，更早的不补。到时间时 agent 没有加载，这一次不会运行，任务留在日程表里，下次启动时按同样的规则处理。
- 到时间后，Core 创建这个人在创建任务的那个会话里的用户主体，并把 `unattended` 设为真，表示他没有亲自在场。私聊里创建的任务用他主账号的私聊身份，群里创建的任务用他在那个群里的身份，群角色未知。能做什么取决于他**此刻**的身份，和他现在亲自发消息时一样。创建任务时是不是 Bot 管理员不算数。

agent 用这个主体办事。群里创建的任务，结果直接发回那个群并 @ 他。私聊里创建的任务，结果发到他的私聊，或者先递进他的账本，由聊天在合适的时候说，怎样选见 [xiaoqing_agent 的定时任务](../plugins/xiaoqing_agent/README.md#定时任务)。没人在场时，只有查询可以直接执行。以下操作不会当场执行：

- 写入、删除、以小青的身份向外发送，以及没有声明性质的命令。
- 执行参数中代码的 `execute` 命令、本机代码或文件写入、服务器命令和 Codex。

私聊里创建的任务遇到这些操作时，agent 会原样记下完整调用，列为待批准项。任务结果发出后，再把完整的调用单独发给他。一条消息放不下的调用，不会记录，也不会执行。他当面回答后，真正执行的就是之前存下的那一次调用。

群里创建的任务遇到这些操作时，agent 不执行，也不记成待批准项，只在回复里请他本人到群里说。待批准项只能由他在私聊里当面决定，执行时用的也是他私聊的身份。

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

`xiaoqing_life` 负责替小青上网和保存经历，`xiaoqing_chat` 读取可以用在聊天里的结果。反过来，`xiaoqing_life` 向聊天取她的线下生活：

```mermaid
flowchart LR
    SCH["Core scheduler"] -->|"xiaoqing_life.tick"| LIFE["xiaoqing_life"]
    SCH -->|"xiaoqing_life.travel"| LIFE
    LIFE -->|"后台 GET"| HOSTS["固定域名"]
    LIFE -->|"codex.travel_\npostcards"| CDX["codex"]
    CHAT["xiaoqing_chat"] -->|"life.turn_context\nlife.export_memes"| LIFE
    LIFE -->|"chat.day"| CHAT
    BR["浏览器"] -->|"web_port\n(示例 12002)"| OBS["观测站"]
```

Core 每 15 分钟检查一次要不要上网，并按北京时间在每个整点检查旅行明信片。聊天插件每轮回复前，通过 `life.turn_context` 读取内存中的内容；每小时的第 07、37 分，再通过 `life.export_memes` 读取梗图。观测站展示已经保存的生活记录和人设作息。

- 每轮回复前，聊天插件会挑一两点和话题相关的经历，放进给模型的提示词。超时、报错、功能关闭或插件不在时，就当作没有。
- 请求不含用户 ID 与群号。数据只和小青自己有关，所以不按用户身份限制，系统主体也可以使用。只有调用方在 `uses_services` 中声明需要这项服务，Core 才提供 `capabilities.life_context`。
- 每次上网和写日记前，`xiaoqing_life` 通过 `chat.day` 向聊天插件取她某一天已经发生的生活小事，和手头的事此刻的进展。手头的事接在上网、研究、作品和日记各处提示词的人设后面，小事是日记的材料。聊天插件不在、超时或出错时，这两样都按没有处理。
- 小青观测站是 `xiaoqing_life` 在 `plugin.json` 里声明的公开网页，不需要登录。Core 的网页服务在 `plugins.xiaoqing_life.web_port`（示例配置是 12002）端口上提供它，监听地址取 `web.host`，随应用启动和停止。即使关闭生活模拟，网站仍会展示已有记录。
- 旅行明信片由定时任务通过 `codex.travel_postcards` 交给 Codex 绘制。定时入口只登记后台任务，等待 Codex 时，不会一直占用两个插件的执行名额。

### 统一记忆

聊天、办事和网上生活都通过同一套服务，在 `xiaoqing_memory` 中读写记忆：

```mermaid
flowchart LR
    subgraph Write["写入 (memory.record)"]
        W1["xiaoqing_chat\n消息落盘 / 回复后"]
        W2["xiaoqing_agent\n真正办了事的一轮结束时"]
        W3["xiaoqing_life\n定时检查后"]
    end
    subgraph Consolidate["整理 (xiaoqing_memory.tick)"]
        EV["事件"] --> NT["笔记"] --> PG["页面"]
    end
    subgraph Read["读取"]
        R1["xiaoqing_chat\nrecall / search"]
        R2["xiaoqing_agent\nmemory.recall"]
        R3["xiaoqing_companion\nmemory.page"]
    end
    W1 --> EV
    W1 --> NT
    W2 --> EV
    W3 --> NT
    PG --> R1
    PG --> R2
    PG --> R3
```

Core 每 30 分钟检查一次，夜间或积压达到阈值时整理记忆。`memory.page` 给页面的每一行附上来源和确认时间，本人私聊的页面还会通过 `pendo.current_items` 带上 Pendo 的近期日程和待办。

- 记忆有三个范围：`global` 是小青自己的事，`g-2-qq-gq2tm` 是一个群的事，`u-2-qq-gezdg` 是一个人的事。私聊的事不进群，一个群的事不进另一个群。一个人在群里说过的自己的事，可以带进和他本人的私聊。谁能看到什么，统一由记忆插件判断。
- 服务提供方通过 `context.caller` 得知调用方插件的名字，通过 `context.principal` 得知调用身份，这两项都由 Core 设置，请求内容里写什么都不影响。用户发起的调用只能处理他自己主体范围里的记忆，请求里写别的范围会被拒绝。每个调用方能写哪些类型，由记忆插件规定。
- `memory.recall` 只读取，不改任何记录，结果里列出实际用到的笔记。带着这些内容的话确认发出后，调用方再经 `memory.record` 给这些笔记记一次使用：聊天在回复或主动消息送达后记，agent 在开始新的办事会话时记。没发出去的草稿不记。
- 如果一条内容的来源中包含网页文字，就不会交给 `xiaoqing_agent`。
- 每轮聊天用到的网上经历由 `life.turn_context` 选择，不通过记忆读取。小青自我页由记忆整理，也会写到网上看过的东西。如果两边说到同一条经历、查明白的事或日记，聊天按 life 的条目键核对，只保留 life 提供的细节。记忆整理时还会记录群里最近在聊的话题词，由聊天转交给 life，作为上网查找的方向。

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

**说过以后的更新**

- 聊天把实际使用的素材记下来，投递确认后告诉账本。
- 确认送达后如果账本暂时不可用，聊天保存素材编号，在下次检查这个会话时补报。
- 聊天认领素材后，素材处于**在途**状态，不会再次交给聊天，也不会因数量上限被移除。发送确认后，聊天报告已经说出；发送被拒绝或结果未知时，就把素材放回去。如果一直没有结果，两分钟后自动放回收件箱。
- 素材过期后，来源插件可以再次提交同一件事。返回结果会说明它已经说过、正在处理还是已经过期，来源据此判断小青有没有说过。

**判断现在适合说的事**

`companion.context` 返回某个会话此刻的状态快照。私聊时，账本会同时查询以下三项，每项最多等 2 秒，取不到就留空：

- `pendo.day_summary`：今天的日程，以及此刻是否忙碌。
- `arxiv.feedback`：论文反馈。
- `agent.summary`：定时任务和待批准项的数量。

快照还包括近 30 天对方是否愿意互动；群聊快照只包括这一项。聊天的定时任务没有这个人的主体，所以 Core 用他**此刻**在私聊中的无人值守主体查询后两项。

对方正忙时，私聊主动联系只说会在 `private_min_interval_minutes` 指定的间隔内到期的素材。私聊回复会把快照摘要的前 3 行加入有关这个人的事实。

**提前处理紧急素材**

账本收到重要度至少 0.9，或在 30 分钟之内到期的素材时，通过 `chat.urgent_offer` 唤醒对应会话。聊天会先在内存中记下来，同一会话 5 分钟内只记一次。每分钟运行的 `xiaoqing_chat.urgent_proactive` 只检查被唤醒的会话，处理步骤与普通定时检查相同。万一没有唤醒，5 分钟一次的定时检查仍会处理。

**这些服务的调用方**

| 服务 | 谁能调用 |
|---|---|
| `companion.offer`、`companion.retract` | 声明了 `uses_services` 的插件。Core 在上下文里写明调用插件的名字（`context.caller`），账本据此登记来源 |
| `companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes` | `xiaoqing_chat` |
| `chat.ledger_switched`、`chat.urgent_offer`、`agent.summary` | `xiaoqing_companion` |

### 忘掉一个范围

一个人或一个群的数据分别存放在多个插件里。因此，重置时需要通知每个存有这些数据的插件：

```mermaid
flowchart LR
    CMD["/xc reset"] --> CHAT["xiaoqing_chat"]
    CHAT -->|"capabilities\n.scope_forget"| CORE["Core 清理\n当前会话范围"]
    CORE --> ST["删除这个范围\n待结算的定时回执"]
    CORE --> US["删除这个范围的\n用户定时任务"]
    CORE -->|"先登记，成功后销账"| PEND["持久记录\nforget_pending.json"]
    CORE -->|"已加载插件"| FG["forget(scope)"]
```

Core 会同时调用已加载插件声明的 `forget`，每个调用最多等 10 秒。

> [!WARNING]
> 重置会删除当前范围的记忆和相关数据。私聊中，每个人只能重置自己的数据。群里由群主、群管理员或 Bot 管理员发送 `/xc reset confirm`。Core 每次调用前都按这条命令的权限重新核对。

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

只存一个范围的文件直接删除；多个范围共用的文件，去掉这个范围的内容后整份重写。Core 自己的任务列表和 `forget_pending.json` 也这样处理。插件开发规则见 [`forget()`](03-plugin-development.md#forgetscope-context)。

Core 核对插件目录、已加载清单和已有数据目录。在调用 `forget` 前写入待清项，每个范围只在清理成功后销账。清单损坏或读取失败时，Core 记录插件名和错误，保留待处理的范围。待清期间，这个账号作为主账号或副账号的认领都会被阻止。

- **插件没有加载**：数据目录里有内容的插件，待清项留在 `forget_pending.json` 里，等插件随应用启动并加载后处理。空目录会跳过。
- **插件已加载，但清理失败**：出错、超时或正在关闭都算失败。Core 会记下来，每 5 分钟重试一次，直到成功。Bot 启动时也会马上重试。
- **插件已被移除**：Core 保留待清项，待插件恢复并加载后再处理。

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

应用依次创建共享 HTTP 会话、加载已启用的插件、核对 `identity_links` 里的副账号（副账号已有数据时拒绝启动）、打开网页端口、启动调度器并登记任务，然后启动会话清理和已配置的通道。启动中途失败时，进程入口会调用 `stop()` 收回已创建的资源。

关闭时，Core 依次停止会话清理和网页、通道（先排空已接纳的事件，再关闭各适配器）、调度器、插件与同步工作线程，最后关闭共享 HTTP 会话。某一步失败时，Core 记录下来并继续关闭其余部分，进程入口随后以失败退出。

---

## 数据所有权

备份、同步或恢复前，先用这张表确认每类数据由谁管理、放在哪里：

| 数据 | 所有者 | 默认位置 |
|---|---|---|
| 公开运行配置 | ConfigManager | `config/config.json` |
| 敏感配置 | ConfigManager | `config/secrets.json` |
| 插件源码 | PluginManager | `plugins/<name>/` |
| 插件运行数据 | 对应插件 | `data/<name>/` |
| 账号绑定、认领码、网页登录码和会话（码和会话只存摘要） | IdentityRegistry | `data/identity.sqlite3` |
| 用户的定时任务 | UserScheduleBook | `data/user_schedules.json` |
| 待清理的范围 | PluginContextFactory | `data/forget_pending.json` |
| 待结算的定时回执 | ScheduledSettlements | `data/scheduled_receipts/` |
| 多轮会话 | SessionManager | 进程内状态 |
| 运行日志 | 日志系统 | `logs/` |

这些数据分开存放，所以同步代码时可以保留生产数据，也可以分别备份和恢复。多轮会话只在内存里，进程重启后不会保留。`data_root` 会改变上表里所有 `data/` 下内容的位置，相对路径从运行目录算起。使用 `--root` 或 wheel 前，先看[安装 wheel 后启动](01-getting-started.md#安装-wheel-后启动)里的提醒。

---

## 下一步

- 逐模块职责：[Core 模块](04-core-modules.md)
- 事件阶段：[消息处理流程](08-message-flow.md)
- 插件契约：[插件开发指南](03-plugin-development.md)
