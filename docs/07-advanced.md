# 07 - 高级主题

中文 | [English](en/07-advanced.md)

本篇讲插件在单条命令之外用到的机制，以及运行小青的做法：权限、多轮会话、后台任务、定时任务、服务、网页、并发背压、缓存、错误边界、调试和部署。这些机制由 Core 的运行层提供，插件通过 Manifest 声明和 `context` 使用它们。

> [!TIP]
> 先用[插件开发指南](03-plugin-development.md)写好一个基础插件，再按需要阅读本篇。完整签名见 [API 参考](05-api-reference.md)。

---

## 私有 API 依赖登记

第三方库只保证公开接口的稳定性。升级后，它的内部方法可能改名或改变行为。小青还要用到少量私有 API，所以把它们都列在下面。升级依赖时，先查这张表，就知道要重新检查哪些代码。

| 位置 | 私有 API | 用途 | 不能使用或出错时怎么处理 |
|---|---|---|---|
| `core/shared/bounded_http.py` | urllib3 响应底层的套接字（`_fp.fp.raw._sock`） | 用 `requests` 流式读取时，按总时限剩下的时间收紧每次读取的超时 | 取不到套接字时，只按配置的读取超时等待，总时限仍在每块数据之间检查 |

升级 `requests` 或 `urllib3` 后，运行 `tests/transport/test_bounded_http.py`。

---

## 权限模型

假设群管理员可以清空群聊记录，但只有 Bot 管理员能执行服务器命令。如果每个插件都自己判断权限，用户直接发送和 agent 代为执行时，结果就可能不一致。

因此，项目只用一套命令权限。每条命令在 `plugin.json` 里写明谁能使用、能在哪里使用，Core 的 `core.sdk.router.command_access` 统一检查。

| 声明 | 含义 |
|---|---|
| `permission` | `public` 给所有人使用，`group_admin` 给当前群群主、群管理员和 Bot 管理员使用，`bot_admin` 只给 Bot 管理员使用。子节点只能收紧权限 |
| `contexts` | 可以在 `private`、`group` 中的哪些地方使用。子节点只能使用父子都允许的场景 |

绑定组里任意一个账号写在 `admin_user_ids` 里，整组都是 Bot 管理员。以下情况都使用同一项检查：

- 执行命令：用户直接发送和 agent 通过 `command_runner` 代为执行时，规则相同。
- 继续会话：每次收到后续消息前，Core 会检查这个人能不能使用会话所属插件的至少一条顶层命令。都不能用时，关闭会话。没有顶层命令的插件不受这项检查影响。
- 提供其他能力：密钥管理跟随 `/set_secret`，通道原始操作（`channel_actions`）跟随 `/channel`，用户触发的 arXiv 摘要跟随 `/codex`。agent 的本机工具、SSH 和 Codex 分别跟随 `/shell`、`/ssh`、`/codex`。忘掉一个范围（`scope_forget`）在私聊中跟随 `/xc reset`，在群里跟随 `/xc reset confirm`。每次使用前，Core 都会按当前配置复核。插件自己的 arXiv 定时任务由系统执行，可以直接使用摘要能力。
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
from core.sdk.router import resolve_context_subcommand

# 按 Core 已校验权限的子命令分发，避免自行分词绕过权限声明
subcommand, rest = resolve_context_subcommand(context, "minecraft.mc", request.args)
if subcommand == "run":
    return await _handle_mc_command(rest, target)
```

这里的 `_handle_mc_command()` 是 Minecraft 插件自己的处理函数。写数据的操作也要确认调用从哪个子命令进入，例如 color 只接受 `add`、`delete` 节点。

> [!WARNING]
> 不要用 `is_bot_admin` 替代命令声明，也不要自己分词来选择受限的操作。`context.capabilities.is_bot_admin` 只用于检查具体对象的权限，例如只有任务的发起人或 Bot 管理员能停止某个 agent 任务。

---

## 多轮会话模式

玩猜数字时，插件要记住答案和已猜次数，再等用户发来下一个数字。会话把后续消息交给同一个插件的 `handle_session()`，并保存每一步的数据：

```mermaid
flowchart TD
    A["命令入口"] --> B["create_session()"]
    B --> C["用户后续消息"]
    C --> D["handle_session()"]
    D --> E["返回时保存 session 修改"]
    E --> F["end_session()"]
```

创建、读取、更新和结束会话的写法见[插件开发指南的会话](03-plugin-development.md#会话)，`handle_session()` 的返回值和异常处理见 [`handle_session()`](03-plugin-development.md#handle_session)，退出词和 `close_session()` 见 [`close_session()`](03-plugin-development.md#close_session)，接口见 [Session API](05-api-reference.md#session-api)。完整的猜数字例子见 `plugins/guess_number/`。下面是这套机制的几个边界：

- Core 调用 `handle_session()` 时，会锁住这份会话，并把工作副本交给插件。你直接修改 `request.session`，函数正常返回后，修改才会保存。函数抛出异常时，Core 丢弃修改、调用 `close_session()` 并结束会话。
- 在 `handle_session()` 里调用 `context.update_session()` 会尝试再次修改已经锁住的会话，抛出 `RuntimeError`。在命令入口或单独的后台任务里调用它，会等正在处理的消息结束。
- 一次修改只能访问一个会话，不能在回调里再读写其他会话。需要协调多个用户或群时，把协调代码放在回调外面，用业务数据库或专用锁保存结果。
- Core 每次继续会话前，都会按上面的权限规则检查。用户失去权限，或当前场景不再允许使用时，Core 会调用插件的 `close_session()`、结束会话，并回复 `你在这里已经不能再用这个功能，会话已关闭`。

---

## 后台任务模式

一次分析可能要运行 10 分钟，但插件入口有执行时限，见[插件执行配置](06-configuration.md#插件执行配置)。你可以让命令先保存任务、立即回复任务编号，再由插件自己的后台程序继续：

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
- **怎么取消**：区分排队中和正在运行的任务，并停掉它启动的整棵进程树，外部命令用 [`run_process()`](05-api-reference.md#外部命令)。
- **重启后怎么办**：决定哪些任务继续、哪些标为中断。用幂等键识别同一个任务，避免重复执行。
- **最多产生多少内容**：限制输出字节数、文件和消息数量。
- **停机清理**由插件的 `shutdown(context)` 完成。保存仍需恢复的作业，等待持有的资源释放。
- **什么时候标为完成**：确认消息送达后再更新业务状态。分别处理明确失败和结果未知，结果未知时不要自动重发。

你可以参考 Codex 插件和 XiaoQing Agent 的完整实现。

agent 还处理了一种特殊情况：命令先预留一张图片并返回发送回执，但 agent 要等稍后才真正发出附件。agent 会保存这份回执，等附件发出后再更新业务状态。附件没发出或任务结束时，释放预留。回执用法见[发送回执](05-api-reference.md#发送回执coresdkdelivery)。

---

## 定时任务

你想每天早上 8 点发送天气，不能让一条命令一直等到明天。在 Manifest 的 `schedule` 中填写时间和处理函数，Core 就会按时调用它。

完整的字段、投递模式和目标群规则见[调度字段](03-plugin-development.md#调度字段)，函数写法见[调度函数](03-plugin-development.md#调度函数)。下面是常用的 CronTrigger 写法，时间使用配置中的时区：

| 场景 | `cron` |
|---|---|
| 每天 08:00 | `{"hour": 8, "minute": 0}` |
| 每两小时 | `{"hour": "*/2"}` |
| 工作日 09:00 | `{"day_of_week": "mon-fri", "hour": 9}` |
| 每月 1 日 | `{"day": 1, "hour": 0}` |

同一个插件任务还没结束时，Core 不会再启动一份。错过的多次执行会合并为一次，错过超过 60 秒的就放弃这次执行。

Core 启动时根据已加载的插件清单登记定时任务，停机时停止调度并等待在途任务结束。

一条通知要发到多个群时，用 `core.sdk.delivery.Fanout` 把通知和各群的进度保存在磁盘。定时入口恢复待办，为尚待处理的群返回 `list[ScheduledDelivery]`，没有投递时返回 `[]`。Core 检查每个目标并发送，把实际结果交给每条消息指定的 `settle` 函数。接口见 [API 参考的调度](05-api-reference.md#调度)。

CHIME 和地震快讯会在明确送达或结果未知时将该群记为完成，明确失败时留下待办供下次重试。结果未知的群可能漏收一则通知。全部群处理完毕后，插件更新通知基线或读取位置，再清除待办。参见 [CHIME 定时通知](../plugins/chime/README.md#定时通知)和[地震快讯定时投递](../plugins/earthquake/README.md#定时投递)。

CHIME 和地震快讯各自创建 `Fanout(filename, commit)`，每个实例拥有独立的锁（`fanout.lock`）、进度文件和提交回调。持锁调用 `await fanout.prepare(context)` 时，只要结果不是 `None` 就直接返回，空列表也要返回。只有结果为 `None` 时才用 `create_pending()` 创建新通知。插件入口导出实例的 `confirm_delivery`、`settle_delivery` 和 `forget` 方法。每个文件保存一条通知，通知里相同的目标只留一个。

---

## 声明式服务

例如，`smalltalk` 想把回复变成语音时，调用 `voice` 插件提供的 `voice.synthesize_text` 服务。Core 按加载状态和双方声明验证请求。

提供服务的插件在 `services` 中导出函数，并写明谁能调用，字段见[声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。使用服务的插件写上 `uses_services`：

```json
{
  "uses_services": ["voice.synthesize_text"]
}
```

插件通过 `context.capabilities.services` 调用已获授权的服务。例如，`smalltalk` 使用 `await context.capabilities.services["voice.synthesize_text"]({"text": text})`。

每次调用时，Core 按提供方的声明核对调用方、发起人的身份和命令权限。服务调用使用提供方的排队、并发与超时策略。

不写 `callers` 的是开放服务，例如 `companion.offer` 和 `companion.retract`，任何声明了 `uses_services` 的插件都能调用。开放服务可能收到任何插件写错的数据，提供方要返回 `{"error": 说明}` 这样的错误说明，调用方才能处理。抛出的异常会原样交给调用方。

调用其他插件只需要改双方的清单。Core 自己的特权能力（例如管理密钥、执行本机命令）由 `core/runtime/models.py` 的 `_CAPABILITY_CONTRACTS` 写明发给哪些插件，对应的命令权限写在 `CAPABILITY_COMMANDS` 里，新增时同时更新签发逻辑和测试。

---

## 插件网页

有些插件除了聊天命令，还需要网页界面。例如，Pendo 让你在浏览器中管理日程。插件只写页面和接口，监听端口、登录、CSRF 检查和安全响应头由 Core 负责。

先在 `plugin.json` 里声明，字段见[网页字段](03-plugin-development.md#网页字段)：

```json
{"web": {"app": "create_web", "path": "/notes", "title": "便签"}}
```

写 `path` 和 `title` 的页面挂在登录站点里，写 `public` 的公开页面在配置的 `plugins.<插件名>.web_port` 端口上单独监听，不用登录。Pendo 把其他登录页面排在侧栏工作区的末尾，放进自己内容区的框架里打开。登录页面只允许同一来源的页面这样嵌入，框架铺满 Pendo 的内容区，页面发现自己在框架里（`window.self !== window.top`）时，藏起自己的导航，并留出 Pendo 内容区的边距（24px，窄屏 16px），和 Pendo 的页面对齐。公开页面使用自己的端口，部署时可以和登录页面放在不同的域名下，原因见[网页服务](06-configuration.md#网页服务)。

`app` 指向的函数（这里是 `create_web(context)`）在所有插件加载完以后调用一次，返回 Starlette、FastAPI 等 ASGI 应用。关闭小青时网页先停、插件后停。它抛出异常时记录日志，只有这个页面打不开。页面和机器人在同一个事件循环里运行，耗时的同步工作写成普通函数的接口（框架会放进线程），或者用 `run_sync`。

### 登录的人

```python
from core.sdk.web import web_visitor


async def my_notes(request):
    visitor = web_visitor(request)
    if visitor is None:
        return JSONResponse({"ok": False, "message": "请先登录"}, 401)

    async def work(context):
        return await load_notes(context, context.principal.person_id)

    return JSONResponse({"ok": True, "data": await visitor.run(work)})
```

`web_visitor()` 没有人登录时返回 `None`。哪些接口要登录由插件决定，静态文件通常不用。登录的人（`WebVisitor`）有 `owner`、`account`、`csrf_token` 和 `run(work)`，完整说明见 [API 参考的网页接口](05-api-reference.md#网页接口coresdkweb)。

写网页代码时要记住两点：`account` 是登录时用的账号，签发要长期使用的凭据时记它，解绑后凭据就读不到主账号的数据；`run(work)` 里的 `context` 和他此刻亲自私聊这个插件时拿到的一样，包括是不是 Bot 管理员和能用哪些服务。

> [!WARNING]
> 是谁只能从 `web_visitor()` 取得，不要相信请求参数里的用户编号。

### 登录和写请求

登录站点的根地址下有 `session`，所有登录页面共用。它的响应都是 `{"ok": true, "data": ...}` 或 `{"ok": false, "message": ...}`：

| 请求 | 作用 |
|---|---|
| `GET session` | `data` 是 `{"owner_id", "csrf_token", "sites"}`。没登录时是 401。`sites` 是能去的页面，每项有 `path`、`title` 和 `hint`，`path` 相对登录站点的根地址 |
| `POST session`，`{"code": 登录码}` | 登录，成功时返回内容同上并设置会话 Cookie。请求的 `Content-Type` 不是 `application/json` 时返回 415，登录码无效或已过期时返回 401 |
| `DELETE session` | 退出 |

登录的人发来的写请求要在 `X-CSRF-Token` 头里带上 `csrf_token`，Core 在请求到达插件之前检查，不对就返回 403。登录码由插件的命令私聊发给用户，见 [`capabilities.web`](05-api-reference.md#web)。

页面地址都写成相对地址，例如 `api/notes`、`../session`，放在反向代理的子路径下也能用。每个站点的 `shared/` 下有共用的像素字体和 `theme.css`：颜色、基础元素、按钮，以及页面骨架 `.page`、页头 `.page-header`、面板 `.panel`、卡片 `.card`、读数卡 `.tile`（里面的小标题、数值和说明用 `.tile-label`、`.tile-value`、`.tile-meta`）、标签 `.tag`、分段按钮 `.seg`、空状态 `.empty` 和开关 `.switch`。登录页面都用这一套，样子才一致。`core.sdk.web` 的完整接口见 [API 参考](05-api-reference.md#网页接口coresdkweb)。

完整例子见 `plugins/xiaoqing_companion/website.py` 和 [Pendo 架构说明](../plugins/pendo/ARCHITECTURE.md)。

---

## 并发与背压

多个群同时发来慢请求时，如果不限制任务数量，它们会占满线程、内存或外部服务的额度。Core 分三层限制任务，并在任务过多时让新任务等待，或直接拒绝它：

1. Dispatcher 的 `max_concurrency` 控制同时处理的消息数。超过后，新消息排队。
2. 每个插件的执行门按 `plugin_execution` 控制同时处理的请求、等待数量和时限。排队和执行共用一个时限。
3. `run_sync()` 把阻塞操作提交给所有插件共用的 4 个工作线程，`global_sync_queue_limit` 控制全局等待容量。调用方超时后，已经运行的线程仍占着名额，直到函数真正退出。

各项的默认值见[插件执行配置](06-configuration.md#插件执行配置)和[配置详解](06-configuration.md)。调用超时与队列已满是两种独立的结果，用户看到的提示取决于入口，见[插件执行](08-message-flow.md#8-插件执行)。排查时按 request ID 找到相应入口的日志，再核对对应的限制。

`gather_bounded()` 按输入顺序返回结果。首个异常或外层取消会取消并等待同批工作任务结束，关闭剩余的协程。下面的示例限制同时发出的请求数：

```python
from core.sdk.plugin_base import gather_bounded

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

已解析的配置、任务对象和短期缓存，可以放在 `context.state`。例如，一次解析好的模板可以供后面的消息直接使用。这些值只属于当前加载的插件，进程重启后重新创建。重启后不能丢的数据，要保存到 `context.data_dir`。

### 磁盘缓存

反复下载同一张图片会浪费时间和流量，但一直缓存又会占满磁盘。`BoundedFileCache` 可以保存图片等文件，并限制缓存大小：

- **TTL**：删除过期文件。
- **LRU**：超过限制时，先删除最久没有使用的文件。
- 限制文件数量和总字节数。
- 原子写入文件，不会让读取方看到写了一半的内容。

```python
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits

# 给磁盘缓存同时设置条目数、总字节数与过期时间上限
cache = BoundedFileCache(
    context.data_dir / "cache",
    FileCacheLimits(max_entries=200, max_bytes=50 * 1024 * 1024, ttl_seconds=24 * 3600),
)
path = cache.put("preview.png", payload)
```

`put()` 返回保存的路径。单个文件超过总上限时，返回 `None`。之后用 `cache.get_any(("preview.png",))` 查找，没有时返回 `None`。`put_if_absent(name, payload)` 用于按内容命名的条目，返回 `(路径, 是否新增)`，`prune()` 立即清理一次。读取和保存都会访问磁盘。在异步入口中，用 `run_sync()` 调用它们。

新旧和过期都按文件修改时间计算，不需要另存元数据，读取命中时会刷新这个时间。缓存键就是调用方提供的安全文件名：以字母或数字开头，只含字母、数字、`.`、`_` 和 `-`，最长 128 个字符，插件通常会用整理后的输入生成摘要作为文件名。不合规的文件名会抛出 `ValueError`。每次操作都会检查整个目录，所以给每种缓存使用单独的目录，并把文件数限制在几千个以内。缓存和业务数据库也要放在不同目录：缓存可以删除后重新生成，业务数据库则要备份和恢复。

### 数据库

记录多、需要按条件查询，或要同时修改几项数据时，适合使用 SQLite。例如，扣除库存和创建订单必须同时成功。可以这样管理数据库：

- 只让一个插件负责这个数据库的表和文件。
- 把必须一起成功的修改放进同一个显式事务。
- 启动时创建缺少的表和索引，运行时只读写当前结构。表结构变化时，用离线脚本迁移已有数据库。
- 用 `PRAGMA quick_check` 检查数据库，也检查备份能否读取。
- 查询用户数据时，始终限定用户范围。
- 启用 WAL 后，用 SQLite 支持的一致备份方式，不要只复制主数据库文件。

按人保存的数据还要跟随账号绑定搬家，见[插件开发指南的个人数据归属](03-plugin-development.md#个人数据归属)。

---

## 错误边界

网页超时、用户写错参数和数据库损坏，需要不同的处理方式。在错误发生的地方先处理，再告诉用户下一步怎么做：

| 错误来源 | 处理方式 |
|---|---|
| 用户输入 | 说明哪个字段不对、允许的范围和正确用法 |
| 第三方 HTTP | 分别处理超时、HTTP 状态码、内容类型和响应过大，写法见[插件开发指南的 HTTP](03-plugin-development.md#http) |
| AI Provider | 按 route 的 `max_retry` 和 `fallback_on` 重试或换用后备模型，遵守总时限，并记录使用的模型信息 |
| 文件与数据库 | 用原子写入或事务回滚避免只改一半，检查数据是否完整，并准备备份 |
| 后台任务 | 记录任务状态，处理取消、进程树清理和重启恢复 |
| 生命周期 | 由创建资源的代码关闭它，应用按相反顺序停止 |

在插件日志里记录业务标识、当前步骤和上游返回的状态。Core 会给每次请求的日志加上 request ID，方便你从用户看到的错误找到对应日志。

没有预料到的异常要交给公开错误接口。它会用一句话告诉用户原因、重试有没有用、异常类型、出错位置和 request ID，不会显示异常消息。完整规则见[插件开发指南的错误处理](03-plugin-development.md#错误处理)。

---

## 调试与验证

修改插件后运行定向测试，再用本地验收脚本检查命令路由。

### DEBUG 日志

要查看详细日志，把配置里 `logging.level` 设为 `DEBUG`，只想看某个模块、插件或第三方库时，在 `logging.levels` 里写上对应的 logger 名，改完重启主进程：

```json
{
  "logging": {"level": "INFO", "levels": {"plugins.pendo": "DEBUG", "websockets": "DEBUG"}}
}
```

第三方库的日志只有在传了格式化参数时才会写成 `<redacted>`，库代码已经把参数拼进消息时，Core 会原样写出整条消息。打开第三方库的 DEBUG 日志前，先考虑消息里可能包含哪些敏感信息。日志级别、行格式和第三方库的规则见[配置详解的日志配置](06-configuration.md#日志配置)。

### 定点测试

先运行改动插件的测试，再检查代码格式问题和类型错误：

```bash
python -m pytest tests/plugins/<plugin> -q
python -m ruff check plugins/<plugin> tests/plugins/<plugin>
python -m mypy plugins/<plugin>
```

把 `<plugin>` 换成插件名。三条命令都没有失败，才算通过这一步。

### 本地验收

```bash
python scripts/run_command_matrix.py
```

它在临时目录中用私聊和群聊事件检查三个只读命令（`/echo`、`/回显` 和 `/hello`）的回复内容和目标。

---

## 生产运行

管理员可在私聊中使用 `/set_secret` 更新已有凭据。变更配置文件、连接 token 或插件源码时，停止服务，保存完整文件，再启动服务并验证连接，各项改动何时生效见[生效矩阵](06-configuration.md#生效矩阵)。

给 Bot 使用专用系统用户，只开放必要的文件权限，并限制它能访问的外部网络。日志要轮转，数据要备份，还要定期检查服务状态。

### Windows

Windows 下的后台守护与日志轮转启动链（`run-bot.vbs` → `run-bot-monitor.ps1` → `run_process_with_rotating_logs.py`）和启停步骤见[快速开始的 Windows 生产启动](01-getting-started.md#windows-生产启动)。启动前的配置，以及停止脚本（`stop-bot.vbs`）怎样避免误停其他进程，见[配置详解的 Windows 生产启动](06-configuration.md#windows-生产启动)。

### systemd

Linux 服务器重启后，可以由 systemd 启动小青，并在失败后重新运行：

```ini
[Unit]
Description=XiaoQingBot
After=network-online.target

[Service]
Type=simple
User=xiaoqing
WorkingDirectory=/path/to/XiaoQing
ExecStart=/path/to/XiaoQing/.venv/bin/python main.py
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

把 `/path/to/XiaoQing` 换成小青所在的目录，`User` 换成运行小青的系统用户，`ExecStart` 里的 Python 换成这个用户安装了依赖的解释器的绝对路径。这里启动的仍是 `python main.py`。

### Docker

用 Docker 时，Python 和项目依赖会放进镜像。配置、数据和日志要留在容器外，重新创建容器后才能继续使用。在仓库根目录构建镜像：

```bash
docker build -t xiaoqing .
```

镜像基于 `python:3.13-slim`，在 `/app` 中运行 `python main.py`。`.dockerignore` 会避免把本机的 `config.json`、`secrets.json`、运行数据和日志放进镜像。

启动容器时，把准备好的配置目录挂载到 `/app/config`，把 `/app/data` 和 `/app/logs` 挂载到会长期保存的位置。

> [!WARNING]
> 容器里的 `127.0.0.1` 指的是容器自己。如果 OneBot 在另一个容器中，出站 API 要填写小青能访问的 OneBot 地址。入站监听要连到受保护的代理网络，不要直接暴露到公网。监听非回环地址时，还要设置 `inbound_trusted_tls_proxy: true`，并限制可以连接的来源。完整步骤见 [Inbound 网络边界](06-configuration.md#inbound-网络边界)。

---

## 下一步

- 了解各组件负责什么：[系统架构](02-architecture.md)
- 查看配置上限：[配置详解](06-configuration.md)
- 查看插件的具体功能：[插件使用手册](09-plugins.md)
