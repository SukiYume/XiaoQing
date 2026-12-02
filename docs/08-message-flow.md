# 08 - 消息处理流程

中文 | [English](en/08-message-flow.md)

你在 QQ 私聊里发送 `/echo 你好`，小青回复 `你好`。这条消息会经过网络接收、身份核对、命令匹配、插件执行和发送回复。本章按这个顺序讲，也会说明群聊、多轮会话和普通闲聊有什么不同。

> [!TIP]
> 阅读本章前，可以先浏览 [项目概览](00-overview.md) 了解 OneBot、Core 与插件的基本分工；读完想定位具体源码文件，再看 [Core 模块](04-core-modules.md)。

每条消息都有自己的 request ID。出现漏回或重复回复时，可以用它在日志里找到每一步，再看处理停在哪里。下面是标准 HTTP 上报的 `/echo 你好` 在 INFO 级别留下的主要日志，省略了时间和级别：

```text
[3f9a1c2e] core.dispatcher: message.received user_id=123456789 text_length=8 command_prefix=true url_only=false
[3f9a1c2e] core.dispatcher: observe.skipped category=command:echo
[3f9a1c2e] core.dispatcher: command.matched plugin=echo command_name=echo args_length=2
[3f9a1c2e] plugins.echo.main: echo.accepted length=2
[3f9a1c2e] core.dispatcher: command.done
[3f9a1c2e] core.app_delivery: send.start action=send_private_msg user_id=123456789 message_length=2
[3f9a1c2e] core.onebot: send.done transport=HTTP action=send_private_msg target_id=123456789 message_length=2
```

同一个 `[3f9a1c2e]` 说明这些日志属于同一条消息。它们依次表示：收到消息、不把命令内容交给聊天观察、找到命令、插件处理、插件完成、开始发送回复、OneBot 确认发送成功。

---

## 流程总览

```mermaid
flowchart TD
    A["OneBot Event"] --> B["网络接入与鉴权"]
    B --> C["事件模型校验"]
    C --> D["MessageContext"]
    D --> E["Dispatcher A-G 流程"]
    E --> F["插件执行 gate"]
    F --> G["插件返回值标准化"]
    G --> H["OneBot Action"]
    H --> I["HTTP / WebSocket 投递"]
    I --> J["发送回执与指标"]
```

---

## 1. 网络接入

消息可以由 OneBot 主动推送给 XiaoQing，也可以由 XiaoQing 连到 OneBot 接收。`/echo 你好` 从哪个入口进来都可以，之后会进入相同的应用处理流程。

### 被动 Inbound

- `POST /event` 接收 HTTP 事件。
- `WebSocket /ws` 接收 WebSocket 事件并发送 Action。
- 两个入口共享 `inbound_token`、接纳队列和会话排序。也就是说，它们使用同一个 token，共用排队名额，也按同一规则保证同一会话的消息依次处理。

标准 HTTP 事件进入处理队列前，依次检查以下内容：

1. Listener 代际状态检查，也就是确认这个监听器已开始接收事件
2. Bearer token 校验
3. 请求体的媒体类型与大小
4. JSON 解析
5. OneBot 事件模型校验
6. 当前 token revision 复验，确认处理期间 token 没有换

没有通过检查，或者排队名额已满时，HTTP 上报会直接收到结果：

| 情况 | HTTP 状态 |
|---|---|
| 监听器还没准备好，或者正在关闭 | 503 |
| token 缺失、错误或已经失效 | 401 |
| `Content-Type` 不是 JSON | 415 |
| 请求体超过默认的 1 MiB | 413 |
| JSON 或事件内容无效 | 400 |
| 等待队列已满 | 503，正文是 `{"error": "Inbound event queue overloaded"}` |

WebSocket 在建立连接时检查 token，然后逐条检查收到的消息。无法解析的 JSON 会被忽略；事件内容无效时返回错误，不会断开连接。队列满时，返回与 HTTP 相同的错误内容。token 改变后，使用旧 token 的连接会关闭。

排队后的事件在真正开始处理前，还会再核对 token。已经失效的旧事件不会交给插件。

### 主动 WebSocket

`OneBotWsClient` 连接 `onebot_ws_uri`，读取事件 JSON，再交给相同的应用处理流程。连接任务负责断线后重连、配置变化时切换，以及关闭时收尾。它每次重试会逐渐延长等待时间，并加一点随机变化。等待规则见 [主动 WebSocket Client](02-architecture.md#主动-websocket-client)。

---

## 2. 事件标准化

不同 OneBot 实现提供的消息格式可能不完全一样。`OneBotEvent` 检查常用字段，并把它们整理成同一种格式。下面是群里收到 `/help` 时的事件：

```json
{
  "post_type": "message",
  "message_type": "group",
  "user_id": 123456789,
  "group_id": 987654321,
  "message_id": 456,
  "message": [
    {"type": "text", "data": {"text": "/help"}}
  ],
  "sender": {
    "user_id": 123456789,
    "role": "member"
  }
}
```

`message` 可以是字符串，也可以是消息段列表。两种格式都会转换为标准消息段。`core.message` 从中读取文字、引用、@、图片、face、mface 和其他媒体信息。

---

## 3. MessageContext

Dispatcher 把后续判断需要的信息放进 `MessageContext`。其中既有原始事件，也有去掉名字和命令前缀后的文字：

| 字段 | 说明 |
|---|---|
| `request_id` | 请求追踪 ID |
| `event` | 校验后的 OneBot 事件 |
| `text` | 消息段提取的文本 |
| `clean_text` | Bot 名称与命令前缀处理后的文本 |
| `user_id` | 当前用户 |
| `group_id` | 当前群，私聊为空 |
| `is_private` | 私聊标记 |
| `has_bot_name` | 文本任意位置包含 Bot 名称 |
| `has_command_prefix` | 原消息以命令前缀开头 |
| `has_prefix` | 原消息以命令前缀开头、包含 Bot 名称或 @Bot |
| `is_only_bot_name` | 只叫 Bot 名称，或只 @Bot 且没带图 |
| `is_at_me` | @Bot 标记 |
| `is_url_only` | `clean_text` 是单个 HTTP/HTTPS URL |
| `is_empty` | 没有文本、媒体和 @，只允许活动 Session 接收 |
| `cached_session` | Step A 取得的活动 Session 副本，只用来选择处理路径 |

`MessageContext` 不保存管理员能力。调用插件时，Core 再根据当前事件创建用户身份、群角色和管理员状态（principal）。

Bot 名称和命令前缀按配置顺序处理。例如，你发送“小青 /help pendo”：

```text
输入：小青 /help pendo
Bot 名称处理：/help pendo
命令前缀处理：help pendo
路由输入：help pendo
```

XiaoQing 先去掉开头的名字，再去掉命令前缀，最后用 `help pendo` 查找命令。

---

## 4. 处理门控

Step A 决定消息能不能进入后面的处理流程。只要满足以下任一条件，就会继续：

- 消息来自私聊。
- 消息以命令前缀开头。
- 消息中包含 Bot 名称。
- 消息 @Bot。
- 当前用户在这个聊天里有活动 Session。
- 配置把 `require_bot_name_in_group` 设为 `false`，允许处理没有叫小青的群聊普通消息。

只叫 Bot 名称时，不检查活动 Session，直接按 Bot 名称处理。没有文本、媒体和 @ 的空消息只有活动 Session 能接收。

没有通过以上条件的群聊消息，再按类型处理：

- **普通文字**：`smalltalk_provider` 是 `xiaoqing_chat` 时，直接到 G，由聊天插件决定要不要回复。其他 Provider 最多观察这条消息，不会处理回复。
- **单独的 URL**：不观察，也不解析。

群聊静音不在这一步判断。静音期间，B 跳过 URL 解析，G 跳过闲聊；命令、只叫 Bot 名称和活动 Session 照常处理。

聊天插件也需要了解群里正在聊什么，才能判断何时参与。完成 A 的检查后、进入 B 之前，Dispatcher 会把允许观察的消息交给 Smalltalk Provider 的 `observe_message()`。这包括没有叫到 Bot 的群聊普通消息；URL、已匹配的命令、带命令前缀的文本和活动 Session 的输入不会交给它。

---

## 5. Dispatcher A–G 流程

通过 A 后，Dispatcher 从 B 开始按顺序检查，直到找到合适的处理方式。`/echo 你好` 没有进入 B、C、D，最后在 E 找到 `echo` 命令。没有通过 A 但允许直接闲聊的群消息会跳到 G。

### A. 处理门控

这里创建消息上下文，并决定要不要继续处理。具体条件和聊天插件什么时候观察消息，见 [处理门控](#4-处理门控)。

### B. URL 解析

`clean_text` 是单个 HTTP/HTTPS URL 时，Dispatcher 调用 URL Provider，也就是 `url_parser` 插件。调用前先检查地址，拒绝访问不安全的目标。插件读取链接内容时也要使用安全网络接口，不能只靠开始时的检查。URL 在这一步处理，所以即使用户有活动 Session，也不会把 URL 交给它。

### C. Bot 名称回应

用户消息只包含 Bot 名称（或只 @Bot 且没带图）时，Dispatcher 调用 Smalltalk Provider 的 `call_bot_name_only()`，见 [`call_bot_name_only()`](03-plugin-development.md#call_bot_name_only)。这个回应也先于活动 Session。

Provider 无法使用或出错时，Dispatcher 使用备用方式：

1. 如果当前 Provider 既不是 `smalltalk`，也不是 `xiaoqing_chat`，就先尝试 `smalltalk`。
2. 仍无法回复时，使用 Core 的预设短语。

### D. 活跃会话

如果这个人正在当前聊天中与插件连续问答，Dispatcher 就把消息交给会话所属插件：

```python
await plugin.handle_session(text, event, context, session)
```

同一会话的消息依次处理。插件直接修改传入的 `session`，`handle_session()` 正常返回后，Core 会一起保存这些修改。需要结束会话时，调用 `end_session()`。返回 `None` 时，Dispatcher 会继续尝试匹配命令。

> [!WARNING]
> 不要在 `handle_session()` 里调用 `context.update_session()`。Core 已经开始修改这个会话，再次更新会抛出 `RuntimeError`。

调用前，Dispatcher 会按 [权限模型](07-advanced.md#权限模型) 重新检查。对于提供命令的插件，这个人此刻还必须能使用会话所属插件的至少一条顶层命令。权限被撤销或当前场景不再允许时，会话关闭，用户会收到说明。

用户发送 `退出`、`取消`、`exit`、`quit` 或 `q` 时，Core 先调用插件的 [`close_session()`](03-plugin-development.md#close_session) 清理资源，再结束会话。这条消息不会到达 `handle_session()`。

### E. 命令

Router 从命令目录查找顶层触发词，再逐级查找子命令。例如：

```mermaid
flowchart TD
    A["/pendo todo add 写周报"] --> B["plugin: pendo"]
    B --> C["root: pendo"]
    C --> D["child: todo"]
    D --> E["leaf: add"]
    E --> F["arguments: 写周报"]
```

调用插件前完成以下步骤：

1. 匹配命令与别名。
2. 把父命令的权限和场景限制用于子命令。子命令可以更严格，不能更宽松。
3. 用 `command_access` 检查权限和场景：先检查 `bot_admin` / `group_admin` 权限，再检查现在是私聊还是群聊。全项目只有这一处权限判断。
4. 使用当前匹配到的那一代插件处理函数，以及同一代的执行闸门。这样，重载期间不会把旧处理函数交给新一代的执行闸门。
5. 让这一代插件的执行 gate 决定现在能否运行。

解析结果通过 `context.command_invocation` 传给插件。

agent 执行任务时也会调用命令，入口是 `Dispatcher.run_command_text`。它以发起人的身份运行，只执行命令这一步，并使用与本人直接发送时相同的权限与场景检查：

- 每次调用使用单独的一次性会话空间，不影响这个人原有的会话。命令新开的会话会先交给插件的 `close_session()` 收尾，再丢弃。
- 每次调用有独立的操作标识。请求 ID 为 `原请求ID.command.<操作标识>`。
- 命令返回的 `DeliverySegments` 和回执会原样交给 agent。

### F. 命令兜底

如果消息以命令前缀开头，前缀后的第一个字符是字母，但没有匹配到命令，Dispatcher 会告诉你怎样查看可用命令。例如，默认前缀下发送 `/nosuch`，会收到：

```text
❓ 未知命令: /nosuch
💡 输入 /help 查看可用命令
```

### G. Smalltalk Provider

没有进入前面步骤的普通聊天，会交给配置的 `smalltalk_provider`。如果是 `xiaoqing_chat`，它会自己判断要不要参与（attention），检查回复频率，计划怎样回复，生成文字，再用 reply checker 检查回复。

有人明确召唤小青时，聊天和办事的判断会同时进行：

1. `xiaoqing_chat` 通过 `agent.handle_turn` 询问 `xiaoqing_agent`：这一轮要不要动手做事？能用哪些工具由发起人的权限决定。
2. 等待判断时，聊天插件仍照常生成回复。
3. 判断为闲聊就使用聊天回复；agent 接手后，就放弃已经生成的聊天回复。agent 没有开启、判断为闲聊或调用失败时，都继续原来的聊天流程。

生成回复前，聊天插件还会读取两类内容。任何一项没有取到，都按没有处理：

- 通过 `memory.recall` 从 `xiaoqing_memory` 读取这一轮需要的记忆：说话人的页面、群页、相关旧事、小青自己的近况和往事，以及适合现在问起的到期话题。这项读取只访问内存。
- 通过 `life.turn_context` 从 `xiaoqing_life` 读取和当前话题相关的网上经历、用语与表达。这项读取有时间限制。

回复确认发出、聊天记录保存到磁盘后，消息会通过 `memory.record` 写进统一记忆。

`smalltalk` 和 `xiaoqing_chat` 无法使用或出错时，这一轮普通聊天不回复。其他 Provider 失败时，先尝试 `smalltalk`，仍然失败才不回复。

---

## 6. Router

Router 把已通过检查的 Manifest 整理成命令目录。目录里的每条命令或子命令都包含：

- 稳定 code
- 规范名与别名
- 用法与帮助
- 权限
- 场景
- 正确样例与错误样例
- 直接子节点，也就是下一级子命令

启动和插件重载时，Router 检查不同命令是否在同一优先级使用了相同的顶层触发词。有冲突的新命令不会启用，错误会写入日志。

每个插件的命令目录启用后不能直接修改。`/help`、JSON 导出、权限检查和插件调用都使用同一份数据，所以看到的帮助和实际权限来自相同的声明。

---

## 7. Session 路径

Session 用来记住一段多轮对话进行到哪一步。同一个人在私聊和不同群里的 Session 分开保存，会话键是：

```text
私聊：(user_id, None)
群聊：(user_id, group_id)
```

插件从创建会话到结束会话的顺序如下：

```mermaid
flowchart TD
    A["create_session()"] --> B["SessionManager\n保存初始值"]
    B --> C["后续事件命中 Step D"]
    C --> D["handle_session()\n直接修改 session"]
    D --> E["正常返回后一起保存"]
    E --> F["end_session()\n或空闲超时结束"]
```

在 `handle()` 或后台任务里，可以用 `get_session()` 读取会话。它返回单独的副本，只修改这个副本不会保存任何内容。需要修改时，使用 `update_session(callback)`，同一会话的修改会依次进行。

无论修改发生在 `handle_session()` 还是 `update_session(callback)` 中，正常结束后都会一次保存；中途出错或取消时，不保存改到一半的内容。

每个 Session 只属于一个插件。Dispatcher 根据插件名选择 `handle_session()`，再用用户与会话键把不同用户的数据分开。

---

## 8. 插件执行

命令、Session、闲聊、URL、定时任务和插件声明的服务都通过插件的执行 gate。它确认这一代插件仍可使用，再检查排队、并发和时间限制：

```mermaid
flowchart TD
    A["插件代授权"] --> B["admission queue"]
    B --> C["concurrency gate"]
    C --> D["timeout / circuit"]
    D --> E["handler"]
    E --> F["result normalization"]
    F --> G["generation release"]
```

图里的 admission queue 是等待运行的调用，concurrency gate 控制同时运行多少个，timeout / circuit policy 检查总时限和是否需要暂停插件。处理结束后，gate 释放占用的名额。若有调用在排队，就让下一个开始运行。

`parallel` 插件按配置的数量同时处理，`sequential` 插件每次只处理一个。同步函数通过 `run_sync()` 在共用的工作线程中执行，并受单独的并发和排队限制。具体默认值和超时后的处理，见 [执行治理](02-architecture.md#执行治理)。

插件无法处理命令时，Core 会在回复里说明原因，并附上这一轮的 request ID：

| 情况 | 命令回复 |
|---|---|
| 等待队列已满 | `⚠️ 插件繁忙，请稍后重试（request_id：…）` |
| 排队和执行超过总时限 | `⚠️ 插件执行超时，请稍后重试（request_id：…）` |
| 连续失败后正在冷却，或超时的工作仍未结束 | `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |
| 插件正在重载或已卸载，或者这一代已经停用 | `⚠️ 插件正在重载或已卸载，请稍后重试（request_id：…）` |

活动 Session 遇到这些情况时，提示中的“插件”会写成“会话插件”。URL 解析遇到这些情况时不发送提示，会在日志里记录原因。普通聊天按 G 中的备用规则处理，也不会发送上面的执行状态提示。

插件遇到没有处理的普通异常时，命令会返回带 request ID 的错误信息，日志里可以找到同一 ID 的 `public_error`。Session 会返回错误信息，并尝试结束当前会话。

---

## 9. 返回值标准化

插件处理完成后，把回复交回 Core。支持以下返回值：

- 字符串
- OneBot 消息段列表
- 带发送回执的消息段 `DeliverySegments`
- 空结果

Core 把字符串转换为文本段，再把消息段转换为发给当前用户或群的 Action。空结果不会发送消息。文字超过 3000 字时会拆成几条，两条之间等待 0.3 秒。图片、语音等消息段会按原顺序保留在相邻的消息里。

插件不能直接返回 OneBot Action 列表。需要主动发送 Action 时，请调用 `context.send_action()`。图片、文件和语音的来源与大小由插件检查，Core 只检查消息段的结构。

---

## 10. 出站投递

现在，`你好` 已变成一个 `send_private_msg` Action。发送方式与消息从哪里来有关：

- **标准 HTTP 上报和主动 WebSocket 事件**：Core 通过统一发送层发出回复。
- **Inbound WebSocket 事件**：回复直接发回收到事件的那条连接。
- **动作列表响应**：发送了 `X-XiaoQing-Response-Mode: actions` 的 HTTP 客户端收到动作列表，再由客户端执行。

统一发送层按以下顺序尝试：

1. 使用已连接、可信的主动 WebSocket。
2. 使用已连接的 Inbound WebSocket。连接不止一条时，会发给所有连接，任意一条写入成功就算已发送。
3. 使用可信的 HTTP Action。

前一种方式明确没有发送成功时，才会尝试下一种。如果结果未知，就停止尝试，避免重复发送。

### HTTP Action

`OneBotHttpSender` 向 `onebot_http_base` 发送 OneBot Action。`onebot_token` 不为空时，会用它进行 Bearer 鉴权。

标准 HTTP 事件也通过这个统一发送层实际投递。所有回复都确认成功后，事件响应才是 `{}`。发送失败或结果未知时，返回 500。

开发客户端设置 `X-XiaoQing-Response-Mode: actions` 后，会收到动作列表并负责执行。HTTP 上报使用的 Bearer 凭据和 OneBot action API 使用的凭据分别配置。

### WebSocket Action

主动 WebSocket 和 Inbound WebSocket 都能发送 Action，但判断成功的方式不同。主动 WebSocket 会等待 OneBot 返回带相同 `echo` 编号的结果。Inbound WebSocket 把数据成功写入连接后，就算已经发送。

发给所有 Inbound WebSocket 连接时，`inbound_ws_max_workers` 限制同时写入的连接数。每条连接最多等待 `inbound_ws_broadcast_timeout_seconds` 秒；超时或失败的连接会断开。所有连接都没有写入成功，并且其中有连接超时时，结果记为未知，也不会改用 HTTP 重发。

> [!NOTE]
> 日志里的 `send.start` 只说明 Core 准备发送。主动 WebSocket 和 HTTP Action 收到 OneBot 的成功结果时记录 `send.done`，被拒绝时记录 `send.rejected`。Inbound WebSocket 的确认只说明数据已写入连接；动作列表模式的确认只说明响应已写给客户端。QQ 是否实际发出，还要由另一端执行 Action。

### 出站观察

其他插件也可能以小青的名义发通知。聊天插件需要看到这些消息，后面才能理解有人对它们的回复。

插件通过 `context.send_action()` 主动发送，或由定时任务发送的私聊、群聊 Action 由统一发送层确认成功后，Core 会调用 `core.observe_outgoing_action` 服务的提供者（当前为 `xiaoqing_chat`）。插件通过返回值发送的当轮回复不会再调用这个服务。

`xiaoqing_chat` 自己的回复已在回执提交时记下，所以这里会跳过。设置了 `SENSITIVE_ACTION_KEY` 的 Action 也不通知观察者，例如 Pendo 登录码；这个标记会在交给网络前移除。

### 回执

假设插件发出一条提醒，需要等真正发出后再标记完成。它可以把更新状态的回调放进 `DeliveryReceipt`，Core 再把真实发送结果交给这个回执：

| 发送结果 | 执行哪个回调 | 适合做什么 |
|---|---|---|
| 全部确认成功 | 提交 | 保存提醒、任务或通知的完成状态 |
| 有任何一条明确发送失败 | 回滚 | 撤销预留的状态 |
| 不知道有没有发送 | 未知 | 记录结果未知，避免贸然重发 |

这种等发送确认后再提交状态的做法叫 commit-after-ack。一份回执跟踪一条逻辑回复所需的全部物理 Action。长消息拆成几条时，Core 会在每条确认发出后先登记消息 ID，再记录结果。全部确认后，提交回调可以从 `message_ids` 读取整条回复的全部 ID。`xiaoqing_chat` 用这些 ID 对应小青说过的话和真实消息；群友引用其中任何一条，都能找到对应的回复。

事件处理期间，action sink 先暂存动作，并负责把回执留给实际发送。`send_with_receipt` 发现动作只是暂存时，不会提前确认。插件发送工具与网络发送使用同一份回执，不会把拆分消息的成功次数算两遍。

主动 WebSocket 刚连上时，会一边发送上线通知，一边继续接收消息。接收循环处理通知对应的 `echo` 回执。连接结束时，Core 一起取消还没完成的通知，并处理仍在等待响应的请求。

---

## 11. 并发与排序

你连续发送两条命令时，同一私聊或同一群里的两条消息会依次处理。其他用户或其他群的消息可以同时处理。

### Inbound 接纳

HTTP 与 WebSocket 入口使用同一个调度器：

- 同一私聊用户按接纳顺序串行，也就是依次处理。
- 同一群与用户组合按接纳顺序串行。
- 不同会话可以同时处理。
- `inbound_ws_max_workers` 的配置范围为 `1..128`，限制正在处理的消息数。
- `ws_queue_size` 的配置范围为 `1..10000`，限制等待的消息数（backlog）。
- 总接纳容量为 worker 与 backlog 之和，也就是正在处理和等待的总上限，由 HTTP 与 WebSocket 共用。

两个入口把消息事件放进队列时，会登记到 `InboundBacklog`。事件开始处理时，就移除这项登记。登记按“会话 + 发送者”分开，只用来提供信息，不影响排队顺序。超过 60 秒的登记不再显示为等待中的消息。声明了 `inbound_backlog` capability 的插件，处理一条消息时，可以查看同一个人后面还排着哪些消息。

### 主动 WebSocket 队列

主动 WebSocket 也按用户和群分别排队。每个队列最多保存 `ws_queue_size` 条消息，所有队列合计最多同时处理 100 条。这里的 `ws_queue_size` 不与 Inbound 共用排队名额。某个队列满时，会丢弃其中最早的事件，再放入新事件，并记录 `ws.queue.full`。

### 重复消息

同一条消息可能从多个入口收到。同一个机器人账号、聊天、发送者和消息 ID 都相同时，5 分钟内只处理第一份，后面的记录为 `inbound.drop.duplicate`。Core 最多记住 10000 条，超过后先移除最早的记录，所以消息很多时，去重时间可能短于 5 分钟。

### Dispatcher

`max_concurrency` 限制 Dispatcher 最多同时处理多少条消息，默认 5 条。名额用完后，其他已接收的消息等待，不会立刻丢弃。

### 插件

`plugin_execution` 还会分别限制每个插件的入口队列、同时运行数、总时间、熔断冷却和同步任务。完整说明见 [执行治理](02-architecture.md#执行治理)。

### 配置切换

监听器、token、管理员状态与插件 Context 都按 revision 更新。排队的消息开始处理前，还会再次检查当前授权状态，已经失效的旧消息不会运行。

---

## 12. 静音语义

在群里，你可以用 `/闭嘴` 暂停普通回复，没有指定时长时默认 10 分钟；用 `/说话` 立即恢复。权限和支持的时长写法可以用 `/help 闭嘴` 查看。

静音会停止这个群的普通聊天和 URL 自动解析。即使 @小青，普通聊天也会受影响。管理员命令、有权限使用的业务命令、只叫 Bot 名称和活动 Session 仍按自己的规则处理。静音只保存在内存里，进程重启后会清除。

插件可以调用 `context.get_mute_remaining(group_id)` 查看还剩多少分钟。

---

## 13. 观测与排障

先找到有问题的消息，再复制 `logs/xiaoqing.log` 中第二个方括号里的 request ID，例如 `[3f9a1c2e]`。搜索这个 ID，就能找到从接收、插件处理到回执结算的日志。

request ID 从哪里来，取决于消息入口：

- **主动 WebSocket**：客户端收到事件时创建。
- **HTTP Inbound**：每个 `POST /event` 请求创建一个。
- **WebSocket Inbound**：每个收到的事件帧创建一个。

排查时，要注意几种特殊情况：

- `ws.handler.failed` / `ws.handler.fatal` 表示主动 WebSocket 事件处理失败。`ws.queue.full` 使用被丢弃的最旧事件的 ID，不使用后来放进队列的新事件的 ID。
- 入站事件可能在取消后才返回、被丢弃或遇上停机，结果因此没能发出。这时，回执的回滚记在原事件的 ID 下。
- 主动 WebSocket 的 drainer 会依次处理某个发送者的多个事件，入站 worker 也会处理不同事件。它们自己没有固定 ID，每个事件仍使用自己的 ID。
- 代为执行的命令在发起那一轮的 ID 后加 `.command.<操作 ID>`。每次定时任务运行另有一个 ID，不属于任何请求的行是 `-`。

两个入口会分别记录收到的事件或请求：

- 主动 WebSocket 收到的每个事件记一条 DEBUG 级的 `ws.event.received`（`core.onebot`），Action 的响应帧不记。
- 入站 HTTP 监听器每个请求记一条 `inbound.http.access`（`core.server`）。它包含 `method`（标准方法，其他写 `OTHER`）、`status`、`route`（命中的路由模板，没有命中时省略）和 `elapsed_s`。状态码小于 400 记为 DEBUG，400 及以上记为 WARNING。`POST /event` 使用当前事件的 request ID，其他路由使用 `-`。请求路径、查询串、请求头、User-Agent 和对端地址不记录，aiohttp 自带的访问日志也不写。

需要查看 DEBUG 级接收日志时，在 `logging.levels` 中加入 `{"core.onebot": "DEBUG", "core.server": "DEBUG"}`，再重启进程。然后按以下顺序检查：

1. Inbound 或主动 WebSocket 是否收到消息
2. token 与事件模型是否通过检查
3. MessageContext 是否满足继续处理的条件
4. Dispatcher 走到了哪一步
5. Router 找到的命令 code 与权限结果
6. 插件代、排队情况与 handler 是否正常
7. OneBot Action 与发送回执是否得到预期结果

要查看运行情况，管理员可以发送 `/metrics`，也可以用 Inbound token 请求 `GET /metrics`。结果包含已记录的插件命令调用次数、耗时、慢调用、错误、取消次数和成功率，还有运行时间和平均耗时最长的 5 个插件。它不统计收到的消息总数或队列长度。

---

## 关键代码位置

已经知道哪一步有问题时，从对应的文件开始看：

| 阶段 | 文件 |
|---|---|
| Inbound HTTP/WS | `core/server.py` |
| 主动 WebSocket 与 HTTP Action | `core/onebot.py` |
| 事件与消息段模型 | `core/models.py`, `core/message.py` |
| MessageContext 与 A–G 流程 | `core/dispatcher.py` |
| 命令目录与解析 | `core/router.py` |
| 权限与场景判断 | `core/router.py` 的 `command_access` |
| agent 命令执行器 | `core/dispatcher.py` 的 `run_command_text` |
| Session | `core/session.py` |
| 排队消息登记 | `core/inbound_backlog.py` |
| 插件代与执行 | `core/plugin_generation.py`, `core/plugin_runtime.py`, `core/plugin_execution.py` |
| 出站回执 | `core/delivery.py`, `core/app_delivery.py` |
| 配置 revision | `core/config.py`, `core/app_config_apply.py` |
| 日志与 request ID 作用域 | `core/log.py` |

---

## 下一步

- 组件关系：[系统架构](02-architecture.md)
- 配置与网络边界：[配置详解](06-configuration.md)
- 插件入口：[插件开发指南](03-plugin-development.md)
