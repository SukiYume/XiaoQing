# 06 - 配置详解

中文 | [English](en/06-configuration.md)

这一篇讲 Core 读取的两个配置文件：公开配置 `config/config.json` 放服务地址、通道、命令前缀和模型选择，敏感配置 `config/secrets.json` 放通道 token、API Key、管理员账号和插件凭据。Core 的全部字段、通道配置、账号绑定和部署设置都在这里，插件自己的字段写在各插件的 README，入口见[插件配置索引](#插件配置索引)。

> [!TIP]
> 第一次部署请先按[快速开始](01-getting-started.md)把小青跑起来。小青已经在运行时，改文件之前先看[改动的生效方式](#改动的生效方式)。

---

## 配置文件

| 文件 | 放什么 | 怎么管理 |
|---|---|---|
| `config/config.json` | 公开的运行设置、通道、AI 模型与路由和插件配置 | 从 `.example` 复制一份，再按部署环境修改 |
| `config/secrets.json` | token、管理员身份、AI Key 和插件凭据 | 只放在部署主机上，并限制谁能读取 |
| `config/config.json.example` | 当前公开配置的结构 | 随源码版本维护 |
| `config/secrets.json.example` | 当前敏感配置的结构 | 随源码版本维护 |

先从示例文件各复制一份，再填入自己的设置：

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

在 Linux 和 macOS 上，再运行 `chmod 600 config/secrets.json`，只让文件所有者读写。同组或其他用户能读这个文件时，Core 会记一条 `config.secrets_permissions.too_open` 警告。Windows 使用 ACL（访问控制列表），Core 不检查它，需要你自己确认谁能读取。

Core 把两个文件组合成一份只读设置，也就是配置快照。每份快照有一个版本号 `revision`，每次写入密钥（例如 `/set_secret`）后递增。插件通过自己的 Context（Core 传给它的运行接口）读取属于自己的那部分设置。

两个文件的分区方式相同。`config.json` 顶层的 `ai` 放模型服务、模型简称和各项任务的模型路由，`plugins` 放各插件的公开设置，`channels` 放各通道的连接设置。`secrets.json` 用同名的 `channels`、`ai` 和 `plugins` 保存对应的凭据。

示例文件里以 `_example_` 开头的键（`_example_channels`、`_example_identity_links`）只是可以复制的模板，Core 不读取它们。

### 改动的生效方式

Core 启动时读取两份配置和插件清单。手工修改文件后重启进程。管理员私聊的 `/set_secret` 可以更新已有的密钥，随后读取设置的调用可以取得新值。传输 token 和监听地址按启动时的设置建立连接。完整的对照见[生效矩阵](#生效矩阵)。

除非另有说明，下文各表里的字段都在启动时读取，改完后重启进程。

### 启动时读不到有效配置

小青刚启动就退出时，先从这里找原因。进程启动时第一次读取 `config/config.json`。出现下面任何一种情况，进程都不会启动，会在记下原因后以退出码 1 结束：

- 文件不存在、读不了，或者不是合法 JSON。
- 文件内容没有通过校验。
- 开启了文件日志，但运行目录下的 `logs/` 建不了。

这时还没有换成你在配置里设置的日志出口。诊断只写到控制台（标准输出），`logs/xiaoqing.log` 里没有：

| 事件 | 含义 |
|---|---|
| `config.source.missing source=config` | 文件不存在，WARNING 级 |
| `config.source.invalid source=config status=… error=…` | `status` 为 `invalid` 时，内容无效：不是合法 JSON，或者校验失败。`status` 为 `unavailable` 时，文件读不了。JSON 语法错误带出错的行号 `line` 和列号 `column`，文件读不了时带 `errno`，校验失败带出错字段数 `field_errors` |
| `config.field.invalid source=config field=<字段路径> error_type=<错误类型>` | 校验失败时，每个出错字段一条，最多 20 条。`error_type` 是 pydantic（校验库）的错误类型，例如 `string_type`、`greater_than_equal` |
| `config.loaded config_status=… secrets_status=…` | 两份文件都读完后记一条，状态是 `valid`、`missing`、`invalid` 或 `unavailable` |
| `process.failed error=… error.at=…` | 进程入口记的最后一条，CRITICAL 级，带异常类型和出错位置，下一行是异常类型名 |

例如把 `bot_name` 写成数字、把 `channels.qq.ws_queue_size` 写成 `0`，会看到下面这些行：

```text
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.source.invalid source=config status=invalid error=ConfigLoadError error.at=core/app/config.py:214 field_errors=2
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.field.invalid source=config field=bot_name error_type=string_type
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.field.invalid source=config field=channels.qq.ws_queue_size error_type=greater_than_equal
2026-11-17 09:30:12 [INFO] [-] core.app.config: config.loaded config_status=invalid secrets_status=valid
2026-11-17 09:30:12 [CRITICAL] [-] __main__: process.failed error=ConfigLoadError error.at=core/app/__init__.py:72
ConfigLoadError
```

日志不会打印配置里的值、地址和异常消息。

`secrets.json` 有问题时也记同样的事件，只是写成 `source=secrets`。Core 不会使用有问题的凭据，规则见[读取失败的处理](#读取失败的处理)。进程能不能启动，要看有没有配置 Inbound：

- 启用了 Inbound 并填写了任一监听地址（示例配置就是这样），但 secrets 文件缺失、无效，或其中没有非空的 `inbound_token` 时，监听启动失败。进程记一条 `process.failed`，以退出码 1 结束。
- 没有要启动的 Inbound 监听时，进程可以启动，但没有管理员，也没有可用的凭据。

用 Windows 生产启动链时，读到配置之前的诊断在 `logs/bot-monitor.log` 里。Bot 退出后，监控器会等一段时间再启动它，配置改好之前，这些行会反复出现，等待时间见 [Windows 生产启动](#windows-生产启动)。监控器自己启动时也会读取 `config.json`。文件缺失或不是合法 JSON 时，监控器报错退出，不启动 Bot。

---

## Core 配置

这一节的字段写在 `config.json` 顶层，通道的字段写在 `channels.<channel_id>` 下。`web`、`logging`、`user_schedules`、`plugin_execution` 和每个通道条目都不接受未知字段，多写一个字段、类型不对或数值超出范围时，配置校验不通过，启动失败，错误行带字段路径。其余顶层键，包括 `ai`、`plugins`、`require_bot_name_in_group` 和 `mkl_threading_layer`，启动时不检查，用到它们的地方才读取。

### 机器人与命令

这些设置控制 Bot 名称、人设卡、命令前缀、群聊触发和时区。

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `bot_name` | string | `"小青"` | Bot 运行时使用的唯一名称，首尾空白会去掉，空值使用默认名。叫她的名字、判断群消息是不是对她说的、聊天人格、历史消息的角色标签和 OneBot 的默认上线通知都用它 |
| `persona_file` | string | `""` | Chat、Agent 和 Life 共用的人设卡。空值使用 `core/persona.md`，相对路径从部署的 `config/` 目录算起，也接受绝对路径。Chat 可用 `personality.persona_file` 单独指定卡片 |
| `command_prefixes` | 非空 string[] | `["/"]` | 命令前缀列表。空列表，或者列表里有空串、纯空白的项时，配置校验不通过 |
| `require_bot_name_in_group` | boolean | `true` | 群里的普通文本是否要提到 Bot 名称。为 `true` 时，私聊、以命令前缀开头的消息、提到名字或 @ 她的消息和进行中的会话照常处理，其余普通消息只交给闲聊插件观察。为 `false` 时，群里每条消息都按对她说的处理 |
| `timezone` | IANA timezone | `"Asia/Shanghai"` | Scheduler（定时任务调度器）、`context.now()` 和业务日期使用的时区。不是有效的时区名时，配置校验不通过 |

`command_prefixes` 可以写多个前缀。Manifest（插件的 `plugin.json`）里的 `triggers` 只写命令词，不带前缀。Core 解析消息时先去掉前缀，再由 Router 匹配命令词。

### QQ、Telegram 与自定义通道

`channels` 是一个对象，键是通道的实例名。名称由 1 到 32 个小写英文字母、数字、下划线或连字符组成，以字母或数字开头。每个值的 `type` 指定协议：`onebot`（QQ）、`telegram` 或 `generic`。两个 Telegram 机器人使用不同的实例名和凭据。`channels` 至少要有一个通道。所有跨通道配置统一使用 `<channel_id>:<peer_id>` 的地址格式，见[地址格式](#地址格式)。

每个通道在 `secrets.json` 的 `channels.<channel_id>` 下有同名条目，放这个通道的凭据。示例启用 `qq`。需要其他通道时，把示例里 `_example_channels` 的条目复制到 `channels`，删除用不到的通道。每个监听器使用独立端口。下面的例子同时启用 QQ 和 Telegram：

```json
{
  "channels": {
    "qq": {
      "type": "onebot",
      "enable_ws_client": false,
      "enable_inbound_server": true,
      "onebot_http_base": "http://127.0.0.1:11001",
      "inbound_http_base": "http://127.0.0.1:12000",
      "default_group_ids": ["123456789"]
    },
    "telegram": {
      "type": "telegram",
      "mode": "polling",
      "poll_timeout_seconds": 30,
      "default_group_ids": ["-1001234567890"]
    }
  }
}
```

在 `secrets.json` 中填入对应的凭据：

```json
{
  "channels": {
    "qq": {
      "onebot_token": "",
      "inbound_token": "replace-with-private-qq-token"
    },
    "telegram": {
      "bot_token": "replace-with-botfather-token"
    }
  }
}
```

三种通道共用下面的字段。字段名都写在通道条目里：

| 字段 | 类型 | 默认值 | 说明 |
|---|---|---|---|
| `type` | `"onebot"`、`"telegram"` 或 `"generic"` | 必填 | 通道协议 |
| `default_group_ids` | (integer or string)[] | 空 | `broadcast` / `targeted` 定时任务没有指定 `group_ids` 时，发往这些群。每项是平台原始群号。OneBot 要求正整数，其他通道接受任意非空字符串或整数，UTF-8 不超过 105 字节且不含控制字符 |

所有通道共用 Core 的入站队列，由顶层的两个字段控制：

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `inbound_workers` | integer | `8`，`1..128` | 同时处理多少个入站事件 |
| `inbound_queue_size` | integer | `200`，`1..10000` | 处理名额用完后，最多再排多少个事件 |

所有通道最多一共接纳 `inbound_workers + inbound_queue_size` 个事件，包括正在处理的和排队的。使用默认值时是 208 个。同一个通道里，同一个私聊用户的事件按接纳顺序逐个处理，同一个群里同一个用户的事件也一样，其他会话共用 worker 并行处理。满了以后，新事件不会处理，各通道的表现见各自的小节。

`default_group_ids` 里的群号用平台原始写法。定时任务的 `group_ids` 可以混用 `qq:123456789` 和 `telegram:-1001234567890`。

### OneBot 通信

下表的字段写在 OneBot 通道条目内，例如 `channels.qq`。令牌写在 `secrets.json` 的同名通道内。

接入方式、网络地址和认证 token 在启动时读取。更换 token 时，在维护窗口内同时更新小青和 OneBot。

小青可以用两种方式接收消息。两种方式的最小配置见[配置 OneBot](01-getting-started.md#3-配置-onebot)：

- **主动 WebSocket**：小青连接 OneBot，由 `enable_ws_client` 和 `onebot_ws_uri` 控制。
- **Inbound**：OneBot 把消息发给小青，可以用 HTTP 或 WebSocket，由 `enable_inbound_server` 和两个监听地址控制。

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `enable_ws_client` | boolean | 不写时按 `true` | 是否启用主动 OneBot WebSocket Client。还要有 `onebot_ws_uri` 才会连接，写了 `true` 却没有 `onebot_ws_uri` 时，配置校验不通过 |
| `onebot_ws_uri` | absolute URL | 无 | 主动 WebSocket 地址，支持 `ws` 与 `wss`，例如 `ws://127.0.0.1:11000/ws` |
| `onebot_http_base` | absolute URL | 无 | 发送 OneBot HTTP Action 的地址，支持 `http` 与 `https`，例如 `http://127.0.0.1:11001` |
| `ws_queue_size` | integer | `200`，`1..10000` | 主动 WebSocket 里每个会话最多排多少个等待中的事件 |
| `enable_inbound_server` | boolean | 不写时按 `true` | 是否启用 HTTP/WS Inbound Server。`inbound_http_base` 和 `inbound_ws_uri` 至少写一个才会监听，两个都不写就不监听 |
| `inbound_http_base` | 明文监听 URL | 无 | HTTP 监听基址，例如 `http://127.0.0.1:12000`，只接受 `http://`，必须写端口，路径只能是根路径，提供 `POST /event`、`GET /health` 和 `GET /metrics` |
| `inbound_ws_uri` | 明文监听 URL | 无 | WebSocket 监听地址，例如 `ws://127.0.0.1:12000/ws`，只接受 `ws://`，必须写端口，不写路径时使用 `/ws` |
| `inbound_ws_max_workers` | integer | `8`，`1..128` | 同时向 Inbound WebSocket 连接写出消息的上限 |
| `inbound_ws_broadcast_timeout_seconds` | number | `5.0`，`0 < value <= 300` | 向一条 Inbound WebSocket 连接写出一条消息最多用多少秒 |
| `inbound_trusted_tls_proxy` | boolean | `false` | 确认非本机的明文监听位于受控的代理网络里，开启条件见下一节 |
| `connect_notification` | string | `"🟢 <bot_name>已上线~"` | 主动 WebSocket 每次连上后，发往 `default_group_ids` 的上线通知。写空字符串关闭通知 |
| `connect_notification_min_interval_seconds` | number | `300`，`>= 0` | 两次上线通知至少间隔多少秒，连接反复断开重连时靠它限流 |
| `napcat_account` | string | `""` | Windows 生产启动链传给 NapCat 的账号，见 [Windows 生产启动](#windows-生产启动) |

监听 URL 不接受 `https://` 和 `wss://`，也不接受带用户名、查询串或片段的地址。`inbound_http_base` 和 `inbound_ws_uri` 的主机和端口相同时共用一个监听器，不同时各开一个。

接入时按下面的规则配置认证和回复：

- 启用 HTTP 或 WebSocket Inbound 时，`secrets.json` 的 `channels.qq.inbound_token` 必须是非空字符串。两个入口共用这个 token、接纳队列和会话排序。
- HTTP 上报端用请求头 `Authorization: Bearer <inbound_token>` 认证，`/health` 和 `/metrics` 也一样，认证失败返回 401。请求体要是 JSON，否则返回 415，事件格式不对返回 400。
- 收到标准 HTTP 上报后，小青通过 `onebot_http_base` 的 Action API 发送回复。每条回复都确认送达后，上报请求才返回 `{}`。有一条没得到确认时，请求返回 HTTP 500。因此，用 HTTP 上报时还要配置可用的回复通道及其 `onebot_token`。
- 开发验收程序可以主动加上 `X-XiaoQing-Response-Mode: actions`，直接取得动作列表，并自己负责执行这些动作。
- 通过 Inbound WebSocket 收到的事件，回复发回收到事件的那条连接。插件主动发出的消息依次尝试主动 WebSocket、所有 Inbound WebSocket 连接和 HTTP Action，前一种明确没有送达时才换下一种。
- OneBot 的 `secret` / `X-Signature` 使用 HMAC 签名。入站接口只验证 Bearer token，只配置 HMAC 会收到 401。
- 主动 WebSocket 与 HTTP Action 使用 `secrets.json` 的 `channels.qq.onebot_token` 做 Bearer 鉴权。双方约定匿名连接时，在有效的 secrets 里把它设为空字符串，不写这个字段也是匿名连接，写成非字符串时通道启动失败。secrets 文件缺失或读取失败时不会变成匿名连接，小青不发起任何连接。

事件满额时，OneBot 的两种连接方式表现不同：

- **Inbound** 接纳不了新事件时，HTTP 返回 503，WebSocket 发回一条消息，内容都是 `{"error": "Inbound event queue overloaded"}`。
- **主动 WebSocket** 按通道、群和用户限制等待数。某个会话的等待事件达到 `ws_queue_size` 时，移除该会话最早的等待事件，记录 `inbound.queue.full`。所有通道共用的容量（`inbound_workers` 加 `inbound_queue_size`）已满时，丢弃新到的这条事件，记录 `ws.event.dropped`。已开始执行的事件继续运行。

### Inbound 网络边界

默认监听地址使用 loopback（本机回环地址），只有本机程序能连接。如果 OneBot 和小青在同一台主机上，保留默认地址就行。需要从公网接入时，按下面的路径转发：

```mermaid
flowchart LR
    A["公网 HTTPS/WSS"] --> B["Nginx / Caddy\nTLS 终止与访问控制"]
    B --> C["loopback HTTP/WS"]
    C --> D["XiaoQing Inbound"]
```

按下面的步骤设置：

1. 给 `inbound_http_base` 使用 `http://` 地址，给 `inbound_ws_uri` 使用 `ws://` 地址，并让它们监听 loopback。小青只处理明文 HTTP/WS。
2. 用 Nginx、Caddy 或其他网络层处理 TLS，再把 HTTPS/WSS 流量转发到上一步的地址。外部客户端只连接代理的 HTTPS/WSS 地址。
3. 在代理和主机防火墙上限制来源。代理在同一台主机时，到这里就完成了。
4. 代理必须从另一个容器或主机连接时（例如受控的跨容器网络），让监听绑定那张受控网络的地址，设置 `inbound_trusted_tls_proxy: true`，再用主机防火墙只放行代理的来源。Telegram webhook 和 Generic 的监听用 `trusted_tls_proxy`，规则相同。OneBot 通道里写 `trusted_tls_proxy` 时配置校验不通过。

监听地址不是 loopback 又没有开启对应的选项时，配置校验不通过。

> [!WARNING]
> `inbound_trusted_tls_proxy` 和 `trusted_tls_proxy` 只允许小青在非 loopback 地址上使用明文监听，不会加密流量，也不会检查代理。开启前必须确认代理已经提供 TLS，防火墙也只放行代理。否则消息和 token 会以明文传输。

### Telegram

Telegram 通道通过 Bot API 收发消息，字段写在 `type` 为 `telegram` 的通道条目里，例如 `channels.telegram`：

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `mode` | `"polling"` 或 `"webhook"` | `"polling"` | 接收消息的方式。轮询使用出站 HTTPS，Webhook 由 Telegram 把消息推到你的监听地址 |
| `poll_timeout_seconds` | integer | `30`，`1..300` | 轮询时每次长轮询最多等多少秒 |
| `api_base` | absolute URL | `https://api.telegram.org` | Bot API 服务地址，不能带查询串。`http://` 只允许 loopback 地址 |
| `proxy` | absolute URL | 无 | 访问 Bot API 的 HTTP 或 HTTPS 代理 |
| `webhook_listen` | 明文监听 URL | 无 | Webhook 模式必填，例如 `http://127.0.0.1:12004`，规则同 `inbound_http_base`。监听 `POST /event` |
| `trusted_tls_proxy` | boolean | `false` | 确认非本机的 `webhook_listen` 位于受控的代理网络里，开启条件见 [Inbound 网络边界](#inbound-网络边界) |

`secrets.json` 的 `channels.telegram` 里 `bot_token` 必填，只能含字母、数字、下划线、冒号和连字符。Webhook 模式还要有非空的 `webhook_secret_token`。这些字段缺失或写错时，应用启动失败。

通过 BotFather 创建机器人并取得令牌。启动后私聊机器人发送 `/help`。机器人只处理私聊、群和超级群里真人发来的消息，群里用 `/help@机器人用户名` 的写法，写着其他机器人用户名的命令不处理。私聊过机器人的用户可接收私信。

启动时连不上 Telegram 不影响其他通道，后台每秒重试一次。启动时令牌被拒（Bot API 返回 401 或 404），应用停止启动。后台重试中令牌被拒时，只停用这个通道并记一条错误日志。队列满时，轮询等一秒后从同一条更新继续，Webhook 返回 HTTP 503。

轮询模式下，切换回轮询前先调用 Telegram 的 `deleteWebhook`。Webhook 模式下，用 HTTPS 反向代理暴露 `/event`，再通过 Telegram 的 `setWebhook` 注册该地址，并把 `secret_token` 设为 `webhook_secret_token` 的值。请求头 `X-Telegram-Bot-Api-Secret-Token` 对不上时返回 401。详见 [Telegram Bot API](https://core.telegram.org/bots/api)。

### Generic HTTP 与 WebSocket

Generic 通道让你自己的 Bridge 程序接入。字段写在 `type` 为 `generic` 的通道条目里，例如 `channels.bridge`：

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `listen` | 明文监听 URL | 必填 | 监听地址，例如示例里的 `http://127.0.0.1:12003`，规则同 `inbound_http_base` |
| `trusted_tls_proxy` | boolean | `false` | 确认非本机的 `listen` 位于受控的代理网络里，开启条件见 [Inbound 网络边界](#inbound-网络边界) |
| `action_url` | absolute URL | 无 | 仅用 HTTP 收发时，小青把出站动作 `POST` 到这里。`http://` 只允许 loopback 地址 |
| `ack_timeout_seconds` | number | `10`，`0 < value <= 300` | 等 Bridge 回执最多多少秒，超时按结果未知处理 |

`secrets.json` 的 `channels.bridge` 里 `inbound_token` 必填，设置了 `action_url` 时还要有独立的 `outbound_token`，缺失时应用启动失败。在两份文件里把 `_example_channels.bridge` 复制到 `channels.bridge`，替换 `inbound_token` 即可开始。

WebSocket 客户端连接 `/ws`，HTTP 客户端通过 `POST /event` 上报事件，两者都用 `Bearer <inbound_token>` 认证。设置了 `action_url` 的通道在没有 WebSocket 连接时，用它发出站动作。事件和回执的格式、认证失败与队列满时的返回值、未知结果的判定见 [Generic Bridge 协议](02-architecture.md#generic-bridge-协议)。

### 地址格式

账号使用 `channel_id:peer_id`。例如 `qq:123` 和 `telegram:123` 属于两个独立账号。`peer_id` 不能为空，UTF-8 不超过 105 字节，不含控制字符。`/link` 可以将账号归到同一主身份。私聊记忆、个人任务和权限按主身份读取，回复按实际收件通道投递。通道内的原始编号保留字符串内容，消息 ID 和外部服务账号各自独立。

写在配置里的账号都用这个格式。顶层 `secrets.json` 的 `admin_user_ids` 填完整账号，例如 `["qq:123456789", "telegram:987654321"]`。通道密钥 `channels.<channel_id>.admin_user_ids` 里填该通道的原始用户标识。

会话的范围键由 `core.sdk.address.format_scope` 生成。`u` 表示私聊，`g` 表示群聊。其余三段依次是通道名长度、通道名和原始编号 UTF-8 字节的小写 Base32 编码（省略填充），例如 `u-2-qq-gezdg` 是 `qq` 通道里编号为 `123` 的私聊。在项目根目录执行以下命令可以取得范围键。`/channel groups` 也会在支持群管理的通道列出群范围键。

```bash
python -c "from core.sdk.address import format_scope; print(format_scope('qq', 'private', '123'))"
```

### 绑定同一人的账号

1. 在主账号私聊中发送 `/link`，取得 10 分钟有效的一次性认领码。签发认领码的一方是主账号。
2. 在副账号私聊中发送 `/link <code>`。副账号已有数据时，Core 列出每个插件的条数，核对后用 `/link <code> --merge` 确认合并。
3. `/link status` 显示当前账号、主账号和已绑定账号。
4. 想让定时任务、提醒和主动消息发到另一端时，在那个副账号的私聊里发送 `/link primary`，它就成为主账号。也可以在主账号上指定，例如 `/link primary telegram:987654321`。
5. 副账号发送 `/unlink` 恢复独立身份。主账号发送 `/unlink <账号>` 解除指定的副账号，例如 `/unlink telegram:987654321`。已合并的数据和任务留在主账号。

> [!WARNING]
> 绑定立即共享主账号的全部权限，包括管理员命令、SSH、Shell 和 Agent 审批。副账号丢失或不再可信时，立即在主账号执行 `/unlink <账号>`。

绑定的账号里有任意一个写在 `admin_user_ids` 里，各端就都有管理权限，和谁是主账号无关。解绑后，只有写在 `admin_user_ids` 里的那一端保留权限。管理员账号去认领普通账号签发的认领码时，绑定会被拒绝，避免把权限交给别人。先把对方加入 `admin_user_ids`，或改由管理员账号签发认领码。

**合并规则**

- 同一项设置两边都有时，保留主账号的。小聊问答在容量内去重合并，合并后超出上限时绑定失败，视频任务按会话和发起人保留最近记录，Chat 当日额度合计计算。
- Agent 用的 Codex 会话交给主账号。主账号已有会话时，副账号的历史归入主账号的归档。
- 同群两端各有宠物、个人色库同名异色、Agent 工作区文件重名时，整次绑定回滚，双方数据和认领码都保留。
- 有待重试的清除、未结算的投递、正在运行的 Agent、Codex 或视频任务，或者某个插件的数据归属无法核对时，先处理完再用同一认领码绑定。
- 副账号绑定前签发的网页登录码和登录会话作废，绑定后在任一端用 `/pendo web token` 重新取登录码。

**换主账号**

- 原主账号的全部数据和定时任务搬到新主账号名下，其余副账号跟着绑定到它。搬移和合并用同一套规则，失败时整次撤回。
- 各端的网页登录、Pendo 小组件令牌和日历订阅照常可用，看到的仍是同一份数据。原主账号还没用掉的认领码作废。
- 有投递、Agent、Codex 或视频任务正在进行时，等它们结束后再换。

**绑定之后**

- 两端共享私聊记忆、活跃节律、账本、Agent 和 Pendo。任一端私聊执行 `/xc reset` 都会清理共同的私聊范围。
- 即时回复和用户请求的视频回话发回请求端。视频回话在起草前后和最终确认时核对绑定，绑定已解除就不再发送。
- 个人定时推送全部发往主账号，包括 Agent 任务结果、Pendo 提醒、周期简报和主动私聊。例如主账号是 QQ 时，从 Telegram 创建的日程也提醒到 QQ。主通道离线时，各任务按自己的投递失败规则处理。
- 群任务按指定通道和群地址发送。
- 在任一端执行 `/pendo web token`，登录码发回该私聊。

部署者也可以在顶层设置 `identity_links`，默认是空对象。键是副账号，值是主账号，都写成 `channel_id:peer_id`，例如 `{"telegram:987654321": "qq:123456"}`。重复、指向自己或连成链（主账号又是别人的副账号）的映射，配置校验不通过。映射和已有的 `/link` 绑定冲突时，应用启动失败。这种绑定只能改配置后重启来解除或换主账号。副账号已有个人数据或定时任务时，静态映射会阻止启动，请先移除映射，再用认领码合并。留有数据但没有加载的插件无法核对，启动时只记一条警告。

绑定通过 SQLite 回滚日志协调身份库、Pendo 和 QingPet。进程中断后，启动时按 `data/identity.recovery` 恢复文件或保留已提交的变更。请限制数据目录的访问权限。

### 运行时与数据

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `max_concurrency` | integer | `5`，`1..1024` | Dispatcher（消息分发器）全局最多同时处理多少条消息 |
| `data_root` | path string | `"data"` | 插件运行数据的根目录。空字符串或含 NUL 字符时，配置校验不通过 |
| `enable_plugin_schedules` | boolean | `true` | 启用插件清单中的定时任务 |
| `session_timeout` | number | `300`，`0.001..604800` | Session（多轮会话）默认空闲多少秒后超时 |

`data_root` 可以写相对路径或绝对路径。相对路径从运行目录算起。运行目录由 `--root` 指定，没有指定时，从源码运行就是源码目录，安装 wheel 后就是当前目录。不写这个字段时，数据放在运行目录下的 `data/`。数据目录必须放在 `plugins/` 源码目录之外，否则启动失败。每个插件使用 `data_root/<plugin_name>/`。

> [!WARNING]
> 用 `--root` 做隔离测试前，先检查测试配置里的 `data_root`。绝对路径不跟随 `--root`，如果它指向正式数据，测试就会改动那里。建议写成隔离目录的绝对路径，并在启动前核对。

插件源码及清单在启动时加载。

### 用户的定时任务

用户在私聊或群里让小青以后再办的事，保存在 `data_root/user_schedules.json`，用法见[用户的定时任务](03-plugin-development.md#用户的定时任务)。想调整每个人能排多少条、多久运行一次时，改 `user_schedules`。没写的项使用默认值。写了其他字段、类型不对或数值超出范围时，配置校验报错。

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `user_schedules.max_per_user` | integer | `10`，`1..100` | 每人最多同时排多少条，私聊和各个群里排的合在一起算，也包括任务安排自己再次运行的 |
| `user_schedules.min_interval_minutes` | number | `10`，`1..10080` | 一次性任务最早排在几分钟以后。重复任务的相邻两次至少隔这么久 |
| `user_schedules.max_runs_per_day` | integer | `100`，`1..10000` | 所有人每天合计最多运行几次，日期按配置时区计算。次数用完后，重复任务跳过这一次，一次性任务留着等下次重排 |
| `user_schedules.catch_up_hours` | number | `12`，`0..168` | 停机时错过的一次，如果恢复时还没超过这么多小时就补跑，更早的不补。进程启动时按配置的时区重排日程表 |

启动时 `enable_plugin_schedules` 为 `false`，用户的定时任务也不会排进调度器，日程表原样保留。

### 网页服务

Pendo、“小青”页和小青观测站的网页都由 Core 提供。插件在 `plugin.json` 的 `web` 里声明站点：声明了 `path` 的是需要登录的站点，这些站点共用一个端口和一套登录；声明了 `public` 的是公开站点，各用 `plugins.<插件名>.web_port` 配置的端口。示例配置把端口接着 `web.port` 往后排，方便反向代理或内网穿透逐个转发。

```json
{
  "web": {"enabled": true, "host": "127.0.0.1", "port": 12001, "secure_cookie": false}
}
```

| 路径 | 默认值与范围 | 说明 |
|---|---|---|
| `web.enabled` | `true` | 是否提供网页，包括观测站 |
| `web.host` | `"127.0.0.1"` | 所有网页的监听主机，不能为空 |
| `web.port` | `12001`，`1..65535` | 需要登录的页面用的端口。Pendo 在 `/`，“小青”页在 `/xiaoqing/` |
| `web.secure_cookie` | `false` | 是否给登录 Cookie 加上 Secure（浏览器只在安全连接中发送）。用 HTTPS 部署时设为 `true` |

端口被占用时只有对应的网页打不开，聊天照常工作，原因写在日志的 `web.start_failed` 里。某个站点建不起来记 `web.site_failed`，两个站点声明了同一个路径记 `web.path_taken`，机器人照常运行。公开站点没写 `web_port` 或写成 `0` 时不启动，日志记 `web.port_missing`；其他超出 `1..65535` 或不是整数的值记 `web.start_failed`。观测站的端口见 [XiaoQing Life 的配置字段](../plugins/xiaoqing_life/README.md#配置字段)。

> [!WARNING]
> `web.host` 不是本机地址时，必须把 `web.secure_cookie` 设为 `true`，否则配置检查不通过，小青不会启动。局域网或公网访问要使用 TLS 反向代理，`secure_cookie` 本身不会为连接加密。

反向代理可以把各个站点放在子路径下，例如 `/pendo/` 转到 `12001`、`/life/` 转到 `12002`，去掉前缀后整段转发即可。同一个域名下的页面在浏览器看来是同一个网站，观测站加载的脚本也能读到已登录的 Pendo 数据，所以 `plugins.xiaoqing_life.live2d_widget_url` 只填自己信任的脚本。要完全隔开，就给观测站单独用一个子域名。

登录码有效期为 7 天，只能兑换一次。登录后的浏览器会话也有效 7 天，各页面通用。登录码和会话只保存摘要，放在 `data_root/identity.sqlite3`。

### Windows 生产启动

Windows 上用 `scripts/run-bot.vbs` 启动监控器 `scripts/run-bot-monitor.ps1`。监控器每 10 秒检查一次 Bot 和 NapCat，不在运行就启动。Bot 退出后，监控器等一段时间再启动它：第一次等 10 秒，连续退出时每次翻倍，最长 300 秒，稳定运行 300 秒后重新从 10 秒算起。监控器按仓库路径命名一个互斥量（同一仓库共用的锁），保证每份部署只运行一个。Bot 的标准输出和错误输出分别写进 `logs/bot-monitor.log` 和 `logs/bot-monitor-error.log`，NapCat 的写进 `logs/napcat-monitor.log` 和 `logs/napcat-monitor-error.log`，每个文件最大 10 MB，保留 5 份。

要换 NapCat 登录账号，或指定 Bot 子进程使用的 MKL（数学计算库）线程层时，改下面两项。新值在下次启动监控链时生效。

| 字段 | 类型 | 默认值 | 用途 |
|---|---|---|---|
| `channels.<channel_id>.napcat_account` | string | `""` | 非空时作为位置参数传给 NapCat。只能有一个 OneBot 通道设置它，多于一个时监控器报错退出 |
| `mkl_threading_layer` | string | `""` | 非空时设置环境变量 `MKL_THREADING_LAYER`，Bot 子进程继承它 |

存在 OneBot 通道时，监控器会一并看护 NapCat，默认路径是仓库旁边的 `NapCat.Shell\NapCatWinBootMain.exe`，可以用 `-NapCatPath` 指定。NapCat 由别处启动时，给监控脚本加 `-DisableNapCat`。监控脚本调用当前 `PATH` 中的 Python，解释器和依赖由你的部署环境管理。

按下面的顺序改：

1. 双击 `scripts/stop-bot.vbs`。它会用监控器的 `-Stop` 模式停止监控器、Bot 和 NapCat。
2. 等完成提示出现后，保存修改过的 `config/config.json`。
3. 双击 `scripts/run-bot.vbs` 重新启动。

停服时，脚本先停监控器，再拿到互斥量，新的监控器就启动不了，然后停止 Bot 和 NapCat 及其子进程。脚本按进程名和命令行里的绝对路径识别进程，只处理这份仓库的。

进程如果是由提升权限的 SSH、计划任务或管理员终端启动的，普通桌面入口可能读不到它的命令行，这时会弹出一次 UAC 提示。获得权限后，停止脚本重新识别并停止这份部署的进程。

---

## 插件执行配置

Core 在启动时读取 `plugin_execution`。可在 `overrides.<plugin_name>` 下单独指定插件策略，`<plugin_name>` 写插件名，和 `plugin.json` 的 `name` 一样是小写 ASCII 的 Python 标识符。

| 字段 | 类型 | 默认值与范围 | 执行行为 |
|---|---|---|---|
| `timeout_seconds` | number | `60`，`0` 或 `0.1..86400` | 单次调用的等待及执行时限，单位为秒。设为 `0` 可关闭时限 |
| `parallel_limit` | integer | `4`，`1..1024` | 并行插件可同时执行的调用数，串行插件每次执行一个 |
| `admission_queue_limit` | integer | `64`，`0..10000` | 等待执行的调用上限，`0` 表示只接收能立即执行的调用 |
| `drain_timeout_seconds` | number | `5`，`0.1..3600` | 停机时，所有插件和同步线程池一共最多等多少秒收尾。只能写在 `plugin_execution` 顶层，写进 `overrides` 时配置校验不通过 |
| `global_sync_queue_limit` | integer | `256`，`1..100000` | 全局同步任务预算，由所有插件共享，只能写在 `plugin_execution` 顶层，不能写进 `overrides` |

前三项既可以写在 `plugin_execution` 顶层作为所有插件的默认值，也可以写在 `overrides.<plugin_name>` 里。字段不能写成 `null`，不想改就省略。队列满时命令会收到繁忙提示。超时会取消异步调用；同步线程实际退出后才释放占用的名额。`codex`、`jupyter`、`qingssh` 和 `shell` 声明了 `execution_timeout_exempt`，默认不限时（相当于 `timeout_seconds` 为 `0`），可以用 `overrides` 改。停机时 Core 停止接纳新调用，等待已接纳的工作，并执行插件的 `shutdown(context)`。

---

## 日志配置

想看更详细的日志、减少某个库的输出，或者改日志保留时间时，修改顶层 `logging` 对象。日志输出在进程启动时创建，改完这一节都要重启主进程：

```json
{
  "logging": {"level": "INFO", "levels": {}, "console": true, "file": true, "keep_days": 5}
}
```

| 字段 | 类型 | 默认值与范围 | 说明 |
|---|---|---|---|
| `level` | string | `"INFO"`；`DEBUG`、`INFO`、`WARNING`、`ERROR`、`CRITICAL` | Core、插件、脚本和进程入口的日志级别。第三方库的规则见下文[级别](#级别) |
| `levels` | object | `{}` | 按 logger（日志来源）的名字单独设级别，取值同 `level` |
| `console` | boolean | `true` | 是否输出到标准输出 |
| `file` | boolean | `true` | 是否写入 `logs/xiaoqing.log`。和 `console` 都关闭时，不输出任何日志 |
| `keep_days` | integer | `5`，`1..365` | 轮转后最多保留几份历史文件 |

`logging` 里有其他字段、级别名不是大写，或者 `keep_days` 超出范围时，配置校验报错。启动后，找到 `日志系统初始化完成 level=… dir=… keep_days=…` 这一行，核对实际使用的设置，没有文件日志时 `dir` 是 `-`。读到配置之前，进程入口只向控制台输出 `INFO` 及以上级别的日志，行格式和控制台日志相同。读到配置后，再换成这里设置的输出位置。

文件日志只有 `logs/xiaoqing.log`，位于运行目录下。它每天午夜轮转一次，保留 `keep_days` 份历史文件。标准输出是终端时，控制台日志按级别着色。标准输出重定向到文件或管道时，日志不着色。

Windows 生产启动链会把 Bot 的标准输出另存为 `logs/bot-monitor.log`。生产配置应设 `"console": false`，读到配置后的每条日志就只写一份。读到配置之前写到控制台的几行，例如[启动时读不到有效配置](#启动时读不到有效配置)的诊断，只在 `bot-monitor.log` 里。

### 级别

多数时候只要设 `level`。它管理项目自己的 logger：`core`、`plugins`、`scripts`，以及进程入口的 `main`、`__main__`。其他 logger 都算第三方库，默认使用 `WARNING`。`level` 比 `WARNING` 更严格时，第三方库也使用 `level`。

只想调整某一部分时，在 `levels` 里写它的 logger 名，项目和第三方库都能调高或调低。写 logger 名的前缀，就会作用于它下面的所有模块：

- Core 模块写 `core.<模块>`。
- 插件模块写 `plugins.<插件名>.<模块>`。
- 第三方库写库自己的 logger 名。

例如，`{"plugins.xiaoqing_chat": "WARNING", "core.sdk.ai": "DEBUG"}` 只显示聊天插件的警告及更严重的日志，同时打开 AI 调用参数的 DEBUG 日志。`{"websockets": "DEBUG"}` 打开 websockets 库自己的 DEBUG 日志。

### 日志行

文件里的一行日志是这样：

```text
2026-11-16 09:30:12 [INFO] [3f9a1c2e] plugins.hello.main (main.py:42): fetch.done status=ok items=3
```

控制台里的行不带 `(文件名:行号)`。第二个方括号里是 request ID，用来把同一次请求的日志串起来。每条入站消息和每次定时任务运行各有一个，不属于任何请求的行显示 `-`。

后面的消息由事件名和字段组成，哪些字段显示原值见[插件开发指南的日志与指标](03-plugin-development.md#日志与指标)。消息正文、账号、路径和凭据都写成 `<redacted>`。异常只记类型和位置，不记异常消息和回溯，类型名单独占一行。消息里的换行和控制字符写成 `\n`、`\r`、`\xNN`。消息超过 4000 个字符时会截断，并注明多出多少个字符。

第三方库的日志不使用 `LogEvent`。库代码给消息模板传了参数时，整条消息写成 `<redacted>`，没有传参数时原样写出。

### 未捕获的异常

没有代码处理的异常，也会写成普通日志事件，带 `error=…` 和 `error.at=…`：

| 事件 | logger 与级别 | 什么时候出现 |
|---|---|---|
| `process.uncaught` | `core.shared.log`，CRITICAL | 主线程里有异常没有处理 |
| `thread.uncaught` | `core.shared.log`，ERROR | 其他线程里有异常没有处理 |
| `process.unraisable` | `core.shared.log`，ERROR | 析构函数、垃圾回收等位置的异常无法继续向外抛出 |
| `asyncio.unhandled` | `asyncio`，ERROR | 事件循环里有异常没人处理，或有任务、连接没有正常关闭。没有异常时不带 `error` |

启动或运行因异常结束时，进程入口会记一条 CRITICAL 级的 `process.failed`，然后以退出码 1 结束。

磁盘已满，或日志文件被别的进程占用时，写不出去的日志会丢弃，不影响小青运行。

---

## AI/VLM 注册表

AI 配置都写在 `config/config.json` 顶层的 `ai` 里，分三节：

- `ai.providers` 写每家模型服务的接口地址和代理。
- `ai.models` 给常用的模型起简称，并写明它能不能看图、默认用哪个思考档位。这一节可以省略。
- `ai.routes` 写每项任务按什么顺序尝试哪些模型。

每家服务的密钥写在 `config/secrets.json` 的 `ai.providers.<name>.api_key`。手动修改文件后，重启进程加载新配置。`ai` 块启动时不检查，Core 在使用 route 时才检查，写错的调用会报配置错误。

Provider 名、模型简称和 route 名由字母、数字、下划线、点和连字符组成，以字母或数字开头，最长 128 个字符。下面的示例里，`chat`、`reasoning`、`vision`、`agent`、`triage` 和 `embedding` 是全局 route，各插件里同名的任务都用它们；`pendo.parse` 只给 Pendo 的 `parse` 任务用。简称 `gpt-terra` 写了 `"thinking": "none"`，`chat`、`triage` 这些 route 用它时思考关闭；`agent` 写的 `gpt-terra@medium` 盖过简称里的档位，开 `medium` 档思考。`embedding` 直接写了模型标识。

```json
{
  "ai": {
    "providers": {
      "openai": {"api_base": "https://api.openai.com/v1"},
      "deepseek": {"api_base": "https://api.deepseek.com"},
      "zhipu": {"api_base": "https://open.bigmodel.cn/api/paas/v4"}
    },
    "models": {
      "gpt-terra": {"model": "openai/gpt-6.1-terra", "vision": true, "thinking": "none"},
      "deepseek-flash": "deepseek/deepseek-flash",
      "glm-5.2": "zhipu/glm-5.2@on"
    },
    "routes": {
      "chat": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "vision": "gpt-terra",
      "agent": ["gpt-terra@medium", "deepseek-flash"],
      "triage": ["gpt-terra", "deepseek-flash"],
      "embedding": "openai/text-embedding-3-small",
      "pendo.parse": ["deepseek-flash", "glm-5.2"]
    }
  }
}
```

### Provider

Provider 是提供模型接口的服务。`ai.providers.<name>` 接受下面三个字段，写了别的字段时，用到这个 Provider 的调用报配置错误：

| 字段 | 类型 | 默认值 | 规则 |
|---|---|---|---|
| `api_base` | absolute HTTP(S) URL | 必填 | 写完整的协议和主机，不能包含凭据、query 和 fragment |
| `proxy` | absolute HTTP(S) URL or empty string | `""` | 只给这个 Provider 使用的代理，可以不设 |
| `api` | `openai`、`deepseek`、`zhipu` 或 `openai_chat` | 自动识别 | 这家接口的协议家族。Core 按它决定请求路径、输出上限的字段名和表达思考的字段，见[思考档位](#思考档位) |

省略 `api` 时，Core 先看 Provider 名：名字是 `openai`、`deepseek` 或 `zhipu` 时就是同名的家族。名字对不上时再看 `api_base` 的主机：`openai.com`、`deepseek.com`、`bigmodel.cn` 和它们的子域名分别对应 `openai`、`deepseek`、`zhipu`。其余的接口都是 `openai_chat`，也就是通用的 OpenAI 兼容接口。经自建网关转发某一家的接口时，用 `api` 写明家族。

`openai` 家族的对话请求发到 `<api_base>/responses`，其余家族的发到 `<api_base>/chat/completions`。语音转写发到 `<api_base>/audio/transcriptions`，向量请求发到 `<api_base>/embeddings`。

### 模型

模型标识有两种写法，末尾都可以带 `@<思考档位>`：

- `<provider>/<上游模型名>`，例如 `deepseek/deepseek-flash`、`openai/gpt-6.1-terra@medium`。第一个斜杠之前是 `ai.providers` 中的名称，之后的部分原样发给上游，可以包含冒号和斜杠。
- `ai.models` 里的简称，例如 `gpt-terra`、`gpt-terra@medium`。

`ai.models.<简称>` 的值是一个 `<provider>/<上游模型名>` 字符串（末尾可带 `@<思考档位>`），或者一个对象。对象接受下面的字段，写了别的字段时，用到这个简称的调用报配置错误：

| 字段 | 类型 | 规则 |
|---|---|---|
| `model` | string | 必填，`<provider>/<上游模型名>`，末尾可带 `@<思考档位>` |
| `vision` | boolean | 默认 `false`。模型能直接看图时设为 `true` |
| `thinking` | boolean 或思考档位 | 可以不写。`true` 等同 `on`，`false` 等同 `none` |
| `request_defaults` | object | 每次请求这个模型都带上的附加字段，用来写上游接口的私有参数。不能写 `model`、`messages`、`stream`、`temperature`、`top_p`、`max_tokens`、`tools` 和 `tool_choice` |

直接写在 route 里的 `<provider>/<上游模型名>` 只接收文字，要让模型看图，就给它起一个带 `"vision": true` 的简称。语音转写和向量各有专用的接口，这两类 route 直接写模型标识即可，例如 `"transcription": "openai/gpt-transcribe"`。

同一个上游模型只要定义一次，各条 route 用 `@<思考档位>` 选自己的档位。登记成简称的模型不写进 route 也能单独选用：插件调用时传 [`pinned_model`](05-api-reference.md#ai-capability)，Bot 管理员在聊天里用 [`/agent model`](../plugins/xiaoqing_agent/README.md#办事会话) 给自己的办事会话固定模型。

### 思考档位

思考档位有七种写法：`none` 和 `off` 关闭思考，`on` 开启思考但不指定强度，`low`、`medium`、`high`、`xhigh` 开启思考并指定强度。一个模型的档位可以写在三处，Core 取最先写明的一处：route 里模型标识末尾的 `@<档位>`、简称条目的 `thinking`、简称条目 `model` 末尾的 `@<档位>`。三处都没写时，这个模型没有档位，各家接口的处理见下表。

各家接口表达思考的字段不同，Core 按 Provider 的协议家族填写。route 里的输出上限统一写 `max_tokens`，Core 发请求时换成这一家的字段：

| 协议家族 | 请求路径 | 没写档位 | `none`、`off` | `on` 或具体强度 | 输出上限字段 |
|---|---|---|---|---|---|
| `openai` | `/responses` | 不带 `reasoning`，上游按模型的默认处理 | 带 `"reasoning": {"effort": "none"}` | 带 `"reasoning": {"effort": "<强度>"}`，`on` 按 `medium` | `max_output_tokens` |
| `deepseek` | `/chat/completions` | 带 `"thinking": {"type": "disabled"}` | 同没写档位 | 带 `"thinking": {"type": "enabled"}`；`low`、`medium`、`high` 另带 `"reasoning_effort": "<强度>"` | `max_tokens` |
| `zhipu` | `/chat/completions` | 带 `"thinking": {"type": "disabled"}` | 同没写档位 | 带 `"thinking": {"type": "enabled"}` | `max_tokens` |
| `openai_chat` | `/chat/completions` | 不带思考字段 | 同没写档位 | 带 `"reasoning_effort": "<强度>"`，`on` 按 `medium` | `max_tokens` |

经 Responses 接口请求时，Core 把消息和工具定义换成 Responses 的格式，再把响应换回 Chat Completions 的形状，插件按同一种结构读取正文、工具调用和用量。请求里的 `response_format` 换成 Responses 的 `text.format`。

思考开着的 OpenAI 模型不接受 `temperature` 和 `top_p`，所以 Core 只在档位是 `none` 或 `off` 时把这两项发给 `openai` 家族的模型。要让 route 的采样参数对一个 OpenAI 模型起作用，就给它写上 `none`，像示例里的 `gpt-terra`。有的 OpenAI 模型关不掉思考，写 `none` 时上游返回 400，这类模型不写档位，或者写 `low` 到 `xhigh` 中的一档。

`deepseek` 和 `zhipu` 家族没有 `xhigh` 这一档，写了时调用报配置错误。

组成请求时，Core 先写入上表的思考字段，再加入模型的 `request_defaults`，然后加入 route 的 `request_defaults`，后加入的覆盖同名字段。采样参数和输出上限先取 route 里的值，这次调用另外传了值时，以这次传入的为准。

### 插件 route

`ai.routes` 的每个键是一条 route，有两种写法：

- `<route>`，名字里不带点，例如 `chat`、`vision`：全局 route，各插件里叫这个名字的任务都用它。
- `<插件名>.<route>`，例如 `pendo.parse`：只给这个插件的这项任务用。

插件调用一条 route 时，Core 先找 `ai.routes["<插件名>.<route>"]`，没有时再找全局的 `ai.routes["<route>"]`，两处都没有时调用报配置错误。内置插件用到的 route 名见下面的默认值表。

route 的值是一个模型标识，或者按尝试顺序排列的非空列表，例如 `["deepseek-flash", "glm-5.2"]`。列表的首项是主模型，后续依次备用，各项互不重复。Core 会检查 route 里的模型是否支持任务所需的输入类型。

需要覆盖任务参数时，把 route 写成对象，用 `models` 字段写同样的内容。下例只调整记忆插件 `reasoning` 的单次请求超时，其他插件的 `reasoning` 用全局的那一条：

```json
{
  "ai": {
    "routes": {
      "chat": ["gpt-terra", "deepseek-flash"],
      "reasoning": ["gpt-terra", "deepseek-flash"],
      "xiaoqing_memory.reasoning": {"models": ["gpt-terra", "deepseek-flash"], "timeout_seconds": 90},
      "vision": "gpt-terra"
    }
  }
}
```

写成对象时，可以使用下面的字段。Core 按这个顺序取值：主配置里这条 route 写的值、插件声明的默认值、下表的 Core 默认值。全局 route 里写的值对每个用到它的插件都生效。

| 字段 | Core 默认值与范围 | 说明 |
|---|---|---|
| `models` | 必填 | 一个模型标识，或非空的模型标识列表 |
| `temperature` | 可选，`0..2` | 这条 route 的采样温度。`openai` 家族的模型只在思考档位是 `none` 时收到它和 `top_p`，见[思考档位](#思考档位) |
| `top_p` | 可选，`0..1` | 累积概率采样（nucleus sampling）的上限 |
| `max_tokens` | 可选，`1..1000000` | 最多输出多少 token |
| `timeout_seconds` | `30`，`0.1..600` | 一次上游请求最多用多少秒 |
| `total_timeout_seconds` | `max(timeout, 60)`，`0.1..1800` | 包括重试和备用模型在内，最多用多少秒 |
| `max_retry` | `1`，`0..10` | 每个模型最多重试几次 |
| `retry_interval_seconds` | `0.5`，`0..60` | 第一次重试前等多少秒，后续按指数增加 |
| `fallback_on` | 见下表 | 遇到哪些类别的错误时换用下一个模型。只能写下表出现的类别 |
| `request_defaults` | `{}` | 这条 route 每次请求附加的字段，规则同模型的 `request_defaults` |

插件在代码里用 `declare_route_defaults` 声明默认值。内置插件的默认值如下，第一列也是这条 route 在 `ai.routes` 里的专属键：

| 插件 route | 用途 | temperature / top_p | max_tokens | 单次 / 总超时（秒） | 重试 |
|---|---|---|---|---|---|
| `xiaoqing_chat.chat` | 日常回复 | 0.8 / 0.6 | 768 | 15 / 60 | 1 |
| `xiaoqing_chat.reasoning` | 数值或公式类回复、生活记录抽取、表达与黑话学习、每天的生活小事 | 0.6 / 0.9 | 2048 | 15 / 45 | 1 |
| `xiaoqing_chat.vision` | 读图 | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_chat.embedding` | 群友说法的语义向量。可以不配，不配时聊天按字面挑说法 | — / — | — | 10 / 20 | 1 |
| `xiaoqing_agent.agent` | 办事执行 | 0.2 / — | — | 180 / 900 | 3，间隔 2 秒起 |
| `xiaoqing_agent.triage` | 分流 | 0.1 / — | — | 15 / 20 | 1 |
| `xiaoqing_agent.vision` | `read_image` 读本地图片 | 0.2 / — | 800 | 20 / 60 | 1 |
| `xiaoqing_life.reasoning` | 消化、研究、睡前整理、看视频的分段摘要和看完的整理 | 0.6 / 0.9 | 2048 | 30 / 120 | 1，间隔 1 秒 |
| `xiaoqing_life.vision` | 梗图判定、视频截图描述 | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_life.transcription` | 视频语音转写 | — / — | — | 45 / 100 | 1，间隔 1 秒 |
| `xiaoqing_memory.reasoning` | 夜间整理：写笔记、并页面、核对 | 0.3 / 0.9 | 3000 | 60 / 180 | 1，间隔 2 秒 |
| `pendo.parse` | 自然语言解析 | 0.3 / — | 1000 | 30 / 60 | 1，间隔 1 秒 |
| `xiaoai.plan` | 米家操作规划 | 0 / — | 1600 | 25 / 28 | 0 |
| `ads_paper.summary` | 论文摘要 | 0.7 / — | 1200 | 60 / 90 | 0 |

要查看实际的调用参数，在 `logging.levels` 里写 `{"core.sdk.ai": "DEBUG"}`，重启后查看 `ai.request.settings` 日志。它会记录选用的插件、route、route 里写的模型标识（`profile`）、采样值、输出 token 上限、单次请求超时、重试次数和间隔。日志只记录这些调用参数，不记录密钥和消息正文。

### Provider secret

给每个 Provider 准备一个 API Key，并写进 `config/secrets.json`：

```json
{
  "ai": {
    "providers": {
      "deepseek": {
        "api_key": "replace-with-provider-key"
      }
    }
  }
}
```

每个 API Key 的路径都是 `secrets.ai.providers.<provider_name>.api_key`。

AI Service 先调用 route 中第一个有密钥的模型，再根据错误决定是否重试或换模型：

| 错误类别 | 在当前模型上重试吗 | 默认会换用下一个模型吗 |
|---|---|---|
| `transport`、`timeout`、`rate_limit`、`server_error`、`invalid_response`、`empty_response` | 会，最多按 `max_retry` 重试 | 重试用完后会 |
| `model_unavailable` | 不会 | 会 |
| `request_timeout`、`conflict` | 会，最多按 `max_retry` 重试 | 不会，需要时写进 `fallback_on` |
| 认证、权限、请求参数和配置错误 | 不会 | 不会，直接交给发起调用的插件处理 |

上游返回 404（没有这个模型）或 402（账户欠费）时归为 `model_unavailable`：这个模型眼下用不了，重试也没有用，所以直接换下一个。

上游返回 413，或者返回 400 且正文说的是上下文超长时，归为 `request_too_large`。它属于请求参数错误，不重试也不换模型，由发起调用的插件缩短内容后再试。其余的 400 归为 `invalid_request`；400 的正文读不出来时（压缩格式不支持、正文过大），和别的读不出的响应一样归为 `invalid_response`。

一次响应的正文传输时最多 2 MiB，解压后最多 4 MiB，超出时归为 `invalid_response`。

`total_timeout_seconds` 限制一次 route 调用的总时间，包括重试等待和备用模型的调用，用完后调用以 `route_timeout` 失败。

没有 Provider 的凭据块、没有 `api_key`，或者密钥为空字符串、只有空白时，对应模型暂时不可用。发请求前，Core 会按顺序跳过它们，可选模型列表里也只显示可用模型。固定使用一个缺少密钥的模型，或者整条 route 都没有可用密钥时，调用会报配置错误。

地址无效、简称没有在 `ai.models` 里定义、模型标识里的 Provider 没有在 `ai.providers` 里定义、思考档位写错，或密钥类型错误时，调用会报配置错误。route 里任何一个模型不支持这次要用的输入类型时也会报错，Core 不会跳过它。

---

## 插件配置命名空间

每个插件有自己的设置位置，不同插件的同名字段不会互相影响。公开设置写在：

```text
config.plugins.<plugin_name>
```

token、密码等敏感设置写在：

```text
secrets.plugins.<plugin_name>
```

例如 `plugins.chat.daily_user_limit`，在 `config.json` 里要写成 `plugins` 下的 `chat` 对象，再在里面写 `daily_user_limit`。下面的“路径”都按这种方式对应到 JSON 的层级。没有特别说明时，它们写在 `config.json` 里。重启后插件读取新的公开配置。

插件代码用这些接口读取自己的设置：

```python
# 按点分路径读单个字段，或一次取完整只读快照保证同一 revision
context.get_config("path.to.value")
context.get_secret("path.to.value")
context.get_settings_snapshot()
```

### 只属于这个部署的设置

群号、用户标识、服务器地址和本机路径因部署而异，写在 `config/config.json` 里，凭据写在 `config/secrets.json` 里。`plugin.json`、插件目录和小青的行为文件随仓库发布，不写真实部署信息。部署机上的这些文件应与仓库版本一致。

| 路径 | 什么时候写 |
|---|---|
| `plugins.<插件名>.schedules.<任务 ID>.group_ids` | 给一个定时任务单独指定目标群时写。它优先于 `plugin.json` 中的设置和 `default_group_ids`，见[调度字段](03-plugin-development.md#调度字段) |
| `plugins.minecraft.servers.<配置名>` | 连接 Minecraft 服务器时写，字段见 [Minecraft](../plugins/minecraft/README.md#配置) |
| `plugins.xiaoqing_chat.<字段>` | 只在当前部署里修改 `xiaoqing_config.json` 中的同名字段时写，逐层合并 |

每个定时任务按自己的 ID 取目标群，互相独立。同一个插件里有几个任务要在同一批群里工作时，每个任务都要写同样的 `group_ids`。例如 `xiaoqing_chat.proactive` 和每分钟运行一次的 `xiaoqing_chat.urgent_proactive`：

```json
{
  "plugins": {
    "xiaoqing_chat": {
      "schedules": {
        "xiaoqing_chat.proactive": {"group_ids": ["qq:987654321"]},
        "xiaoqing_chat.urgent_proactive": {"group_ids": ["qq:987654321"]}
      }
    }
  }
}
```

用 `scripts/sync_to_remote.sh` 同步时，本机的 `config/config.json` 会覆盖部署机上的那份。如果本机漏写了某个任务的 `group_ids`，任务不会停，会改发到 `plugin.json` 里的群。那里也没写时，就发到 `default_group_ids` 里的群。

所以，同步脚本会先通过 SSH 只读取回部署机的 `config/config.json` 和各插件的 `plugin.json`，再用 `scripts/check_schedule_targets.py` 分别算出两边每个会投递的任务发到哪些群。比对只读取 manifest 中决定推送目标的内容：插件名、是否启用和定时任务，其他字段不参与校验。

> [!WARNING]
> `--apply` 会覆盖部署机的公开配置并删除过期源码。维护窗口内先停止部署机上的小青，同步完整文件后再启动。

首次使用前，创建 `scripts/sync_to_remote.local.sh`，在里面设置 `REMOTE_HOST` 和 `REMOTE_DIR`。这个文件只在本机，不进 Git。

1. 先预览。不带参数时也只预览，不会应用同步：

   ```bash
   ./scripts/sync_to_remote.sh --dry-run
   ```

2. 查看预览里列出的目标群变化。有不该出现的变化时，先改好本机的 `config/config.json`，再预览一次。

3. 停止部署机上的小青。目标群没有变化时，执行：

   ```bash
   ./scripts/sync_to_remote.sh --apply --confirm-delete
   ```

   目标群有变化时，上面的命令会拒绝同步。确认每处变化都符合预期后，加上 `--accept-target-changes`：

   ```bash
   ./scripts/sync_to_remote.sh --apply --confirm-delete --accept-target-changes
   ```

4. 同步完成后，启动部署机上的小青，检查日志和目标群。

比对在本机运行，默认使用 `python`。要换解释器，可以设置 `PYTHON_BIN`。

提交代码前，可以启用私有信息检查。`.githooks/pre-commit` 会运行 `.githooks/check_private.py`。待提交文件中出现下面的内容时，会拒绝提交：

- 本机 config 或 secrets 里的群号、账号、凭据和用户目录。
- `config/private_terms.txt` 里列出的词，每行一个，例如群友昵称。

报错只列文件和字段路径，不显示具体值。文本文件检查完整内容。图片、PSD 等二进制文件按字节检查，覆盖元数据中常见的 UTF-8 和 UTF-16 写法。命中内容前后紧挨着字母或数字时不算，这样可以避开压缩像素数据中碰巧出现的片段。

克隆仓库后执行一次下面的命令，启用检查：

```bash
git config core.hooksPath .githooks
```

想检查全部文件时，运行：

```bash
python .githooks/check_private.py --all
```

### Core 插件选择

想换用另一个闲聊插件时，改下面这项：

| 路径 | 示例 | 说明 |
|---|---|---|
| `plugins.smalltalk_provider` | `"xiaoqing_chat"` | 指定已加载的闲聊插件 ID。省略时使用 `default_chat` 提供方。指定的插件不可用时普通消息保持静默 |

### 插件配置索引

下表列出需要配置才能使用的插件，以及字段、默认值和范围的说明位置。route 写在顶层的 `ai.routes` 里，写法和调用参数默认值见上文[插件 route](#插件-route)。其余路径都是 `config.json` 里 `plugins.<插件名>` 下的字段，密钥路径见 [Secrets](#secrets)。

| 插件 | 要配置什么才能用 | 说明 |
|---|---|---|
| `xiaoqing_chat` | route `chat`、`reasoning`、`vision`，可选 route `embedding` 和字段 `ai.model_aliases` | [配置模型路由](../plugins/xiaoqing_chat/README.md#2-配置模型路由)、[行为配置](../plugins/xiaoqing_chat/README.md#行为配置) |
| `xiaoqing_agent` | `enabled` 设为 `true`，route `agent`（模型要支持工具调用），可选 route `vision`、`triage`，以及决定 Bot 管理员的任务能用哪些技能目录的 `system_skills`、`skill_dirs` | [XiaoQing Agent](../plugins/xiaoqing_agent/README.md#开启)、[技能和项目约定](../plugins/xiaoqing_agent/README.md#技能和项目约定) |
| `xiaoqing_life` | `enabled` 设为 `true`，route `reasoning`，可选 route `vision`、`transcription`；观测站端口 `web_port` | [XiaoQing Life](../plugins/xiaoqing_life/README.md#配置字段)、[观测站](../plugins/xiaoqing_life/README.md#小青观测站) |
| `xiaoqing_memory` | 默认开启；整理夜间记忆要配置 route `reasoning` | [XiaoQing Memory](../plugins/xiaoqing_memory/README.md#配置字段) |
| `xiaoqing_companion` | `default_on` 决定默认打开哪些账本 | [XiaoQing Companion](../plugins/xiaoqing_companion/README.md#配置) |
| `chat` | 每日额度 `daily_user_limit`、`daily_global_limit` | [Chat](../plugins/chat/README.md#配置与凭据) |
| `pendo` | 可选 route `parse` 和字段 `web_demo_enabled` | [插件设置](../plugins/pendo/README.md#插件设置) |
| `wechat_secretary` | `enabled` 设为 `true`，route `triage`，secrets 里的 `owner_qq` 和 `token`，本机另有一份配置 | [远端小青](../plugins/wechat_secretary/README.md#远端小青)、[Windows 本机](../plugins/wechat_secretary/README.md#windows-本机) |
| `ads_paper` | 可选 route `summary` | [ADS Paper](../plugins/ads_paper/README.md#配置与凭据) |
| `xiaoai` | 自然语言控制设备要配置 route `plan` | [米家设备与小爱桥接](../plugins/xiaoai/README.md#使用条件) |
| `arxiv_filter` | 可选 `offer_scopes`、`offer_keywords` | [论文反馈与主动素材](../plugins/arxiv_filter/README.md#论文反馈与主动素材)、[插件配置](../plugins/arxiv_filter/README.md#插件配置) |
| `github` | `offer_scopes`、`offer_keywords` | [主动素材](../plugins/github/README.md#主动素材) |
| `apod` | `offer_scopes` | [递给主动素材账本](../plugins/apod/README.md#递给主动素材账本) |
| `twitter` | `offer_scopes` | [主动素材](../plugins/twitter/README.md#主动素材) |
| `qingssh` | 输出和归档上限；服务器索引在 `data/qingssh/servers.json` | [输出预算](../plugins/qingssh/README.md#输出预算)、[服务器配置](../plugins/qingssh/README.md#服务器配置) |
| `codex` | 队列、超时、输出、图片、沙箱和审批 | [基础配置](../plugins/codex/README.md#基础配置)、[资源预算](../plugins/codex/README.md#资源预算) |
| `shell` | 终端运行方式 `terminal.backend`、`terminal.executable` | [终端配置](../plugins/shell/README.md#终端配置) |
| `smalltalk` | `voice_probability` | [语音概率](../plugins/smalltalk/README.md#语音概率) |
| `minecraft` | `servers.<配置名>` 的 `host`、`port`、`log_file` | [配置](../plugins/minecraft/README.md#配置) |

`arxiv_filter`、`github`、`apod` 和 `twitter` 的 `offer_scopes` 里写主动素材账本的会话范围键，例如 `u-2-qq-gezdg` 或 `g-2-qq-gq2tm`，只写在本机配置里。其余插件的配置和数据位置见[插件使用手册](09-plugins.md)里各插件小节末尾的 README 链接。

---

## Secrets

接入新服务、更换密钥或管理员时，改 `config/secrets.json`。先用下面的表找到字段，再按[应用配置更改](#应用配置更改)里的步骤更新。

Core 使用这些顶层字段：

| 字段 | 用途 |
|---|---|
| `channels.<channel_id>.onebot_token` | OneBot 主动 WebSocket 与 HTTP Action 的 Bearer token |
| `channels.<channel_id>.inbound_token` | OneBot 和 Generic 入站的 Bearer token |
| `channels.<channel_id>.outbound_token` | Generic 通道通过 `action_url` 发出站动作时的 Bearer token |
| `channels.<channel_id>.bot_token` | Telegram 机器人令牌 |
| `channels.<channel_id>.webhook_secret_token` | Telegram Webhook 的校验令牌 |
| `channels.<channel_id>.admin_user_ids` | 该通道的管理员原始用户标识 |
| `admin_user_ids` | Bot 管理员的完整账号列表 |
| `ai.providers.<name>.api_key` | AI Provider 的 API Key |
| `plugins.<name>` | 插件的私有凭据 |

填写时注意：

- 启用 Inbound 监听时，`inbound_token` 要使用高熵字符串，也就是足够长的随机值，且不能为空。
- `onebot_token` 要和 OneBot 中设置的 token 一致。双方约定匿名连接时，两边都留空。
- `admin_user_ids` 使用完整账号列表，例如 `["qq:123456789", "telegram:987654321"]`。绑定的账号里有任意一个在名单里，整组都是管理员，见[绑定同一人的账号](#绑定同一人的账号)。手工编辑时应保留正确的通道名和账号格式，通道名不在 `channels` 里时 `/set_secret` 会拒绝。

示例 secrets 里有这些插件字段。各字段的含义和格式见对应插件的 README：

| 路径 | 说明 |
|---|---|
| `plugins.flickr` | [Flickr](../plugins/flickr/README.md#使用条件) |
| `plugins.wolframalpha` | [Wolfram\|Alpha](../plugins/wolframalpha/README.md#app-id) |
| `plugins.voice` | [Azure Voice](../plugins/voice/README.md#凭据与音色) |
| `plugins.chat` | [Chat](../plugins/chat/README.md#配置与凭据) |
| `plugins.twitter` | [Twitter 图片](../plugins/twitter/README.md#凭据配置) |
| `plugins.signin.yingshijufeng` | [影视飓风远端签到](../plugins/signin/README.md#凭据配置) |
| `plugins.ads_paper` | [ADS Paper](../plugins/ads_paper/README.md#配置与凭据) |
| `plugins.adnmb.uuid` | [A 岛订阅种子](../plugins/adnmb/README.md#配置与数据) |

另外 `plugins.minecraft.<配置名>` 是 RCON 密码，见 [Minecraft](../plugins/minecraft/README.md#配置)。`plugins.shell` 是命令启用列表，见 [Shell](../plugins/shell/README.md#命令启用与超时)。`plugins.codex` 与公开设置有同名字段时，Codex 使用 secrets 里的值，见 [Codex](../plugins/codex/README.md#基础配置)。QingSSH 的密码由管理员命令 `/ssh add` 写入自己的 secret 命名空间，见 [QingSSH](../plugins/qingssh/README.md#服务器配置)。

生产环境使用随机的高熵 token，并通过文件权限、备份策略和主机访问控制保护 secrets 文件。反向代理还可以增加来源限制、速率限制和外层认证。

---

## 应用配置更改

管理员可以私聊更新现有密钥。手工修改配置或插件文件后重启服务。`/reload` 只会提示重启。

### 更换已有密钥

只换一项已有密钥时，可以在私聊中完成，不用编辑文件。下面以 Flickr API Key 为例：

1. 用管理员私聊小青，查看已有字段。目录只显示字段名，单项值会打码：

   ```text
   /get_secret plugins.flickr
   ```

2. 写入新值：

   ```text
   /set_secret plugins.flickr.api_key replace-with-new-key
   ```

3. 收到 `✅ 已更新 plugins.flickr.api_key` 和打码后的新值，说明更新成功。Core 会在锁定配置后写入文件，并马上发布新的 revision。不需要再发送 `/reload`。

4. 用这个密钥对应的功能确认新值有效。

`/set_secret` 只能修改已经存在的路径。路径不存在时，小青会回复 `❌ 配置路径不存在`。要新增字段，手工编辑 `secrets.json` 后重启小青。磁盘上的 secrets 已被其他程序改过时，这次写入会被拒绝，需要先重启小青加载外部改动，再使用命令。

> [!WARNING]
> `/set_secret` 会先按 JSON 判断值的类型。`123456` 会保存为数字，`"123456"` 才是字符串。token 写成数字后会失效。修改管理员时必须传入完整列表，例如 `/set_secret admin_user_ids ["qq:123456789"]`。命令会在写入前核对账号和通道，校验失败时保留原配置。

> [!WARNING]
> 更换 `inbound_token` 或 `onebot_token` 时，在维护窗口同步更新小青和 OneBot，重启后验证连接。见[生效矩阵](#生效矩阵)。

### 生效矩阵

| 更改 | 生效时间 |
|---|---|
| 手工编辑 `config.json`、`secrets.json`、插件清单、源码或定时任务目标 | 进程重启时 |
| 私聊 `/set_secret` 更新已有插件密钥、AI Key 或管理员名单 | 写入成功后通过新的凭据快照读取 |
| OneBot 和 Inbound token、连接地址、端口 | 停止服务，更新小青和 OneBot 两端，再启动 |

### 读取失败的处理

Core 在启动时校验两份文件。公开配置无效时启动失败。密钥缺失或无效时，管理员和凭据不可用；启用的 Inbound 监听器要求有效且非空的 token。修复文件后重新启动。

---

## 生产配置检查表

上线前，逐项确认：

- `bot_name`、命令前缀和每个通道的 `default_group_ids` 符合已启用的通道。
- `inbound_token` 是高熵随机值。
- Inbound 监听只绑定 loopback 或受控的代理网络。
- 反向代理已配置 TLS、允许的来源和速率限制。
- `admin_user_ids` 只包含当前管理员。
- AI Key 和插件凭据都写在 secrets 里。
- 定时任务目标群、服务器地址等部署设置写在 config 里，仓库文件与发布版本一致。
- 修改文件后已重启服务，并核对管理员、连接 token 和群范围。
- `data_root`、日志目录和备份目录都明确由谁管理。
- Windows 生产启动链中的 `logging.console` 为 `false`。
- `plugin_execution` 给耗时较长的插件设置了合适的时限、并发数和排队上限。
- `web.secure_cookie` 与 HTTPS 部署一致。
- 使用 `python scripts/run_command_matrix.py` 检查临时运行目录中的私聊和群聊命令。

---

## 下一步

- 首次部署：[快速开始](01-getting-started.md)
- 各插件的用途和 README 入口：[插件使用手册](09-plugins.md)
- 网络与消息路径：[消息处理流程](08-message-flow.md)
