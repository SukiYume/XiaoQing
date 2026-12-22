# 08 - 消息处理流程

中文 | [English](en/08-message-flow.md)

本章跟着一条消息走一遍 Core：你在私聊里发送 `/echo 你好`，小青回复 `你好`。这条消息会经过网络接收、事件标准化、命令匹配、插件执行和发送回复。本章按这个顺序讲，也会说明群聊、多轮会话和普通闲聊有什么不同。账号、范围和回复目标的约定见[系统架构](02-architecture.md#账号范围与回复目标)。

> [!TIP]
> 阅读本章前，可以先浏览[项目概览](00-overview.md)了解 OneBot、Core 与插件的基本分工；读完想定位具体源码文件，再看 [Core 模块](04-core-modules.md)。

每条消息都有自己的 request ID。出现漏回或重复回复时，可以用它在日志里找到每一步，再看处理停在哪里。下面是标准 HTTP 上报的 `/echo 你好` 在 INFO 级别留下的主要日志，省略了时间、级别和部分字段：

```text
[3f9a1c2e] core.runtime.dispatcher: message.received channel_id=qq user_id=<redacted> text_length=8
[3f9a1c2e] core.runtime.dispatcher: command.matched plugin=echo command_name=echo args_length=2
[3f9a1c2e] core.app.delivery: send.start action=send_message channel=qq
[3f9a1c2e] core.channels.onebot.transport: send.done transport=HTTP action=send_private_msg target_id=<redacted> message_length=2
```

用同一个 request ID 可以串起四步记录：收到消息、匹配命令、发送 Action，以及 OneBot 确认。日志只记标识、长度和状态，用户号、群号、正文和凭据显示为 `<redacted>`。

---

## 流程总览

```mermaid
flowchart TD
    A["OneBot / Telegram / Generic"] --> B["协议适配与鉴权"]
    B --> C["CanonicalEvent + channel_id"]
    C --> D["ChannelManager\n接纳、排队、去重"]
    D --> E["MessageContext"]
    E --> F["Dispatcher A-G 流程"]
    F --> G["插件执行 gate"]
    G --> H["插件返回值标准化"]
    H --> I["CanonicalAction + channel_id"]
    I --> J["原通道适配器"]
    J --> K["发送与回执结算"]
```

---

## 1. 网络接入

Telegram 用轮询或 Webhook 接收更新。Generic 通过 HTTP 或 WebSocket 接收标准 JSON，协议见[系统架构的 Generic Bridge 协议](02-architecture.md#generic-bridge-协议)。OneBot 支持 HTTP 上报和 WebSocket 连接。下文用 OneBot 说明协议报文与标准事件的转换。

### 被动 Inbound

- `POST /event` 接收 HTTP 事件。
- `WebSocket /ws` 接收 WebSocket 事件并发送 Action。
- 两个入口共享 `inbound_token`、接纳队列和会话排序。也就是说，它们使用同一个 token，共用排队名额，也按同一规则保证同一个人在同一会话里的消息依次处理。

标准 HTTP 事件进入处理队列前，依次检查以下内容：

1. Bearer token 校验
2. 请求体的媒体类型
3. 请求体大小与 JSON 解析
4. OneBot 事件模型校验
5. 接纳：队列有空位，监听器没有在关闭

不是消息的上报（心跳、通知等）直接返回 `{}`。没有通过检查时，HTTP 上报会直接收到结果：

| 情况 | HTTP 状态 |
|---|---|
| token 缺失或不对 | 401，正文是 `{"status": "unauthorized"}` |
| `Content-Type` 不是 JSON | 415 |
| 请求体超过默认的 1 MiB | 413 |
| JSON 或事件内容无效 | 400 |
| 等待队列已满 | 503，正文是 `{"error": "Inbound event queue overloaded"}` |
| 监听器正在关闭 | 503，正文是 `{"status": "shutting_down"}` |
| 事件处理器出错 | 500，正文是 `{"error": "Event handler unavailable"}` |

WebSocket 握手时校验 token，不对返回 401。之后逐条处理文本帧：不是 JSON 的帧直接忽略，事件无效时回复 `{"error": "…"}`，队列满时回复 `{"error": "Inbound event queue overloaded"}`，监听器正在关闭时丢弃，不回复。

### 主动 WebSocket

`OneBotWsClient` 连接 `onebot_ws_uri`，将事件交给同一接纳入口，并在连接中断后重试。重连间隔和上线通知见[系统架构的 OneBot 主动 WebSocket Client](02-architecture.md#onebot-主动-websocket-client)。停机时客户端关闭连接。

---

## 2. 事件标准化

不同 OneBot 实现提供的消息格式可能不完全一样。OneBot 适配器检查常用字段，并把它们整理成同一种格式。下面是群里收到 `/help` 时的事件：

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

`message` 可以是字符串，也可以是消息段列表。两种格式都会转换为标准消息段：`at` 变成 `mention`，`record` 变成 `audio`，`face` 和 `mface` 变成 `sticker`，`reply` 的 `id` 变成 `message_id`。`core.sdk.message` 读取标准的文本、提及和图片、贴纸等媒体段。

---

## 3. MessageContext

Dispatcher 把后续判断需要的信息放进 `MessageContext`。其中既有原始事件，也有去掉名字和命令前缀后的文字。下表中带 `command.` 的字段属于 `MessageContext.command`：

| 字段 | 说明 |
|---|---|
| `request_id` | 请求追踪 ID |
| `event` | 标准化事件的插件视图 |
| `text` | 消息段提取的文本 |
| `command.clean_text` | Bot 名称与命令前缀处理后的文本 |
| `user_id` | 当前用户 |
| `group_id` | 当前群，私聊为空 |
| `is_private` | 私聊标记 |
| `command.has_command_prefix` | 原消息以命令前缀开头 |
| `command.has_prefix` | 原消息以命令前缀开头、包含 Bot 名称或 @Bot |
| `command.is_only_bot_name` | 只叫 Bot 名称，或只 @Bot，并且没带图片 |
| `command.is_at_me` | @Bot 标记 |
| `command.is_url_only` | `clean_text` 是单个 HTTP/HTTPS URL |
| `is_empty` | 没有文本、媒体和 @，只允许活动 Session 接收 |
| `cached_session` | Step A 取得的活动 Session 副本，只用来选择处理路径 |

`MessageContext` 不保存管理员能力。调用插件时，Core 再根据当前事件创建用户身份、群角色和管理员状态（principal）。

Bot 名称和命令前缀按配置顺序处理。名称只匹配消息开头，不区分大小写，后面可以跟空格或常见标点。例如，你发送“小青 /help pendo”：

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

只叫 Bot 名称（或只 @Bot）并且没带图片时，不检查活动 Session，直接按 Bot 名称处理。没有文本、媒体和 @ 的空消息只有活动 Session 能接收。

没有通过以上条件的群聊消息，再按类型处理：

- **普通文字**：当前闲聊插件声明 `ambient_chat` 时，消息进入 G，插件自行判断是否参与。缺少这个角色时，当前插件只观察消息。
- **单独的 URL**：不观察，也不解析。

群聊静音不在这一步判断。静音期间，B 跳过 URL 解析，G 跳过闲聊；命令、只叫 Bot 名称和活动 Session 照常处理。

聊天插件也需要了解群里正在聊什么，才能判断何时参与。Dispatcher 在决定要不要继续处理的同时，把允许观察的消息交给 Smalltalk Provider 的 `observe_message()`，包括没有叫到 Bot 的群聊普通消息、私聊文字和只叫名字的消息。单独的 URL、带命令前缀的文本、能匹配到命令的消息和有活动 Session 的输入不会交给它。

---

## 5. Dispatcher A–G 流程

通过 A 后，Dispatcher 从 B 开始按顺序检查，直到找到合适的处理方式。`/echo 你好` 没有进入 B、C、D，最后在 E 找到 `echo` 命令。没有通过 A 但允许直接闲聊的群消息会跳到 G。

### A. 处理门控

这里创建消息上下文，并决定要不要继续处理。具体条件和聊天插件什么时候观察消息，见[处理门控](#4-处理门控)。Bot 自己发出的消息在这里直接丢弃，避免循环触发。

### B. URL 解析

`clean_text` 是单个 HTTP/HTTPS URL 时，Dispatcher 调用声明 `url` 角色的插件。随包提供者为 `url_parser`。调用前先检查地址，拒绝访问不安全的目标，这时不回复。插件读取链接内容时也要使用安全网络接口，不能只靠开始时的检查。URL 在这一步处理，所以即使用户有活动 Session，也不会把 URL 交给它。

### C. Bot 名称回应

用户消息只包含 Bot 名称（或只 @Bot 且没带图）时，Dispatcher 调用 Smalltalk Provider 的 `call_bot_name_only()`，见 [`call_bot_name_only()`](03-plugin-development.md#call_bot_name_only)。这个回应也先于活动 Session。

名称回应在当前插件不可用或调用失败时，从 Core 的预设短语里随机选一句：`叫我干嘛`、`嗯？`、`在的~` 或 `有事吗？`。

### D. 活跃会话

如果这个人正在当前聊天中与插件连续问答，Dispatcher 就把消息交给会话所属插件：

```python
await plugin.handle_session(request, context)
```

同一会话的消息依次处理。插件直接修改 `request.session`，修改在 `handle_session()` 正常返回后一起保存，规则见 [Session 路径](#7-session-路径)。需要结束会话时，调用 `end_session()`。返回 `None` 时，Dispatcher 会继续尝试匹配命令。

> [!WARNING]
> 不要在 `handle_session()` 里调用 `context.update_session()`。Core 已经开始修改这个会话，再次更新会抛出 `RuntimeError`。

调用前，Dispatcher 会按[权限模型](07-advanced.md#权限模型)重新检查。对于提供命令的插件，这个人此刻还必须能使用会话所属插件的至少一条顶层命令。权限被撤销或当前场景不再允许时，会话关闭，用户会收到“你在这里已经不能再用这个功能，会话已关闭”。

用户发送 `退出`、`取消`、`exit`、`quit` 或 `q` 时，Core 先调用插件的 [`close_session()`](03-plugin-development.md#close_session) 清理资源，再结束会话，回复“已退出当前对话”。这条消息不会到达 `handle_session()`。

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

1. 匹配命令与别名。消息以某个子命令的快捷词开头时，Core 把到这个子命令的路径补在参数前面，之后和写出完整路径时一样处理。
2. 把父命令的权限和场景限制用于子命令。子命令可以更严格，不能更宽松。
3. 用 `command_access` 检查权限和场景：先检查 `bot_admin` / `group_admin` 权限，再检查现在是私聊还是群聊。全项目只有这一处权限判断。被拒绝时回复“权限不足”“需要当前群管理员或群主权限”或“当前会话类型不支持此命令”。
4. 检查参数：超过命令声明的 `max_args_length`，或含有不可显示的控制字符时，直接回复错误。
5. 通过插件的执行 gate 运行回调。开始执行前，Core 再核对一次这个人的主账号和管理员身份。排队期间账号绑定或权限变了，这次调用不会执行。

解析结果通过 `context.command_invocation` 传给插件。

agent 执行任务时也会调用命令，入口是 `Dispatcher.run_command_text`。它以发起人的身份运行，只执行命令这一步，并使用与本人直接发送时相同的权限与场景检查：

- 每次调用使用单独的一次性会话空间，不影响这个人原有的会话。命令新开的会话会先交给插件的 `close_session()` 收尾，再丢弃，结果末尾会附上一句说明，状态记为 `incomplete`。
- 每次调用有独立的操作标识。请求 ID 为 `原请求ID.command.<操作标识>`。
- 命令返回的 `DeliverySegments` 和回执会原样交给 agent。
- 发起调用的插件不能通过它调用自己的命令。

### F. 命令兜底

如果消息以命令前缀开头，前缀后的第一个字符是字母或汉字，但没有匹配到命令，Dispatcher 会告诉你怎样查看可用命令。例如，默认前缀下发送 `/nosuch`，会收到：

```text
❓ 未知命令: /nosuch
💡 输入 /help 查看可用命令
```

回显的命令词最多 20 个字符，超出的部分用 `...` 代替。

### G. Smalltalk Provider

没有进入前面步骤的普通聊天，会交给配置的 `smalltalk_provider`，没有配置时交给声明 `default_chat` 角色的插件。如果是 `xiaoqing_chat`，它会自己判断要不要参与（attention），检查回复频率，起草回复，并在本地核对链接、引语和图片说法的依据。

有人明确召唤小青时，聊天和办事的判断会同时进行：

1. `xiaoqing_chat` 通过 `agent.handle_turn` 询问 `xiaoqing_agent`：这一轮要不要动手做事？聊天插件会把这一轮、人设、说话方式和她最近反复用的开头与口癖一起交给 agent，能用哪些工具由发起人的权限决定。
2. 等待判断时，聊天插件仍照常生成回复。
3. 判断为闲聊就使用聊天回复；agent 接手后，就放弃已经生成的聊天回复，agent 按同一份人设写回复。agent 没有开启、判断为闲聊或调用失败时，聊天插件发送它自己生成的回复。接手后的当轮回复仍由聊天插件按聊天回复的方式收尾、发送并记录，再通过 `agent.report_delivery` 把投递结果告诉 agent。

生成回复前，聊天插件还会读取两类内容。任何一项没有取到，都按没有处理：

- 通过 `memory.recall` 从 `xiaoqing_memory` 读取这一轮需要的记忆：说话人的页面、群页、相关旧事、小青自己的近况和往事，以及适合现在问起的到期话题。群聊里还有这段对话里另外几个人的简短页面，私聊里还经 Pendo 的 `pendo.current_items` 附上这个人当前的待办和日程。这一步只读取，不调用模型，也不改任何记录。
- 通过 `life.turn_context` 从 `xiaoqing_life` 读取和当前话题相关的网上经历、用语与表达。这项读取有时间限制。

回复确认发出、聊天记录保存到磁盘后，消息会通过 `memory.record` 写进统一记忆，这一轮用到的笔记也在这时记一次使用。没有发出的草稿不记。

当前插件不可用或调用失败时，普通聊天保持静默。

---

## 6. Router

Router 把已通过检查的 Manifest 整理成命令目录。目录里的每条命令或子命令都包含：

- 稳定 code
- 规范名、别名和直达这个子命令的快捷词
- 用法与帮助
- 权限
- 场景
- 匹配方式（`match`，`prefix` 或 `exact`）和声明的性质（`effect`）
- 正确样例与错误样例
- 直接子节点，也就是下一级子命令

匹配顶层触发词时，`priority` 大的先匹配，同一优先级里触发词长的先匹配。触发词必须是完整的词，后面只能是空格或消息结束，顶层触发词区分大小写。两个插件的顶层触发词和优先级都相同时，后加载的插件加载失败，日志里是 `plugin.load.failed`。子命令的快捷词和顶层触发词一起匹配，也按这条规则算冲突。

每个插件的命令目录启用后不能直接修改。`/help`、JSON 导出、权限检查和插件调用都使用同一份数据，所以看到的帮助和实际权限来自相同的声明。

---

## 7. Session 路径

Session 用来记住一段多轮对话进行到哪一步。同一个人在不同通道、私聊和不同群里的 Session 分开保存，会话键是：

```text
私聊：(channel_id, user_id, None)
群聊：(channel_id, user_id, group_id)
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

在 `handle()` 或后台任务里，可以用 `get_session()` 读取会话。它返回单独的副本，只修改这个副本不会保存任何内容，同时刷新空闲计时。需要修改时，使用 `update_session(callback)`，同一会话的修改会依次进行。

无论修改发生在 `handle_session()` 还是 `update_session(callback)` 中，正常结束后都会一次保存；中途出错或取消时，不保存改到一半的内容。会话处理函数抛出普通异常时，Core 向用户返回错误信息，并尝试关闭这个会话。

每个键下只有一个 Session，再次 `create_session()` 会替换它。Session 只属于创建它的插件：Dispatcher 根据插件名选择 `handle_session()`，再用通道、用户和群把不同用户的数据分开。空闲超过 `session_timeout` 的会话会过期，默认值见[运行时与数据](06-configuration.md#运行时与数据)。

---

## 8. 插件执行

命令、Session、闲聊、URL、定时任务和插件声明的服务都通过插件的执行 gate。每次调用先过入口检查，再等并发名额，然后运行，整个过程共用一个总时限：

```mermaid
flowchart TD
    A["入口检查\n已关闭 / 名额被占 / 队列已满"] --> B["等待并发名额"]
    B --> C["运行 handler"]
    C --> D["释放名额"]
    T["总时限\n(从进入 gate 起算)"] -.-> B
    T -.-> C
```

gate 的并发、排队和关停规则见[系统架构的插件运行时](02-architecture.md#插件运行时)，字段和默认值见[执行治理](06-configuration.md#插件执行配置)。

插件无法处理命令时，Core 会在回复里说明原因，并附上这一轮的 request ID：

| 情况 | 命令回复 |
|---|---|
| 等待队列已满 | `⚠️ 插件繁忙，请稍后重试（request_id：…）` |
| 排队和执行超过总时限 | `⚠️ 插件执行超时，请稍后重试（request_id：…）` |
| 已关闭插件入口 | `⚠️ 插件正在关闭，请稍后重试（request_id：…）` |
| 上一次调用的同步线程还没退出，名额被占满，或排队期间账号绑定或权限变了 | `⚠️ 插件当前不可用，请稍后重试（request_id：…）` |

活动 Session 的提示中会写明“会话插件”。URL 解析会把原因写入日志。普通聊天按 G 的规则处理，这两类入口都省略上述执行状态提示。

插件遇到没有处理的普通异常时，命令会返回带 request ID 的错误信息，日志里可以找到同一 ID 的 `public_error`。Session 会返回错误信息，并尝试结束当前会话。

---

## 9. 返回值标准化

消息入口返回标准消息段列表。文字用 `segments("文字")`，已处理且无回复用 `[]`，需要回执时用 `DeliverySegments`。会话入口返回 `None` 时继续匹配命令。Core 校验每个消息段的 `type` 和 `data`，并生成发给当前用户或群的 Action。

适配器负责拆分长回复。OneBot 的纯文本上限为 3,000 字符，Telegram 和 Generic 的纯文本上限为 4,096 字符；Telegram 给媒体附带的说明文字最多 1,024 字符，多出的部分另发文字。Core 将各分片的结果汇总为一份逻辑回执。图片和文件的路径、大小、类型、读取量等检查由生成它们的插件负责，可以使用 `core.shared.image_validation` 等共用工具。

---

## 10. 出站投递

Core 按 `CanonicalAction.channel_id` 查找适配器。Telegram 通过 Bot API 投递。Generic 按动作关联回执。OneBot 将私聊回复转换为 `send_private_msg`，在该实例的连接中选择发送方式。

- **标准 HTTP 上报和主动 WebSocket 事件**：Core 通过统一发送层发出回复。
- **Inbound WebSocket 事件**：回复直接发回收到事件的那条连接。
- **动作列表响应**：发送了 `X-XiaoQing-Response-Mode: actions` 的 HTTP 客户端收到动作列表，再由客户端执行。

OneBot 适配器依次尝试以下传输。

1. 使用已连接的主动 WebSocket。
2. 使用已连接的 Inbound WebSocket。连接不止一条时，会发给所有连接，任意一条写入成功就算已发送。
3. 使用 HTTP Action。

前一种方式明确没有发送成功时，才会尝试下一种。如果结果未知，就停止尝试，避免重复发送。插件主动发送消息时，如果主动 WebSocket 刚断开，会先等它重连，最多 2 秒，再改用其他传输。

### HTTP Action

`OneBotHttpSender` 向 `onebot_http_base` 发送 OneBot Action，总时限 15 秒。`onebot_token` 不为空时，会用它进行 Bearer 鉴权。

标准 HTTP 事件也通过这个统一发送层实际投递。所有回复都确认成功后，事件响应才是 `{}`。发送失败或结果未知时，返回 500。

开发客户端设置 `X-XiaoQing-Response-Mode: actions` 后，会收到动作列表并负责执行。HTTP 上报使用的 Bearer 凭据和 OneBot action API 使用的凭据分别配置。

### WebSocket Action

主动 WebSocket 和 Inbound WebSocket 都能发送 Action，但判断成功的方式不同。主动 WebSocket 会等待 OneBot 返回带相同 `echo` 编号的结果，最多 15 秒，超时按结果未知处理。Inbound WebSocket 把数据成功写入连接后，就算已经发送。

发给所有 Inbound WebSocket 连接时，`inbound_ws_max_workers` 限制同时写入的连接数。每条连接最多等待 `inbound_ws_broadcast_timeout_seconds` 秒；超时或失败的连接会断开。所有连接都没有写入成功，并且其中有连接超时时，结果记为未知，也不会改用 HTTP 重发。

> [!NOTE]
> 日志里的 `send.start` 只说明 Core 准备发送。主动 WebSocket 和 HTTP Action 收到 OneBot 的成功结果时记录 `send.done`，被拒绝时记录 `send.rejected`。Inbound WebSocket 的确认只说明数据已写入连接；动作列表模式的确认只说明响应已写给客户端。QQ 是否实际发出，还要由另一端执行 Action。

### 出站观察

其他插件也可能以小青的名义发通知。聊天插件需要看到这些消息，后面才能理解有人对它们的回复。

插件通过 `context.send_action()` 主动发送，或由定时任务发送的私聊、群聊 Action 由统一发送层确认成功后，Core 会调用 `core.observe_outgoing_action` 服务的提供者（当前为 `xiaoqing_chat`）。插件通过返回值发送的当轮回复不会再调用这个服务。

`xiaoqing_chat` 自己的回复已在回执提交时记下，所以这里会跳过。设置了 `CanonicalAction.sensitive` 的 Action 也不通知观察者，例如 Pendo 登录码。

### 回执

假设插件发出一条提醒，需要等真正发出后再标记完成。它可以把更新状态的回调放进 `DeliveryReceipt`，Core 再把真实发送结果交给这个回执：

| 发送结果 | 执行哪个回调 | 适合做什么 |
|---|---|---|
| 全部确认成功 | 提交 | 保存提醒、任务或通知的完成状态 |
| 明确没有发出：单条消息被拒绝，或拆分后的第一条被拒绝 | 回滚 | 撤销预留的状态 |
| 不知道有没有发送，或第一条之后有失败或结果不明 | 未知 | 记录结果未知，避免贸然重发 |

这种等发送确认后再提交状态的做法叫 commit-after-ack。一份回执跟踪一条逻辑回复所需的全部物理 Action。长消息拆成几条时，Core 会在每条确认发出后先登记消息 ID，再记录结果。全部确认后，提交回调可以从 `message_ids` 读取整条回复的全部 ID。`xiaoqing_chat` 用这些 ID 对应小青说过的话和真实消息；群友引用其中任何一条，都能找到对应的回复。

长消息的第一条就被明确拒绝时，整条算发送失败，后面几条不再发。第一条之后有失败或结果不明的，Core 照样发完其余几条，回执记为未知。发送过程中被取消或出现异常时，已经交给传输的按未知结算，否则回滚。

事件处理期间，插件发出的动作先放进这次事件的暂存队列；设置了 `sensitive` 或 `bypass_sink` 的动作不进队列，直接发送（字段见 [API 参考的基础类型](05-api-reference.md#基础类型)）。**放进队列不算发出**，回执要等队列中的动作实际发送后才结算。`send_with_receipt` 发现动作只是暂存时，不会提前确认。插件发送工具与网络发送使用同一份回执，不会把拆分消息的成功次数算两遍。

---

## 11. 并发与排序

你连续发送两条命令时，同一私聊或同一群里属于你的两条消息会依次处理。其他用户或其他群的消息可以同时处理。

### Inbound 接纳

所有通道共用同一个调度器：

- 同一个人在同一私聊里的消息按接纳顺序串行，也就是依次处理。
- 同一个人在同一个群里的消息按接纳顺序串行。
- 不同的人和不同的会话（包括同一个群里的不同人）可以同时处理。
- 顶层 `inbound_workers` 控制同时处理的事件数。`inbound_queue_size` 提供额外的等待名额，所有通道共享总容量。
- OneBot 的 `inbound_ws_max_workers` 只限制广播时的并发写入。Telegram 轮询遇到准入拒绝会保留该条更新的偏移量，等 1 秒后从这条更新重试。Webhook 过载返回 HTTP 503。

所有通道把消息事件放进队列时，会登记到 `InboundBacklog`。事件开始处理时，就移除这项登记。登记按“会话 + 发送者”分开，只用来提供信息，不影响排队顺序。超过 60 秒的登记不再显示为等待中的消息。声明了 `inbound_backlog` capability 的插件（目前是 `xiaoqing_chat`），处理一条消息时可以查看同一个人后面还排着哪些消息。

### 主动 WebSocket 队列

主动 WebSocket 也使用共享准入。每个私聊用户、每个群和发送者组合另有 `ws_queue_size` 条等待上限，满时移除该队列最早等待的事件，日志里是 `inbound.queue.full`。所有通道共用的容量已满时，主动 WebSocket 丢弃新到的这条事件，记 `ws.event.dropped`。

### 重复消息

Core 按通道、机器人账号、群、发送者和消息 ID 去重，没有消息 ID 的事件不去重。数字与对应的字符串 ID 共用同一个键。完成后的记录最多保存 5 分钟，共 10000 条，满时淘汰最早记录。处理中的重复请求排在后面，前一次完成后直接忽略。要求发送确认的入口只重试明确拒收、无敏感内容且无回执副作用的剩余普通消息。业务异常和投递结果未知时，缓存期内的重试仍返回失败，避免重复执行。

### Dispatcher

`max_concurrency` 限制 Dispatcher 最多同时处理多少条消息，默认 5 条。名额用完后，其他已接收的消息等待，不会立刻丢弃。

### 插件

`plugin_execution` 还会分别限制每个插件的入口队列、同时运行数、总时间、及同步任务预算。完整说明见[执行治理](06-configuration.md#插件执行配置)。

### 配置切换

网络监听器和通道连接使用启动时读取的凭据，更新通道凭据后需要重启。管理员用 `/set_secret` 更新密钥后，管理员名单和插件读取的设置立即使用新的快照。

---

## 12. 静音语义

在群里，Bot 管理员可以用 `/闭嘴` 暂停普通回复，没有指定时长时默认 10 分钟；用 `/说话` 立即恢复。支持的时长写法可以用 `/help 闭嘴` 查看。

静音会停止这个群的普通聊天和 URL 自动解析。即使 @小青，普通聊天也会受影响。管理员命令、有权限使用的业务命令、只叫 Bot 名称和活动 Session 仍按自己的规则处理。静音按通道区分，只保存在内存里，进程重启后会清除。

插件可以调用 `context.get_mute_remaining(group_id)` 查看还剩多少分钟。

---

## 13. 观测与排障

先找到有问题的消息，再复制 `logs/xiaoqing.log` 中第二个方括号里的 request ID，例如 `[3f9a1c2e]`。搜索这个 ID，就能找到从接收、插件处理到回执结算的日志。

request ID 从哪里来，取决于消息入口：

- **主动 WebSocket**：客户端收到事件时创建。
- **HTTP Inbound**：每个 `POST /event` 请求创建一个。
- **WebSocket Inbound**：每个收到的事件帧创建一个。
- **Telegram 与 Generic**：事件被接纳时创建。

排查时，要注意几种特殊情况：

- `inbound.handler.failed` 表示一条已接纳的事件处理失败，所有通道共用这个名称。`inbound.queue.full` 表示主动 WebSocket 的某个会话排队超过 `ws_queue_size`，最早的一条被移除。`ws.event.dropped` 表示共用容量已满，主动 WebSocket 丢掉了新到的事件。`inbound.http.rejected` 表示 HTTP 入口队列满，返回了 503。
- 入站事件可能在取消后才返回、被丢弃或遇上停机，结果因此没能发出。这时，回执的回滚记在原事件的 ID 下。
- 代为执行的命令在发起那一轮的 ID 后加 `.command.<操作 ID>`。每次定时任务运行另有一个 ID，不属于任何请求的行是 `-`。

两个入口会分别记录收到的事件或请求：

- 主动 WebSocket 收到的每个事件记一条 DEBUG 级的 `ws.event.received`（`core.channels.onebot.adapter`），Action 的响应帧不记。
- 入站 HTTP 监听器每个请求记一条 `inbound.http.access`（`core.channels.onebot.server`）。它包含 `method`（标准方法，其他写 `OTHER`）、`status`、`route`（命中的路由模板，没有命中时省略）和 `elapsed_s`。状态码小于 400 记为 DEBUG，400 及以上记为 WARNING。`POST /event` 使用当前事件的 request ID，其他路由使用 `-`。请求路径、查询串、请求头、User-Agent 和对端地址不记录，aiohttp 自带的访问日志也不写。

需要查看 DEBUG 级接收日志时，在 `logging.levels` 中加入 `{"core.channels.onebot.adapter": "DEBUG", "core.channels.onebot.server": "DEBUG"}`，再重启进程。然后按以下顺序检查：

1. Inbound 或主动 WebSocket 是否收到消息
2. token 与事件模型是否通过检查
3. `MessageContext` 是否满足继续处理的条件
4. Dispatcher 走到了哪一步
5. Router 找到的命令 code 与权限结果
6. 插件的执行 gate、排队情况与 handler 是否正常
7. OneBot Action 与发送回执是否得到预期结果

要查看运行情况，管理员可以发送 `/metrics`，也可以用 Inbound token 请求 `GET /metrics`。两者都给出运行时间、已记录的插件命令调用次数、成功率、平均耗时、慢调用（超过 5 秒）、错误数和平均耗时最长的 5 个插件；`GET /metrics` 还多出 `plugins_count` 和 `commands_count`，是有调用记录的插件数和命令数。已加载的插件数在 `GET /health` 的 `plugins_loaded` 里。被执行闸门拒绝或超时的命令不计入指标，指标也不统计收到的消息总数或队列长度。

---

## 关键代码位置

已经知道哪一步有问题时，从对应的文件开始看：

| 阶段 | 文件 |
|---|---|
| OneBot HTTP/WS | `core/channels/onebot/server.py` |
| OneBot 报文与标准事件的转换 | `core/channels/onebot/codec.py` |
| Telegram | `core/channels/telegram/adapter.py` |
| Generic HTTP/WS | `core/channels/generic/adapter.py` |
| ChannelManager | `core/channels/registry.py` |
| 主动 WebSocket 与 HTTP Action | `core/channels/onebot/transport.py` |
| OneBot 发送顺序 | `core/channels/onebot/adapter.py` |
| 事件与消息段模型 | `core/sdk/types.py`, `core/sdk/message.py` |
| MessageContext 与 A–G 流程 | `core/runtime/dispatcher.py` |
| 命令目录与解析 | `core/sdk/router.py` |
| 权限与场景判断 | `core/sdk/router.py` 的 `command_access` |
| agent 命令执行器 | `core/runtime/dispatcher.py` 的 `run_command_text` |
| Session | `core/sdk/session.py` |
| 排队消息登记 | `core/sdk/message.py` |
| 插件加载与执行 | `core/runtime/plugin_manager.py`, `core/runtime/plugin_execution.py`, `core/sdk/execution.py` |
| 出站回执 | `core/sdk/delivery.py`, `core/app/delivery.py` |
| 配置快照与 revision | `core/runtime/config.py`（`ConfigSnapshot`）, `core/app/config.py` |
| 日志与 request ID 作用域 | `core/shared/log.py` |

---

## 下一步

- 组件关系：[系统架构](02-architecture.md)
- 配置与网络边界：[配置详解](06-configuration.md)
- 插件入口：[插件开发指南](03-plugin-development.md)
