# 07 - 高级主题

中文 | [English](en/07-advanced.md)

有些功能不能在一次命令里完成。例如，小青可能要等用户回答下一步，在后台运行几分钟，或在指定时间发消息。本章会带你处理这些情况，再说明并发、数据保存、错误处理、验证和部署。

> [!TIP]
> 先用 [插件开发指南](03-plugin-development.md) 写好一个基础插件，再按需要阅读本章。完整签名见 [API 参考](05-api-reference.md)。

---

## 私有 API 依赖登记

第三方库只保证公开接口的稳定性。升级后，它的内部方法可能改名或改变行为。小青还要用到少量私有 API，所以把它们都列在下面。升级依赖时，先查这张表，就知道要重新检查哪些代码。

| 位置 | 私有 API | 用途 | 不能使用或出错时怎么处理 |
|---|---|---|---|
| `core/plugin_manager_support.py` | `importlib._bootstrap._get_module_lock` | 插件热加载时，等待相关模块导入完成 | 用 `getattr` 查找接口，再实际检查模块锁能否挡住导入。不能使用时进入 restart-only 模式，修改插件后要重启进程 |
| `core/scheduler.py` | APScheduler 内部的 job store、executor、timer 和 pending future | 关闭调度器或切换时区时，等待正在运行的任务结束 | 检查所需属性、方法和数据类型。不能使用时改用公开的关闭方法，最多等待 5 秒 |
| `plugins/jupyter/jupyter_manager.py` | Jupyter 的 `_kill_kernel`，以及不同版本可能不同的清理方法 | 在不同 Jupyter 版本中终止内核 | `_invoke_cleanup` 读取方法签名，只传它接受的命名参数。一种方法失败后继续尝试下一种，并把结果写进清理报告 |
| `plugins/codex/runner.py` | `process._transport.get_pipe_transport` | 终止子进程后没能读完输出时，关闭剩余管道 | 先检查接口能否调用。关闭一条管道出错时，继续关闭其他管道。进程树由单独的步骤终止并等待结束 |

每处调用都要先检查接口，分开处理错误，提供其他清理办法，并在升级测试中覆盖。升级依赖时，运行私有 API 探针测试，再测试一次完整的关闭过程。

---

## 权限模型

假设群管理员可以清空群聊记录，但只有 Bot 管理员能执行服务器命令。如果每个插件都自己判断权限，用户直接发送和 agent 代为执行时，结果就可能不一致。

因此，项目只用一套命令权限。每条命令在 `plugin.json` 里写明谁能使用、能在哪里使用，Core 的 `core.router.command_access` 统一检查。

| 声明 | 含义 |
|---|---|
| `admin_only: true` | 顶层命令只给 Bot 管理员使用，Core 将它转换为 `permission: bot_admin` |
| `permission` | `public` 给所有人使用，`group_admin` 给当前群群主、群管理员和 Bot 管理员使用，`bot_admin` 只给 Bot 管理员使用。子节点只能收紧权限 |
| `contexts` | 可以在 `private`、`group` 中的哪些地方使用。子节点只能使用父子都允许的场景 |

以下情况都使用同一项检查：

- 执行命令：用户直接发送和 agent 通过 `command_runner` 代为执行时，规则相同。
- 继续会话：每次收到后续消息前，Core 会检查这个人能不能使用会话所属插件的至少一条顶层命令。都不能用时，关闭会话。没有顶层命令的插件不受这项检查影响。
- 提供其他能力：密钥管理跟随 `/set_secret`，QQ 操作（`onebot_actions`）跟随 `/qq`，用户触发的 arXiv 摘要跟随 `/codex`。agent 的本机工具、SSH 和 Codex 分别跟随 `/shell`、`/ssh`、`/codex`。忘掉一个范围（`scope_forget`）在私聊中跟随 `/xc reset`，在群里跟随 `/xc reset confirm`。每次使用前，Core 都会按当前配置复核。插件自己的 arXiv 定时任务由系统执行，可以直接使用摘要能力。
- 给模型看命令：agent 的命令清单只显示发起人当前能用的命令。

如果一条命令里的操作需要不同权限，把它们拆成子命令。例如，Minecraft 的 `/mc` 对所有人开放，但把 `/mc run` 限定给 Bot 管理员：

```json
{
  "name": "run",
  "aliases": ["执行"],
  "help": "原样执行一条服务器命令",
  "usage": "/mc run <服务器命令>",
  "effect": "execute",
  "permission": "bot_admin"
}
```

公开的 `/mc say` 是另一个子命令。`/xc reset confirm` 也与可以在私聊使用的 `/xc reset` 分开：前者只允许在群聊使用，并限定给群管理员。

处理命令时，使用 Core 已检查过权限的子命令：

```python
# plugins/minecraft/main.py
from core.router import resolve_context_subcommand

# 按 Core 已校验权限的子命令分发，避免自行分词绕过权限声明
subcommand, arguments = resolve_context_subcommand(context, "minecraft.mc", args)
if subcommand == "run":
    return await run_server_command(arguments)
```

这里的 `run_server_command()` 是插件自己的处理函数。写数据的操作也要确认调用从哪个子命令进入，例如 color 只接受 `add`、`delete` 节点。

> [!WARNING]
> 不要用 `is_bot_admin` 替代命令声明，也不要自己分词来选择受限的操作。`context.capabilities.is_bot_admin` 只用于检查具体对象的权限，例如只有任务的发起人或 Bot 管理员能停止某个 agent 任务。

---

## 多轮会话模式

玩猜数字时，插件要记住答案和已猜次数，再等用户发来下一个数字。会话会把后续消息交给同一个插件，并保存每一步的数据：

```mermaid
flowchart TD
    A["命令入口"] --> B["create_session()"]
    B --> C["用户后续消息"]
    C --> D["handle_session()"]
    D --> E["返回时保存 session 修改"]
    E --> F["end_session()"]
```

下面的例子会让用户猜 1 到 100 之间的数字，猜对后结束会话：

```python
# plugins/guess_number/main.py
import random

from core.args import parse_int
from core.plugin_base import segments


async def handle(command, args, event, context):
    # 启动 5 分钟会话并写入初始谜底与计数
    await context.create_session(
        {"answer": random.randint(1, 100), "attempts": 0},
        timeout=300.0,
    )
    return segments("请输入 1 到 100 的整数")


async def handle_session(text, event, context, session):
    # 直接在工作副本 session 上修改，函数正常返回后由 Core 一次提交
    value = parse_int(text, minimum=1, maximum=100)
    if value is None:
        return segments("请输入 1 到 100 的整数")

    attempts = session.get("attempts", 0) + 1
    session.set("attempts", attempts)
    answer = session.get("answer")
    if value == answer:
        await context.end_session()
        return segments(f"猜对了，一共猜了 {attempts} 次")
    return segments("大了" if value > answer else "小了")
```

调用 `handle_session()` 时，Core 会锁住这份会话，并把工作副本传给插件。你直接修改 `session`，函数正常返回后，修改才会保存。如果函数抛出异常，Core 会丢弃修改、调用插件的 `close_session()`，然后结束会话。函数返回 `None` 时，修改仍会保存，但消息还会继续匹配命令。

> [!WARNING]
> 不要在 `handle_session()` 里调用 `context.update_session()`。它会尝试再次修改已经锁住的会话，并抛出 `RuntimeError`。在命令入口或单独的后台任务里修改会话时，才使用 `update_session()`。它会等正在处理的消息结束。

一次修改只能访问一个会话，不能在回调里再读写其他会话。需要协调多个用户或群时，把协调代码放在回调外面，用业务数据库或专用锁保存结果。

Core 每次继续会话前，都会按上面的规则检查权限。用户失去权限，或当前场景不再允许使用时，Core 会调用插件的 `close_session()`、结束会话，并回复 `你在这里已经不能再用这个功能，会话已关闭`。退出词、失败后的清理等规则见 [`close_session()`](03-plugin-development.md#close_session)，完整会话接口见 [Session API](05-api-reference.md#session-api)。

---

## 后台任务模式

一次分析可能要运行 10 分钟，但插件入口的时限默认是 60 秒。你可以让命令先保存任务、立即回复任务编号，再由插件自己的后台程序继续：

```mermaid
flowchart LR
    subgraph Cmd["命令入口"]
        A1["校验任务"] --> A2["写入队列与持久状态"] --> A3["返回 job ID"]
    end
    subgraph Worker["后台 worker"]
        B1["执行任务"] --> B2["保存 artifacts"] --> B3["context.send_action()"] --> B4["提交完成状态"]
    end
    A2 -.-> B1
```

这里的 worker 是从队列取出任务并运行的后台程序。开始写之前，先定好下面几件事，避免任务无限增加，或重启后重复执行：

- **能排多少**：限制每个用户、每个标签和整个插件的排队数量。达到上限时，直接告诉用户队列已满。
- **能同时运行几个**：限制并行任务数。
- **怎么取消**：区分排队中和正在运行的任务，并停掉它启动的整棵进程树。
- **重启后怎么办**：决定哪些任务继续、哪些标为中断。用幂等键识别同一个任务，避免重复执行。
- **最多产生多少内容**：限制输出字节数、文件和消息数量。
- **重载时怎么停**：检查完新版 Manifest 和文件后，Core 会取消旧版正在运行的入口，默认最多等 5 秒（`drain_timeout_seconds`）。入口都结束后，Core 调用 `shutdown()`，最多等 30 秒。插件要在这里停止接收新任务，并处理后台任务。旧版成功关闭后，Core 才会导入并初始化新版。旧版没有按时结束，或 `shutdown()` 失败时，Core 会隔离插件，不加载新版。
- **什么时候标为完成**：确认消息送达后再更新业务状态。分别处理明确失败和结果未知，结果未知时不要自动重发。

你可以参考 Codex 插件和 XiaoQing Agent 的完整实现。

agent 还处理了一种特殊情况：命令先预留一张图片并返回发送回执，但 agent 要等稍后才真正发出附件。agent 会保存这份回执，等附件发出后再更新业务状态。附件没发出或任务结束时，释放预留。回执用法见 [发送回执](05-api-reference.md#发送回执coredelivery)。

---

## 定时任务

你想每天早上 8 点发送天气，不能让一条命令一直等到明天。在 Manifest 的 `schedule` 中填写时间和处理函数，Core 就会按时调用它。

完整的字段、投递模式和目标群规则见 [调度字段](03-plugin-development.md#调度字段)，函数写法见 [调度函数](03-plugin-development.md#调度函数)。下面是常用的 CronTrigger 写法，时间使用配置中的时区：

| 场景 | `cron` |
|---|---|
| 每天 08:00 | `{"hour": 8, "minute": 0}` |
| 每两小时 | `{"hour": "*/2"}` |
| 工作日 09:00 | `{"day_of_week": "mon-fri", "hour": 9}` |
| 每月 1 日 | `{"day": 1, "hour": 0}` |

同一个插件任务还没结束时，Core 不会再启动一份。错过的多次执行会合并为一次，错过超过 60 秒就不再补跑。

插件加载、重载或卸载后，Core 会更新它的定时任务。更新前会先检查全部新任务，再把旧任务一起换掉。有任务写错时，插件的命令仍可使用，但这次更新的定时任务不会运行。日志会记下 `plugin.change_handler.failed`。

假设一条通知要发到十个群，发到第四个时失败。如果下次从头开始，前三个群就会收到重复通知。`core.durable_fanout` 会记住每个群的进度，下次只处理剩下的群：

```python
# plugins/example_fanout/main.py
from functools import partial

from core.delivery import DeliveryReceipt, send_with_receipt
from core.durable_fanout import (
    clear_pending,
    create_pending,
    default_group_targets,
    load_pending,
    mark_delivered,
)
from core.lifecycle import to_thread_owned
from core.plugin_base import build_action, segments


async def scheduled_announcement(context):
    # 先尝试恢复上次未发完的进度；没有时再创建新的待投递清单
    path    = context.data_dir / "announcement.json"
    pending = await to_thread_owned(load_pending, path)
    if pending is None:
        targets = default_group_targets(context)
        if not targets:
            return None
        pending = await to_thread_owned(
            create_pending,
            path,
            event_id = f"announcement:{context.now():%Y-%m-%d}",
            payload  = segments("今天的公告"),
            targets  = targets,
            commit   = {},
        )

    # 逐群发送，只有收到送达确认或不确定回执才标记该群已处理
    for target in pending.pending_targets():
        action = build_action(pending.payload, None, target.target_id)
        if action is None:
            continue
        confirm = partial(to_thread_owned, mark_delivered, path, pending, target)
        receipt = DeliveryReceipt(
            expected_actions = 1,
            commit           = confirm,
            rollback         = lambda: None,
            unknown          = confirm,
        )
        await send_with_receipt(context.send_action, action, receipt)
        if receipt.callback_error is not None:
            raise receipt.callback_error

    # 全部目标完成后清理进度文件
    if pending.complete:
        await to_thread_owned(clear_pending, path)
```

把这个函数注册为 `targeted` 定时任务，并用 `sequential` 插件模式或自己的锁防止重复运行。函数自己发送消息，所以最后不返回消息。文件操作会在线程中运行，并等到真正写完才继续。

示例把“结果未知”也标为已处理，用于宁可漏发、也不重复发送的公告。如果漏发更严重，就要保存单独的“未知”状态，等人核对，不能直接重发。发送时的异常要按传输方式处理，完整示例见 `plugins/chime/main.py`。

每个进度文件只记录一条待发送通知。创建新的会替换旧的，所以先用 `load_pending()` 检查。每条通知最多有 1000 个目标和 1000 个消息段，目标不能为空或重复，`event_id` 最多 256 个字符。已有文件的内容不正确时，Core 会抛出 `DurableFanoutStateError`。JSON 损坏时，会直接抛出解析错误。

---

## 声明式服务

假设 `smalltalk` 想用 `voice` 把回复变成语音。如果它直接导入 `voice` 的函数，就会绕过插件加载检查和使用限制，也可能在重载后继续调用旧代码。通过 Core 的服务调用，就能找到当前加载的插件，并检查双方的声明。

Core 预先定义了全部可用服务。提供服务的插件在 `services` 中导出函数，字段见 [声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。使用服务的插件写上 `uses_services`：

```json
{
  "uses_services": ["voice.synthesize_text"]
}
```

对应的服务通过 `capabilities` 使用。例如，`smalltalk` 使用 `context.capabilities.voice_synthesis.synthesize_text(text)`。

Core 会核对服务名、提供方、调用方、callback 和所需 capability。调用使用提供方插件的排队、并发和时限设置。重载时，Core 先检查新版 Manifest 和文件。检查通过后，它会停止旧版接收新调用，取消正在运行的调用，并在默认 5 秒的时限内等它们结束。旧版执行完 `shutdown()` 后，才导入并初始化新版，所以这段时间不能使用服务。失败后能否恢复旧版、何时隔离插件，见 [代际发布](02-architecture.md#代际发布)。

每项服务固定由一个插件提供。多数服务也限定了谁能使用，但 `companion.offer` 和 `companion.retract` 是开放服务。它们在服务表里的调用方是 `None`：任何插件只要在自己的 `uses_services` 中声明，就能使用。提供方导出时省略 `callers`，Core 每次都会检查调用方当前加载的 `plugin.json`。

开放服务可能收到任何插件写错的数据。提供方要返回错误说明，不要抛出异常。连续的异常会让 Core 暂停整个提供方插件，其他插件也无法继续使用它。

要新增服务或 capability，需要一起修改这些内容：

1. 在 `PluginServiceName` 或 `PluginCapabilityName` 中加入名称。
2. 写明服务由谁提供、谁能使用，开放服务的调用方写 `None`。新增 capability 时，写明哪些插件可以申请。
3. 添加 Protocol 或 capability 类型。
4. 更新 Manifest。
5. 测试授权和插件生命周期。

---

## 内嵌 Web 服务

有些插件除了 QQ 命令，还需要网页界面。例如，Pendo 让你在浏览器中管理日程。插件可以在 `init()` 中启动 FastAPI 或其他异步服务，在 `shutdown()` 中关闭它：

```python
# plugins/example_web/main.py
async def init(context):
    # 把内嵌服务挂在当前代的 context.state，重载时由旧代 shutdown 释放
    server = await start_web_server(context)
    context.state["web_server"] = server


async def shutdown(context):
    server = context.state.get("web_server")
    if server is not None:
        await server.stop()
```

这里的 `start_web_server()` 由你的插件提供。启动失败时，它要先清理已经占用的端口、连接和后台任务，再抛出错误。这样，重载后才能再次启动。

Web 代码较多时，可以这样划分文件：

```text
plugin/
├── main.py  Core 生命周期适配
├── config.py  插件配置解析
├── services/  业务服务
├── web/
│   ├── server.py  Web 生命周期
│   ├── api/  路由
│   ├── auth.py  认证与会话
│   └── static/  前端资源
└── data access  数据库与仓储
```

每一部分只负责自己的数据和资源：

- 插件在自己的生命周期里启动和关闭 Web Server。
- 数据库代码开始、提交或回滚事务。
- 认证代码管理凭据和登录会话。
- 路由检查请求参数，并整理响应。

完整实现见 [Pendo 架构说明](../plugins/pendo/ARCHITECTURE.md)。

---

## URL 处理扩展

群友可能发来一个普通网页，也可能发来指向内网设备的地址。如果插件直接访问它，就可能把内网内容带到群里，或被很大的页面占住。单 URL 消息会先在 Dispatcher 的 URL 阶段检查，再由 URL Parser 处理：

1. 规范化 URL。
2. 检查 scheme、DNS、目标网段和每次重定向。
3. 限制连接时间、总时长和响应大小。
4. 检查内容类型。
5. 提取长度受限的标题和摘要，以及受支持的媒体。
6. 生成 OneBot 消息段。

在你的插件里抓取公开网页时，使用同一个安全客户端：

```python
from core.safe_http import fetch_public_html

# 不可信网页链接先经 safe_http 校验公网地址与重定向，再解析预览
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个网页没有可用的预览")
```

HTTP 状态不成功，或返回的不是 HTML 时，函数返回 `None`。目标地址不安全或重定向过多时，抛出 `UnsafeUrlError`。响应过大或格式不对时，抛出 `SafeHttpError`。超时和其他网络错误也会抛出异常，插件要自己处理。

`core.safe_http` 会检查目标地址和重定向，并限制下载大小。固定地址的 API 可以使用 `core.bounded_http` 限制响应，但地址由用户或外部内容决定时，要使用 `core.safe_http`。业务代码只处理已经通过这些检查的内容。

> [!WARNING]
> 不要用 `context.http_session.get()` 直接访问用户发来的地址。它不会自动检查内网地址、DNS 和重定向。完整示例见 [HTTP](03-plugin-development.md#http)。

---

## Smalltalk Provider

普通聊天需要由一个插件统一回复，不能让每个插件都来抢答。`plugins.smalltalk_provider` 用来选择负责闲聊的插件，这个插件要提供 `handle_smalltalk()`：

```python
async def handle_smalltalk(text, event, context): ...
```

闲聊插件可以按需加入这些步骤：

- 判断要不要回应
- 控制每个用户、群和会话的回复频率
- 整理上下文和图片
- 决定怎么回复
- 通过 AI route 生成内容
- 检查准备发送的回复
- 返回或发送消息段
- 学习记忆和表达习惯

命令、URL、会话和普通闲聊分别处理。闲聊插件只负责回复普通聊天，不用再匹配命令，见 [处理流程](08-message-flow.md#5-dispatcher-ag-流程)。

明确叫到小青时，`xiaoqing_chat` 会通过 `agent.handle_turn` 询问 `xiaoqing_agent` 要不要接手，同时生成聊天回复。agent 接手时，聊天会放弃自己生成的回复。agent 不接手时，就使用已经开始生成的回复，不必从头等待。

---

## 并发与背压

多个群同时发来慢请求时，如果不限制任务数量，它们会占满线程、内存或外部服务的额度。Core 分三层限制任务，并在任务过多时让新任务等待，或直接拒绝它：

1. `max_concurrency`：控制 Dispatcher 同时处理的消息，默认是 5 条。超过后，新消息会排队。
2. `plugin_execution`：控制每个插件同时处理的请求、等待数量和时限。`parallel` 插件默认同时处理 4 次调用，另有 64 次可以等待。排队和执行合计默认最多 60 秒。
3. `run_sync()`：控制阻塞任务。Core 共有 4 个同步线程，每个插件默认用 1 个，最多配置为 3 个。默认每个插件可以有 16 个等待任务，全部插件合计 256 个。多个插件排队时，Core 会轮流处理。

达到上限后的用户提示取决于入口。命令和会话中的插件繁忙时，用户会看到 `⚠️ 插件繁忙，请稍后重试（request_id：3f9a1c2e）`。其他状态是“执行超时”“正在重载或已卸载”“当前不可用”，会话中的“插件”会写成“会话插件”。URL 和普通闲聊不会发送这条提示，只记录日志。request ID 可以帮你找到对应记录。

`plugin_execution` 还会暂停接连失败的插件。默认连续失败 3 次后，这个插件会暂停 60 秒，这就是熔断。单次执行超时会立刻触发熔断，成功完成一次会清空失败次数。所有上限和默认值都能在 [插件执行配置](06-configuration.md#插件执行配置) 中查看和修改。

> [!WARNING]
> 插件入口要处理自己调用外部服务时产生的 `TimeoutError`。如果让它直接传到 Core，Core 会把它当成整个入口超时，并立刻暂停这个插件。

插件自己也会同时做几件事。要从 20 个地址取数据时，用 `gather_bounded()` 限制同时请求的数量：

```python
# 限制同时执行的外部请求数，避免一次批量查询打满连接或超时
results = await gather_bounded(
    (fetch_one(item) for item in items),
    limit=4,
)
```

后台队列、HTTP 连接池、缓存、文件读取和输出也要设置容量或字节上限。达到上限时，要么让新任务等待，要么直接拒绝并说明原因，不要让数据在内存中无限增加。

---

## 缓存与持久状态

有些数据只用于加快下次处理，有些在重启后也不能丢。先按用途选择保存方式，再决定怎样清理和恢复。

### 内存缓存

已解析的配置、任务对象和短期缓存，可以放在 `context.state`。例如，一次解析好的模板可以供后面的消息直接使用。这些值只属于当前加载的插件，重载后由新代码重新创建。重启后不能丢的数据，要保存到 `context.data_dir`。

### 磁盘缓存

反复下载同一张图片会浪费时间和流量，但一直缓存又会占满磁盘。`BoundedFileCache` 可以保存图片等文件，并限制缓存大小：

- **TTL**：删除过期文件。
- **LRU**：超过限制时，先删除最久没有使用的文件。
- 限制文件数量和总字节数。
- 原子写入文件，不会让读取方看到写了一半的内容。

```python
from core.bounded_file_cache import BoundedFileCache, FileCacheLimits

# 给磁盘缓存同时设置条目数、总字节数与过期时间上限
cache = BoundedFileCache(
    context.data_dir / "cache",
    FileCacheLimits(max_entries=200, max_bytes=50 * 1024 * 1024, ttl_seconds=24 * 3600),
)
path = cache.put("preview.png", payload)
```

`put()` 返回保存的路径。单个文件超过总上限时，返回 `None`。之后用 `cache.get_any(("preview.png",))` 查找，没有时返回 `None`。读取和保存都会访问磁盘。在异步入口中，用 `run_sync()` 调用它们。

新旧和过期都按文件修改时间计算，不需要另存元数据。缓存键就是调用方提供的安全文件名，插件通常会用整理后的输入生成摘要作为文件名。不合规的文件名会抛出 `ValueError`。每次操作都会检查整个目录，所以给每种缓存使用单独的目录，并把文件数限制在几千个以内。缓存和业务数据库也要放在不同目录：缓存可以删除后重新生成，业务数据库则要备份和恢复。

### 数据库

记录多、需要按条件查询，或要同时修改几项数据时，适合使用 SQLite。例如，扣除库存和创建订单必须同时成功。可以这样管理数据库：

- 只让一个插件负责这个数据库的表和文件。
- 把必须一起成功的修改放进同一个显式事务。
- 用一张表记录 schema 版本。
- 启动时把旧数据迁移到当前版本。
- 用 `quick_check` 检查数据库，也检查备份能否读取。
- 查询用户数据时，始终限定用户范围。
- 启用 WAL 后，用 SQLite 支持的一致备份方式，不要只复制主数据库文件。

---

## 错误边界

网页超时、用户写错参数和数据库损坏，需要不同的处理方式。在错误发生的地方先处理，再告诉用户下一步怎么做：

| 错误来源 | 处理方式 |
|---|---|
| 用户输入 | 说明哪个字段不对、允许的范围和正确用法 |
| 第三方 HTTP | 分别处理超时、HTTP 状态码、内容类型和响应过大 |
| AI Provider | 按 route 配置重试或换用 fallback，遵守总时限，并记录使用的模型信息 |
| 文件与数据库 | 用原子写入或事务回滚避免只改一半，检查数据是否完整，并准备备份 |
| 后台任务 | 记录任务状态，处理取消、进程树清理和重启恢复 |
| 生命周期 | 由创建资源的代码关闭它，应用按相反顺序停止 |

在插件日志里记录业务标识、当前步骤和上游返回的状态。Core 会给每次请求的日志加上 request ID，方便你从用户看到的错误找到对应日志。

没有预料到的异常要交给公开错误接口。它会用一句话告诉用户原因、重试有没有用、异常类型、出错位置和 request ID，不会显示异常消息。完整规则见 [插件开发指南的错误处理](03-plugin-development.md#错误处理)。

---

## 调试与验证

改完后，先看日志确认问题发生在哪一步，再运行相关测试。准备上线时，运行完整 UAT，也就是用户验收测试。

### DEBUG 日志

要查看详细日志，把 `level` 设为 `DEBUG`。Core、插件和脚本会写出 DEBUG 日志，第三方库仍保持 `WARNING`：

```json
{
  "logging": {"level": "DEBUG"}
}
```

只想查看某个模块、插件或第三方库时，保持原来的 `level`，在 `levels` 中写上对应的 logger 名：

```json
{
  "logging": {"level": "INFO", "levels": {"plugins.pendo": "DEBUG", "websockets": "DEBUG"}}
}
```

第三方库日志会保留代码里的消息模板，再按字段规则处理参数。参数可能显示为数字、日期、异常类型名、`[N items]`，或长度和指纹。

> [!WARNING]
> 如果库代码已经把参数拼进消息，没有单独传递，Core 会原样写出整条消息。打开第三方库的 DEBUG 日志前，要先考虑消息里可能包含哪些敏感信息。

修改后重启主进程。日志级别和行格式见 [配置详解的日志配置](06-configuration.md#日志配置)。

### 定点测试

先运行改动插件的测试，再检查代码格式问题和类型错误：

```bash
python -m pytest tests/plugins/<plugin> -q
python -m ruff check plugins/<plugin> tests/plugins/<plugin>
python -m mypy plugins/<plugin>
```

把 `<plugin>` 换成插件名。三条命令都没有失败，才算通过这一步。

### 完整 UAT

第一条命令只显示测试计划，不启动服务。先检查计划中的步骤，再运行第二条命令：

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py
```

完整测试会启动一份隔离的小青，再运行命令矩阵、Core 压力测试和代码检查。它不会修改仓库里的 `config/`。外部服务和会消耗模型额度的聊天测试默认不运行。需要聊天测试时，加上 `--include-chat-quality`。需要测试外部服务时，加上 `--include-external`，并用 `--scenario-fixtures` 指定测试数据文件。

---

## 生产运行

生产环境中的错误配置，可能让小青断线或失去凭据。不同改动使用不同方法：

- **更新一项已有密钥**：Bot 管理员在私聊中使用 `/set_secret`。
- **只替换整个 `secrets.json`**：先写好完整文件，再一次替换旧文件。只有文件有效，并且没有未确认的公开配置改动时，watcher 才会暂存它。当前管理员收到字段路径摘要、核对无误后，使用 `/reload` 确认。确认前，小青继续使用原来的密钥。文件缺失、无效，或与未确认的公开配置同时变化时，Core 会撤销凭据，小青可能断线。
- **修改公开配置，或同时替换两个配置文件**：安排停机时间，停止服务后再更新。重新启动后，Core 会把两份配置作为一组已经确认的版本使用。

完整步骤和失败时的处理见 [配置热重载](06-configuration.md#配置热重载)。

给 Bot 使用专用系统用户，只开放必要的文件权限，并限制它能访问的外部网络。日志要轮转，数据要备份，还要定期检查服务状态。

### Windows

Windows 下的后台守护与日志轮转启动链（`run-bot.vbs` → `run-bot-monitor.ps1` → `run_process_with_rotating_logs.py`）和启停步骤见 [快速开始的 Windows 生产启动](01-getting-started.md#windows-生产启动)，启动前配置见 [配置详解的 Windows 生产启动](06-configuration.md#windows-生产启动)。

为防止 `stop-bot.vbs` 误停其他进程，或在停止期间又被监控器重新拉起，脚本在内部做了四层保护：

- 停止过程与监控器共用同一个仓库级互斥量，阻止停止期间启动新监控器。
- 结束进程前，再次核对 PID、进程名和绝对命令路径。
- 通过 CIM 读取进程信息时，最多短间隔重试三次。
- 遇到更高权限启动的进程时，请求一次 UAC 授权并在提权后重新核对进程再停止。

### systemd

Linux 服务器重启后，可以由 systemd 启动小青，并在失败后重新运行：

```ini
[Unit]
Description=XiaoQingBot
After=network-online.target

[Service]
Type=simple
WorkingDirectory=/path/to/XiaoQing
ExecStart=python main.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

把 `WorkingDirectory` 换成小青所在的目录，并为服务设置运行用户。在这个用户的环境中，`python` 要可用，所需依赖也要已安装。如果使用虚拟环境，把 `ExecStart` 中的 `python` 换成该环境里 Python 的绝对路径。这里启动的仍是 `python main.py`。

### Docker

用 Docker 时，Python 和项目依赖会放进镜像。配置、数据和日志要留在容器外，重新创建容器后才能继续使用。在仓库根目录构建镜像：

```bash
docker build -t xiaoqing .
```

镜像在 `/app` 中运行 `python main.py`。`.dockerignore` 会避免把本机的 `config.json`、`secrets.json`、运行数据和日志放进镜像。

启动容器时，把准备好的配置目录挂载到 `/app/config`，把 `/app/data` 和 `/app/logs` 挂载到会长期保存的位置。

> [!WARNING]
> 容器里的 `127.0.0.1` 指的是容器自己。如果 OneBot 在另一个容器中，出站 API 要填写小青能访问的 OneBot 地址。入站监听要连到受保护的代理网络，不要直接暴露到公网。监听非回环地址时，还要设置 `inbound_trusted_tls_proxy: true`，并限制可以连接的来源。完整步骤见 [Inbound 网络边界](06-configuration.md#inbound-网络边界)。

---

## 下一步

- 了解各组件负责什么：[系统架构](02-architecture.md)
- 查看配置上限：[配置详解](06-configuration.md)
- 查看插件的具体功能：[插件使用手册](09-plugins.md)
