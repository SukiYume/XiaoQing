# 🔌 05 - API 参考

中文 | [English](en/05-api-reference.md)

本章汇总插件开发常用的公开类型、函数和入口签名。
开发流程见 [插件开发指南](03-plugin-development.md)，实现所有权见 [Core 模块](04-core-modules.md)。

`core` 包本身不导出任何名称，请从具体子模块导入，例如 `from core.args import parse`、`from core.plugin_base import text`。

---

## 📌 基础类型

```python
Segments = list[dict[str, Any]]
Event = dict[str, Any]
```

OneBot 消息段结构：

```python
{
    "type": "text",
    "data": {"text": "你好"},
}
```

---

## 📌 `core.plugin_base`

### 消息段构造

| 函数 | 返回消息段 | 用途 |
|---|---|---|
| `text(content)` | `text` | 文本 |
| `image(file_path)` | `image` | 本地图片，路径转换为 `file://` URI |
| `emoji(file_path, *, summary="")` | `emoji` | 本地表情图片与可选摘要 |
| `image_url(url)` | `image` | 远程图片 URL |
| `face(face_id)` | `face` | QQ face |
| `record(file_path)` | `record` | 本地语音 |
| `qr_image(content)` | `image` | 把文字做成二维码 PNG，以 `base64://` 内联 |
| `segments(payload)` | `Segments` | 字符串、列表或空值标准化 |

示例：

```python
from core.plugin_base import image, segments, text

reply = [
    text("结果如下"),
    image(str(context.data_dir / "result.png")),
]

plain_reply = segments("完成")
```

`qr_image()` 在用到时才导入二维码库，库缺失时抛出 `ImportError`，由调用方换成自己的提示。
二维码内容可能是登录凭据的一部分，不要写进日志。

### Action 构造

```python
build_action(
    segs: Segments,
    user_id: int | None,
    group_id: int | None,
) -> dict[str, Any] | None
```

`group_id` 存在时生成 `send_group_msg`，否则 `user_id` 存在时生成 `send_private_msg`。
消息段为空，或 `group_id` 与 `user_id` 都为 `None` 时返回 `None`。

### 文本边界

```python
has_control_characters(
    value: str,
    *,
    allow_formatting_whitespace: bool = False,
    include_c1: bool = False,
) -> bool
```

```python
bounded_external_text(
    value: object,
    *,
    max_chars: int,
    max_bytes: int | None = None,
    default: str = "",
    suffix: str = "…",
    strip_ansi: bool = True,
    strip: bool = True,
    truncate: bool = True,
) -> str
```

```python
head_tail_preview(text: str, max_chars: int, *, marker: str) -> str
```

这些函数用于第三方响应、终端输出、标题和日志摘要的字符、字节与控制字符边界。
`bounded_external_text()` 不传 `max_bytes` 时取 `max_chars * 4`，即 UTF-8 的最坏情况；只有需要比它更紧的字节预算时才显式传入。

```python
quote_in(quote: object, source: object) -> bool
```

模型给出的摘录是不是原文里一字不改的连续片段：两边去掉全部空白后比较，空摘录返回 `False`。记忆整理核对笔记的出处、agent 核对发起人对待批准项的回答都用它。

```python
file_uri_to_path(value: str) -> Path | None
```

此函数将消息段中的 `file://` URI 转换为本地路径。它兼容 `file:///C:/x`、`file://C:/x`、`file://localhost/x` 和 UNC。其他 URI 类型返回 `None`。
`image()`、`emoji()`、`record()` 方向相反，把本地路径转换为 `file://` URI。

### 外部命令

```python
from core.process_tree import ProcessResult, run_process

result = await run_process(argv, timeout=30, cwd=workdir, max_capture_bytes=64 * 1024)
```

命令在独立进程树里执行（Windows 用 Job 对象，POSIX 用进程组）。
stdout 与 stderr 共用捕获预算，超时、超出预算或调用方取消时整树回收，命令自己退出后留下的后台子进程也会收掉，不会借收尾多跑。
`ProcessResult` 含 `exit_code`（被终止时为 `None`）、`stdout`、`stderr`、`timed_out`、`output_limited`。

### 命令发起人

```python
requester_user_id(context, event: Mapping[str, Any]) -> int | None
```

返回发起命令的用户 ID：优先取 `context.current_user_id`，没有再取事件里的 `user_id`。
结果不是正整数时返回 `None`，由调用方决定怎么拒绝。

### 配置取值

```python
config_bool(value, default: bool) -> bool
config_int(value, default: int, *, minimum: int, maximum: int) -> int
config_float(value, default: float, *, minimum: float, maximum: float) -> float
resolve_bot_name(value: object) -> str
```

`config_bool()` 只认真正的布尔值。`config_int()` 与 `config_float()` 拒绝布尔值，并把结果夹到 `[minimum, maximum]`；`config_float()` 同时拒绝 NaN 和无穷。类型不对时三者都返回 `default`。
`resolve_bot_name()` 去掉配置里 `bot_name` 的首尾空白，为空或没配时返回 `DEFAULT_BOT_NAME`（`小青`）。

### 异步工具

```python
await run_sync(func, *args, **kwargs)
```

`run_sync()` 将同步函数提交到当前插件的执行 bulkhead。

```python
await gather_bounded(awaitables, *, limit: int)
```

按输入顺序返回结果，并限制同时运行的 awaitable 数量。

```python
await offer_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

把一件可以主动说的事递进 `xiaoqing_companion` 的账本，返回账本的回答；插件要在 `uses_services` 里声明 `companion.offer`。没声明、账本插件不在、超时（5 秒）或出错时返回 `None`，载荷写错时账本回 `{"error": 说明}` 并记一条警告。载荷与返回值见 [递素材给主动开口](03-plugin-development.md#递素材给主动开口)。

```python
await retract_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

撤回自己递进账本、还没被认领的一条素材：载荷 `{"scope", "dedupe_key"}`，返回 `{"retracted": 条数}`；插件要在 `uses_services` 里声明 `companion.retract`。失败处理与 `offer_material` 相同。

```python
has_companion(context) -> bool
```

此刻有没有账本可递：声明了账本服务、`xiaoqing_companion` 也已加载（装了、启用了）时为真。为假时 `offer_material` 一定返回 `None`；为真时返回 `None` 是账本这次没答上来（超时、出错），要等之后重递的来源据此区分两种情况。

### 文件工具

```python
ensure_dir(path: Path) -> None
atomic_write_bytes(path: Path, payload: bytes) -> None
atomic_write_text(path: Path, payload: str) -> None
load_json(path: Path, default=None, *, raise_on_error=False)
write_json(path: Path, data: Any) -> None
```

`atomic_write_bytes()` 通过同目录临时文件、`fsync` 和原子替换提交字节。
`atomic_write_text()` 使用 UTF-8 编码调用同一原语。
`load_json()` 与 `write_json()` 分别通过 `AtomicJsonStore` 读和写。
持久数据路径以 `context.data_dir` 为根。

```python
from core.atomic_store import AtomicJsonStore

store = AtomicJsonStore(path: Path)
store.read(default, *, raise_on_error=False)
store.write(value) -> None
store.write_with_backup(value) -> None
```

`AtomicJsonStore` 用同目录的 `<文件名>.bak` 保存备份。
`write()` 写入前把仍可解析的旧内容存为备份，备份是上一代；`write_with_backup()` 原子写入新值并让备份与主文件同代。
`read()` 在文件不存在时返回 `default`；主文件无法解析时退回备份（并把备份写回主文件），没有可用备份则返回 `default`，退回到哪一代由写入方选的方法决定。
`raise_on_error=True` 时不使用备份，主文件无法解析就直接抛出解析错误，适合不能回滚到旧状态的授权类数据。

```python
from core.atomic_store import quarantine_corrupt_file

quarantine_corrupt_file(path: Path, *, suffix: str | None = None) -> Path | None
```

读到无法解析的状态文件时，用它把坏文件改名留底，再从空状态开始，避免后续保存覆盖仅存的原件。
留底名是原文件名加 `suffix`，默认 `.corrupt-<纳秒时间戳>`，每次不重名；传入固定后缀时同名的旧留底会被覆盖。
文件此时已不存在返回 `None`，改名本身失败的错误原样抛出。

### 长消息拆分

```python
split_message_segments(
    segs: Segments,
    max_length: int = MAX_MESSAGE_TEXT_LENGTH,
) -> list[Segments]
```

函数按文本边界拆分长消息，并保留混合消息段顺序。

---

## 🧩 `PluginContext`

公开结构由 `core.interfaces.PluginContextProtocol` 定义。

### 身份与路径属性

| 属性 | 类型 | 说明 |
|---|---|---|
| `plugin_name` | `str` | 当前插件规范名 |
| `plugin_dir` | `Path` | 当前插件源码根目录 |
| `data_dir` | `Path` | 当前插件持久数据目录 |
| `runtime_root` | `Path` | 运行目录，`config/` 与 `logs/` 在它下面；插件数据的位置以 `data_dir` 为准 |
| `current_user_id` | `int \| None` | 当前用户 |
| `current_group_id` | `int \| None` | 当前群 |
| `request_id` | `str \| None` | 当前请求追踪 ID |
| `principal` | `PluginPrincipal` | 当前调用身份 |
| `command_invocation` | `CommandInvocation \| None` | Core 解析后的命令节点 |
| `request_texts` | `tuple[str, ...]` | 由命令执行器代为执行时发起人本人的原话，按先后；用户直接发命令时为空 |
| `state` | `dict[str, Any]` | 当前插件代共享内存状态 |

### 共享服务属性

| 属性 | 类型 | 说明 |
|---|---|---|
| `http_session` | `aiohttp.ClientSession \| None` | 应用拥有的共享 HTTP Session |
| `send_action` | async callable | 主动发送 OneBot Action，并返回投递结果 |
| `metrics` | `MetricsCollector \| None` | 运行指标 |
| `capabilities` | `PluginCapabilities` | Manifest 与身份共同签发的能力 |

共享 HTTP Session 由应用生命周期统一管理。
插件在请求作用域内复用该对象。

```python
await context.send_action(action: dict[str, Any]) -> bool | None
```

返回 `True` 表示拆分后的全部 Action 已确认交给投递边界，`False` 表示至少一个 Action 已确认失败，`None` 表示传输端可能已经提交 Action 且最终结果未知。
结果未知时由业务层保留待确认状态，避免自动重试造成重复消息。

携带登录码、Token 等凭据的私聊消息用 `send_sensitive_private` 发送，它给 Action 打上敏感标记：

```python
from core.delivery import send_sensitive_private

delivered = await send_sensitive_private(context, user_id, segments(message))
```

```python
await send_sensitive_private(context, recipient: int, message: list[dict[str, Any]]) -> bool | None
```

返回 `True` 表示确认送达，`False` 表示明确失败或发送本身抛出异常，`None` 表示结果未知。
需要自行构造 Action 时，把 `core.delivery.SENSITIVE_ACTION_KEY` 键设为 `True` 即可达到同样效果。
带标记的 Action 不会交给 `core.observe_outgoing_action` 观察者（例如聊天插件的上下文记录），投递层在序列化前移除该标记和内部收据字段。
Pendo 的 Web 登录码与 Widget Token 使用该标记。

### 配置方法

```python
context.get_config(path: str) -> Any
context.get_secret(path: str) -> Any
context.get_settings_snapshot() -> PluginSettingsSnapshot
context.now() -> datetime
context.callback_deadline() -> float | None
context.default_groups() -> list[int]
```

`get_config()` 与 `get_secret()` 接受当前插件命名空间内的点路径。
`get_settings_snapshot()` 返回同一 revision 的只读配置与 secret 视图。
`callback_deadline()` 是这次回调必须在什么时刻之前返回（`asyncio` 事件循环时钟，`loop.time()`），由插件的执行时限算出，排队的时间算在里面；到时没返回，Core 取消这次回调、丢掉结果。插件不限时时为 `None`。

### `PluginSettingsSnapshot`

| 属性或方法 | 类型 | 说明 |
|---|---|---|
| `config` | `Mapping[str, Any]` | 当前 revision 的公开配置快照 |
| `secrets` | `Mapping[str, Any]` | 当前 revision 的敏感配置快照 |
| `revision` | `int` | 原子发布版本号 |
| `config_status` | `str` | 公开配置来源状态 |
| `secrets_status` | `str` | 敏感配置来源状态 |
| `plugin_config(plugin_name)` | `Mapping[str, Any]` | 指定插件的公开命名空间 |
| `plugin_secrets(plugin_name)` | `Mapping[str, Any]` | 指定插件的敏感命名空间 |

Context 返回的快照已限定到当前插件可见范围。
插件在一次业务事务中复用同一对象，可以保证公开配置与凭据来自同一 revision。

### `PluginPrincipal`

| 属性 | 类型 | 说明 |
|---|---|---|
| `kind` | `Literal["user", "scheduled_system", "lifecycle"]` | 调用主体类型 |
| `user_id` | `int \| None` | 用户主体的 QQ 号 |
| `group_id` | `int \| None` | 用户主体所在群 |
| `is_bot_admin` | `bool` | 签发时的 Bot 管理员状态 |
| `is_private` | `bool` | 用户主体来自私聊 |
| `group_role` | `Literal["owner", "admin", "member", "unknown"]` | 当前群角色 |
| `delivery_targets` | `tuple[DeliveryTarget, ...]` | Core 校验后的主动投递目标 |
| `schedule_delivery` | `ScheduleDeliveryMode \| None` | 调度主体的 Core 投递模式 |
| `unattended` | `bool` | 没有入站消息的用户主体：Core 在这个人自己的定时任务到点时签发，是他在私聊里的身份，Bot 管理员状态按签发时的配置算 |

`DeliveryTarget.kind` 为 `private` 或 `group`，`target_id` 为正整数。`scope` 是这个会话的范围写法：群 `g<群号>`，私聊 `u<QQ号>`，和统一记忆、主动素材账本相同。
`principal.is_system` 标识调度主体，`principal.can_manage_group(group_id)` 校验当前用户是否可管理指定群。

### 静音方法

```python
context.mute_group(group_id: int, duration_minutes: float) -> None
context.unmute_group(group_id: int) -> bool
context.is_group_muted(group_id: int) -> bool
context.get_mute_remaining(group_id: int) -> float
```

`get_mute_remaining()` 返回剩余静音时间（分钟）。

### 应用操作

```python
context.reload_config() -> None
context.reload_plugins() -> asyncio.Task[bool] | None
context.get_command_catalog() -> tuple[CommandCatalogNode, ...]
context.list_plugins() -> list[str]
```

这些方法属于受信任插件的进程内 API，已加载插件可直接调用。
`reload_plugins()` 在后台重载并立即返回任务，任务结果为 `True` 表示重载完成；正在停止或当前环境不支持热重载时返回 `None`。
Bot Core 的用户命令按各自的 Manifest 声明授权，由 Dispatcher 在调用前用 `command_access` 校验：`/help`、`/plugins` 对所有人开放；`/reload`、`/metrics` 需要 Bot 管理员，私聊、群聊均可；静音命令需要 Bot 管理员且仅限群聊；`/set_secret`、`/get_secret` 需要 Bot 管理员且仅限私聊。完整列表见[插件使用手册的命令入口速查](09-plugins.md#️-命令入口速查)。
部署者通过插件来源审查保护代码调用边界。

---

## 🧩 Capability

`context.capabilities` 包含 Core 签发的窄能力：

| 属性 | 用途 |
|---|---|
| `is_bot_admin` | 当前 principal 的 Bot 管理员状态。只用于对象层面的规则，命令权限由 Manifest 声明、Core 判断 |
| `is_system` | 调度调用状态 |
| `secret_admin` | Bot Core 的敏感配置管理（跟随 `/set_secret` 的声明，每次调用复核） |
| `onebot_media` | XiaoQing Chat 的 OneBot 媒体查询 |
| `onebot_actions` | XiaoQing Chat 的 `/qq` 调用 OneBot 动作：`call(action, params)` 返回实现端的原始响应，没有可用连接或结果未知时为 `None`（跟随 `/qq` 的声明，每次调用复核） |
| `inbound_backlog` | XiaoQing Chat 查询“同一个人后面还排着哪些消息”：`waiting()` 只返回当前发送者在本会话里已到达、还没开始处理的消息（`message_id`、`message`、`raw_message`、`time`），看不到其他人和其他会话 |
| `config_subscription` | Pendo 的配置 revision 订阅 |
| `codex_arxiv_summary` | arXiv Filter 到 Codex 摘要服务（定时任务可用。用户触发时跟随 `/codex` 的声明） |
| `voice_synthesis` | Smalltalk 到 Voice 合成服务 |
| `chat_reply` | Smalltalk 到 Chat 回复服务 |
| `agent_turn` | XiaoQing Chat 到 XiaoQing Agent 的一轮交接（用户消息。可分判断与执行两步），回报当轮回复是否发出；`schedules()` 列出私聊对象自己排着的定时任务（`task`、下一次的 Unix 秒 `next_run_at`、怎么重复 `repeat`），群里和 agent 关着时为空 |
| `codex_agent` | XiaoQing Agent 到 Codex 的同步任务（跟随 `/codex` 的声明，每次调用复核） |
| `travel_postcards` | XiaoQing Life 的定时任务请 Codex 画旅行明信片：`await travel_postcards(prompt, references)` 等任务结束，返回带文本与图片结果的映射；只签发给系统主体 |
| `ssh_agent` | XiaoQing Agent 到 QingSSH 的服务器列表与一次性命令（跟随 `/ssh` 的声明，每次调用复核） |
| `command_runner` | XiaoQing Agent 以发起人身份执行已发布命令，权限与场景检查同本人直接发送。`run(text, *, sender_name, operation_id, request_texts)` 原样返回命令的 `DeliverySegments`，由调用方结算回执；`request_texts` 是发起人原话，命令在 `context.request_texts` 读取 |
| `local_tools` | XiaoQing Agent 在本机执行代码、读写文件前的授权确认（跟随 `/shell` 的声明，每次调用复核） |
| `user_schedules` | XiaoQing Agent 管理私聊对象自己的定时任务：`create(trigger, task, data)`、`entries()`、`cancel(id)`，所属人由 Core 按主体绑定，只签发给私聊里的用户主体（包括无人值守的）；见 [用户的定时任务](03-plugin-development.md#用户的定时任务) |
| `agent_owner` | XiaoQing Companion 与 Pendo 取这个人自己的 agent 状态：`overview()` 返回他私聊里在跑的（`running`）和最近结束的任务（`recent`）、等他点头的事（`approvals`，每条有完整的 `what`）和排着的定时任务（`schedules`）；Pendo 另有 `decide_approval(id, approve)`（照存下来的原样执行或作罢，返回 `{"state", "text"}`，没有这一条或已过期时 `{"error": 说明}`）和 `cancel_schedule(id)`（返回 `{"cancelled": 删没删}`）。只签发给他本人当面的私聊主体，无人值守的主体和群里都没有 |
| `paper_feedback`、`chat_rhythm` | XiaoQing Companion 的 `/companion status` 取调用方所在范围的两段摘要：`await paper_feedback()` 返回 `{"relevant", "irrelevant"}` 篇数，`await chat_rhythm()` 返回 `{"messages", "hours"}`（记下的消息条数、通常有人说话的钟点）；只签发给用户主体，范围由所有者插件按主体判断 |
| `paper_feedback_for`、`agent_summary_for` | XiaoQing Companion 汇总状态快照时取私聊对象的两段摘要：`await paper_feedback_for(scope)` 返回 `{"relevant", "irrelevant"}` 篇数，`await agent_summary_for(scope)` 返回 `{"schedules", "approvals"}` 条数（agent 关着时为 `None`）。调用方是什么主体都可以；Core 以 `scope`（只认 `u<QQ号>`，否则抛出 `ValueError`）这个人此刻在私聊里的无人值守主体调用所有者插件，所有者按主体给他本人的那份 |
| `pendo_day_summary` | XiaoQing Companion 取私聊对象今天的日程与待办负荷：`await pendo_day_summary(scope)`（`u<QQ号>`）返回 `{"date", "event_count", "upcoming", "open_tasks", "overdue_tasks", "busy_now", "next_event_in_minutes"}`；`busy_now` 为真表示此刻有日程在进行或下一场 30 分钟之内开始，`next_event_in_minutes` 是离下一场开始的分钟数（今天没有还没开始的为 `None`）。系统主体也可用 |
| `chat_ledger_switched` | XiaoQing Companion 每次设了一本账的开关之后：`await chat_ledger_switched(scope, on)` 告诉 XiaoQing Chat 哪本账（`u<QQ号>` / `g<群号>`）、开关后的状态，聊天马上开始或停止为这个会话记节律；系统主体也可用，聊天不在时抛出异常 |
| `chat_urgent_offer` | XiaoQing Companion 收下一条高优或快到期的素材之后：`await chat_urgent_offer(scope, offer_id)` 以载荷 `{"scope", "offer_id"}` 告诉 XiaoQing Chat 哪本账、账本里的哪一条，聊天尽快为这个会话做一次主动检查；系统主体也可用，聊天不在时抛出异常 |
| `scope_forget` | XiaoQing Chat 的 `/xc 重置`：`await forget()` 让 Core 忘掉用户主体所在会话的范围，返回 `ForgetOutcome`：`failed` 是加载着、这次没清成、Core 会定时重试的插件名，`unloaded` 是此刻没加载、数据目录里存过东西、加载时再清的插件名（没存过数据的不在里面）；权限同 `/xc 重置`（群里是 `/xc 重置 确认`），签发和每次调用前复核；见 [`forget()`](03-plugin-development.md#forget) |
| `web_person` | Pendo Web 上登录的人：`await run(user_id, work)` 在 Bot 的事件循环上以他此刻在私聊里的当面身份签发 Pendo 的能力，交给 `work(capabilities)` 并返回它的结果，可以从 Web 服务自己的事件循环里调用；见 [登录的人：Pendo Web](03-plugin-development.md#登录的人pendo-web) |
| `life_context` | XiaoQing Chat 向 XiaoQing Life 取小青自己的网上生活：`turn_context(payload)` 与 `export_memes(payload)`，返回映射或 `None`（没有可用内容）；数据只关于小青自己，不按用户身份门控，系统主体也可用 |
| `memory` | XiaoQing Chat、Agent、Life 读写小青的统一记忆（XiaoQing Memory），XiaoQing Companion 与 Pendo 看用户主体所在范围的页面：`record`、`recall`、`search`、`page`，各接收一个载荷映射，返回映射或 `None`（插件关闭或出错）。只签发 `uses_services` 里声明了的方法，调用没声明的抛出 `RuntimeError`；Core 把调用方名字、主体类型和用户主体所在的会话写进载荷，调用方填的同名字段无效，系统主体也可用 |
| `companion` | 读写小青的主动素材账本（XiaoQing Companion）：`offer` 与 `retract` 给任何在 `uses_services` 里声明了它们的插件递素材、撤回自己递的，`material`、`context`、`claim`、`report_outcome` 与 `enabled_scopes` 只给 XiaoQing Chat 取排好序的素材、取状态快照、发出前认领、回报结局、列出开着的账本，`ledger` 与 `switch` 只给 Pendo 看和开关用户主体自己的那本。各接收一个载荷映射，返回映射；载荷写错时返回 `{"error": 说明}`。只签发声明了的方法，调用没声明的抛出 `RuntimeError`；Core 把调用方名字写进载荷的 `caller`，调用方填的同名字段无效，系统主体也可用 |
| `ai` | 当前插件的统一 AI route |

`is_bot_admin` 与 `is_system` 始终提供布尔值。
应用签发的 Context 始终提供 `ai` 服务，具体调用由当前插件的 route、provider、model 和凭据配置决定。
其余可选服务根据 Manifest 的 `capabilities`、`uses_services`、服务绑定和当前 principal 签发，条件未满足时属性值为 `None`。
协议将服务属性声明为可选值，便于最小 Context 实现和测试替身表达不可用状态。

### AI Capability

```python
await context.capabilities.ai.complete(
    route: str,
    messages: list[dict[str, Any]],
    *,
    required_modalities: tuple[str, ...] = ("text",),
    pinned_model: str | None = None,
    temperature: float | None = None,
    top_p: float | None = None,
    max_tokens: int | None = None,
    timeout_seconds: float | None = None,
    total_timeout_seconds: float | None = None,
    max_retry: int | None = None,
    retry_interval_seconds: float | None = None,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: Any = None,
    extra_payload: Mapping[str, Any] | None = None,
) -> AICompletionResult
```

```python
context.capabilities.ai.list_models(
    route: str,
    *,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]
```

`list_models()` 按路由顺序返回具备密钥的可用模型。缺少密钥的供应商自动跳过；整条链不可用时抛出 `AIConfigError`。`complete()` 对显式固定的缺密钥模型报错。常规请求参数由主配置路由提供，调用参数用于动态任务预算。

### `AIModelInfo`

| 属性 | 类型 | 说明 |
|---|---|---|
| `name` | `str` | 项目配置中的模型 profile 名 |
| `provider` | `str` | Provider 名 |
| `model` | `str` | 发送给 Provider 的模型名 |
| `modalities` | `tuple[str, ...]` | 模型声明的输入模态 |

### `AICompletionResult`

| 属性 | 类型 | 说明 |
|---|---|---|
| `response` | `dict[str, Any]` | Provider 返回的规范响应 |
| `profile` | `str` | 最终成功的模型 profile |
| `provider` | `str` | 最终成功的 Provider |
| `model` | `str` | 最终成功的模型名 |
| `finish_reason` | `str` | 补全结束原因 |
| `attempts` | `int` | 当前模型链的请求尝试总数 |
| `content` | `str` | 常见 Chat Completions 文本内容 |

复杂响应可读取 `response`。
纯文本调用优先读取 `content`。

### `first_json_object()`

```python
from core.ai import first_json_object

first_json_object(text: str) -> dict[str, Any] | None
```

取模型输出里的第一个 JSON 对象。模型常在 JSON 前后加解释文字，或把答案包在 ``` 代码围栏里：文本里有完整的围栏块时，函数先在各个围栏块里找；没有围栏块或围栏里没有对象，再去掉首尾的围栏标记，在全文里找。“找”是从每个 `{` 起尝试解析，第一个能解析成对象的就是结果；取不到返回 `None`，怎么办由调用方决定。

---

## ⌨️ 命令目录类型

### `CommandCatalogNode`

命令目录由 Core 从已验证 Manifest 生成，并以不可变快照提供给帮助、导出、权限校验和插件调用。

| 属性 | 类型 | 说明 |
|---|---|---|
| `code` | `str` | 稳定命令码 |
| `plugin` | `str` | 所属插件规范名 |
| `path` | `tuple[str, ...]` | 从根命令到当前节点的规范路径 |
| `name` | `str` | 当前节点规范名 |
| `aliases` | `tuple[str, ...]` | 当前节点别名 |
| `help_text` | `str` | 简短帮助 |
| `usage` | `str` | 完整用法 |
| `match_mode` | `str` | `prefix` 或 `exact` |
| `permission` | `str` | `public`、`bot_admin` 或 `group_admin` |
| `contexts` | `tuple[str, ...]` | `private`、`group` 场景集合 |
| `examples` | `tuple[str, ...]` | 正确样例 |
| `invalid_examples` | `tuple[str, ...]` | 错误样例 |
| `children` | `tuple[CommandCatalogNode, ...]` | 直接子命令 |
| `effect` | `str \| None` | 插件声明的 `read` / `write` / `send` / `delete` / `execute`；叶子命令没写时是父命令的，带子命令的节点只算自己写的，没有声明为 `None` |

```python
node.walk() -> tuple[CommandCatalogNode, ...]
node.resolve_child(token: str) -> CommandCatalogNode | None
node.to_dict() -> dict[str, Any]
```

`walk()` 按目录顺序返回自身与全部后代。
`resolve_child()` 按规范名或别名解析直接子节点。
`to_dict()` 返回可直接 JSON 序列化的公开目录，子节点递归展开。其中 `help`、`match`、`subcommands` 三个键分别对应属性 `help_text`、`match_mode`、`children`，其余键与属性同名。

### `CommandInvocation`

| 属性或方法 | 类型 | 说明 |
|---|---|---|
| `root` | `CommandCatalogNode` | 顶层命令节点 |
| `chain` | `tuple[CommandCatalogNode, ...]` | 实际匹配的节点链 |
| `remainders` | `tuple[str, ...]` | 每个路径深度消费后的原始余串 |
| `node` | `CommandCatalogNode` | 最深匹配节点 |
| `arguments` | `str` | 最深节点后的业务参数 |
| `remainder_after(depth)` | `str` | 指定路径深度后的余串，根节点深度为 0 |

### `command_access()`

```python
from core.router import command_access

command_access(node, principal, *, is_bot_admin=None) -> str | None
```

全项目唯一的命令权限判断：按节点的 `permission` 与 `contexts` 判断此人能否在当前私聊或群里使用。
能用时返回 `None`，否则返回 `"bot_admin"`、`"group_admin"`（没有权限）或 `"context"`（有权限但当前场景不能用）。
先判断权限再判断场景。
`is_bot_admin` 给出时代替签发时的快照，供长任务按当前配置复核。
命令执行、会话继续、Core 签发的派生能力和 agent 的命令清单都调用它。

---

## 📌 发送回执（`core.delivery`）

| 接口 | 说明 |
|---|---|
| `DeliveryReceipt(*, expected_actions, commit, rollback, unknown)` | 一个逻辑回复的回执，四个参数都按关键字传入。全部物理消息确认后调用 `commit`，明确失败调用 `rollback`，结果未知调用 `unknown`，至多结算一次 |
| `await receipt.record(delivered)` | 记录一次传输结果：`True`、`False` 或 `None`（未知） |
| `receipt.message_ids` | 已确认发出的各条物理消息 ID，按发送顺序。长回复被拆成几条时每条都有，提交回调里读取 |
| `receipt.resolved` / `committed` / `outcome` | 是否已结算、提交回调是否成功、最终三态结果 |
| `DeliverySegments(values, receipt=None, *, outcome=None)` | 带回执的消息段。插件入口返回它，Core 随实际投递结算；回执和命令结局分别在 `delivery_receipt`、`command_outcome` 属性上 |
| `CommandOutcome(state, next_command="", result_text="", has_more=None, page=None, confirmation_command="")` | 命令的执行状态与机器可读结果，经 `DeliverySegments` 的 `outcome` 带出。`state` 取 `completed`、`accepted`（后台已接收，完成通知由原插件负责）、`error`、`incomplete`；`next_command` 指向下一页；`has_more` 为 `None` 表示分页完整性未知，`False` 表示末页；`page` 是当前页码；`confirmation_command` 是用户明确同意待确认操作后可原样续执行的命令 |
| `merge_delivery_outcomes(outcomes)` | 把几部分各自的送达结果合成一个：任一部分明确失败为 `False`，全部明确送达为 `True`，其余为 `None` |
| `await send_with_receipt(send_action, action, receipt)` | 主动发送一条带回执的 Action，并确保结果恰好结算一次 |

---

## 📌 日志（`core.log`）

插件用 `logging.getLogger(__name__)` 取 logger，用 `LogEvent` 构造每条日志；字段规则、request ID 和级别约定见 [插件开发指南的日志与指标](03-plugin-development.md#日志与指标)。

| 接口 | 说明 |
|---|---|
| `LogEvent(name, /, **fields)` | 一条已脱敏、已渲染的事件，作为 logger 方法的消息传入：`log.info(LogEvent("reply.done", chat_id=1))` |
| `event.name` | 事件名 |
| `event.fields` | `Mapping[str, object]`，脱敏、展开后的字段值，供测试读取 |
| `str(event)` / `repr(event)` | 渲染后的文本 `name k1=v1 k2=v2`，不含原始值 |
| `log_scope(request_id)` | 上下文管理器：块内的日志带上 `request_id`，传 `None` 表示清空，退出时恢复进入前的值。插件只在常驻循环里使用 |
| `current_request_id()` | 当前作用域的 request ID，不在任何作用域内时为 `None` |
| `new_request_id()` | 新的 8 位十六进制 request ID。Core 为每条入站消息（连同它的回复发送）和每次定时任务运行各生成一个，插件不需要调用 |
| `summarize_exception(exc)` | 返回 `ExceptionSummary`：异常里能安全写出去的部分，不含异常消息 |
| `ExceptionSummary(type_name, location, cause, details)` | `type_name` 类型名；`location` 出错位置 `文件:行`（规则同字段 `error.at`），没有回溯时为 `None`；`cause` 异常链最里层的类型名或 `None`；`details` 状态码一类的属性（`status`、`errno`、`winerror`、`returncode`、`lineno`、`colno`、`sqlite`、`module`）。作为 `LogEvent` 的字段值时和异常本身渲染成一样的字段 |
| `exception_chain(exc)` | `exc` 和它的 `__cause__` / 未抑制的 `__context__`，从外到里的列表，最多 8 个 |

`LoggingSettings`、`setup_logging()`、`bootstrap_logging()` 和 `asyncio_exception_handler()` 属于进程启动流程，插件不调用：进程入口读配置之前调 `bootstrap_logging()`，只开控制台输出，并把未捕获异常的出口换成日志事件；`XiaoQingApp` 读到配置后调 `setup_logging(settings, log_dir)` 换成配置的出口；`app.start()` 把 `asyncio_exception_handler` 装到事件循环上，没人处理的异常记成 `asyncio.unhandled`。
配置字段见 [配置详解的日志配置](06-configuration.md#️-日志配置)。

---

## 📌 公开错误（`core.public_errors`）

```python
public_error_response(context, exc: BaseException, *, component: str) -> DeliverySegments
public_error_message(context, exc: BaseException, *, component: str) -> str
log_public_error(context, exc: BaseException, *, component: str) -> None
PUBLIC_ERROR_PREFIX = "操作失败："
```

| 接口 | 说明 |
|---|---|
| `public_error_message()` | 记一条 ERROR 级的 `public_error` 日志，返回一行说明 `操作失败：<原因>（<异常类型> @ <位置>；request_id：…）`，用于插件自己组织回复的场合 |
| `public_error_response()` | 同上，返回只有这一段文字的消息段，带 `CommandOutcome("error")` |
| `log_public_error()` | 只记日志、不返回说明，用于失败不该打扰用户的地方：后台任务、静默降级 |
| `PUBLIC_ERROR_PREFIX` | 每条公开错误说明的开头；只拿到回复文字的一方（例如命令矩阵）靠它认出公开错误 |

原因按异常链分类，类别、各类的说法和日志字段见 [插件开发指南的错误处理](03-plugin-development.md#-错误处理)；异常消息不进回复，也不进日志。
`component` 是写进日志的稳定组件名，例如 `hello.handle`。
日志记在 `plugins.<插件名>` logger 上，`context` 没有合法插件名时记在 `core.public_errors` 上。
request ID 取 `context.request_id`，它不合规时取当前日志作用域的 ID，再没有就新生成一个；回复和日志带同一个 ID。

---

## 🌐 Session API

### Context 方法

```python
await context.create_session(
    initial_data: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Session
```

```python
await context.get_session() -> Session | None
await context.update_session(callback: Callable[[Session], Any]) -> Any
await context.end_session() -> bool
await context.has_session() -> bool
```

`get_session()` 返回隔离快照，并刷新空闲超时。
`update_session()` 为 callback 提供私有工作副本。
成功返回会提交副本，异常与取消会回滚该次事务。
`has_session()` 查询活动状态。

Session 到期后结束，插件可以再调用 `create_session()` 建立新会话。

### `Session` 属性

| 属性 | 类型 | 说明 |
|---|---|---|
| `user_id` | `int` | 用户 ID |
| `group_id` | `int \| None` | 群 ID |
| `plugin_name` | `str` | 会话插件 |
| `session_id` | `str` | 唯一会话 ID |
| `state` | `str` | 业务状态 |
| `data` | `dict[str, Any]` | 业务数据 |
| `created_at` | `float` | 创建时间戳 |
| `updated_at` | `float` | 更新时间戳 |
| `timeout` | `float` | 空闲超时秒数 |
| `version` | `int` | 本地版本计数 |

### `Session` 方法

```python
session.get(key, default=None) -> Any
session.set(key, value) -> None
session.delete(key) -> bool
session.clear() -> None
session.update() -> None
session.is_expired() -> bool
```

持久修改在 `context.update_session(callback)` 的工作副本中执行。

---

## 📌 参数解析

```python
from core.args import chinese_number, parse, parse_int, quote_token, tokenize
```

### `parse()`

```python
args = parse('alpha "two words" --limit 5 -v')

args.tokens  # ["alpha", "two words"]
args.first  # "alpha"
args.second  # "two words"
args.get(0)  # "alpha"
args.rest(1)  # "two words"
args.opt("limit")  # "5"
args.has("v")  # True
```

支持单字母短选项、ASCII 长选项、`--key=value` 和 `--` 选项终止符。
选项后面紧跟的非选项词是它的值（`--limit 5`），没有值的选项是开关，取值为 `FLAG_VALUE`（`"true"`）。
返回的 `ParsedArgs` 还有 `raw`（原始字符串）和 `options`（选项名到值的字典）两个属性；`len(args)` 是位置参数个数，原始字符串去掉空白后为空时 `bool(args)` 为 `False`。

### `parse_int()`

```python
parse_int(text, *, minimum=None, maximum=None) -> int | None
```

函数接受 ASCII 十进制整数字符串，并应用可选范围。

### `chinese_number()`

```python
chinese_number(text: str) -> int | None
```

把“八百”“一百零五”“十二万”这类中文数字读成整数；含有别的字符时返回 `None`。
末尾省掉单位的口语读法按上一级单位的下一位算：“一百二”是 120，“一千五”是 1500，“三万五”是 35000。

### `tokenize()`

```python
tokenize(text: str, *, strict: bool = False) -> list[str]
```

按空白分词，引号包住的内容算一个词，`parse()` 用它切分。
默认把未闭合的引号退回按空白切分；`strict=True` 时抛出 `ValueError`，适合需要严格命令语法的调用方。

### `quote_token()`

```python
quote_token(value: str) -> str
```

把一个字符串编码成可由 `tokenize()` 无损还原的单个词：不含空白、引号和反斜杠的非空串原样返回，其余加引号。参数不是 `str` 时抛出 `TypeError`。

---

## ⌨️ 插件入口签名

以下示例采用推荐的异步定义。
Core 同时接受相同参数签名的同步 `def` 回调。
同步回调进入当前插件的同步 bulkhead，回调返回 awaitable 时 Core 继续等待其完成。

### 命令

```python
async def handle(
    command: str,
    args: str,
    event: Event,
    context: PluginContextProtocol,
) -> Segments | list[dict[str, Any]] | str | None: ...
```

各入口返回的消息段都可以是带回执的 `DeliverySegments`。

### 会话

```python
async def handle_session(
    text: str,
    event: Event,
    context: PluginContextProtocol,
    session: Session,
) -> Segments | list[dict[str, Any]] | str | None: ...
```

### 闲聊

```python
async def handle_smalltalk(
    text: str,
    event: Event,
    context: PluginContextProtocol,
) -> Segments | list[dict[str, Any]] | str | None: ...
```

### URL

```python
async def handle_url(
    url: str,
    event: Event,
    context: PluginContextProtocol,
) -> Segments | list[dict[str, Any]] | str | None: ...
```

### 生命周期

```python
async def init(context: PluginContextProtocol) -> None: ...


async def shutdown(context: PluginContextProtocol) -> None: ...
```

### 调度

```python
async def scheduled_handler(
    context: PluginContextProtocol,
) -> Segments | ScheduledDelivery | list[ScheduledDelivery] | str | None: ...
```

返回类型由 Manifest 的 `delivery` 决定：`broadcast` 使用普通消息段或字符串，`targeted` 与 `reply` 使用一个或多个 `ScheduledDelivery`，`silent` 返回 `None`。
Core 负责目标校验、OneBot Action 构建与最终发送。

`targeted` 与 `reply` 处理器通过 Core 类型构造目标消息：

```python
ScheduledDelivery.group(group_id, message, *, receipt=None)
ScheduledDelivery.private(user_id, message, *, receipt=None)
ScheduledDelivery(target, message, *, confirm="", settle="", payload={})
```

`targeted` 的群目标必须属于当前 schedule 经 Core 解析后的 `group_ids`；`reply` 的群目标是插件记下的请求所在群，不受这项限制。
私聊目标必须是正整数 QQ 号。
`receipt` 可选，用于在 OneBot 投递结果确定后提交业务状态，由交出它的那一代插件结算。
`confirm` 和 `settle` 是插件入口模块里的函数名，Core 按名字到插件此刻加载着的那一代里调用：
`async def confirm(payload, context)` 在交给传输之前调用，返回 True 或一份普通数据（票据，`Mapping`）时发，返回别的或抛错时这条不发、按未投递结算；
`async def settle(payload, delivered, message_ids, ticket, context)` 在传输结果出来后调用一次，`delivered` 是 True、False 或 None（结果未知），`ticket` 是确认交回的票据（确认返回 True 或没写确认时是 `{}`，没交给传输时是 None）。
Core 在发前确认前登记该消息，并在交给传输前保存票据。传输结束时先保存三态结果和消息 ID，再调用当前插件的结算入口。重载、重新启用或进程重启会继续未完成的结算。中断时已经交给传输且没有最终回执的消息按结果未知处理。结算入口须能按消息键重复处理相同结果。
`payload` 和票据是插件自己的普通数据，原样交回；`settle` 和 `receipt` 只能用一种。

---

## 🌐 OneBot 事件字段

插件常用字段：

```python
event.get("post_type")
event.get("message_type")
event.get("user_id")
event.get("group_id")
event.get("message_id")
event.get("message")
event.get("raw_message")
event.get("sender")
```

`event["message"]` 在 Core 入口完成消息段标准化。
插件可结合 `core.message` 工具提取文本和媒体段。
`sender_display_name(event["sender"])` 取发送者显示名（群名片、昵称、名称依次取第一个非空的）。

---

## 🌐 Inbound API

### `POST /event`

- 请求体：OneBot v11 事件 JSON 对象，媒体类型为 `application/json` 或 `application/*+json`
- 鉴权：`Authorization: Bearer <inbound_token>`
- 标准成功响应：`{}`；应用通过 OneBot action API 投递回复并等待确认
- 自定义动作列表响应：显式发送 `X-XiaoQing-Response-Mode: actions`，收到 `{"actions": [...]}`；调用者负责执行动作，该模式用于命令矩阵
- 主要状态：`200` 成功，`400` JSON 或事件结构错误，`401` 鉴权失败，`415` 媒体类型错误，`500` 处理器异常，`503` 服务关闭或接纳队列过载

### `WebSocket /ws`

- 入站：OneBot v11 事件 JSON
- 出站：OneBot Action JSON
- 鉴权：与 HTTP Inbound 共享 token 策略

### `GET /health`

返回服务状态、运行时版本、在线时长、请求数和 WebSocket 连接数，并按可用性附加插件、Session 与任务计数。

### `GET /metrics`

返回消息、插件、错误、延迟和队列指标。
指标提供器未配置时返回 `501`，指标生成失败时返回 `500`。

`/health`、`/metrics`、`POST /event` 与 WebSocket 握手共享同一 Bearer token。
Listener 启用时使用非空 `inbound_token`。

---

## 🌐 OneBot Action

群消息：

```python
{
    "action": "send_group_msg",
    "params": {
        "group_id": 123456789,
        "message": [{"type": "text", "data": {"text": "你好"}}],
    },
}
```

私聊消息：

```python
{
    "action": "send_private_msg",
    "params": {
        "user_id": 123456789,
        "message": [{"type": "text", "data": {"text": "你好"}}],
    },
}
```

---

## 🧭 下一步

- Manifest 与开发流程：[插件开发指南](03-plugin-development.md)
- 配置字段：[配置详解](06-configuration.md)
- 运行模式：[高级主题](07-advanced.md)
