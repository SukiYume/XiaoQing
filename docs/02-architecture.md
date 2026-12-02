# 02 - 系统架构

中文 | [English](en/02-architecture.md)

一条 QQ 消息要经过四步：从网络进来，找到处理它的插件，由插件执行，再把回复发出去。读完本章，你会知道每一步由谁负责、数据归谁管、哪里出错会影响什么，以及五个小青插件怎样配合。想找具体源码，看 [Core 模块索引](04-core-modules.md)；想查插件能调用的接口，看 [插件 API](05-api-reference.md)。

> [!TIP]
> 第一次读代码时，可以先看 [消息处理流程](08-message-flow.md) 里的一条完整消息，再回来看各部分怎样配合。

---

## 架构总览

```mermaid
flowchart TD
    OB["OneBot v11\n(HTTP / WS)"]
    subgraph Core["XiaoQing Core (XiaoQingApp)"]
        CFG["Config +\nsecrets snapshot"]
        DR["Dispatcher +\nRouter"]
        PM["PluginManager\n(generations)"]
        SCH["Scheduler\n(fan-out)"]
    end
    PL["Plugins\ncommands / services\nsessions / web / jobs"]
    OB -->|"events"| Core
    Core -->|"actions"| OB
    Core -->|"capabilities"| PL
```

后面会反复用到三个词：

- **generation（代）**：插件每次加载或重载，都会产生新的一代。每一代有自己的代码、运行状态和执行入口。
- **gate（执行闸门）**：插件被调用前要先经过这里。它控制同时能运行几个、排队多少个，以及最多等多久。
- **capability（能力）**：Core 交给插件的一组受限操作，例如发送消息、调用 AI、查询排队中的消息。

Core 在一个进程里用异步方式处理所有工作，插件也在这个进程里运行。

> [!WARNING]
> 插件是受信任的 Python 代码，和 Core 共享进程与系统权限。执行闸门、代和 capability 用来保持服务可用、管理加载过程和整理接口，不能隔离恶意代码。只安装你信任的插件。

---

## 应用门面与内部服务

`XiaoQingApp` 代表整个正在运行的小青。`core/app.py` 创建各个组件，把它们连起来，并提供少量公开入口。具体工作按用途放在下面的 `app_*` 模块里：

| 模块 | 职责 |
|---|---|
| `app_config_apply.py` | 依次启用新的配置、凭据和运行参数 |
| `app_plugin_context.py` | 为插件创建 Context、capability 和受限的服务入口 |
| `app_lifecycle.py` | 按顺序启动，启动失败时撤回已启动的部分，关闭时按依赖关系回收资源 |
| `app_ingress.py` | 切换 Inbound 监听地址，失败时恢复可用的旧监听 |
| `app_delivery.py` | 发送 OneBot Action、记录回执，并暂存事件产生的回复 |
| `app_identity.py` | 保存管理员名单，创建并核对调用者身份（principal） |
| `app_scheduling.py` | 登记和撤下插件定时任务 |
| `app_plugin_watch.py` | 管理插件文件监视任务，异常时重新启动 |

这些模块属于同一个 `XiaoQingApp` 实例，一起启动和关闭。拆成不同文件后，你可以单独测试一部分，也更容易找到是谁创建或关闭了某个资源。

---

## 配置发布

`ConfigManager` 从磁盘读取 `config.json` 与 `secrets.json`，检查后把两者合成一份只读快照。每启用一份新快照，它的序号 `revision` 就会增加。这样，同一次 AI 调用不会一半用旧配置、一半用新配置。

配置重载时，XiaoQing 按以下顺序应用新快照：

1. 检查两个文件的格式和状态。
2. 立即更新管理员名单、Inbound token 和 OneBot token，让失效的凭据马上停用。
3. 更新命令前缀、插件执行限制、插件文件监视、会话超时和消息并发上限。
4. 时区变了，就重建调度器并重新登记任务。
5. 依次更新 HTTP 回复地址、主动 WebSocket 和 Inbound 监听。

插件通过设置接口读取自己的配置和 secret 时，会拿到当前快照。AI 在每次调用时也会读取当前的模型配置和凭据。应用过程中出现更新的快照时，旧的应用任务会取消，不能覆盖新结果。

两个文件出错时，处理办法不同：

| 出错的文件 | XiaoQing 怎么做 |
|---|---|
| 运行中的 `config.json` | 继续使用上一份有效配置（last-known-good） |
| `secrets.json` | 立即停用网络凭据和管理员权限，不继续使用旧凭据（fail-closed） |

配置 watcher 会监视文件。它会自动启用有效的公开配置，但密钥不能只因为文件变了就直接启用。例如，你在 Bot 运行时只编辑了 `secrets.json`，XiaoQing 还要确认这次修改是你想要的：

1. 如果新文件完整有效，公开配置没变，当前使用的两个文件也都已确认过，Core 会把新密钥记为待确认。插件、管理员权限和网络连接继续使用旧密钥。
2. Core 只把改动的字段路径私聊给当前管理员，不发送密钥内容。
3. 管理员核对后发送 `/reload`。Core 重新读取磁盘上的两个文件，检查后一起启用。

密钥文件被删除、损坏、读不了，或者与新公开配置的搭配尚未确认时，Core 会立即撤掉网络凭据与管理员权限。通过 `ConfigManager` 的写入接口修改密钥时，它会加锁写入文件，然后直接启用，不用再发 `/reload`。

> [!WARNING]
> 改了公开配置，或者要同时更新两个文件时，请先停止服务，把两个文件都保存好再启动。如果在运行时保存了 `config.json`，管理员权限和全部网络凭据会一起失效，独立的 Inbound 也不能用来发送 `/reload`。这时同样要先停服，再核对两个文件。具体步骤见 [配置热重载](06-configuration.md#配置热重载)。

---

## 网络接入与发送

### Inbound Server

`server.py` 提供四个入口。前两个接收消息，后两个查看运行状态：

- `POST /event`
- `WebSocket /ws`
- `GET /health`
- `GET /metrics`

HTTP 与 WebSocket Inbound 使用同一套 token 检查、会话键、等待队列和排序规则。也就是说，同一会话的消息无论走哪个入口，都按到达队列的顺序依次处理。

两个入口还共用一份排队消息登记（`inbound_backlog.py`）。消息到达后、开始处理前，会按发送者登记在这里。插件可以通过 `inbound_backlog` capability 查询当前发送者后面还有哪些消息。例如，聊天插件能借此判断对方是不是还在接着说。

修改 Inbound 监听设置时，Core 会避免新旧两套服务同时处理消息：

- **新旧端口不同**：先启动新监听，但暂不接收事件。等旧监听停止后，新监听才开始接收事件。
- **端口有重叠**：先停止旧监听，再用同一端口启动新监听。

旧监听停止时，还没有 worker 接手的 WebSocket 事件会马上撤销。Core 等其余已接收的事件处理完，最多 5 秒；仍未完成的会被取消，再最多等 5 秒让它们结束。新监听起不来时，旧监听继续或重新在原地址提供服务，只接受当前启用的 token。当前没有可信 token 时，旧监听也不接收事件。

标准 HTTP 上报的回复由 OneBot action API 发送，收到实际确认后返回 `{}`。开发客户端可以用 `X-XiaoQing-Response-Mode: actions`，直接取得要执行的动作列表。入站 Bearer token 和出站 OneBot token 分别管理。

### 主动 WebSocket Client

`onebot.py` 的 WebSocket Client 主动连接 OneBot，在同一条连接上接收事件和发送 Action。

连接断开后，首次重连前大约等 5 秒。连续失败时，等待时间逐次加倍，最长 60 秒，并随机增减最多 20%，最后仍不超过 60 秒。连接稳定保持至少 30 秒后再断开，等待时间从 5 秒重新算起。配置或凭据改变会立即唤醒重连等待，不用等完剩余时间。

刚连上时，XiaoQing 可能要发上线通知，并等待 OneBot 用同一个 `echo` 编号返回结果。接收消息与发送通知会同时进行，否则通知会一直等不到结果。连接关闭时，Core 会取消这条连接的通知任务，并等它结束。

### 出站发送

无论是插件回复还是主动消息，都先经过应用的发送层：

```mermaid
flowchart LR
    A["插件消息段"] --> B["Delivery"]
    B --> C["WebSocket 或\nHTTP Action"]
    C --> D["发送结果 / 回执"]
```

插件不能在生成文字后就认定消息已经送达。例如，一条提醒要等 QQ 一侧确认发出，插件才把它标记为“已提醒”。发送回执用来把真实结果告诉插件，让它选择合适的处理方式：

| 结果 | 回执怎么做 |
|---|---|
| 全部发送成功 | 调用提交回调，保存完成状态 |
| 有任何一条明确发送失败 | 调用回滚回调，撤销预留的状态 |
| 可能已经发出，但没收到结果 | 调用未知结果回调，由插件避免贸然重发 |

长消息会拆成几条发送。所有物理消息都确认后，回执才提交，并按发送顺序把每条消息 ID 放进 `message_ids`。插件可以在提交回调里把业务记录和真实消息对应起来。

Core 会检查消息段结构，并拆分过长的文字。图片和文件的路径、大小、类型、读取量等检查由生成它们的插件负责，可以使用 `core.image_validation` 等共用工具。

处理事件时，插件可能产生多条回复。Core 先把它们放进这次事件的暂存队列。**放进队列不算发出**，回执要等队列中的动作实际发送后，才会提交、回滚或记为未知。

---

## 消息分发

Dispatcher 负责决定一条消息该由谁处理。它把 OneBot 事件整理成 `MessageContext`，再按固定的 A–G 顺序检查：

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

### 发现与加载

`PluginManager` 按目录名从前往后寻找插件。每个插件要经过以下步骤才能接收消息：

1. 读取并检查 `plugin.json`，确认插件名和必需的 Python 依赖，再检查入口路径。
2. 记录源码和指定资源此刻的内容，形成一份稳定快照。
3. 按这份源码导入插件。每一代都有自己的模块对象。
4. 创建插件自己的 Context。
5. 执行 `init()`，最多等待 30 秒。
6. 确认文件在加载期间没有变化，也没有命令或服务名称冲突，再同时启用这一代的命令和服务。
7. 登记这一代的定时任务。

启动时，Core 等全部插件处理完再统一登记定时任务。单个插件加载出错会记录原因，不影响其他插件继续加载。

### 代际发布

假设旧版插件正在回复一条消息，这时你发送了 `/reload`。两个版本不能同时修改同一份状态，所以 Core 会先停掉旧代，再启动新代：

1. 旧代还在运行时，Core 读取并检查新的 Manifest 和文件快照。Manifest 无效或插件已停用，就卸载旧代；Manifest 暂时读不了或缺少必需依赖，就继续使用旧代。文件快照读取失败时，Manifest 没变就继续使用旧代，变了就卸载旧代。
2. 检查通过后，旧代不再接收新调用。Core 会取消它正在执行的调用，并等待结束，默认最多 5 秒。时限由 `drain_timeout_seconds` 控制。被取消的消息可能没有回复。
3. 旧代全部结束后，Core 调用它的 `shutdown()`，最多等 30 秒。插件应按创建的相反顺序关闭自己的资源。
4. 旧代成功关闭后，Core 导入并初始化新代。初始化完成、文件再次核对无误，才启用新代的命令和服务，然后更新定时任务。

`/reload` 在重载每个插件前，还会清除这个插件的活动会话。

新代加载失败时，Core 会先清理它，再决定旧代能不能恢复：

- Manifest 没变，文件和代码状态也能安全恢复时，Core 重新初始化旧代，并恢复服务。
- Manifest 变了，新代码已开始导入却没有完成，或者回滚没做完时，Core 停用并**隔离**这个插件。隔离就是保留出错现场、不再调用它。
- 旧代在时限内停不下来，或 `shutdown()` 失败，也会隔离。

> [!WARNING]
> 重载期间，插件不可用的时间可能不止一瞬。只要还有插件处于隔离状态，`/reload` 就不会重载任何插件，只会更新配置。请根据日志修好原因，再重启进程。

### 文件监视

默认情况下，插件文件改了不会自动重载。启用插件 watcher 后，它会定期检查 Python 源码、插件根目录的 JSON 和 Manifest 中的 `watch_files`。读取期间文件发生变化时，这次结果不会启用，等下次检查再试。

热重载要暂时阻止代码导入，让新旧版本安全切换。Core 启动时会检查当前 Python 的模块锁能否做到这一点（module-lock 能力探针）。检查不通过时，插件可以在启动时正常加载，但运行中不能热重载，这就是 restart-only 模式。修改源码后，重启进程才会生效。

### 执行治理

先看一个例子：某个插件调用的网站很慢，又连续收到许多命令。如果没有限制，一个插件就可能拖慢整个小青。每个插件因此有自己的执行限制：

1. `parallel` 插件默认最多同时处理 4 次调用，另有最多 64 次排队。名额用完后，Core 拒绝新调用，并回复插件“繁忙”。
2. 排队和执行合计默认最多 60 秒。时间用完后，Core 取消这次调用。如果是用户发的命令，会回复插件“执行超时”。
3. 连续出错 3 次，或只要超时 1 次，就会触发**熔断**，也就是在默认的 60 秒冷却期内暂停这个插件，不让更多调用继续出错。期间的命令会收到插件“当前不可用”的回复。

阻塞的同步函数可以交给 `run_sync()`，避免卡住其他异步工作。所有插件共用 4 个工作线程，每个插件默认最多同时占 1 个，最高可配置为 3 个。Core 会在插件之间轮换取任务，免得一个插件把线程都占满。每个插件默认最多排 16 个同步任务，所有插件合计最多排 256 个。任何一处满了，这次 `run_sync()` 都会被拒绝。插件没有自己处理这个异常时，用户命令会收到“繁忙”。

这些限制就是每个插件的 bulkhead（隔舱）：一个插件过慢时，尽量不影响其他插件。

> [!NOTE]
> Python 不能安全地强行停止已经运行的线程。同步任务超时后，用户会先收到结果，线程里的工作可能还在继续。它结束前，同一代插件不会接受新的普通调用。

Manifest 的 `concurrency` 决定一代插件能否同时处理多次调用。会话、命令、定时任务和服务等插件入口都使用这个设置，没写时默认为 `parallel`：

- `parallel`：插件入口可按配置并行。
- `sequential`：插件入口按插件串行，每次只处理一个。

声明了 `execution_timeout_exempt` capability 的插件，入口默认没有总时限，由插件自己控制长任务。默认值、允许范围和单个插件的设置方法见 [插件执行配置](06-configuration.md#插件执行配置)，用户看到的提示见 [插件执行](08-message-flow.md#8-插件执行)。

---

## 插件 Context 与能力

插件不用自己找管理员、数据目录或网络连接。每次调用时，Core 会传入只包含所需内容的 Context。主要内容有：

- 当前插件的公开配置与 secret 快照
- 插件自己的私有数据目录，以及当前这一代的 runtime 状态。重新加载后，runtime 状态从新的一代重新开始。
- 指标和 HTTP Session
- Session API
- 主动发送与回执
- AI route
- 声明式服务调用
- 调度相关操作与静音查询。具体操作由当前插件和调用身份拥有的 capability 决定。

日志不通过 Context 传递。插件用标准库 logger 加 `core.log.LogEvent` 记录，request ID、脱敏、格式和级别由 Core 的日志系统统一处理。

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

`SchedulerManager` 按 Manifest `schedule` 中的 cron 时间运行任务，并把任务与当前插件代关联起来。到时间后，`app_scheduling.py` 检查目标，再按任务的投递方式处理：

| 投递方式 | 用途 |
|---|---|
| `broadcast` | 把返回的同一条消息发给每个目标群 |
| `targeted` | 把不同内容发给各自的目标。群必须在允许的目标群列表中，也可以返回私聊目标 |
| `reply` | 把结果发回插件记下的原会话，群目标不受目标群列表限制。任务的 Context 不能主动发送 |
| `silent` | 只运行任务，不发送它返回的内容，也不允许任务的 Context 主动发送 |

目标群的配置方法见 [调度字段](03-plugin-development.md#调度字段)。

给几个群发通知时，Bot 可能在发到一半时重启。使用 `durable_fanout.py` 的插件会逐个记下已经确认的目标，恢复后继续处理其余目标。它是供插件使用的进度工具，不会自动为每个广播任务保存进度。

插件停止或重载时，旧代可能还有任务正在执行。Core 先让旧代停止接受调用，完成收尾后再撤下或更新它的排程。这段时间里旧排程即使到了时间，也会被执行闸门拒绝。

---

## 插件内嵌服务

有些插件不只提供命令，还带网页、数据库或后台任务。这类插件可以在 `init()` 中启动内部服务，在 `shutdown()` 中关闭。Pendo 就用这种方式同时提供 FastAPI、SQLite、前端资源、提醒调度和聊天命令。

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
| `xiaoqing_companion` | 每个人、每个群一本账：开关、还没说的素材、在途的认领、说过的素材和结局统计 | `companion.offer`、`companion.retract`（开放）、`companion.material`、`companion.context`、`companion.claim`、`companion.report_outcome`、`companion.enabled_scopes`、`companion.ledger`、`companion.switch` | 私聊主动联系没有人，群聊主动开口照常、只是没有递来的素材 |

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
- `/agent approve`、`/agent reject` 和 Pendo Web 上的按钮都不经过模型。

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

Core 每 30 分钟检查一次，夜间或积压达到阈值时整理。聊天从内存读取记忆，不调用模型；agent 在新的办事会话开始时读取。`/companion status` 和 Pendo Web 通过 `memory.page` 查看当前范围的页面。

- 记忆有三个范围：`global` 是小青自己的事，`g<群号>` 是一个群的事，`u<QQ号>` 是一个人的事。私聊的事不进群，一个群的事不进另一个群。一个人在群里说过的自己的事，可以带进和他本人的私聊。谁能看到什么，统一由记忆插件判断。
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

来源插件可以提交素材，原条目变了也可以撤回。聊天插件先查看哪些账本开着，再为每个会话挑选素材。在私聊中起草主动消息或回复前，还会读取当前状态。交给发送层之前先认领素材，最后再根据发送结果和对方的反应更新账本。

**素材可以用在哪里**

- 账本和记忆使用相同的个人、群范围：`u<QQ号>` 或 `g<群号>`。个人账本只用于和他的私聊，群账本只用于这个群。素材不会用到其他范围。
- 私聊主动联系只面向账本已经打开的人。群账本关闭时，群聊仍会按没有这个插件时的规则主动开口，只是不使用账本素材。
- 素材来自工具，只能用于这次起草和发送前自检，不写进记忆。

**说过以后怎样更新**

- 聊天把实际使用的素材记下来，投递确认后告诉账本。
- 从说出算起，三小时过完后，聊天把这期间别人说的话交给 `checker`，逐件判断对方接着聊了、推开了还是没有关系。聊天会报告接着聊和推开的情况，账本据此调整（来源插件, 种类）组合和标签的排序。对方明确说了自己的喜好时，还会写进统一记忆的 `person.pref`。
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
| `companion.ledger`、`companion.switch` | `pendo` |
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
> 重置会删除当前范围的记忆和相关数据，也会清理备份。私聊中，每个人只能重置自己的数据。群里需要群主、群管理员或 Bot 管理员发送 `/xc 重置 确认`。权限与执行 `/xc 重置` 时相同。

范围写法与记忆、账本一致：私聊是 `u<QQ号>`，群是 `g<群号>`。

以下插件声明了 `forget`，重置时会删除对应的数据：

| 插件 | 会清理什么 |
|---|---|
| `xiaoqing_chat` | 会话状态和节律，以及停用功能的旧文件中属于这个会话的内容 |
| `xiaoqing_memory` | 这个范围的记忆 |
| `xiaoqing_companion` | 这本账 |
| `arxiv_filter` | 论文反馈 |
| `ads_paper` | 作者身份和研究兴趣 |
| `xiaoqing_agent` | 这个会话的任务记录、执行记录、办事会话和工作目录；私聊还包括这个人的待批准项和免问清单 |
| `codex` | agent 在这个会话用的 Codex 会话 |
| `xiaoqing_life` | 从这个会话发起的 `/life watch` 任务和进度记录 |
| `example_source`（默认不加载） | 带给这个人的话 |

备份也要一起清理。只存一个范围的文件，连同 `.bak` 一起删除；多个范围共用的文件，用 `write_with_backup()` 重写，让文件和备份都不再包含被清理的数据。Core 自己的任务列表和 `forget_pending.json` 也这样处理。插件开发规则见 [`forget()`](03-plugin-development.md#forget)。

Core 会检查插件目录中所有声明了 `forget` 的 `plugin.json`，不只检查已加载的插件：

- **插件没有加载**：可能是关着、加载失败、缺少依赖或正在重载，这时不会调用 `forget`。如果数据目录里存过内容，就记下来，等插件加载后再清理；目录不存在或为空，就没有需要清理的数据。
- **插件已加载，但清理失败**：出错、超时或正在关闭都算失败。Core 会记下来，每 5 分钟重试一次，直到成功。Bot 启动或时区改变时，也会马上重试。
- **插件目录已从磁盘删除**：已记下的清理项仍会保留，等插件装回并加载后再处理。

### 看她记着的：/companion status 与 Pendo Web

一个人或一个群可以查看小青记着的相关内容。每次查看时，系统直接向保存数据的插件查询，不另存副本：

```mermaid
flowchart LR
    ST["/companion status"] --> M1["memory.page"]
    ST --> AX["arxiv.feedback"]
    ST --> RH["chat.rhythm"]
    ST -->|"私聊另查"| AO1["agent.overview"]
    ST -->|"私聊另查"| PD["pendo.day_summary"]
    BR["浏览器"] --> PW["Pendo Web\n(pendo)"]
    PW -->|"web_person.run"| WP["个人面板操作"]
    WP --> AO2["agent.overview\ndecide_approval\ncancel_schedule"]
    WP --> CL["companion.ledger\ncompanion.switch"]
    WP --> M2["memory.page"]
```

- 保存数据的插件根据 Core 创建的主体判断查询范围，调用方不能要求查看其他范围。私聊只看本人的内容，群聊只看这个群的内容。
- Pendo Web 上的登录用户只从 Pendo 浏览器会话确定。一次性登录码会私聊发给他，所有修改请求还要检查 CSRF 令牌，防止其他网站冒用他的登录状态提交修改。
- 每次网页请求，Core 都会创建他在私聊中的当面主体。权限与他此刻亲自私聊小青时相同，所以他在网页上能做的事，就是他能在私聊里做的事。网页可以同意或拒绝待批准项；同意后，按保存的内容原样执行一次，但不能设置以后免问。

---

## 启动与关闭顺序

### 启动

`main.py` 启动后，XiaoQing 按下面的顺序准备服务：

1. 先开启控制台日志，再读取并检查配置快照。`config.json` 缺失或无效时，进程以退出码 1 结束。
2. 按配置设置日志输出，并准备 HTTP、指标和会话服务。
3. 加载插件，创建 Context，并启用服务和命令目录。
4. 启动调度器，登记插件定时任务。
5. 先准备 HTTP 发送，再启动主动 WebSocket 和 Inbound。
6. 启动配置 watcher。如果启用了插件 watcher，也会在这时启动。

启动中途失败时，Core 会清理已经创建的资源。如果清理没有完成，也会记录错误。

### 关闭

关闭时，Core 会先停止可能继续产生任务的部分，再关闭它们使用的资源：

1. 停止还在进行的配置更新、插件重载、文件 watcher 和会话清理任务。
2. 关闭 Inbound 与主动 WebSocket，不再接收新事件，同时按时限处理或取消已经收到的事件。
3. 停止定时任务，避免插件卸载时再次触发。
4. 按插件名依次卸载插件：等它们的调用结束，再执行 `shutdown()`，由插件保存自己的状态并关闭资源。最后关闭插件共用的同步任务线程池。这一步总时限默认 5 秒，由全局 `drain_timeout_seconds` 控制。
5. 关闭共用的 HTTP 连接。

如果前一步没有完成，Core 会保留后续步骤仍需使用的资源，避免正在收尾的任务因为资源提前关闭而失败。日志会记录 `shutdown.incomplete`。正常关闭的最后一条日志是 `shutdown.done`。

`XiaoQingApp.shutdown_errors` 是最近一次关闭的错误快照，只能读取，不能修改。进程入口等待 `XiaoQingApp.stop()` 结束，再检查它。仍有错误时，进程以失败状态退出。验收关闭过程时，还要检查退出状态、关闭完成日志和端口是否释放。

---

## 数据所有权

备份、同步或恢复前，先用这张表确认每类数据由谁管理、放在哪里：

| 数据 | 所有者 | 默认位置 |
|---|---|---|
| 公开运行配置 | ConfigManager | `config/config.json` |
| 敏感配置 | ConfigManager | `config/secrets.json` |
| 插件源码 | PluginManager | `plugins/<name>/` |
| 插件运行数据 | 对应插件 | `data/<name>/` |
| 多轮会话 | SessionManager | 进程内状态 |
| 运行日志 | 日志系统 | `logs/` |
| UAT 报告 | UAT Runner | `test_reports/` |

这些数据分开存放，所以同步代码时可以保留生产数据，也可以分别备份和恢复。多轮会话只在内存里，进程重启后不会保留。`data_root` 会改变插件数据的位置，相对路径从运行目录算起。使用 `--root` 或 wheel 前，先看 [安装 wheel 后启动](01-getting-started.md#安装-wheel-后启动) 里的提醒。

---

## 下一步

- 逐模块职责：[Core 模块](04-core-modules.md)
- 事件阶段：[消息处理流程](08-message-flow.md)
- 插件契约：[插件开发指南](03-plugin-development.md)
