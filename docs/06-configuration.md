# 06 - 配置详解

中文 | [English](en/06-configuration.md)

小青的设置分在两个文件里。服务地址、命令前缀和模型选择写在公开配置 `config/config.json`，token、API Key 和管理员 QQ 写在敏感配置 `config/secrets.json`。各插件的专用字段见[插件手册](09-plugins.md)。

> [!TIP]
> 第一次部署请先按[快速开始](01-getting-started.md)把小青跑起来。小青已经在运行时，改文件之前先看[改完怎么生效](#改完怎么生效)。

---

## 配置文件

| 文件 | 放什么 | 怎么管理 |
|---|---|---|
| `config/config.json` | 公开的运行设置、模型 profile 和插件配置 | 从 `.example` 复制一份，再按部署环境修改 |
| `config/secrets.json` | token、管理员身份、AI Key 和插件凭据 | 只放在部署主机上，并限制谁能读取 |
| `config/config.json.example` | 当前公开配置的结构 | 随源码版本维护 |
| `config/secrets.json.example` | 当前敏感配置的结构 | 随源码版本维护 |

先从示例文件各复制一份，再填入自己的设置：

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

在 Linux 和 macOS 上，再运行 `chmod 600 config/secrets.json`，只让文件所有者读写。同组或其他用户能读这个文件时，Core 会记一条 `config.secrets_permissions.too_open` 警告。Windows 使用 ACL（访问控制列表），Core 不检查它，需要你自己确认谁能读取。

Core 把两个文件组合成一份只读设置，也就是配置快照。每份快照有一个版本号 `revision`，运行中每次发布新设置时递增。插件通过自己的 Context（Core 传给它的运行接口）读取属于自己的那部分设置。

两个文件的分区方式相同。`config.json` 顶层的 `ai` 放所有插件共用的模型注册表，`plugins` 放各插件的公开设置。`secrets.json` 用同名的 `ai` 和 `plugins` 保存对应的凭据。

### 改完怎么生效

小青运行时，配置 watcher（检查文件变化的后台任务）每 2 秒检查一次这两个文件。你要改的内容不同，做法也不同：

| 你要改什么 | 怎么做 |
|---|---|
| `secrets.json` 里已有的值，两个连接 token 除外 | 管理员私聊发送 `/set_secret`，写入后马上生效 |
| 在 `secrets.json` 里增删字段，或一次改好几项，两个连接 token 除外 | 只替换 `secrets.json`，核对私聊通知后发送 `/reload` |
| `config.json`、`onebot_token`、`inbound_token`，或同时改两个文件 | 停止服务，保存完整文件，再启动 |

每种做法的具体步骤见[配置热重载](#配置热重载)。

> [!WARNING]
> 小青运行时不要保存 `config.json`。新文件有效时，Core 会先启用新的公开设置，同时撤销全部凭据：管理员身份、OneBot 和 Inbound token、AI Key、插件凭据都会失效。这时管理员也发不了 `/reload`，只能停止服务后再启动。

后面写的“热重载”，指 Core 能在运行中换上新值。修改 `config.json` 时，文件仍按“停止服务、保存、启动”来改，新值在启动时一起生效。写“重启”的字段只在启动时读取。

### 启动时读不到有效配置

小青刚启动就退出时，先从这里找原因。进程启动时第一次读取 `config/config.json`。出现下面任何一种情况，进程都不会启动，会在记下原因后以退出码 1 结束：

- 文件不存在、读不了，或者不是合法 JSON。
- 文件内容没有通过校验。
- 开启了文件日志，但运行目录下的 `logs/` 建不了。

这时还没有换成你在配置里设置的日志出口。诊断只写到控制台（标准输出），`logs/xiaoqing.log` 里没有：

| 事件 | 含义 |
|---|---|
| `config.source.missing source=config` | 文件不存在 |
| `config.source.invalid source=config status=… error=…` | `status` 为 `invalid` 时，内容无效：不是合法 JSON、超过 8 MiB 或校验失败。`status` 为 `unavailable` 时，文件读不了，或者读取期间一直在变。JSON 语法错误带出错的行号 `error.lineno` 和列号 `error.colno`，校验失败带出错字段数 `field_errors` |
| `config.field.invalid source=config field=<字段路径> error_type=<错误类型>` | 校验失败时，每个出错字段一条，最多 20 条。`error_type` 是 pydantic（校验库）的错误类型，例如 `string_type`、`greater_than_equal` |
| `process.failed error=… error.at=…` | 进程入口记的最后一条，CRITICAL 级，附回溯（出错时的调用位置） |

例如把 `bot_name` 写成数字、把 `ws_queue_size` 写成 `0`，会看到下面这些行（节选）：

```text
2026-11-17 09:30:12 [ERROR] [-] core.config: config.source.invalid source=config status=invalid error=ConfigLoadError error.at=core/config.py:244 error.cause=ValidationError field_errors=2
2026-11-17 09:30:12 [ERROR] [-] core.config: config.field.invalid source=config field=bot_name error_type=string_type
2026-11-17 09:30:12 [ERROR] [-] core.config: config.field.invalid source=config field=ws_queue_size error_type=greater_than_equal
2026-11-17 09:30:12 [CRITICAL] [-] __main__: process.failed error=ConfigLoadError error.at=core/app.py:102
```

日志不会打印配置里的值、地址和异常消息。

`secrets.json` 有问题时也记同样的事件，只是写成 `source=secrets`。Core 不会使用有问题的凭据，规则见[读取失败时会怎样](#读取失败时会怎样)。进程能不能启动，要看有没有配置 Inbound：

- 启用了 Inbound 并填写了任一监听地址（示例配置就是这样），但 secrets 文件缺失、无效，或其中没有非空的 `inbound_token` 时，监听启动失败。进程记一条 `process.failed`，以退出码 1 结束。
- 没有要启动的 Inbound 监听时，进程可以启动，但没有管理员，也没有可用的凭据。

用 Windows 生产启动链时，读到配置之前的诊断在 `logs/bot-monitor.log` 里。Bot 退出后，监控器会等一段时间再启动它：第一次等 10 秒，以后每次翻倍，最长 300 秒。配置改好之前，这些行会反复出现。监控器自己启动时也会读取 `config.json`。文件缺失或不是 JSON 对象时，监控器报错退出，不启动 Bot。

---

## Core 配置

### 机器人与命令

下面的设置决定名称、人设卡、命令前缀、群聊触发条件、默认群和时区，均支持热重载。管理员发送 `/reload` 时，Core 会用新的 revision 发布这些设置，并在后台重载插件。

| 字段 | 类型 | 示例值 | 说明 |
|---|---|---|---|
| `bot_name` | string | `"小青"` | Bot 运行时使用的唯一名称。叫她的名字、判断群消息是不是对她说的、聊天人格、历史消息的角色标签和默认上线通知都用它 |
| `persona_file` | string | `""` | Chat、Agent 和 Life 共用的人设卡。空值使用 `core/persona.md`，相对路径从部署的 `config/` 目录算起，也接受绝对路径。Chat 可用 `personality.persona_file` 单独指定卡片。 |
| `command_prefixes` | 非空 string[]，每项非空 | `["/"]` | 命令前缀列表，不写时是 `["/"]` |
| `require_bot_name_in_group` | boolean | `true` | 是否要求群里的普通文本提到 Bot 名称。为 `true` 时，以命令前缀开头的消息、@ 她的消息和进行中的会话照常处理，其余普通消息仍可交给闲聊插件观察 |
| `default_group_ids` | positive integer[] | `[123456789]` | `broadcast` / `targeted` 定时任务没有指定 `group_ids` 时，发往这些群。主动 WebSocket 连上后，上线通知也发往这里 |
| `timezone` | IANA timezone | `"Asia/Shanghai"` | Scheduler（定时任务调度器）、`context.now()` 和业务日期使用的时区 |

`command_prefixes` 可以写多个前缀。空列表，或者列表里有空串时，配置校验不通过。Manifest（插件的 `plugin.json`）里的 `triggers` 只写命令词，不带前缀。Core 解析消息时先去掉前缀，再由 Router 匹配命令词。

### OneBot 通信

接入 OneBot、换端口或换接入方式时，改下面这组字段。它们支持热重载：Core 换上新设置后，会重建受影响的连接或监听。token 和 OneBot 要一起换，步骤见[配置热重载](#配置热重载)。

小青可以用两种方式接收消息。两种方式的最小配置见[配置 OneBot](01-getting-started.md#3-配置-onebot)：

- **主动 WebSocket**：小青连接 OneBot，由 `enable_ws_client` 和 `onebot_ws_uri` 控制。
- **Inbound**：OneBot 把消息发给小青，可以用 HTTP 或 WebSocket，由 `enable_inbound_server` 和两个监听地址控制。

| 字段 | 类型 | 示例值与范围 | 说明 |
|---|---|---|---|
| `enable_ws_client` | boolean | `false` | 是否启用主动 OneBot WebSocket Client |
| `onebot_ws_uri` | absolute URL | `ws://127.0.0.1:11000/ws` | 主动 WebSocket 地址，支持 `ws` 与 `wss` |
| `onebot_http_base` | absolute URL | `http://127.0.0.1:11001` | 发送 OneBot HTTP Action 的地址，支持 `http` 与 `https` |
| `ws_queue_size` | integer | `200`，`1..10000` | 主动 WS 的事件队列长度，也是 Inbound 最多能排队等待的事件数 |
| `enable_inbound_server` | boolean | `true` | 是否启用 HTTP/WS Inbound Server |
| `inbound_http_base` | 明文监听 URL | `http://127.0.0.1:12000` | HTTP `/event` 的监听基址，必须写端口，路径只能是根路径 |
| `inbound_ws_uri` | 明文监听 URL | `ws://127.0.0.1:12000/ws` | WebSocket 监听地址，必须写端口 |
| `inbound_ws_max_workers` | integer | `8`，`1..128` | 同时处理 Inbound 事件的 worker 数，也是 WS 同时向多个连接发送时的上限 |
| `inbound_ws_broadcast_timeout_seconds` | number | `5.0`，`0 < value <= 300` | 单次 WebSocket 广播最多用多少秒 |
| `inbound_trusted_tls_proxy` | boolean | `false` | 确认非本机的明文监听位于受控的代理网络里，开启条件见下一节 |

`enable_ws_client` 和 `enable_inbound_server` 不写时都按 `true` 处理。主动 WebSocket 还要有地址才会连接。明确写了 `"enable_ws_client": true` 却没有 `onebot_ws_uri` 时，配置校验不通过。Inbound 至少要有一个监听地址才会启动，两个地址都不写就不监听。

接入时按下面的规则配置认证和回复：

- 启用 HTTP 或 WebSocket Inbound 时，`secrets.json` 顶层的 `inbound_token` 必须是非空字符串。两个入口共用这个 token、接纳队列和会话排序。
- HTTP 上报端用请求头 `Authorization: Bearer <inbound_token>` 认证。
- 收到标准 HTTP 上报后，小青通过 `onebot_http_base` 的 Action API 发送回复。每条回复都确认送达后，上报请求才返回 `{}`。有一条没得到确认时，请求返回 HTTP 500。因此，用 HTTP 上报时还要配置可用的回复通道及其 `onebot_token`。
- 开发验收程序可以主动加上 `X-XiaoQing-Response-Mode: actions`，直接取得动作列表，并自己负责执行这些动作。
- OneBot 的 `secret` / `X-Signature` 使用 HMAC 签名。当前入站接口只验证 Bearer token，只配置 HMAC 会收到 401。
- 主动 WebSocket 与 HTTP Action 使用 `secrets.json` 顶层的 `onebot_token` 做 Bearer 鉴权。双方约定匿名连接时，在有效的 secrets 里把它设为空字符串，不写这个字段也是匿名连接。secrets 文件读取失败时不会变成匿名连接。

消息很多时，两种接入方式处理排队的方法不同：

- **Inbound** 最多接纳 `inbound_ws_max_workers + ws_queue_size` 个事件，包括正在处理的和排队的。使用示例值时一共是 208 个。同一私聊用户的事件按接纳顺序逐个处理，同一群里同一用户的事件也一样，其他会话共用 worker 并行处理。满了以后，新事件不会处理。HTTP 返回 503，WebSocket 发回一条消息，内容都是 `{"error": "Inbound event queue overloaded"}`。
- **主动 WebSocket** 为每个私聊用户、每个“群 + 用户”组合各开一条长度为 `ws_queue_size` 的队列。队列满时，丢掉最早排队的事件，并记一条 `ws.queue.full` 警告。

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
4. 代理必须从另一个容器或主机连接时（例如受控的跨容器网络），让监听绑定那张受控网络的地址，设置 `inbound_trusted_tls_proxy: true`，再用主机防火墙只放行代理的来源。

> [!WARNING]
> `inbound_trusted_tls_proxy` 只允许小青在非 loopback 地址上使用明文监听，不会加密流量，也不会检查代理。开启前必须确认代理已经提供 TLS，防火墙也只放行代理。否则消息和 `inbound_token` 会以明文传输。

### 运行时与数据

想限制同时处理的消息数、换数据目录，或者调整插件监视和会话超时时，改下面这组字段。改 `data_root` 需要重启，其他字段的生效方式见表。

| 字段 | 类型 | 默认值与范围 | 生效方式 | 说明 |
|---|---|---|---|---|
| `max_concurrency` | integer | `5`，`1..1024` | 热重载 | Dispatcher（消息分发器）全局最多同时处理多少条消息 |
| `data_root` | path string | 示例值 `"data"`，不写时使用运行目录下的 `data/` | 重启 | 插件运行数据的根目录 |
| `enable_plugin_watcher` | boolean | `false` | 热重载 | 是否启用插件文件 watcher |
| `enable_plugin_schedules` | boolean | `true` | 重新加载插件或重启 | 插件定时任务的总开关。隔离运行（例如全量 UAT）时设为 `false`，到了计划时间也不会调用外部账号或发送消息 |
| `plugin_poll_interval` | number | `3600`，`0.01..86400` | 热重载 | 每隔多少秒检查一次插件文件 |
| `session_timeout` | number | `300`，`0.001..604800` | 热重载 | Session（多轮会话）默认空闲多少秒后超时 |

`data_root` 可以写相对路径或绝对路径。相对路径从运行目录算起。运行目录由 `--root` 指定，没有指定时，从源码运行就是源码目录，安装 wheel 后就是当前目录。不写这个字段时，数据放在运行目录下的 `data/`。数据目录必须放在 `plugins/` 源码目录之外。每个插件使用 `data_root/<plugin_name>/`，改完后重启主进程。

> [!WARNING]
> 用 `--root` 做隔离测试前，先检查测试配置里的 `data_root`。绝对路径不跟随 `--root`，如果它指向正式数据，测试就会改动那里。建议写成隔离目录的绝对路径，并在启动前核对。

启用插件 watcher 后，Core 会检查插件的 Python 文件、根目录下的 JSON 和 Manifest 中的 `watch_files`。文件稳定下来，且整份内容通过检查后，Core 才开始更换版本。更换时先停旧版，再导入并初始化新版。

能不能热重载插件还取决于 Python 环境。Core 启动时会检查当前解释器：通过检查就可以热重载。没通过的环境称为 restart-only 环境，插件源码要重启进程才会更新。

### 用户的定时任务

用户在私聊里让小青以后再办的事，保存在 `data_root/user_schedules.json`，用法见[用户的定时任务](03-plugin-development.md#用户的定时任务)。想调整每个人能排多少条、多久运行一次时，改 `user_schedules`。没写的项使用默认值。写了其他字段、类型不对或数值超出范围时，配置校验报错。

| 字段 | 类型 | 默认值与范围 | 生效方式 | 说明 |
|---|---|---|---|---|
| `user_schedules.max_per_user` | integer | `10`，`1..100` | 热重载 | 每人最多同时排多少条，包括任务安排自己再次运行的 |
| `user_schedules.min_interval_minutes` | number | `10`，`1..10080` | 热重载 | 一次性任务最早排在几分钟以后。重复任务的相邻两次至少隔这么久 |
| `user_schedules.max_runs_per_day` | integer | `100`，`1..10000` | 热重载 | 所有人每天合计最多运行几次，日期按配置时区计算。次数用完后，重复任务跳过这一次，一次性任务留着等下次重排 |
| `user_schedules.catch_up_hours` | number | `12`，`0..168` | 下次重排日程表 | 停机时错过的一次，如果恢复时还没超过这么多小时就补跑，更早的不补。启动、修改时区和重新加载 `xiaoqing_agent` 都会重排日程表 |

启动时 `enable_plugin_schedules` 为 `false`，用户的定时任务也不会排进调度器，日程表原样保留。

### Windows 生产启动

要换 NapCat 登录账号，或指定 Bot 子进程使用的 MKL（数学计算库）线程层时，改下面两项。新值在下次启动监控链时生效。

| 字段 | 示例 | 可以填什么 | 用途 |
|---|---|---|---|
| `napcat_account` | `"1234567890"` | 空字符串，或 5～20 位十进制数字 | 启动 NapCat 时传入的账号位置参数 |
| `mkl_threading_layer` | `"TBB"` | 空字符串，或最长 64 字符的字母、数字、点、下划线和连字符 | 设置 Bot 子进程的 `MKL_THREADING_LAYER` |

`scripts/run-bot-monitor.ps1` 会在创建子进程前读取这两项，然后调用当前 `PATH` 中的 Python。解释器和依赖由你的部署环境管理。

按下面的顺序改：

1. 双击 `scripts/stop-bot.vbs`。它会用监控器的 `-Stop` 模式停止监控器、Bot 和 NapCat。
2. 等完成提示出现后，保存修改过的 `config/config.json`。
3. 双击 `scripts/run-bot.vbs` 重新启动。

停服时，仓库级互斥量（同一仓库共用的锁）会阻止新实例启动。脚本通过当前仓库的脚本路径和 NapCat 可执行文件路径找到要停止的进程，再停止这些进程及其子进程。用 CIM（Windows 的进程查询接口）读取命令行时，最多尝试三次。

进程如果是由提升权限的 SSH、计划任务或管理员终端启动的，普通桌面入口可能读不到它的命令行，这时会弹出一次 UAC 提示。获得权限后，停止脚本会重新核对 PID、进程名和绝对命令路径，核对通过才停止进程。

---

## 插件执行配置

插件处理太慢、提示繁忙，或者经常执行超时时，调整 `plugin_execution`。这组设置支持热重载。它限制一次调用用多长时间、同时运行多少次和最多排队多少次，也管理插件里的同步阻塞任务。已经开始的调用继续使用原来的时限，新时限从下一次调用开始使用。

下面的例子使用全局默认值，只让 `arxiv_filter` 的一次调用最多用 600 秒：

```json
{
  "plugin_execution": {
    "timeout_seconds": 60,
    "parallel_limit": 4,
    "admission_queue_limit": 64,
    "sync_parallel_limit": 1,
    "sync_queue_limit": 16,
    "failure_threshold": 3,
    "cooldown_seconds": 60,
    "drain_timeout_seconds": 5,
    "global_sync_queue_limit": 256,
    "overrides": {
      "arxiv_filter": {"timeout_seconds": 600}
    }
  }
}
```

| 字段 | 默认值 | 范围 | 说明 |
|---|---|---|---|
| `timeout_seconds` | `60` | `0` 或 `0.1..86400` | 单次插件调用最多用多少秒，包括排队时间。`0` 表示 Core 不限时，由插件自己管理 |
| `parallel_limit` | `4` | `1..1024` | 声明为 `parallel` 的插件最多同时处理几个调用 |
| `admission_queue_limit` | `64` | `0..10000` | 一个插件最多有几个调用在排队 |
| `sync_parallel_limit` | `1` | `1..3` | 一个插件最多同时运行几个同步任务 |
| `sync_queue_limit` | `16` | `0..10000` | 一个插件最多有几个同步任务在排队 |
| `failure_threshold` | `3` | `1..10000` | 连续普通失败多少次后，暂停接收这个插件的新调用 |
| `cooldown_seconds` | `60` | `0.1..86400` | 连续失败达到上限或调用超时后，至少暂停多少秒 |
| `drain_timeout_seconds` | `5` | `0.1..3600` | 卸载或重载时，每次等待没完成的工作结束，最多等多少秒 |
| `global_sync_queue_limit` | `256` | `1..100000` | 所有插件合计最多有几个同步任务在排队 |
| `overrides` | `{}` | object | 给指定插件单独设置，除 `global_sync_queue_limit` 外，上面各项都能改 |

并发和排队按这几条规则计算：

- Manifest 写 `concurrency: sequential` 的插件，一次只处理一个调用。写 `parallel` 的插件使用 `parallel_limit`。
- 插件用 `run_sync()` 调用同步库时，使用 `sync_parallel_limit` 和两个同步队列上限。
- `admission_queue_limit` 和 `sync_queue_limit` 只计算排队数量。一个插件能接收的调用总数，等于同时运行数加排队数。队列设为 `0` 时，没有空位就拒绝新请求。
- 在 `overrides.<plugin_name>` 里可以只写要改的项，没写的沿用全局设置。已在 `plugin.json` 里声明 `execution_timeout_exempt` 能力的插件（codex、qingssh、jupyter、shell），时限默认就是 `0`，不用再写。
- 不想设置某一项时，不要写这个字段。写成 JSON `null` 会导致配置校验报错。

用户发送普通命令时，遇到下面的情况会收到对应的提示：

| 情况 | 用户看到什么 | Core 接下来做什么 |
|---|---|---|
| 排队已满 | `⚠️ 插件繁忙，请稍后重试（request_id：…）` | 不运行这次命令，也不计入失败次数 |
| 执行超时，或排队等到超时 | `⚠️ 插件执行超时，请稍后重试（request_id：…）` | 马上进入 `cooldown_seconds` 冷却，暂停接收这个插件的新调用 |
| 插件在冷却中 | `⚠️ 插件当前不可用，请稍后重试（request_id：…）` | 不运行这次命令 |

普通失败连续达到 `failure_threshold` 次时也会进入冷却，中间有一次成功就重新计数。超时的旧任务如果还没停下来，冷却时间过了也仍然不可用，直到它结束。

重载插件时，Core 会先停掉旧版，再启动新版：

1. 检查新版的 Manifest 和文件。
2. 停止接收旧版的新调用，取消未完成的异步调用，最多用 `drain_timeout_seconds` 等它们和同步任务结束。
3. 执行旧版的 `shutdown(context)`，再按同样的时限确认工作都已结束。
4. 导入并初始化新版，再次检查文件后启用。

第 2 步或第 3 步的工作没有按时结束，或 `shutdown(context)` 失败时，Core 会隔离这个插件。到了第 4 步，旧版已经停止。这时新版启动失败，Core 会先清理新版。如果导入中途失败、清理不完整、新旧 Manifest 不同，或检查过的新文件又有变化，Core 会隔离插件。没有这些问题时，Core 会尝试恢复并重新初始化旧版，但不保证成功。

全量重载遇到新隔离的插件时，会停止并报告失败。隔离解除前，再次全量重载也会被拒绝，请查看日志并重启服务。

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

`logging` 里有其他字段、级别名不是大写，或者 `keep_days` 超出范围时，配置校验报错。启动后，找到 `日志系统初始化完成 level=… dir=… keep_days=…` 这一行，核对实际使用的设置。读到配置之前，进程入口只向控制台输出 `INFO` 及以上级别的日志，行格式和控制台日志相同。读到配置后，再换成这里设置的输出位置。

文件日志只有 `logs/xiaoqing.log`，位于运行目录下。它每天午夜轮转一次，保留 `keep_days` 份历史文件。`ERROR` 及以上的记录也写在这个文件里。标准输出是终端时，控制台日志按级别着色。标准输出重定向到文件或管道时，日志不着色。

Windows 生产启动链会把 Bot 的标准输出另存为 `logs/bot-monitor.log`。生产配置应设 `"console": false`，读到配置后的每条日志就只写一份。读到配置之前写到控制台的几行，例如[启动时读不到有效配置](#启动时读不到有效配置)的诊断，只在 `bot-monitor.log` 里。

### 级别

多数时候只要设 `level`。它管理项目自己的 logger：`core`、`plugins`、`scripts`，以及进程入口的 `main`、`__main__`。其他 logger 都算第三方库，默认使用 `WARNING`。`level` 比 `WARNING` 更严格时，第三方库也使用 `level`。

只想调整某一部分时，在 `levels` 里写它的 logger 名，项目和第三方库都能调高或调低。写 logger 名的前缀，就会作用于它下面的所有模块：

- Core 模块写 `core.<模块>`。
- 插件模块写 `plugins.<插件名>.<模块>`。
- 第三方库写库自己的 logger 名。

例如，`{"plugins.xiaoqing_chat": "WARNING", "core.ai": "DEBUG"}` 只显示聊天插件的警告及更严重的日志，同时打开 AI 调用参数的 DEBUG 日志。`{"websockets": "DEBUG"}` 打开 websockets 库自己的 DEBUG 日志。

### 日志行

文件里的一行日志是这样：

```text
2026-11-16 09:30:12 [INFO] [3f9a1c2e] plugins.hello.main (main.py:42): fetch.done status=ok items=3
```

控制台里的行不带 `(文件名:行号)`。第二个方括号里是 request ID，用来把同一次请求的日志串起来。每条消息、每条代为执行的命令和每次定时任务运行各有一个，不属于任何请求的行显示 `-`。

后面的消息由事件名和字段组成，字段按[插件开发指南的日志与指标](03-plugin-development.md#日志与指标)处理：标识和标签直接显示，正文只记长度和指纹，凭据会脱敏。异常只记类型、位置和状态码一类的属性，不记异常消息。消息里的换行和控制字符写成 `\n`、`\r`、`\xNN`。消息超过 4000 个字符时会截断，并注明多出多少个字符。

第三方库的日志不使用 `LogEvent`。Core 保留库代码写的消息模板，再按同一套字段规则处理要填进模板的参数：

| 参数 | 写进日志的内容 |
|---|---|
| 数字和日期 | 原样写出 |
| 异常 | 类型名 |
| 列表、字典等容器 | `[N items]` |
| 文本和其他对象 | 长度和指纹 |

按位置传入的参数没有键名，即使文本看起来像标识，也只记长度和指纹。`%(name)s` 这种带键名的参数，按键名规则处理。例如，APScheduler 跳过一次执行时会写：

```text
2026-11-17 09:30:12 [WARNING] [-] apscheduler.scheduler: Execution of job "<45ch #25c1a32c>" skipped: maximum number of running instances reached (1)
```

处理后的参数可能填不进原模板，例如 `%d` 要数字，参数却换成了带指纹的文本。这时日志写原模板，并在后面加上 ` <arguments do not match the format>`。库代码没有传参数时，消息原样写出。

记录带异常时，后面会附上回溯，也就是出错时的调用位置。异常链上的每个异常各占一段，每段最多保留最里面的 48 个调用位置，写成 `文件:行 in 函数`。外层位置有省略时，先写 `…(+N earlier frames)`。每段最后写异常类型和状态码一类的属性，例如 `core.ai.AIRequestError (status=504)`。

文件位置使用项目内、第三方包内或标准库内的相对路径，不会露出本机目录。异常消息可能包含正文或凭据，所以不会写进日志。每次最多保留 8000 个字符的回溯，超出时截断并注明多出多少个字符。

### 未捕获的异常与出口故障

没有代码处理的异常，也会写成普通日志事件。有异常时，事件带 `error=…` 字段和上面的回溯：

| 事件 | logger 与级别 | 什么时候出现 |
|---|---|---|
| `process.uncaught` | `core.log`，CRITICAL | 主线程里有异常没有处理 |
| `thread.uncaught thread=<线程名>` | `core.log`，ERROR | 其他线程里有异常没有处理 |
| `process.unraisable` | `core.log`，ERROR | 析构函数、垃圾回收等位置的异常无法继续向外抛出 |
| `asyncio.unhandled kind=<种类> task=<任务名>` | `asyncio`，ERROR | 事件循环里有异常没人处理。`kind` 是 `task_exception`、`future_exception`、`callback_exception`、`pending_task_destroyed`、`unclosed_resource` 或 `other`。没有异常时不带 `error` |

线程名或任务名不是简单标识时，不写进日志。启动或运行因异常结束时，进程入口会记一条 CRITICAL 级的 `process.failed`，然后以退出码 1 结束。

磁盘已满，或日志文件被别的进程占用时，日志可能写不出去。这时 Core 在标准错误中写一行诊断，不会附上原来的日志内容。例如，Windows 上午夜轮转被挡住时会看到：

```text
2026-11-17 00:00:03 [ERROR] [-] core.log: log.output_failed handler=file stage=rollover error=PermissionError error.at=core/log.py:700 error.errno=13 error.winerror=32
```

`handler` 是 `console` 或 `file`，`stage` 是 `write` 或 `rollover`（轮转）。同一个输出位置在同一阶段第一次失败时，马上写诊断。之后每分钟最多一行，用 `suppressed` 给出这期间省掉了几次。

轮转失败时，Core 会继续尝试把这条日志写进当前文件，下一条日志再尝试轮转。Windows 生产启动链把标准错误另存为 `logs/bot-monitor-error.log`，可以在那里查看诊断。

---

## AI/VLM 注册表

要接入一家模型服务、换模型，或者给不同任务安排备用模型时，改这一节。AI 设置支持热重载，新设置发布后，从下一次 AI 调用开始使用。正在进行的调用继续使用原来的设置。公开设置分两块，API Key 单独放：

1. **模型**（`config.ai`）：`providers` 写服务地址，`models` 给每个要用的模型起名。一个名字对应的模型设置，也叫模型 profile。
2. **谁用哪个模型**（`config.plugins.<name>.ai.routes`）：每个插件按任务分成多条 route。你给每条 route 列出模型名，第一个是主模型，后面的依次备用。
3. `secrets.ai.providers`：保存各家服务的 API Key。

采样温度、最多输出多少 token、超时和重试次数，由每项任务的需要决定。日常聊天希望回复有变化，审查要稳定，分流要快，所以插件已经在代码里声明了默认值。主配置通常只写模型名。确实要改某一项时，再把那条 route 写成对象。

下面的例子让日常回复和回复审查先用 `gpt-terra`，再以 `deepseek-flash` 备用：

```json
{
  "ai": {
    "providers": {
      "openai":   {"api_base": "https://api.openai.com/v1", "max_tokens_field": "max_completion_tokens"},
      "deepseek": {"api_base": "https://api.deepseek.com"},
      "zhipu":    {"api_base": "https://open.bigmodel.cn/api/paas/v4"}
    },
    "models": {
      "gpt-terra":      {"provider": "openai", "model": "gpt-6.1-terra", "modalities": ["text", "image"], "request_defaults": {"reasoning_effort": "none"}},
      "deepseek-flash": {"provider": "deepseek", "model": "deepseek-flash", "modalities": ["text"], "request_defaults": {"thinking": {"type": "disabled"}}},
      "glm-5.2":        {"provider": "zhipu", "model": "glm-5.2", "modalities": ["text"]}
    }
  },
  "plugins": {
    "xiaoqing_chat": {
      "ai": {
        "routes": {
          "chat":    ["gpt-terra", "deepseek-flash", "glm-5.2"],
          "checker": ["gpt-terra", "deepseek-flash"]
        }
      }
    }
  }
}
```

### Provider

Provider 是提供模型接口的服务。换服务地址、代理或接口字段时，改下面的设置：

| 字段 | 类型 | 默认值 | 规则 |
|---|---|---|---|
| `api_base` | absolute HTTP(S) URL | 必填 | 写完整的协议和主机，不能包含凭据、query 和 fragment |
| `endpoint_path` | absolute URL path | `/chat/completions` | 以 `/` 开头，不能包含 query 与 fragment |
| `proxy` | absolute HTTP(S) URL or empty string | `""` | 只给这个 Provider 使用的代理，可以不设 |
| `max_tokens_field` | `max_tokens` 或 `max_completion_tokens` | `max_tokens` | 这家接口接收输出 token 上限时使用的字段名。OpenAI 当前的模型只认 `max_completion_tokens`。route 里统一写 `max_tokens`，Core 发请求时换成这里指定的字段 |

### 模型

在 `models` 里给要用的模型起名，再按上游接口的说明填写下面的字段：

| 字段 | 类型 | 规则 |
|---|---|---|
| `provider` | string | `config.ai.providers` 中的名称 |
| `model` | string | 发给上游 API 的模型名 |
| `modalities` | string[] | 支持的输入类型。列表不能为空，可用 `text`、`image`、`audio` |
| `request_defaults` | object | 每次请求这个模型都带上的附加字段，例如关闭思考。不能在这里写 `model`、`messages`、`stream`、采样参数和工具字段 |
| `fixed_sampling` | bool，默认 `false` | 模型自己固定采样方式，不接受 `temperature` / `top_p` 时设为 `true`。Core 不会发送这两个字段 |

同一个上游模型通常只要定义一次。需要两种固定用法时，再起两个名字，例如一个开启思考，另一个关闭思考。

### 插件 route

route 最简单的写法是一个模型名。要安排备用模型时，按使用顺序写成列表。只有需要改调用参数时，才写成对象：

```json
{
  "routes": {
    "triage":  "gpt-terra",
    "chat":    ["gpt-terra", "deepseek-flash", "glm-5.2"],
    "checker": {"models": ["gpt-terra", "deepseek-flash"], "timeout_seconds": 20}
  }
}
```

写成对象时，可以使用下面的字段。Core 按这个顺序取值：主配置里这条 route 写的值、插件声明的默认值、下表的 Core 默认值。

| 字段 | Core 默认值与范围 | 说明 |
|---|---|---|
| `models` | 必填，一个名字或非空列表 | 按使用顺序写主模型和备用模型 |
| `temperature` | 可选，`0..2` | 这条 route 的采样温度 |
| `top_p` | 可选，`0..1` | 累积概率采样（nucleus sampling）的上限 |
| `max_tokens` | 可选，`1..1000000` | 最多输出多少 token |
| `timeout_seconds` | `30`，`0.1..600` | 一次上游请求最多用多少秒 |
| `total_timeout_seconds` | `max(timeout, 60)`，`0.1..1800` | 包括重试和备用模型在内，最多用多少秒 |
| `max_retry` | `1`，`0..10` | 每个模型最多重试几次 |
| `retry_interval_seconds` | `0.5`，`0..60` | 第一次重试前等多少秒，后续按指数增加 |
| `fallback_on` | Core 默认错误集合 | 遇到哪些类别的错误时换用下一个模型 |
| `request_defaults` | `{}` | 这条 route 每次请求附加的字段 |

插件在代码里用 `declare_route_defaults` 声明默认值。内置插件的默认值如下：

| 插件 route | 用途 | temperature / top_p | max_tokens | 单次 / 总超时（秒） | 重试 |
|---|---|---|---|---|---|
| `xiaoqing_chat.chat` | 日常回复 | 0.8 / 0.6 | 768 | 15 / 60 | 1 |
| `xiaoqing_chat.reasoning` | 规划、记忆检索、摘要、表达学习、生活记录抽取 | 0.6 / 0.9 | 2048 | 15 / 45 | 1 |
| `xiaoqing_chat.checker` | 回复审查 | 0 / 0.8 | 8192 | 12 / 30 | 0 |
| `xiaoqing_chat.vision` | 读图 | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_agent.agent` | 办事执行 | 0.2 / — | — | 180 / 600 | 1 |
| `xiaoqing_agent.triage` | 分流 | 0.1 / — | — | 15 / 20 | 1 |
| `xiaoqing_agent.vision` | `read_image` 读本地图片 | 0.2 / — | 800 | 20 / 60 | 1 |
| `xiaoqing_life.reasoning` | 消化、研究、睡前整理、看视频的分段摘要和看完的整理 | 0.6 / 0.9 | 2048 | 30 / 120 | 1 |
| `xiaoqing_life.vision` | 梗图判定、视频截图描述 | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_life.transcription` | 视频语音转写 | — / — | — | 45 / 100 | 1 |
| `xiaoqing_memory.reasoning` | 夜间整理：写笔记、并页面、核对 | 0.3 / 0.9 | 3000 | 60 / 180 | 1 |
| `pendo.parse` | 自然语言解析 | 0.3 / — | 1000 | 30 / 60 | 1 |
| `xiaoai.plan` | 米家操作规划 | 0 / — | 1600 | 25 / 28 | 0 |
| `ads_paper.summary` | 论文摘要 | 0.7 / — | 1200 | 60 / 90 | 0 |

### 聊天与 Agent 如何使用 route

XiaoQing Chat 每次加载设置时，会把这些 route 的参数检查好，生成一份类型明确的运行时快照。下面是聊天和办事分别使用的 route：

| 要做什么 | 使用哪条 route |
|---|---|
| 日常回复 | 聊天的 `chat` |
| 规划、记忆检索、摘要和表达学习 | 聊天的 `reasoning` |
| 回复审查 | 聊天的 `checker` |
| 理解图片 | 聊天的 `vision` |
| Agent 执行任务 | Agent 的 `agent` |
| 判断是聊天还是做事 | Agent 的 `triage`，没配时使用 `agent` |
| Agent 的 `read_image` | Agent 的 `vision` |

平常调用按 route 参数运行。发送 `/xc model default` 后，自动选择 `routes.chat` 中第一个可用模型。用户明确要求长文时，聊天会提高输出 token 上限和超时。图片分析因输出太长而被截断时，会提高 token 上限。可选工作和整个 Agent 任务仍遵守各自的总时限。

人设、记忆和参与聊天的方式写在 `plugins/xiaoqing_chat/config/xiaoqing_config.json`。`temperature`、`top_p`、`max_tokens`、前后台超时与重试、规划请求超时、回复审查预算和视觉请求参数，都写在对应的 route 里。深度聊天也使用聊天 route 的采样参数，默认模型由 route 里的顺序决定。行为文件里写了这些 AI 字段或 `ai` 注册表时，加载会报错，并指出应该写在主配置的哪里。

要查看实际的调用参数，在 `logging.levels` 里写 `{"core.ai": "DEBUG"}`，重启后查看 `ai.request.settings` 日志。它会记录选用的 route、模型 profile、采样值、输出 token 上限、单次请求超时、重试次数和间隔。日志只记录这些调用参数，不记录密钥和消息正文。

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

每个 API Key 的路径都是 `secrets.ai.providers.<provider_name>.api_key`。组成请求时，Core 先加入模型的 `request_defaults`，再用 route 的 `request_defaults` 覆盖同名字段。采样参数和输出上限先取 route 里的值，这次调用另外传了值时，以这次传入的为准。

AI Service 先调用 route 中第一个有密钥的模型，再根据错误决定是否重试或换模型：

| 错误类别 | 在当前模型上重试吗 | 默认会换用下一个模型吗 |
|---|---|---|
| `transport`、`timeout`、`rate_limit`、`server_error`、`invalid_response`、`empty_response` | 会，最多按 `max_retry` 重试 | 重试用完后会 |
| `model_unavailable` | 不会 | 会 |
| `request_timeout`、`conflict` | 会，最多按 `max_retry` 重试 | 不会，需要时写进 `fallback_on` |
| 认证、权限、请求参数和配置错误 | 不会 | 不会，直接交给发起调用的插件处理 |

`total_timeout_seconds` 限制整条模型链的总时间，包括重试等待和备用模型的调用。

没有 Provider 的凭据块、没有 `api_key`，或者密钥为空字符串、只有空白时，对应模型暂时不可用。发请求前，Core 会按顺序跳过它们，可选模型列表里也只显示可用模型。固定使用一个缺少密钥的模型，或者整条 route 都没有可用密钥时，调用会报配置错误。

Core 在使用 route 时检查模型配置。地址无效、模型名没有定义或密钥类型错误时，调用会报配置错误。route 里任何一个模型不支持这次要用的输入类型时也会报错，Core 不会跳过它。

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

例如 `plugins.chat.daily_user_limit`，在 `config.json` 里要写成 `plugins` 下的 `chat` 对象，再在里面写 `daily_user_limit`。下面的“路径”都按这种方式对应到 JSON 的层级。没有特别说明时，它们写在 `config.json` 里。新设置发布后由插件读取，表里另写生效时间的，以表里为准。

插件代码用这些接口读取自己的设置：

```python
# 按点分路径读单个字段，或一次取完整只读快照保证同一 revision
context.get_config("path.to.value")
context.get_secret("path.to.value")
context.get_settings_snapshot()
```

### 只属于这个部署的设置

群号、QQ 号、服务器地址和本机路径因部署而异，写在 `config/config.json` 里，凭据写在 `config/secrets.json` 里。`plugin.json`、插件目录和小青的行为文件随仓库发布，不写真实部署信息。部署机上的这些文件应与仓库版本一致。

| 路径 | 什么时候写 |
|---|---|
| `plugins.<插件名>.schedules.<任务 ID>.group_ids` | 给一个定时任务单独指定目标群时写。它优先于 `plugin.json` 中的设置和 `default_group_ids`，见[调度字段](03-plugin-development.md#调度字段) |
| `plugins.minecraft.servers.<配置名>` | 连接 Minecraft 服务器时，写 `host`、`port` 和 `log_file`。RCON 密码写在 `secrets.plugins.minecraft.<配置名>` |
| `plugins.xiaoqing_chat.<字段>` | 只在当前部署里修改 `xiaoqing_config.json` 中的同名字段时写，逐层合并 |

用 `scripts/sync_to_remote.sh` 同步时，本机的 `config/config.json` 会覆盖部署机上的那份。如果本机漏写了某个任务的 `group_ids`，任务不会停，会改发到 `plugin.json` 里的群。那里也没写时，就发到 `default_group_ids` 里的群。

所以，同步脚本会先通过 SSH 只读取回部署机的 `config/config.json` 和各插件的 `plugin.json`，再用 `scripts/check_schedule_targets.py` 分别算出两边每个会投递的任务发到哪些群。比对只检查 manifest 中决定推送目标的内容：插件名、是否启用和定时任务。即使旧版本的其他字段不符合新版本要求，也能比对。

> [!WARNING]
> `--apply` 会覆盖部署机的公开配置，并删除远端已经过期的源码。脚本不会停止或启动小青。应用有变化的 `config.json` 前，先停止部署机上的小青，同步后再启动，避免 watcher 在运行中读到新文件并撤销凭据。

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
| `plugins.smalltalk_provider` | `"xiaoqing_chat"` | 没有其他功能处理普通消息时，Dispatcher 使用哪个闲聊 provider。可选 `smalltalk` 或 `xiaoqing_chat`，不写时使用 `smalltalk` |

### Chat 与 Pendo

Chat 的额度用来限制用户每天成功调用多少次。Pendo 的设置用来启动 Web 控制台、更换监听地址，或者选择解析自然语言的模型。

| 路径 | 示例值 | 说明 |
|---|---|---|
| `plugins.chat.daily_user_limit` | `20` | 每个用户每天最多成功调用几次，范围 `1..1000000` |
| `plugins.chat.daily_global_limit` | `100` | 所有用户每天合计最多成功调用几次，范围 `1..1000000` |
| `plugins.pendo.web_enabled` | `true` | 是否随 Pendo 一起启动 Web 服务 |
| `plugins.pendo.web_host` | `"127.0.0.1"` | Web 监听主机 |
| `plugins.pendo.web_port` | `12001` | Web 监听端口，范围 `1..65535` |
| `plugins.pendo.web_session_cookie_secure` | `false` | 是否给浏览器会话 Cookie 加上 Secure（浏览器只在安全连接中发送）。用 HTTPS 部署时设为 `true` |
| `plugins.pendo.web_demo_enabled` | `false` | 是否启用 Web Demo 空间 |
| `plugins.pendo.ai.routes.parse` | 模型名列表 | 把自然语言解析成日程、待办等结构化内容时使用的模型 |

Pendo 把五个 Web 字段作为一组检查，通过后用新 revision 一次换上，不会混用新旧值。`web_host` 或 `web_port` 变化时，会停止插件自己启动的 Web Server，再用新地址启动。

> [!WARNING]
> `web_host` 不是 loopback 地址，且 `web_session_cookie_secure` 为 `false` 时，Pendo Web 会拒绝启动。局域网或公网访问要使用 TLS 反向代理，并把 `web_session_cookie_secure` 设为 `true`。这个字段本身不会为连接加密。

登录 Code 有效期为 7 天，只能兑换一次。登录后的浏览器会话也有效 7 天，Widget Token 有效期为 365 天。认证、Demo 和数据目录的说明见 [Pendo 配置与 Web](../plugins/pendo/README.md#web-控制台)。

### ADS Paper 与 XiaoQing Chat AI

想给论文摘要、聊天回复或其他任务换模型时，改对应的 route：

| 路径 | 说明 |
|---|---|
| `plugins.ads_paper.ai.routes.summary` | `/paper summarize` 生成论文 AI 摘要时使用的 route |
| `plugins.xiaoqing_chat.ai.routes.chat` | 主回复使用的 route |
| `plugins.xiaoqing_chat.ai.routes.checker` | 检查回复使用的 route |
| `plugins.xiaoqing_chat.ai.routes.reasoning` | 规划和推理使用的 route |
| `plugins.xiaoqing_chat.ai.routes.vision` | 理解图片使用的 route，模型要支持 `image` modality |
| `plugins.xiaoqing_chat.ai.model_aliases` | 可选，把 `/xc model` 使用的短名称对应到模型名。不写时直接使用模型名 |

XiaoQing Chat 的四条 route 各自决定模型的使用顺序，调用参数的默认值见[插件 route](#插件-route)。

行为、参与聊天、记忆和表达的设置在 `plugins/xiaoqing_chat/config/xiaoqing_config.json` 里，也可以写在 `config.plugins.xiaoqing_chat` 下。两处设置逐层合并，同名字段以 config 中的值为准。每组字段的用途见 [XiaoQing Chat 配置](../plugins/xiaoqing_chat/README.md#行为配置)。

### XiaoQing Agent

想让小青替人做事，就开启 Agent，并给它一个支持工具调用的模型。它默认关闭。所有人都可以使用，但每个人能做什么，取决于自己的权限。任务太慢或占用太多名额时，再调整时间和并发设置：

| 路径 | 默认 | 说明 |
|---|---|---|
| `plugins.xiaoqing_agent.enabled` | `false` | 总开关。关闭时，`xiaoqing_chat` 照常回复，就像没有安装 agent。新设置发布后，从下一条消息开始生效 |
| `plugins.xiaoqing_agent.ai.routes.agent` | 必填 | 执行任务的 route，模型要支持 `tools` 调用 |
| `plugins.xiaoqing_agent.ai.routes.vision` | 可选 | 给 `read_image` 看图，也替只支持文本的执行模型把图片转成文字。模型要声明支持 `image` |
| `plugins.xiaoqing_agent.ai.routes.triage` | 复用 `agent` | 判断用户是想聊天还是要做事的 route，建议用快速且关闭思考的模型 |
| `plugins.xiaoqing_agent.inline_wait_seconds` | `12` | 当前消息等待结果的时限。超时后本轮安静结束，任务完成时主动向原会话发送结果 |
| `plugins.xiaoqing_agent.task_timeout_seconds` | `1800` | 一个任务最多运行多少秒 |
| `plugins.xiaoqing_agent.max_steps` | `40` | 一个任务最多调用模型几轮 |
| `plugins.xiaoqing_agent.max_admin_tasks` | `3` | 所有 Bot 管理员合计最多同时运行几个任务 |
| `plugins.xiaoqing_agent.max_member_tasks` | `4` | 其他人合计最多同时运行几个任务。`0` 表示只有 Bot 管理员能用 |
| `plugins.xiaoqing_agent.max_tasks_per_member` | `1` | 除管理员外，每人最多同时运行几个任务 |
| `plugins.xiaoqing_agent.approval_hours` | `24` | 定时任务运行时没人在场，需要本人批准的操作会先记下，过多少小时没批准就作废（1–168） |

Agent 使用任务发起人的命令权限，每条命令还会单独检查权限：

- Python、Shell 和文件读写，跟随 `/shell` 的权限。
- SSH 跟随 `/ssh` 的权限。
- Codex 跟随 `/codex` 的权限。

`plugin.json` 把这三条命令限定为 Bot 管理员使用。私聊中安排的定时任务到点时，小青会按发起人当时的身份重新检查权限，不会沿用排任务时的权限。条数和间隔在 Core 的 [`user_schedules`](#用户的定时任务) 里设置。全部字段、工具和数据目录见 [XiaoQing Agent](../plugins/xiaoqing_agent/README.md#开启)。

### XiaoQing Life

这个插件管理小青自己的网上生活。想让她主动上网、看视频和画旅行明信片时，开启 `enabled`，并配置 `reasoning` route。生活模拟默认关闭，但观测站网站会随插件启动。费用太高或活动太频繁时，调整每天的次数：

| 路径 | 默认 | 说明 |
|---|---|---|
| `plugins.xiaoqing_life.enabled` | `false` | 总开关。关闭时，定时任务不做事，`life.turn_context` 返回 `None`，聊天就像没安装这个插件 |
| `plugins.xiaoqing_life.ai.routes.reasoning` | 必填 | 消化、研究、整理内容和睡前写日记时使用的 route。没有配置时，上网只记录“模型未配置”，等一段时间再试 |
| `plugins.xiaoqing_life.ai.routes.vision` | 无 | 检查梗图是否安全，并描述视频截图。没有配置时不收梗图，看视频只读字幕和文字 |
| `plugins.xiaoqing_life.ai.routes.transcription` | 无 | 把视频里没有字幕的片段转成文字。使用 OpenAI 兼容的 `/audio/transcriptions`，模型要声明支持 `audio` 模态。没有配置时不转写 |
| `plugins.xiaoqing_life.seed_interests` | 21 个初始兴趣 | 她的核心兴趣。按兴趣上网时，有一半会用它们搜索。代码不会读取人设卡，所以这里要和 `xiaoqing_chat` 人设卡中“喜好与口味”的爱好一致。改人设卡时，也要同步修改这一项 |
| `plugins.xiaoqing_life.max_watch_requests_per_day` | `5` | 朋友请她看的视频，每天最多开始看几个 |
| `plugins.xiaoqing_life.max_watch_llm_calls_per_day` | `65` | 看朋友请她看的视频时，每天最多调用几次模型，包括看完后的整理。和 `max_llm_calls_per_day` 分开计算，在调用前计数，失败也不退还。默认按 5 个视频、每个约 13 次计算 |
| `plugins.xiaoqing_life.max_sessions_per_day` | `5` | 按她的作息，每天最多上网几次。一天从配置时区的凌晨 5 点开始算，朋友请她看的视频不算 |
| `plugins.xiaoqing_life.max_llm_calls_per_day` | `60` | 她自己的活动每天最多调用几次模型，包括上网、睡前整理和 `/life watch` 按秒数指定的片段。在调用前计数，失败也不退还。朋友请她看的视频另算，管理员的 `/life watch <链接> all` 不计入任何一份。按默认值，两份合计一天最多 125 次 |
| `plugins.xiaoqing_life.browse_when_busy` | `false` | 作息显示她在忙时，是否允许她偷偷刷一下 |
| `plugins.xiaoqing_life.blocked_keywords` | `[]` | 除了内置屏蔽词，还要丢弃包含哪些词的内容 |
| `plugins.xiaoqing_life.web_port` | `12002` | 观测站的监听端口，范围 `1..65535`，只绑定 `127.0.0.1`。下次启动或重载插件时生效 |
| `plugins.xiaoqing_life.travel_enabled` | `true` | 是否每天请 Codex 画旅行明信片。`enabled` 关闭时不画 |

想控制聊天能不能使用这些经历，就改 `xiaoqing_chat` 行为配置里的 `life.enable_online_life`、`life.online_life_timeout_seconds`、`life.enable_life_memes`、`life.enable_life_share` 和 `life.enable_watch_requests`。全部字段、命令和数据目录见 [XiaoQing Life](../plugins/xiaoqing_life/README.md#开启)，网站页面和旅行明信片见[小青观测站](../plugins/xiaoqing_life/README.md#小青观测站)。

### XiaoQing Memory

XiaoQing Memory 让聊天、办事和网上生活使用同一份长期记忆，默认开启。想关闭记忆、换整理模型，或者调整整理时间和费用时，改下面的字段：

| 路径 | 默认 | 说明 |
|---|---|---|
| `plugins.xiaoqing_memory.enabled` | `true` | 总开关。关闭时，`memory.*` 服务返回 `None`，聊天、办事和网上生活照常工作，只是没有长期记忆 |
| `plugins.xiaoqing_memory.ai.routes.reasoning` | 无 | 夜间整理使用的 route。没有配置时，只记录和取用，不整理 |
| `plugins.xiaoqing_memory.event_keep_days` | `365` | 原始记录保留多少天，过期后按整月删除 |
| `plugins.xiaoqing_memory.night_start` / `night_end` | `"02:00"` / `"05:00"` | 夜间从几点到几点整理，使用配置时区 |
| `plugins.xiaoqing_memory.backlog_trigger_events` | `150` | 没整理的新记录积到多少条时，上面这段时间以外也会整理 |
| `plugins.xiaoqing_memory.max_llm_calls_per_day` | `16` | 整理记忆时，每天最多调用几次模型。在调用前计数，失败也不退还 |

其他预算、上限和保留时间见 [XiaoQing Memory](../plugins/xiaoqing_memory/README.md#配置字段)。

### XiaoQing Companion

想让小青主动和某个人或群聊起合适的话题，就打开对应的主动素材账本。每个人、每个群各有一本，全部默认关闭。素材太多时，再调整两项上限：

| 路径 | 默认 | 说明 |
|---|---|---|
| `plugins.xiaoqing_companion.default_on` | `[]` | 默认打开哪些账本，写成 `u<QQ号>` / `g<群号>`，只写在本机配置里。用户自己设过开关的，以用户的设置为准。范围写错时，会记一条 `config.default_on_invalid` 警告 |
| `plugins.xiaoqing_companion.max_inbox_offers` | `30` | 一本账里最多留几条还没说的素材。满了以后，去掉排在最后的那条 |
| `plugins.xiaoqing_companion.max_offers_per_source_per_day` | `10` | 最近 24 小时内，同一个插件最多给同一本账放几条素材。已经说出的和还没说的都算 |

开关、命令和插件提交素材的方法，见 [XiaoQing Companion](../plugins/xiaoqing_companion/README.md)。`xiaoqing_chat` 主动私聊时，只找已打开账本的人。每天几次、两次至少隔多久，由聊天行为配置里的 `proactive.private_daily_budget` 和 `proactive.private_min_interval_minutes` 决定，见 [XiaoQing Chat 的主动开口配置](../plugins/xiaoqing_chat/README.md#主动开口)。

账本收到高优先级或快到期的素材后，聊天会在一分钟内检查能不能对那个会话主动开口。这由每分钟运行一次的 `targeted` 定时任务 `xiaoqing_chat.urgent_proactive` 完成。

这个任务和其他定时任务一样，按自己的 ID 取目标群。它先读取 `plugins.xiaoqing_chat.schedules."xiaoqing_chat.urgent_proactive".group_ids`，没写时使用 `default_group_ids`。如果你给普通的主动任务 `xiaoqing_chat.proactive` 单独写了 `group_ids`，这里也要写同一份，两个任务才会在同一组群里说话：

```json
{
  "plugins": {
    "xiaoqing_chat": {
      "schedules": {
        "xiaoqing_chat.proactive": {"group_ids": [987654321]},
        "xiaoqing_chat.urgent_proactive": {"group_ids": [987654321]}
      }
    }
  }
}
```

下面这些插件可以给账本提供素材：

| 插件 | 提供什么 |
|---|---|
| `arxiv_filter` | 每天筛出的论文 |
| `ads_paper` | 新引用、研究兴趣方向的新论文、快到的截稿日期 |
| `codex` | arXiv 每日摘要 |
| `pendo` | 到点的日程和待办、每日简报 |
| `github` | 每日 Trending 榜单里命中关键词的热门项目 |
| `apod` | 每日天文图 |
| `twitter` | 新抓到的趣图 |

这些插件只往账本里放素材。账本关闭，或没有安装 `xiaoqing_companion` 时，它们自己的推送和命令照常使用。下面的设置决定素材放进哪些账本、带什么标签：

| 路径 | 默认 | 说明 |
|---|---|---|
| `plugins.arxiv_filter.offer_scopes` | `[]` | 每天的论文还要放进哪些账本。定时推送的目标群，以及给过论文反馈的人或群，会自动加入 |
| `plugins.arxiv_filter.offer_keywords` | 内置的 20 个关键词 | 论文标题出现这些词时，把它们写进 `tags`。按整词匹配，不分大小写，词尾多一个 s 也算。填写后会整份替换默认关键词，超过 24 字的不使用。默认关键词见 [arXiv Filter](../plugins/arxiv_filter/README.md#论文反馈与主动素材) |
| `plugins.github.offer_scopes` | `[]` | 定时任务 `github_offers` 每天 09:30 把命中关键词的前两个热门项目放进哪些账本。列表为空时，不抓取榜单 |
| `plugins.github.offer_keywords` | `["ai", "llm", "agent", "python"]` | 在项目名称、描述和语言中匹配的关键词，规则和上一项的论文关键词相同。命中的词写进 `tags`，超过 24 字的不使用 |
| `plugins.apod.offer_scopes` | `[]` | 每天 13:30 的定时任务抓到图片后，把图和本地缓存放进哪些账本。手动使用 `/apod` 时不放 |
| `plugins.twitter.offer_scopes` | `[]` | 每轮抓到新图后，把最新一张图和本地缓存放进哪些账本。每本账每天最多放一张 |

账本范围写成 `u<QQ号>` / `g<群号>`，只写在本机配置里。范围写错时，账本不收素材，并记一条 `companion.offer_rejected` 警告。

### QingSSH

远端命令经常超时、QQ 消息太长或发送太快时，调整 `plugins.qingssh` 里的公开设置。想保留更多完整输出时，再改归档上限。

| 要调整什么 | 字段和示例值 | 作用 |
|---|---|---|
| 命令 | `command_timeout_seconds=30` | 一条远端命令最多运行多少秒。`0` 表示不限时，由管理员主动停止 |
| QQ action | `qq_max_actions=6` | 一次结果最多发几条 QQ 消息（action） |
| QQ 文本 | `qq_max_text_chars=10000`、`qq_max_message_chars=1800` | 一次结果的总字数上限，以及每条消息的字数上限 |
| 首尾预览 | `qq_head_chars=6000`、`qq_tail_chars=2000` | 输出太长时，开头和结尾各最多预览多少字符 |
| 投递 | `qq_send_interval_seconds=0.35`、`qq_send_timeout_seconds=5` | 两条 QQ 消息间隔几秒，以及每次发送最多等几秒 |
| 归档 | `archive_max_bytes=67108864`、`archive_tail_bytes=1048576`、`archive_retention_files=20` | 每份归档最大多少字节、超出时保留结尾多少字节，以及最多保留几份 |

还有一些数据保存在别处。备份时，下面这些都要包括：

| 数据 | 保存在哪里 | 怎么修改 |
|---|---|---|
| 服务器索引：主机、端口、用户名、认证方式和私钥路径 | `data/qingssh/servers.json` | 使用 `/ssh add`、`/ssh remove` 等管理员命令 |
| 密码 | 插件密钥存储，服务器索引中只有 `password_ref` 引用 | 管理员在私聊中用 `/ssh add` 写入，删除服务器时回收 |
| 私钥 | 服务器索引的 `key_path` 指向的本机文件 | 由部署者自己管理 |
| Host Key，用来核对服务器身份 | 当前系统用户的 `~/.ssh/known_hosts` | 管理员先从可信渠道核对指纹，再手动添加或更新 |
| `~/.ssh/config` 里的主机与跳板设置 | 当前系统用户的 `~/.ssh/config` | 手动编辑后，用 `/ssh import`、`/sshconfig` 读取 |

> [!WARNING]
> 服务器没有 Host Key 记录，或记录与服务器不一致时，QingSSH 会拒绝连接，不会自动添加指纹。不要直接信任第一次收到的指纹。

`servers.json` 读取失败时，插件会阻止后续写入，防止用空数据覆盖原文件。修好文件后重新加载插件。连接配置的字段说明见 [QingSSH 配置](../plugins/qingssh/README.md#服务器配置)。

### Codex

想同时运行更多任务、延长运行时间，或者调整输出、图片和执行权限时，修改 `plugins.codex`。

> [!WARNING]
> `sandbox="danger-full-access"` 让 Codex CLI 使用 Bot 账户能访问的全部文件系统权限。`approval_policy="never"` 让它执行操作前不请求批准。两项一起使用前，确认 Bot 账户的权限都可以交给任务，并限制管理员账号。

| 要调整什么 | 字段和示例值 | 作用 |
|---|---|---|
| 队列 | `max_parallel_jobs=2`、`per_session_queue_limit=10` | 全局最多同时运行几个任务，每个会话最多排队几个任务 |
| 进程 | `spawn_timeout_seconds=30`、`job_timeout_seconds=3600` | 最多等待 CLI 启动多少秒，以及一个任务最多运行多少秒 |
| 输出 | `max_stdout_bytes`、`max_stderr_bytes`、`max_json_line_bytes`、`max_final_output_bytes` | stdout、stderr、一行 JSONL 和最终结果各最多多少字节 |
| QQ | `max_qq_text_chars=60000`、`max_qq_images=10` | QQ 文本最多多少字符，以及最多发送几张图片 |
| 扫描任务生成的文件 | `artifact_scan_max_entries=5000`、`artifact_scan_max_depth=8` | 最多检查多少个项目，以及最多进入几层目录 |
| 图片 | `max_image_artifacts`、`max_image_bytes`、`max_image_total_bytes`、`max_image_pixels`、`max_image_frames` | 图片数量、单张和总字节数、解码后的像素数和帧数上限 |
| 沙箱（执行环境限制） | `sandbox="workspace-write"` | 可选 `read-only`、`workspace-write`、`danger-full-access` |
| 审批 | `approval_policy="never"` | 可选 `untrusted`、`on-failure`、`on-request`、`never` |
| 仓库 | `skip_git_repo_check=true` | 是否跳过 Codex CLI 对 Git 仓库的检查 |
| 旅行明信片 | `travel_model=""` | `xiaoqing_life` 的旅行绘图任务使用的模型。留空时使用 CLI 的默认模型 |

工作目录、允许访问的目录、保留时间、磁盘紧急阈值和 arXiv 摘要会话等设置，见 [Codex 配置](../plugins/codex/README.md#基础配置)。

### Shell 与 Smalltalk

想在 Windows 上使用 `ls`、`grep` 等命令时，可以把 Shell 的运行方式从 `direct` 换成 `git-bash`，并填写程序路径。想让闲聊文字偶尔转成语音时，再调整 `voice_probability`。

| 路径 | 示例 | 说明 |
|---|---|---|
| `plugins.shell.terminal.backend` | `"direct"` | `direct` 用 `create_subprocess_exec` 直接启动外部程序。`git-bash` 把完整命令交给 Git Bash 执行 |
| `plugins.shell.terminal.executable` | Git Bash 绝对路径 | `git-bash` 使用的程序路径 |
| `plugins.smalltalk.voice_probability` | `0` | 纯文本闲聊转成语音的概率，范围 `0..1` |

Shell 命令的启用列表、列表合并方式和超时，写在 `secrets.plugins.shell` 里。两种运行方式都会在启动命令前检查启用列表和高风险写法。完整限制和字段见 [Shell 配置](../plugins/shell/README.md#终端配置)。全部 36 个插件的配置和数据位置见[插件使用手册](09-plugins.md)。

---

## Secrets

接入新服务、更换密钥或管理员时，改 `config/secrets.json`。先用下面两张表找到字段，再按[配置热重载](#配置热重载)里的步骤更新。

Core 使用这些顶层字段：

| 字段 | 用途 |
|---|---|
| `inbound_token` | HTTP/WS Inbound 的 Bearer token |
| `onebot_token` | 主动 WebSocket 与 HTTP Action 的 Bearer token |
| `admin_user_ids` | Bot 管理员的 QQ 列表 |
| `ai.providers.<name>.api_key` | AI Provider 的 API Key |
| `plugins.<name>` | 插件的私有凭据 |

填写时注意：

- 启用 Inbound 监听时，`inbound_token` 要使用高熵字符串，也就是足够长的随机值，且不能为空。
- `onebot_token` 要和 OneBot 中设置的 token 一致。双方约定匿名连接时，两边都留空。
- `admin_user_ids` 使用正整数 QQ 列表，例如 `[123456789]`。列表格式不正确时，Core 会清空整个管理员名单。

示例 secrets 里有这些插件字段：

| 命名空间 | 字段 | 用途 |
|---|---|---|
| `plugins.flickr` | `api_key` | Flickr App Garden 公共只读 API Key |
| `plugins.wolframalpha` | `appid` | Wolfram\|Alpha App ID |
| `plugins.voice` | `subscription_key`、`region`、`voice_name`、`style`、`role`、`proxy` | Azure Speech 凭据、音色与代理 |
| `plugins.chat` | `token`、`bot_id`、`proxy` | Coze API 凭据与代理 |
| `plugins.twitter` | `user_id`、`headers.authorization`、`cookies`、`proxy`、`max_pages` | 抓取 X/Twitter 时使用的身份、会话和最多页数 |
| `plugins.signin.yingshijufeng` | `app_id`、`kdt_id`、`access_token`、`sid` | 影视飓风的有赞签到凭据 |
| `plugins.ads_paper` | `ads_token` | SciX API Token。SciX 是 NASA ADS 的继任服务，原来的 ADS Token 仍然有效 |

QingSSH 的 `/ssh add` 会把密码写进自己的 secret 命名空间，删除服务器时再回收。Shell 和 Codex 会读取各自命名空间里的设置，但没有专门维护这些设置的命令。`secrets.plugins.codex` 与公开设置有同名字段时，Codex 使用 secrets 里的值。完整字段见对应插件的 README。

生产环境使用随机的高熵 token，并通过文件权限、备份策略和主机访问控制保护 secrets 文件。反向代理还可以增加来源限制、速率限制和外层认证。

---

## 配置热重载

管理员发送下面的命令，可以让小青重新读取设置和插件：

```text
/reload
```

新设置发布后，小青会回复 `✅ 配置已重载，插件正在后台重载，完成后通知`。这时，网络切换可能还在后台进行。插件也重载完后，你会收到 `✅ 插件重载完成` 和用时。如果收到失败或未启动的提示，按 [Bot Core](../plugins/bot_core/README.md) 中的说明处理。

Core 按下面的顺序发布和应用设置：

1. `ConfigManager` 连续三次读到相同的两个文件后，才继续处理，最多读取六次。
2. 检查 JSON、字段结构、数值范围和地址，并确认 secrets 能不能使用。
3. ConfigManager 生成新的 revision。插件设置和 AI route 从这份新快照中读取。
4. Core 马上更新管理员，以及现有 OneBot 连接和 Inbound 监听使用的凭据。凭据无效，或连接不再匹配新设置时，先撤销。
5. 应用检查 Session 超时、并发数和插件检查间隔，再依次更新 Bot 名称与命令前缀、`plugin_execution`、插件 watcher、Session 超时和并发数。
6. 应用启动后台任务，依次处理时区、OneBot HTTP Action、主动 WebSocket 和 Inbound。时区变化时，先重建调度器并重排定时任务。
7. Core 通知订阅配置变化的插件，并给它们同一个 revision。通知插件时，不等第 6 步完成。

如果第 6 步还没完成就应用了更新的 revision，Core 会取消旧任务。只有最新的 revision 可以继续修改运行状态。

六次都没读到连续三次相同的内容时，Core 会继续使用原来的公开设置，但撤销全部凭据，`/reload` 也会报错。

### 更换已有密钥

只换一项已有密钥时，可以在 QQ 私聊中完成，不用编辑文件。下面以 Flickr API Key 为例：

1. 用管理员 QQ 私聊小青，查看已有字段。目录只显示字段名，单项值会打码：

   ```text
   /get_secret plugins.flickr
   ```

2. 写入新值：

   ```text
   /set_secret plugins.flickr.api_key replace-with-new-key
   ```

3. 收到 `✅ 已更新 plugins.flickr.api_key` 和打码后的新值，说明更新成功。Core 会在锁定配置后写入文件，并马上发布新的 revision。不需要再发送 `/reload`。

4. 用这个密钥对应的功能确认新值有效。

`/set_secret` 只能修改已经存在的路径。路径不存在时，小青会回复 `❌ 配置路径不存在`。要新增字段，使用下面替换 `secrets.json` 的步骤。磁盘上的 secrets 已被其他程序改过时，这次写入会被拒绝，先核对并确认外部改动，再重试命令。

> [!WARNING]
> `/set_secret` 会先按 JSON 判断值的类型。`123456` 会保存为数字，`"123456"` 才是字符串。token 写成数字后会失效。修改管理员时必须传入完整列表，例如 `/set_secret admin_user_ids [123456789]`。列表格式错误会让所有管理员失去权限。

> [!WARNING]
> 不要用 `/set_secret` 更换 `inbound_token` 或 `onebot_token`。一端先换 token 后，当前连接可能马上断开，你也可能收不到回复。按 [修改公开配置或连接 token](#修改公开配置或连接-token) 的步骤，同时更新小青和 OneBot。

### 增删密钥或一次更换多项

需要新增字段、删除字段，或者一次更换多项时，保持 `config.json` 不变，只替换 `secrets.json`。如果其中包含连接 token，改用[停服步骤](#修改公开配置或连接-token)。

1. 在运行目录里复制一份临时文件。Git 会忽略这个 `.tmp` 文件：

   ```bash
   cp -p config/secrets.json config/secrets.json.tmp
   ```

   使用 Windows PowerShell 时，执行：

   ```powershell
   Copy-Item config/secrets.json config/secrets.json.tmp
   ```

2. 编辑并保存 `config/secrets.json.tmp`，正式文件先不要动。

3. 执行下面的命令。它先检查 JSON，成功后再用临时文件原子替换正式文件，避免 Core 读到只写了一半的内容。JSON 有错时，正式文件不会改变。Windows PowerShell 也使用这条命令：

   ```bash
   python -c "import json, os; json.load(open('config/secrets.json.tmp', encoding='utf-8')); os.replace('config/secrets.json.tmp', 'config/secrets.json')"
   ```

4. 检查新文件的访问权限。替换后的文件会使用临时文件的权限，Windows 部署也要重新检查 ACL。

5. 等待通知。如果替换前两个文件已经确认为一套，而且这次只改变了 `secrets.json`，小青会继续使用原来的凭据。Core 通过当前可信的 OneBot 连接，私聊所有现任管理员。通知开头是 `🔐 检测到 secrets.json 外部修改`，并说明文件完整、格式有效。

6. 核对通知中的新增、删除和修改路径，再确认磁盘上的文件就是你改的那份。通知最多列出 30 个字段，不显示具体值，其余只显示数量。

7. 确认无误后，发送 `/reload`。Core 会重新读取磁盘上的文件，确认后一次换上新凭据。检查命令回复，再试用一次对应功能。

没收到通知时，先检查日志。当前没有管理员会记 `secrets.pending.no_admin`，发送失败会记 `secrets.pending.notify_failed`，没有得到送达确认会记 `secrets.pending.unconfirmed`。

> [!WARNING]
> 看到不是你做的修改时，不要发送 `/reload`，也不要重启，先检查是谁修改了文件并恢复正确内容。`/reload` 会使用发送命令时磁盘上的内容，它可能比通知里的版本更新。重启会直接使用磁盘上完整有效的文件，不会等你确认。

### 修改公开配置或连接 token

修改 `config.json`、`onebot_token`、`inbound_token`，或同时修改两个文件时，按下面的步骤停服更新。部署脚本也应按这个顺序执行：

1. 停止小青。Windows 生产启动链使用 `scripts/stop-bot.vbs`，等完成提示出现。使用 systemd 等服务管理器时，通过服务管理器停止。
2. 备份当前的两个文件，并像保护 secrets 一样保护备份。
3. 在同一目录写好完整的临时文件，检查内容和权限，再原子替换正式文件。两个文件都改时，把两个都替换好再继续。
4. 更换连接 token 时，同时更新 OneBot。`onebot_token` 用于小青连接 OneBot，`inbound_token` 用于 OneBot 上报消息。
5. 启动小青。启动时会把当前的有效公开设置和有效 secrets 确认为一套。
6. 在控制台中找到 `config.loaded config_status=valid secrets_status=valid`。Windows 生产启动链的这一行在 `logs/bot-monitor.log` 中。再用管理员 QQ 发送 `/metrics`，收到结果说明消息能正常收发，管理员身份也有效。

启动后不用再发送 `/reload`。如果你已经在运行时保存了 `config.json`，先停止服务，核对两个文件，再启动。即使部署有独立的 Inbound，此时它的 token 和管理员权限也已失效，不能用来执行 `/reload`。

### 生效矩阵

这张表说明 Core 拿到新设置后怎么换上。文件怎么安全保存、要不要停服，仍按上面的步骤处理。

| 改了什么 | 发布后怎么生效 |
|---|---|
| Bot 名称、前缀、默认群、Session、并发、时区 | 热重载，由 `/reload` 或配置 watcher 换上 |
| OneBot 地址、开关、队列与 token | 已确认的 revision 发布后，重新建立受影响的连接 |
| Inbound 地址、开关、worker、队列与 token | 已确认的 revision 发布后，监听设置有变化时启动候选 Listener（新监听器）并完成切换。只换 token 时，当前监听器直接使用新 token，旧连接失效 |
| `plugin_execution` 与插件 watcher 设置 | 热重载，由 `/reload` 或配置 watcher 换上 |
| AI Provider、profile、route 与 API Key | 已确认的 revision 发布后，从下一次 AI 调用开始使用 |
| 插件公开设置与私有凭据 | 已确认的 revision 发布后，由插件读取 |
| 定时任务目标群（`plugins.<插件名>.schedules`） | 已确认的 revision 发布后，从下一次执行开始使用 |
| 只替换了完整有效的 `secrets.json` | 管理员核对私聊中的字段列表后，发送 `/reload` 确认 |
| `data_root`、`logging`、`napcat_account`、`mkl_threading_layer` | 重启主进程或生产启动链 |
| 插件源码、Manifest 与 `watch_files` | 由 `/reload`、插件 watcher 更新，restart-only 环境要重启进程 |

### 读取失败时会怎样

公开设置读取失败时，Core 继续使用上一次有效的设置（last-known-good 快照）。凭据更敏感，文件无效时，或者两个文件没有确认为一套时，Core 会停用全部凭据。这种处理方式叫 fail-closed。

| 运行中发生了什么 | 公开设置 | 凭据和管理员 |
|---|---|---|
| 当前启用的公开设置已经确认，`config.json` 缺失、损坏、读不了或校验失败，已确认的 `secrets.json` 没有变化 | 继续使用上一次有效的设置 | 继续使用原来的凭据和管理员 |
| 凭据已因公开设置未确认而撤销，之后 `config.json` 又缺失、损坏、读不了或校验失败 | 继续使用当前设置 | 保持撤销 |
| `config.json` 有效但已变化，两个文件还没有一起确认 | watcher 换上新的公开设置 | 立即全部撤销，状态是 `INCONSISTENT` |
| `secrets.json` 缺失、损坏或读不了 | 继续使用当前设置。新的有效设置仍可发布 | 立即全部撤销 |
| 两个文件原本已确认为一套，`config.json` 没变，新的 `secrets.json` 完整有效 | 不变 | 继续使用原来的凭据，等待管理员用 `/reload` 确认 |
| 两个文件都变化 | 新设置有效时换上，否则继续使用上一次有效的设置 | 立即全部撤销。新的 secrets 有效时，状态是 `INCONSISTENT` |

凭据撤销后，OneBot 和 Inbound 连接、管理员身份、AI Key 和插件凭据都会失效。改好或换回文件后，也不要等它自动恢复。先停止服务，核对两个文件，再启动。

启动时还没有上一次有效的公开设置，所以 `config.json` 无效时会直接停止启动，见[启动时读不到有效配置](#启动时读不到有效配置)。

等待确认的 secrets 不会改变当前设置的 revision，也不会改变凭据版本。候选文件里的新值不会交给管理员名单、插件或网络连接。watcher 把每个文件的保存看作单独的变化，不会根据保存先后猜测两个文件是不是一套。即使内容相同，把文件替换成一份新文件也算变化，所以同样要确认。

读取配置时，还有下面的限制：

- 每个文件最多 8 MiB。
- JSON 最多 64 层，最多包含 100000 个节点（对象、列表和值都算节点）。
- 不接受 `NaN`、`Infinity` 等非有限数字。
- 文件反复变化，或内容超过上面的上限时，不会作为有效文件使用。

### 切换网络监听

修改 OneBot 地址或 token 后，主动 WebSocket 会断开，并用新设置重新连接。只更换 Inbound token 时，当前监听继续运行，旧 token 的连接会失效。

修改 Inbound 的监听地址、worker 或队列时，Core 会准备一个候选 Listener。两个监听器的端口没有重叠时，先启动新的，再停止旧的。端口有重叠时，先停止旧的，再启动新的。同一时间只有一个监听器接收新事件，也就是已经提交的 Listener。

假设新端口已被其他程序占用，新监听器就无法启动，日志会记 `config.apply.failed`。当前有可信 token 时，Core 让旧监听器在原地址继续接收事件。端口重叠时，它会尝试重新启动旧监听器。旧监听器只接受当前设置中的 token，换配置前的旧 token 已经失效。如果当前没有可信 token，它也不会接收事件。凭据和管理员权限仍有效时，排除端口问题后再发送 `/reload`，Core 会重新尝试切换。否则，停止服务后再启动。

---

## 生产配置检查表

上线前，逐项确认：

- `bot_name`、命令前缀和默认群符合实际使用的 QQ 场景。
- `inbound_token` 是高熵随机值。
- Inbound Listener 只绑定 loopback 或受控的代理网络。
- 反向代理已配置 TLS、允许的来源和速率限制。
- `admin_user_ids` 只包含当前管理员。
- AI Key 和插件凭据都写在 secrets 里。
- 定时任务目标群、服务器地址等部署设置写在 config 里，仓库文件与发布版本一致。
- 只替换有效的 `secrets.json` 时，管理员已核对字段列表，并发送了 `/reload`。修改公开配置、连接 token 或两个文件时，都按停服步骤处理。
- `data_root`、日志目录和备份目录都明确由谁管理。
- Windows 生产启动链中的 `logging.console` 为 `false`。
- `plugin_execution` 给耗时较长的插件设置了合适的时限、并发数和排队上限。
- Pendo Web 的 Cookie Secure 设置与 HTTPS 部署一致。
- 正式启动前，完成 `python scripts/run_full_uat.py --plan-only` 和完整 UAT。

---

## 下一步

- 首次部署：[快速开始](01-getting-started.md)
- 插件字段：[插件使用手册](09-plugins.md)
- 网络与消息路径：[消息处理流程](08-message-flow.md)
