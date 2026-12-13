# 05 - API 参考

通道把入站消息转为 `CanonicalEvent`，后端按原通道交回 `CanonicalAction`。这两种结构和 `Sender`、`CanonicalSegment` 都由 `core.sdk.types` 定义。`DeliveryTarget` 和主身份迁移钩子在 `core.sdk.interfaces` 中。插件通过 `core.sdk.message` 的 `PluginRequest` 接收请求，使用 `core.sdk.plugin_base` 构造消息或发送敏感私聊。

账号、范围和回复目标的约定见[系统架构](02-architecture.md)。

中文 | [English](en/05-api-reference.md)

写插件时，你可以在这里查一个接口能做什么、要传什么、返回什么，以及失败时会怎样。`text` 代码块是签名，`python` 代码块是用法示例。没有写函数定义的示例要放进插件的异步函数里，其中的 `context` 由 Core 传入。

> [!TIP]
> 第一次写插件时，先照 [插件开发指南](03-plugin-development.md) 的示例跑通一条命令，再回来查接口。

`core` 导出 `VERSION` 和 `get_runtime_version`。插件从具体子模块导入接口，例如 `from core.sdk.args import parse`、`from core.sdk.plugin_base import text`。

---

## 基础类型

小青收发的消息由消息段组成。一段文字是一个消息段，一张图片也是一个消息段。`Segments` 是消息段列表，`Event` 是标准事件的插件字典视图，两者都能从 `core.sdk.plugin_base` 导入：

```python
Segments = list[dict[str, Any]]
Event = dict[str, Any]
```

每个消息段都用 `type` 说明类型，用 `data` 存放内容。一段文字写成这样：

```python
{
    "type": "text",
    "data": {"text": "你好"},
}
```

---

## `core.sdk.plugin_base`

### 消息段构造

你不用手写上面的字典。把内容传给下面的函数，就能得到对应的消息段：

| 函数 | 返回消息段 | 用途 |
|---|---|---|
| `text(content)` | `text` | 文字 |
| `image(file_path)` | `image` | 本地图片 |
| `emoji(file_path, *, summary="")` | `emoji` | 本地表情图片，可以附一句摘要 |
| `image_url(url)` | `image` | 网络图片 |
| `sticker(sticker_id)` | `sticker` | 支持该能力的通道内置贴纸 |
| `audio(file_path)` | `audio` | 本地语音 |
| `qr_image(content)` | `image` | 把文字做成二维码 PNG，以 `base64://` 写进消息段 |
| `segments(payload)` | `Segments` | 把返回值整理成消息段列表 |

`image()`、`emoji()` 和 `audio()` 会把本地路径转换为 `file://` URI。`segments()` 把字符串变成一段文字，列表原样返回，`None` 和其他类型变成空列表。

```python
from core.sdk.plugin_base import image, segments, text

# 组合文字与本地图片（image() 会自动把本地路径转为 file:// URI）
reply = [
    text("结果如下"),
    image(str(context.data_dir / "result.png")),
]

# 单纯文字回复直接用 segments() 包装
plain_reply = segments("完成")
```

`qr_image()` 在你调用时才导入二维码库。没装这个库时会抛出 `ImportError`，你要接住它，换成插件自己的提示。

> [!WARNING]
> 二维码内容可能是登录凭据的一部分，不要写进日志。发送图片、语音等媒体前，插件还要自己检查路径、大小、类型和网络来源。Core 只整理消息段格式，不会检查这些内容。

### Action 构造

`build_action()` 把消息段和接收人组成一条 CanonicalAction：

```text
build_action(
    segs: Segments,
    user_id: PeerId | None,
    group_id: PeerId | None,
    channel_id: str | None = None,
) -> CanonicalAction | None
```

有 `group_id` 时生成群聊目标，单独提供 `user_id` 时生成私聊目标。消息段为空，或 `group_id` 与 `user_id` 都是 `None` 时，函数返回 `None`。

```python
from core.sdk.plugin_base import build_action, segments

# 按当前群或私聊构造发送 Action；无有效目标时返回 None
action = build_action(segments("处理完成"), context.current_user_id, context.current_group_id)
if action is not None:
    delivered = await context.send_action(action)
```

### 文本边界

`core.shared.text` 提供下列函数。网页标题和终端输出可能很长，也可能混入控制字符。把这类文字发给用户或写成摘要前，先用下面的函数检查或整理。

`has_control_characters()` 检查文字里有没有控制字符，有就返回 `True`：

```text
has_control_characters(
    value: str,
    *,
    allow_formatting_whitespace: bool = False,
    include_c1: bool = False,
) -> bool
```

默认检查码位小于 32 的字符和 DEL。正文可以有制表符、换行和回车时，传入 `allow_formatting_whitespace=True`。`include_c1=True` 会再检查码位 128 到 159 的 C1 控制字符。

`bounded_external_text()` 把外部值整理成可以显示的文字，并限制字符数和字节数：

```text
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

- 函数接受字符串和有限数字。布尔值、容器、NaN、无穷和其他类型会换成 `default`。整理后为空的文字也会换成 `default`。
- 默认删除 ANSI 终端控制序列。其他控制字符换成空格，制表符和换行保留。
- 文字超过任一上限时，函数会截断并加上 `suffix`。后缀也算在上限内。
- 不传 `max_bytes` 时，字节上限是 `max_chars * 4`，足够放下这些字符的 UTF-8 编码。只有需要更小的字节上限时才传它。
- `truncate=False` 时，过长的值会换成 `default`。`default` 自己也超限时，函数仍会截断它。
- 上限不是正整数时抛出 `ValueError`。`default` 或 `suffix` 不是字符串时抛出 `TypeError`。

```python
from core.shared.text import bounded_external_text

# 清理 ANSI / 控制字符并截断到 200 字，缺失或非法值时回退到默认文案
title = bounded_external_text(payload.get("title"), max_chars=200, default="（无标题）")
```

`head_tail_preview()` 保留长文本的开头和结尾，中间放入 `marker`：

```text
head_tail_preview(text: str, max_chars: int, *, marker: str) -> str
```

结果连同 `marker` 最多有 `max_chars` 个字符，没有超长的文字原样返回。上限太小、放不下 `marker` 时，只保留开头的 `max_chars` 个字符。`max_chars` 小于等于 0 时返回空串。

`quote_in()` 检查模型给出的摘录，是否真是原文里的一段连续文字：

```text
quote_in(quote: object, source: object) -> bool
```

比较前，函数会去掉两段文字里的全部空白。空摘录返回 `False`。记忆整理用它核对笔记的出处，agent 用它核对发起人对待批准项的回答。

`file_uri_to_path()` 把消息段里的 `file://` URI 还原成本地路径：

```text
file_uri_to_path(value: str) -> Path | None
```

它接受 `file:///C:/x`、`file://C:/x`、`file://localhost/x` 和 UNC。其他类型的 URI 返回 `None`。要把本地路径变成 URI，使用 `image()`、`emoji()` 或 `audio()`。

### 外部命令

`run_process()` 运行一条外部命令，收集退出码和输出，并停掉它启动的全部子进程：

```text
await run_process(
    argv: Sequence[str],
    *,
    timeout: float,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    max_capture_bytes: int = 2 * 1024 * 1024,
) -> ProcessResult
```

`argv` 是程序名和参数的列表，函数不会另外启动 Shell 来解释它。`timeout` 的单位是秒。`max_capture_bytes` 是 stdout 与 stderr 合起来最多保留的字节数。

```python
from core.shared.process_tree import run_process

# 在独立进程树中运行外部命令，限制超时与输出字节上限
result = await run_process(argv, timeout=30, cwd=workdir, max_capture_bytes=64 * 1024)
if result.timed_out:
    return segments("命令超时，已停止")
```

| `ProcessResult` 字段 | 含义 |
|---|---|
| `exit_code` | 命令的退出码。超时或输出超限时为 `None` |
| `stdout`、`stderr` | 已收集到的输出。命令被停止时也会保留 |
| `timed_out` | 是否超时 |
| `output_limited` | 是否超过输出上限 |

函数用 Windows Job 对象或 POSIX 进程组管理整棵进程树。超时、输出超限或调用方取消时，整棵树都会结束。命令自己退出后留下的后台子进程也会被停掉，不能借收尾多运行一段时间。命令为空，或 `timeout` 不是有限正数时，函数抛出 `ValueError`。

### 命令发起人

Core 在命令上下文的 `context.current_user_id` 中提供发起人的用户 ID。定时任务等没有发起人的上下文使用 `None`。

### 配置取值

配置里的值可能类型不对，也可能超出范围。前三个函数帮你得到一个插件可以使用的值，`resolve_bot_name()` 用来整理 Bot 的名字：

```text
config_bool(value, default: bool) -> bool
config_int(value, default: int, *, minimum: int, maximum: int) -> int
config_float(value, default: float, *, minimum: float, maximum: float) -> float
resolve_bot_name(value: object) -> str
```

- `config_bool()` 只接受真正的布尔值。数字和字符串都会换成 `default`。
- `config_int()` 接受整数，`config_float()` 接受整数和小数。两者都不接受布尔值。结果超出 `[minimum, maximum]` 时，会改成最近的边界值。
- 类型不对时，前三个函数都返回 `default`。`config_float()` 遇到 NaN 或无穷时也返回 `default`。
- `resolve_bot_name()` 去掉 `bot_name` 首尾的空白。值为空或没配置时，返回 `DEFAULT_BOT_NAME`（`小青`）。

```python
from core.sdk.plugin_base import config_int

# 读取整数配置：非法值回退到 10，超出 1..50 时截断到边界
limit = config_int(context.get_config("limit"), 10, minimum=1, maximum=50)
```

没配置 `limit` 或把它写成 `"20"` 时，上面的结果是 10。写成 500 时，结果是 50。

### 异步工具

`run_sync()` 把同步函数放到工作线程里，避免它卡住其他消息：

```python
await run_sync(func, *args, **kwargs)
```

它返回同步函数的结果，也会原样抛出同步函数的异常。每个插件能占用的线程和排队位置都有限，见 [插件执行配置](06-configuration.md#插件执行配置)。队列已满时抛出 `PluginExecutionOverloaded`，插件正在卸载时抛出 `PluginExecutionClosed`。

```python
from core.sdk.plugin_base import run_sync

# 把阻塞的文件读取放到 Core 管理的线程池，避免卡住事件循环
report = await run_sync((context.data_dir / "report.txt").read_text, encoding="utf-8")
```

> [!WARNING]
> Python 不能安全地停止正在运行的线程。调用超时或被取消后，线程里的函数仍会继续运行。函数结束前，Core 会拒绝这个插件的新请求。请给同步函数里的网络请求或其他长操作设置时限。

`gather_bounded()` 等待一组异步任务，并限制同时运行几个：

```text
await gather_bounded(awaitables, *, limit: int)
```

结果按输入顺序返回，与谁先完成无关。`limit` 不是正整数时抛出 `ValueError`。任一任务失败时，函数直接抛出那个异常，并关闭还没开始的协程。已经开始的任务不会因为这个失败而自动取消。使用示例见 [并发与背压](07-advanced.md#并发与背压)。

`offer_material()` 把小青可以主动提起的一件事交给 `xiaoqing_companion`，记进对应的素材账本：

```text
await offer_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

先在插件的 `uses_services` 里声明 `companion.offer`。函数会返回账本的回答：

- 账本收下时，返回 `{"accepted": True, "id": 编号}`。
- 账本关闭、内容重复、已过期或达到上限时，返回 `{"accepted": False, "reason": ...}`。这些是正常结果，不记日志。
- 载荷写错时，账本返回 `{"error": 说明}`，函数记一条警告。
- 没有声明服务、账本插件不在、超时（5 秒）或调用出错时，函数返回 `None`。你的插件可以照常继续。

载荷与完整示例见 [递素材给主动开口](03-plugin-development.md#递素材给主动开口)。

`retract_material()` 撤回你的插件交给账本、还没被聊天认领的一条素材：

```text
await retract_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

先在 `uses_services` 里声明 `companion.retract`，再传入 `{"scope", "dedupe_key"}`。成功时返回 `{"retracted": 条数}`。载荷写错、没有声明服务或调用失败时，处理方式与 `offer_material` 相同。

`has_companion()` 告诉你，现在有没有账本插件可以接收素材：

```text
has_companion(context) -> bool
```

插件声明了账本服务，并且 `xiaoqing_companion` 已安装、启用并加载时，函数返回 `True`。返回 `False` 时，`offer_material` 一定返回 `None`。`has_companion()` 返回 `True` 时，`offer_material` 仍可能因为超时或出错返回 `None`。需要以后重试时，可以用它区分“没有账本”和“这次没答复”。

### 文件工具

这组函数帮你创建目录和安全地保存文件。插件要长期保存的数据都放在 `context.data_dir` 下。

```text
atomic_write_bytes(path: Path, payload: bytes) -> None
atomic_write_text(path: Path, payload: str) -> None
load_json(path: Path, default=None, *, raise_on_error=False)
write_json(path: Path, data: Any) -> None
```

| 函数 | 作用 |
|---|---|
| `atomic_write_bytes()` | 先写同目录的临时文件，执行 `fsync`，再一次性替换目标文件 |
| `atomic_write_text()` | 把文字编码成 UTF-8，再用同样的方法保存 |
| `load_json()` | 用 `AtomicJsonStore` 读取 JSON。文件不存在时返回 `default`，没有传默认值就返回空字典 |
| `write_json()` | 用 `AtomicJsonStore.write()` 保存 JSON |

主文件损坏时，如果没有备份，插件就只能丢掉数据。`AtomicJsonStore` 在原子写入之外，还会在同一目录保留 `<文件名>.bak`：

```python
from core.shared.atomic_store import AtomicJsonStore

# 先写临时文件再替换并保留 .bak，避免写入中断导致 JSON 损坏
store = AtomicJsonStore(context.data_dir / "preferences.json")
preferences = store.read(default={})
preferences["theme"] = "dark"
store.write(preferences)
```

备份里存哪一份，由你选择的写入方法决定：

| 方法 | 主文件 | `.bak` 备份 |
|---|---|---|
| `write()` | 新内容 | 写入前的内容。旧主文件无法解析时，不更新备份 |
| `write_with_backup()` | 新内容 | 与主文件相同的新内容 |

`read()` 按下面的规则读取：

- 主文件不存在时，直接返回 `default`。
- 主文件无法解析时，读取备份，并把备份写回主文件。
- 没有可用备份时，返回 `default`。
- `raise_on_error=True` 时，不使用备份。主文件无法解析时，函数直接抛出解析错误。授权记录不能悄悄退回旧状态，适合这样读。

`read_shared(default)` 用于读取多个使用者共用的一份集合。它按顺序检查主文件和备份，并要求数据类型与 `default` 相同。有文件损坏或类型不对、又没有可用的另一份时，它抛出 `ValueError`。这样你不会把读取失败当成空集合，再覆盖别人的数据。两份文件都不存在时，它返回 `default`。

`quarantine_corrupt_file()` 把读不懂的状态文件改名留存，让你的插件可以从空状态开始：

```text
from core.shared.atomic_store import quarantine_corrupt_file

quarantine_corrupt_file(path: Path, *, suffix: str | None = None) -> Path | None
```

这样，后面的保存不会覆盖唯一一份原文件。函数把 `suffix` 加到原文件名后面，返回改名后的路径。默认后缀是 `.corrupt-<纳秒时间戳>`，每次都不重名。使用固定后缀时，新文件会覆盖同名的旧留存文件。原文件已经不存在时返回 `None`，改名失败时原样抛出错误。

```python
from core.shared.atomic_store import AtomicJsonStore, quarantine_corrupt_file

# 主文件与备份都损坏时，隔离坏文件保留现场再以空状态继续
path = context.data_dir / "tasks.json"
try:
    tasks = AtomicJsonStore(path).read(default={}, raise_on_error=True)
except ValueError:
    quarantine_corrupt_file(path)
    tasks = {}
```

### 长消息拆分

`split_message_segments()` 把一条过长的回复拆成几条，并保持文字、图片和语音原来的顺序：

```text
split_message_segments(
    segs: Segments,
    max_length: int = MAX_MESSAGE_TEXT_LENGTH,
) -> list[Segments]
```

默认每条最多有 3000 个文字字符。函数优先在长度范围内最后一个换行后拆分，找不到换行时再按字符拆。图片和语音等非文字消息段不会丢失或重复。Core 发送群聊和私聊消息时会自动拆分，你只有想自己处理每一条时才需要调用它。`max_length` 不是正整数时抛出 `ValueError`。

---

## `PluginContext`

Core 把这次调用的信息和可用功能放进 `context`，再交给你的插件。公开接口由 `core.sdk.interfaces.PluginContextProtocol` 定义。

### 身份与路径属性

这些属性告诉你谁触发了调用，以及插件的文件放在哪里：

| 属性 | 类型 | 说明 |
|---|---|---|
| `plugin_name` | `str` | 当前插件在 Manifest 里的名字 |
| `plugin_dir` | `Path` | 当前插件的源码目录 |
| `data_dir` | `Path` | 当前插件保存长期数据的目录 |
| `runtime_root` | `Path` | 运行目录，`config/` 与 `logs/` 在它下面。保存插件数据时使用 `data_dir` |
| `current_channel_id` | `str` | 当前通道的实例名。下文的 `PeerId` 表示整数或字符串 |
| `current_user_id` | `PeerId \| None` | 当前用户 |
| `current_group_id` | `PeerId \| None` | 当前群 |
| `request_id` | `str \| None` | 这次请求的追踪 ID，用来对应日志和回复 |
| `principal` | `PluginPrincipal` | Core 签发的当前调用身份 |
| `command_invocation` | `CommandInvocation \| None` | Core 解析出的命令路径和剩余参数 |
| `request_texts` | `tuple[str, ...]` | 命令执行器替用户调用命令时，用户本人的原话，按先后排列。用户直接发命令时为空 |
| `state` | `dict[str, Any]` | 当前加载的插件共用的内存字典。进程重启后会清空 |

### 共享服务属性

这些属性让你的插件使用 Core 提供的网络、发送、指标和其他功能：

| 属性 | 类型 | 说明 |
|---|---|---|
| `http_session` | `aiohttp.ClientSession \| None` | 所有插件共用的 HTTP Session |
| `send_action` | async callable | 主动发送标准动作，并返回发送结果 |
| `session_manager` | `SessionManager \| None` | Core 管理的会话存储。插件通过上下文的会话方法操作当前会话。 |
| `metrics` | `MetricsCollector` | 运行指标，用 `context.metrics.summary_snapshot()` 读取汇总 |
| `capabilities` | `PluginCapabilities` | Core 按 Manifest 和当前身份交给插件使用的功能 |

共享 HTTP Session 由应用创建和关闭。你在处理请求时直接使用它，不要自己关闭。

`send_action()` 主动发送一条标准动作：

```text
await context.send_action(action: dict[str, Any]) -> bool | None
```

文字太长时，Core 会把一条消息拆成几条 Action。返回值反映全部几条的结果：

| 返回值 | 含义 |
|---|---|
| `True` | 全部 Action 都已确认交给投递边界 |
| `False` | 至少有一条明确发送失败 |
| `None` | 没有明确失败，但至少有一条的结果未知。传输端可能已经收到它 |

> [!WARNING]
> 返回 `None` 时不要自动重发，否则对方可能收到重复消息。把业务状态标成待确认。

Core 处理一条消息期间，会先收集插件发出的 Action。这时 `True` 只表示 Core 已经收下 Action，还没有确认送达。要等消息真正发出后再更新业务数据，请使用下面的 [发送回执](#发送回执coresdkdelivery)。

定时任务主动发送时，Core 还会检查任务的投递模式。`broadcast` 和 `targeted` 可以向任务的目标群发消息，`targeted` 还可以向用户发私聊。`reply` 和 `silent` 都不能主动发送。目标不符合规则，或 Action 不是发送群聊、私聊消息时，返回 `False`，并记下 `schedule.action_rejected`。

`send_sensitive_private()` 用私聊发送登录码、Token 或其他凭据，并给 Action 加上敏感标记：

```python
from core.sdk.plugin_base import send_sensitive_private, segments

# 敏感私聊交给当前通道，不经过事件收集器，防止回传给测试客户端
delivered = await send_sensitive_private(context, user_id, segments(message))
```

```text
await send_sensitive_private(context, recipient: PeerId, message: list[dict[str, Any]], channel_id: str | None = None) -> bool | None
```

它沿用 `send_action()` 的三种返回值。发送时抛出异常，也会返回 `False`。要自己构造 Action 时，把 `CanonicalAction.sensitive` 属性设为 `True`，效果相同。

Core 不会把带标记的 Action 交给 `core.observe_outgoing_action` 观察者，因此聊天插件不会把它记进上下文。Core 在序列化前移除敏感标记和内部收据字段。Pendo 用这种方式发送 Web 登录码与 Widget Token。

### 配置方法

这些方法让你读取当前插件的配置、时间和投递目标：

```text
context.get_config(path: str) -> Any
context.get_secret(path: str) -> Any
context.get_settings_snapshot() -> PluginSettingsSnapshot
context.now() -> datetime
context.callback_deadline() -> float | None
context.default_groups() -> list[PeerId]
```

| 方法 | 能做什么 |
|---|---|
| `get_config()` | 读取当前插件的一项公开配置 |
| `get_secret()` | 读取当前插件的一项敏感配置 |
| `get_settings_snapshot()` | 一次取得同一 revision 的公开配置和敏感配置，返回值只读 |
| `now()` | 按配置的时区返回当前时间 |
| `callback_deadline()` | 返回这次调用的截止时刻 |
| `default_groups()` | 返回默认群或当前定时任务的目标群 |

`get_config()` 和 `get_secret()` 都用 `provider.model` 这样的点路径读取，路径从当前插件自己的配置开始。没有这一项时返回 `None`。`get_secret()` 的每段路径只能包含 ASCII 字母、数字、下划线和连字符，写错时抛出 `ValueError`。

```python
# 按点分路径读取当前插件的公开配置与凭据
model   = context.get_config("provider.model")
api_key = context.get_secret("provider.api_key")
```

`default_groups()` 在 `broadcast` 和 `targeted` 定时任务中返回当前任务的目标群，在 `reply` 和 `silent` 中返回空列表。在命令和生命周期调用中，它返回当前通道的 `default_group_ids`。

`callback_deadline()` 使用 `asyncio` 事件循环的时钟 `loop.time()`。这次请求开始排队时，Core 就按插件的执行时限定下截止时刻。到时还没返回，Core 会取消调用并丢弃结果。插件不限时，或当前代码不在插件调用中时，函数返回 `None`。你可以用它算出还剩多少秒：

```python
import asyncio

# 计算当前回调距离 Core 执行超时的剩余秒数
deadline  = context.callback_deadline()
remaining = None if deadline is None else deadline - asyncio.get_running_loop().time()
```

### `PluginSettingsSnapshot`

一次操作同时使用服务地址和密钥时，从同一份设置快照读取两项。这样它们共享同一 revision。

```python
# 取同一份快照以保证配置与凭据来自同一 revision
settings = context.get_settings_snapshot()
config   = settings.plugin_config(context.plugin_name)
secrets  = settings.plugin_secrets(context.plugin_name)
```

| 属性或方法 | 类型 | 说明 |
|---|---|---|
| `config` | `Mapping[str, Any]` | 当前 revision 的公开配置 |
| `secrets` | `Mapping[str, Any]` | 当前 revision 的敏感配置 |
| `revision` | `int` | 这份快照的版本号。公开配置和敏感配置一起更新 |
| `config_status` | `str` | 公开配置来源的状态 |
| `secrets_status` | `str` | 敏感配置来源的状态 |
| `plugin_config(plugin_name)` | `Mapping[str, Any]` | 指定插件的公开配置 |
| `plugin_secrets(plugin_name)` | `Mapping[str, Any]` | 指定插件的敏感配置 |

两个状态字段的值是 `valid`、`missing`、`invalid`、`unavailable` 或 `inconsistent`。Context 给你的快照只有公开的共用字段和当前插件的配置。查询其他插件时，两个方法都返回空映射。

### `PluginPrincipal`

`PluginPrincipal` 说明是谁触发了这次调用，以及调用发生在哪里：

| 属性 | 类型 | 说明 |
|---|---|---|
| `kind` | `Literal["user", "scheduled_system", "lifecycle"]` | 来源：用户（`user`）、插件的定时任务（`scheduled_system`）或生命周期（`lifecycle`）。下文分别称为用户主体、系统主体和生命周期主体 |
| `channel_id` | `str` | 主体或会话所属的通道实例名 |
| `person_id` | `str` | 用户认领后的主账号键 |
| `conversation_scope` | `str` | 原始会话地址 |
| `scope` | `str` | 私聊使用主身份范围，群聊使用当前通道内的群范围 |
| `user_id` | `PeerId \| None` | 用户主体的用户标识 |
| `group_id` | `PeerId \| None` | 用户主体所在群 |
| `is_bot_admin` | `bool` | 签发时这个人是不是 Bot 管理员 |
| `is_private` | `bool` | 用户主体是否来自私聊 |
| `group_role` | `Literal["owner", "admin", "member", "unknown"]` | 这个人在当前群里的身份 |
| `delivery_targets` | `tuple[DeliveryTarget, ...]` | Core 校验过的主动投递目标 |
| `schedule_delivery` | `ScheduleDeliveryMode \| None` | 插件定时任务的投递模式 |
| `unattended` | `bool` | Core 在用户自己的定时任务到点时签发私聊身份，这一项为真，称为无人值守主体。当时没有入站消息。他是不是 Bot 管理员，按签发时的配置判断 |

`DeliveryTarget(kind, target_id, channel_id)` 标识原始收件人。`kind` 取 `private` 或 `group`，`target_id` 使用通道内的标识。后台投递时显式传入保存的通道名。持久化地址使用 `format_scope`，当前个人或群资料使用 `principal.scope`。

`principal.scope` 返回用户主体所在会话的范围，写法相同。其他主体返回空串。`principal.is_system` 表示这是系统主体。`principal.can_manage_group(group_id)` 检查用户是不是指定群的群主或管理员。它只对用户当前所在的群有效，不会因为用户是 Bot 管理员就返回 `True`。

### 静音方法

这些方法让小青在指定群里暂停普通闲聊和 URL 自动解析，命令和活动会话仍会处理：

```text
context.mute_group(group_id: PeerId, duration_minutes: float) -> None
context.unmute_group(group_id: PeerId) -> bool
context.is_group_muted(group_id: PeerId) -> bool
context.get_mute_remaining(group_id: PeerId) -> float
```

群静音按通道隔离。`mute_group()` 校验群标识，时长须为有限正数，单位为分钟。`unmute_group()` 返回本次是否解除了静音，`is_group_muted()` 查询当前状态，`get_mute_remaining()` 返回剩余分钟数，未静音时返回零。

### 应用操作

插件通过 `context.get_command_catalog()` 取得命令目录，通过 `context.list_plugins()` 取得已加载插件的名称。管理员命令 `/reload` 提示重启进程以应用变更。

| 命令 | 权限 | 场景 |
|---|---|---|
| `/help`、`/plugins` | 所有人 | 私聊、群聊 |
| `/reload`、`/metrics` | Bot 管理员 | 私聊、群聊 |
| 静音命令 | Bot 管理员 | 仅群聊 |
| `/set_secret`、`/get_secret` | Bot 管理员 | 仅私聊 |

完整列表见 [插件使用手册的命令入口速查](09-plugins.md#命令入口速查)。

---

## Capability

`context.capabilities` 提供当前主体可用的核心能力。`context.services` 与 `context.capabilities.services` 指向同一份只读服务表。例如 `smalltalk` 可以请求语音合成。

```python
voice = context.services.get("voice.synthesize_text")
if voice is None:
    return segments("现在不能合成语音")
audio = await voice("早上好")
```

声明和权限决定服务表中有哪些键。按人读取的摘要使用 `context.capabilities.person_services`。可选的核心能力在未授权时取值为 `None`。

属性有值，只说明这次调用符合提供条件。提供服务的插件可能尚未加载，这时调用会抛出 `RuntimeError`。下面没有写明失败时返回 `None` 或错误信息的，你都要处理异常。

### 基础状态与 AI

每次由应用创建的 Context 都有这三项：

| 属性 | 用途 |
|---|---|
| `is_bot_admin` | 当前用户主体是不是 Bot 管理员，类型是布尔值。它只用于判断能否操作某个对象，例如停止别人的任务。命令权限由 Manifest 声明、Core 判断 |
| `is_system` | 当前调用是不是由系统主体发起，类型是布尔值 |
| `ai` | 使用当前插件的统一 AI route。能否调用成功，由 route、provider、model 和凭据的配置决定 |

### Core 提供的能力

先在 Manifest 的 `capabilities` 中声明能力。属性名通常就是声明的名称，只有 `scope_forget` 对应 `forget_scope`。每项能力还限定了可以申请它的插件，见 [声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。

表中的“跟随某条命令”表示：当前用户能在当前场景使用那条命令时，Core 才提供这项能力。每次调用前，Core 还会按最新配置复核。权限被收回后，调用会抛出 `PermissionError`。

| 属性 | 由谁使用 | 能做什么 | 什么时候提供 |
|---|---|---|---|
| `secret_admin` | Bot Core | 用 `get(path)` 和 `set(path, value)` 管理敏感配置 | 跟随 `/set_secret` |
| `channel_media` | XiaoQing Chat | `get_message`、`get_image` 读取媒体，`builtin_stickers`、`proxy_media_hosts` 描述通道能力 | 需在清单声明，且当前通道支持媒体查询 |
| `channel_actions` | XiaoQing Chat | 请求通道原始动作并读取响应，结果未知时返回 `None` | 适配器声明权限，Core 在签发和每次调用时检查 |
| `inbound_backlog` | XiaoQing Chat | 查询同一个人后面还排着哪些消息，见下文 | 用户主体 |
| `command_runner` | XiaoQing Agent | 以发起人身份执行已发布的命令，见下文 | 用户主体 |
| `local_tools` | XiaoQing Agent | 在本机执行代码或读写文件前，用 `local_tools()` 确认授权 | 跟随 `/shell` |
| `user_schedules` | XiaoQing Agent | 管理私聊对象自己的定时任务，见下文 | 私聊里的用户主体，包括无人值守主体 |
| `scope_forget` | XiaoQing Chat 的 `/xc 重置` | 忘掉当前会话范围的数据，见下文 | 私聊跟随 `/xc 重置`，群聊跟随 `/xc 重置 确认` |
| `web_person` | Pendo | 以 Web 登录者的身份使用 Pendo 的能力，见下文 | 声明后提供 |

#### `inbound_backlog`

`context.capabilities.inbound_backlog()` 返回当前发送者在本会话里已经到达、还没开始处理的消息。每条可能包含 `message_id`、`message`、`raw_message` 和 `time`。你看不到其他人和其他会话的消息。

#### `command_runner`

```text
await context.capabilities.command_runner(
    command_text,
    *,
    sender_name="",
    operation_id="",
    request_texts=(),
) -> list[dict[str, Any]]
```

`command_text` 是要执行的命令。Core 按发起人的身份检查权限与使用场景，和他自己发送命令时一样。其他参数的作用如下：

- `sender_name` 是显示名，不参与权限判断。
- `operation_id` 标识一次调用。两次独立调用要使用不同的值，这样插件才不会把它们当成同一次调用的重试。
- `request_texts` 是发起人本人的原话，命令从 `context.request_texts` 读取。

命令文字不能为空，最多 4000 个字符。`operation_id` 有值时，长度是 1 到 64 个字符，只能使用 ASCII 字母、数字、`.`、`_` 和 `-`。不合要求时，抛出 `ValueError`。命令返回 `DeliverySegments` 时，`command_runner()` 原样交回，调用方随实际发送结算回执。

#### `user_schedules`

| 方法 | 作用 |
|---|---|
| `create(trigger, task, data)` | 创建定时任务。条数、间隔或格式不符合规定时，抛出带说明的 `ValueError` |
| `entries()` | 列出当前用户自己的任务 |
| `cancel(id)` | 删除自己的任务。没有删到时返回 `False` |

三个方法都要 `await`。Core 根据当前用户确定任务属于谁，插件不能改成别人。时间格式、上限和到点后的处理见 [用户的定时任务](03-plugin-development.md#用户的定时任务)。

#### `scope_forget`

`await context.capabilities.scope_forget()` 让 Core 忘掉当前用户所在会话的范围，返回 `ForgetOutcome`：

- `failed`：已经加载、但这次没清成的插件名。Core 会定时重试。
- `unloaded`：现在没加载、数据目录里有内容的插件名。它们下次加载时再清理。没有存过数据的插件不在这里。

权限与 `/xc 重置` 相同，群里使用 `/xc 重置 确认` 的权限。Core 在提供能力时和每次调用前都会检查。清理规则见 [`forget()`](03-plugin-development.md#forget)。

#### `web_person`

Pendo 从已验证的登录会话取得身份。原始账号使用 `await run((channel_id, user_id), work)`，持久化账号键使用 `await run(owner_id=owner, work=work)`。每次提供一种身份和一个回调。Core 按当前私聊身份签发能力，在 Bot 事件循环执行 `work(capabilities)`。

### 其他插件提供的能力

在 `uses_services` 声明依赖。下表列出服务键和参数。一般用 `await context.services[name](payload)` 调用。`memory`、`companion` 和 `life_context` 同时提供方法组。

| 服务或方法组 | 使用方 | 输入和用途 | 条件 |
|---|---|---|---|
| `codex.enqueue_arxiv_summary` | arXiv Filter | `{"date": date, "links": links}` 提交论文摘要 | 系统任务或有 `/codex` 权限的用户 |
| `voice.synthesize_text` | Smalltalk | 文本，返回语音段或 `None` | 声明后可用 |
| `chat.reply` | Smalltalk | 文本，返回回复消息段 | 声明后可用 |
| `agent.handle_turn`、`agent.report_delivery`、`agent.schedules` | Chat | 接管对话、回报投递、查询任务 | 用户主体 |
| `codex.agent_task` | Agent | `prompt`、可选 `cwd` 和 `timeout_seconds`，时限为 (0, 86400] 秒 | `/codex` 权限 |
| `codex.travel_postcards` | Life | `prompt` 和 `references`，返回旅行图和文字 | 系统主体 |
| `qingssh.agent_command` | Agent | `{"op": "list"}` 或 `op="run"` 加 `server`、`command` 和 `timeout_seconds`，时限为 (0, 86400] 秒 | `/ssh` 权限 |
| `chat.history` | XiaoQing Agent 使用 XiaoQing Chat | 读取当前会话的聊天记录，见下文 | 用户主体 |
| `agent.overview`、`agent.decide_approval`、`agent.cancel_schedule` | Companion 读取概览，Pendo 可使用三项 | 个人任务、审批与取消 | 本人当面的私聊 |
| `arxiv.feedback`、`chat.rhythm` | XiaoQing Companion 使用 arXiv Filter 与 XiaoQing Chat | 给 `/companion status` 取两段当前范围的摘要，见下文 | 用户主体 |
| `person_services` | Companion | 私聊范围内的 `arxiv.feedback` 和 `agent.summary` | 私聊范围 |
| `pendo.day_summary` | XiaoQing Companion 使用 Pendo | 查询私聊对象今天的安排，见下文 | 声明后提供，包括系统主体 |
| `chat.ledger_switched` | XiaoQing Companion 使用 XiaoQing Chat | 通知聊天账本已开启或关闭，见下文 | 声明后提供，包括系统主体 |
| `chat.urgent_offer` | XiaoQing Companion 使用 XiaoQing Chat | 通知聊天有一条急事，见下文 | 声明后提供，包括系统主体 |
| `life_context` | XiaoQing Chat 使用 XiaoQing Life | 读取小青自己的网上生活，见下文 | 声明后提供，包括系统主体，不按用户身份限制 |
| `memory` | XiaoQing Chat、Agent、Life、Companion 和 Pendo 使用 XiaoQing Memory | 读写或查看统一记忆，见下文 | 声明后提供，包括系统主体 |
| `companion` | 使用 XiaoQing Companion | 读写小青的主动素材账本，见下文 | 声明后提供，包括系统主体 |

#### `agent.handle_turn`

| 方法 | 作用 |
|---|---|
| `context.services["agent.handle_turn"](turn)` | 让 agent 判断是否接手。你可以分成判断与执行两步，也可以一次做完。返回 `None` 时照常聊天 |
| `context.services["agent.report_delivery"]({"task_id": task_id, "delivered": delivered})` | 告诉 agent 当轮回复是否发出。`delivered` 使用 `True`、`False` 或 `None` |
| `context.services["agent.schedules"]({})` | 列出私聊对象自己排着的任务。每项有任务内容 `task`、下次运行的 Unix 秒 `next_run_at` 和重复方式 `repeat`。在群里或 agent 关闭时返回空列表 |

这三个方法都要 `await`。

#### `chat.history`

`await context.services["chat.history"](payload)` 只读取发起人所在的会话。Core 写入 `chat`，调用方填的同名字段无效。其他字段都是可选的：

- `query`、`sender`：按文字或发言人筛选。
- `count`：要读取的条数，范围是 1 到 50，默认 20。超出范围时使用默认值。
- `before`：从指定的消息或翻页位置往前找。
- `images_only`：设为 `True` 时，只看带图的消息。

返回值包含 `messages`、`total`、`matched`、`earlier` 和下一页要传的 `before`。翻页位置失效时，还会有 `error`。

#### `agent.overview`

`await context.services["agent.overview"]({})` 返回这个人私聊中的任务、待批准的事和定时任务。agent 关闭时返回 `None`。返回值有四部分：

- `running`：正在运行的任务。
- `recent`：最近结束的任务。
- `approvals`：等他批准的事，每条都有完整的 `what`。
- `schedules`：排着的定时任务。

Pendo 还能使用两个方法：

- `await context.services["agent.decide_approval"]({"id": id, "approve": approve})` 批准或拒绝待批准项。批准时，agent 按当初保存的内容执行，不改参数。成功时返回 `{"state", "text"}`。项目不存在、已过期或 agent 不可用时，返回 `{"error": 说明}`。
- `await context.services["agent.cancel_schedule"]({"id": id})` 删除这个人自己的定时任务，返回 `{"cancelled": 删没删}`。

服务表只包含已声明并通过授权的键。

#### `arxiv.feedback` 与 `chat.rhythm`

- `await context.services["arxiv.feedback"]({})` 返回 `{"relevant", "irrelevant"}`，值是两类论文的篇数。
- `await context.services["chat.rhythm"]({})` 返回 `{"messages", "hours"}`，值是记录的消息条数，以及通常有人说话的钟点。

拥有数据的插件根据用户主体确定范围，调用方不能指定。

#### `person_services`

- `await context.capabilities.person_services["arxiv.feedback"](scope)` 返回 `{"relevant", "irrelevant"}` 两个论文篇数。
- `await context.capabilities.person_services["agent.summary"](scope)` 返回 `{"schedules", "approvals"}` 两个条数。agent 关闭时返回 `None`。

任何主体都可以调用，但 `scope` 只接受私聊范围（例如 `u-2-qq-gezdg`），写错时抛出 `ValueError`。Core 先为这个人签发此刻的无人值守私聊主体，再调用拥有数据的插件。插件根据主体，只返回他本人的数据。

#### `pendo.day_summary`

`await context.services["pendo.day_summary"]({"scope": scope})` 查询 `u-2-qq-gezdg` 今天的日程与待办。它返回 `{"date", "event_count", "upcoming", "open_tasks", "overdue_tasks", "busy_now", "next_event_in_minutes"}`。此刻有日程，或下一场会在 30 分钟内开始时，`busy_now` 为真。`next_event_in_minutes` 是离下一场开始的分钟数，今天后面没有日程时为 `None`。`scope` 写错时返回 `{"error": 说明}`。

#### `chat.ledger_switched` 与 `chat.urgent_offer`

Companion 改完账本开关后，调用 `await context.services["chat.ledger_switched"]({"scope": scope, "on": on})`。`scope` 是 `u-2-qq-gezdg` / `g-2-qq-gq2tm`，`on` 是改完的状态。聊天马上开始或停止记录这个会话的节律。

账本收下一条高优或快到期的素材后，Companion 调用 `await context.services["chat.urgent_offer"]({"scope": scope, "offer_id": offer_id})`。Core 把它转换成载荷 `{"scope", "offer_id"}`。聊天会尽快检查是否要主动开口。聊天插件不在时，这两个调用都会抛出异常。

#### `life_context`

`await turn_context(payload)` 返回这一轮聊天能用的内容，`await export_memes(payload)` 返回一页供聊天导入的梗图。没有内容时，两者都返回 `None`。数据只与小青自己有关。没有声明 `life.export_memes` 就调用对应方法时，抛出 `RuntimeError`。

#### `memory`

`record`、`recall`、`search` 和 `page` 都接收一个载荷映射，返回映射或 `None`。记忆插件关闭，或插件内部处理出错时返回 `None`。范围或载荷不合规时，返回带 `error` 的映射。四个方法都要 `await`。

- XiaoQing Chat、Agent 和 Life 可以使用各自声明的读写方法。
- XiaoQing Companion 与 Pendo 可以用 `page` 查看用户主体所在范围的页面。`page` 只用于用户主体。

Core 只提供 `uses_services` 中声明的方法。没有声明就调用会抛出 `RuntimeError`。Core 会写入调用方名称、主体类型和用户所在会话，插件填写的同名字段无效。

#### `companion`

这些方法各接收一个载荷映射，返回一个映射，都要 `await`：

| 方法 | 谁可以用 | 用途 |
|---|---|---|
| `offer`、`retract` | 任何声明了服务的插件 | 交出素材，或撤回自己交出的素材 |
| `material`、`context`、`claim`、`report_outcome`、`enabled_scopes` | XiaoQing Chat | 取得排好序的素材、读取状态快照、在发送前认领、报告结果、列出已开启的账本 |
| `ledger`、`switch` | Pendo | 查看或开关用户主体自己的账本 |

载荷写错时，账本返回 `{"error": 说明}`。没有在 `uses_services` 中声明就调用，会抛出 `RuntimeError`。Core 把调用方名称写入载荷的 `caller`，插件填写的同名字段无效。插件交出素材时，优先使用前面的 `offer_material()`，它还会处理超时和账本不在的情况。

### AI Capability

`complete()` 使用当前插件的一条 AI route 请求模型。它会按配置重试，也会在允许时换用后备模型：

```text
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
    adapt_messages: AIMessageAdapter | None = None,
) -> AICompletionResult
```

多数调用只需传 `route` 和 `messages`。固定的采样和超时设置放在 route 中，只有这次任务确实需要不同设置时才传参数。可用范围和默认值见 [插件 route](06-configuration.md#插件-route)。下面的 `chat` 要换成插件已经配置的 route 名：

```python
from core.sdk.ai import AIConfigError, AIRequestError
from core.sdk.plugin_base import segments

# 区分配置缺失与上游请求失败，给用户明确提示
ai = context.capabilities.ai
if ai is None:
    return segments("AI 功能现在不可用")
try:
    result = await ai.complete(
        "chat",
        [{"role": "user", "content": "用一句话介绍你自己"}],
        max_tokens=100,
    )
except AIConfigError:
    return segments("模型配置还没有准备好")
except AIRequestError:
    return segments("模型请求失败，请稍后重试")
return segments(result.content)
```

使用参数时要注意：

- `required_modalities` 写明消息用到的模态。route 中任一要使用的模型不支持它，就会抛出 `AIConfigError`。
- `pinned_model` 只使用指定模型，它必须已经列在 route 中。指定的模型没有密钥时，抛出 `AIConfigError`，不会换用别的模型。
- `extra_payload` 用来添加其他请求字段。不能用它改模型、消息、`stream`、采样参数、输出上限或工具字段，否则抛出 `AIConfigError`。
- `adapt_messages` 是异步函数，接收消息和当前模型支持的模态，返回要发送的消息。Core 在请求每个模型前调用一次，重试同一模型时不再调用。
- route 没有配置、消息不是非空字典列表或参数无效时，抛出 `AIConfigError`。模型请求失败时，抛出 `AIRequestError`，可以从 `category` 查看错误类别。整条模型链超过总时限时，类别是 `route_timeout`。
- route 名为空时，抛出 `ValueError`。共享 HTTP Session 不可用时，抛出 `RuntimeError`。

`list_models()` 按 route 中的顺序，返回有密钥且符合模态要求的模型：

```text
context.capabilities.ai.list_models(
    route: str,
    *,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]
```

没有密钥的供应商会自动跳过。route 无效、要求的模态不受支持，或整条模型链都没有密钥时，抛出 `AIConfigError`。

`transcribe()` 使用一条支持音频的 route，把音频转成文字：

```text
await context.capabilities.ai.transcribe(
    route: str,
    audio: bytes,
    *,
    audio_format: str = "mp3",
) -> str
```

音频最多有 25,000,000 字节，不能为空。支持 `flac`、`mp3`、`mp4`、`mpeg`、`mpga`、`m4a`、`ogg`、`wav` 和 `webm`。静音音频可能得到空字符串。大小、格式或 route 配置不对时，抛出 `AIConfigError`。请求失败时，抛出 `AIRequestError`。

### `AIModelInfo`

`list_models()` 用它说明一个可用模型：

| 属性 | 类型 | 说明 |
|---|---|---|
| `name` | `str` | 项目配置里的模型名（profile） |
| `provider` | `str` | Provider 名 |
| `model` | `str` | 发送给 Provider 的模型名 |
| `modalities` | `tuple[str, ...]` | 模型声明支持的输入模态 |

### `AICompletionResult`

`complete()` 成功后返回这些信息：

| 属性 | 类型 | 说明 |
|---|---|---|
| `response` | `dict[str, Any]` | Provider 返回的 JSON 对象 |
| `profile` | `str` | 最终成功的模型配置名 |
| `provider` | `str` | 最终成功的 Provider |
| `model` | `str` | Provider 返回的模型名。没有返回时使用配置里的模型名 |
| `finish_reason` | `str` | 模型结束回答的原因 |
| `attempts` | `int` | 整条模型链的请求次数，包括重试 |
| `content` | `str` | 常见 Chat Completions 响应里的文字 |

只需要文字时使用 `content`。需要工具调用或其他结构时，读取 `response`。

### `first_json_object()`

`first_json_object()` 从模型输出中找到第一个 JSON 对象：

```text
from core.sdk.ai import first_json_object

first_json_object(text: str) -> dict[str, Any] | None
```

模型常在 JSON 前后加解释，或把答案包在 ``` 代码围栏里。函数先在每个完整的围栏块中找。围栏里没有对象时，再去掉首尾的围栏标记，并在全文中找。每次都从 `{` 开始尝试解析，返回第一个对象。都找不到时返回 `None`，由你决定怎么处理。

```python
from core.sdk.ai import first_json_object

answer = first_json_object('结果是：{"score": 8}')
score = None if answer is None else answer.get("score")  # 8
```

---

## 命令目录类型

### `CommandCatalogNode`

`CommandCatalogNode` 说明一条命令的用法、权限和子命令。Core 检查 Manifest 后生成命令目录。发布后的目录不会被修改，帮助、导出、权限检查和插件调用都用它。

| 属性 | 类型 | 说明 |
|---|---|---|
| `code` | `str` | 稳定命令码，不随触发词和别名改变 |
| `plugin` | `str` | 所属插件在 Manifest 里的名字 |
| `path` | `tuple[str, ...]` | 从根命令到当前节点的规范名 |
| `name` | `str` | 当前节点的规范名 |
| `aliases` | `tuple[str, ...]` | 当前节点的别名 |
| `help_text` | `str` | 简短帮助 |
| `usage` | `str` | 完整用法 |
| `match_mode` | `str` | `prefix` 或 `exact` |
| `permission` | `str` | `public`、`bot_admin` 或 `group_admin` |
| `contexts` | `tuple[str, ...]` | 可以使用的场景：`private`、`group` |
| `examples` | `tuple[str, ...]` | 正确样例 |
| `invalid_examples` | `tuple[str, ...]` | 错误样例 |
| `children` | `tuple[CommandCatalogNode, ...]` | 直接子命令 |
| `effect` | `str \| None` | 命令的作用：`read` / `write` / `send` / `delete` / `execute`。没有子命令的节点没写时，继承父命令。带子命令的节点只看自己的声明。没有声明时为 `None` |

```text
node.walk() -> tuple[CommandCatalogNode, ...]
node.resolve_child(token: str) -> CommandCatalogNode | None
node.to_dict() -> dict[str, Any]
```

- `walk()` 按目录顺序返回当前节点和它下面的全部节点。
- `resolve_child()` 按规范名或别名查找一个直接子节点，找不到时返回 `None`。
- `to_dict()` 返回可以直接序列化成 JSON 的公开目录，也包含全部子节点。`help`、`match`、`subcommands` 对应属性 `help_text`、`match_mode`、`children`，其他键与属性同名。

### `CommandInvocation`

`CommandInvocation` 记录 Core 匹配到的命令路径，以及每一层后面还剩什么文字：

| 属性或方法 | 类型 | 说明 |
|---|---|---|
| `root` | `CommandCatalogNode` | 顶层命令节点 |
| `chain` | `tuple[CommandCatalogNode, ...]` | 实际匹配到的节点，从根到叶排列 |
| `remainders` | `tuple[str, ...]` | 匹配到每一层后剩下的文字 |
| `node` | `CommandCatalogNode` | 匹配到的最深一层 |
| `arguments` | `str` | 最深一层后面的业务参数 |
| `remainder_after(depth)` | `str` | 指定层级后面的文字，根节点的 `depth` 是 0。层级超出范围时抛出 `IndexError` |

### `resolve_context_subcommand()`

`resolve_context_subcommand()` 取得 Core 已检查过权限的一级子命令，以及后面的参数：

```text
from core.sdk.router import resolve_context_subcommand

resolve_context_subcommand(context, code: str, args: str) -> tuple[str, str]
```

`code` 写成 `"<插件名>.<命令名>"`。没有匹配到子命令，或读不到命令目录时，返回空的子命令名和去掉首尾空白的 `args`。

```python
from core.sdk.router import resolve_context_subcommand

subcommand, arguments = resolve_context_subcommand(context, "greet_demo.greet_demo", request.args)
```

> [!WARNING]
> 不要自己重新分词来选择需要不同权限的子命令。解析方式不同，可能让你进入 Core 没有检查过权限的分支。

### `command_access()`

`command_access()` 判断一个人能否在当前私聊或群里使用某条命令。全项目都使用这一处判断：

```text
from core.sdk.router import command_access

command_access(node, principal, *, is_bot_admin=None) -> str | None
```

函数先检查命令的 `permission`，再检查 `contexts`：

| 返回值 | 含义 |
|---|---|
| `None` | 可以使用 |
| `"bot_admin"` | 需要 Bot 管理员权限 |
| `"group_admin"` | 需要当前群的管理权限 |
| `"context"` | 有权限，但当前场景不能使用 |

`is_bot_admin` 有值时，会代替主体签发时保存的管理员状态，供长任务按当前配置复核。命令执行、会话继续、Core 按命令权限提供的能力和 agent 的命令清单都调用它。

```python
from core.sdk.router import command_access

# 过滤出当前调用者有权限执行的全部命令节点
available = [
    node
    for root in context.get_command_catalog()
    for node in root.walk()
    if command_access(node, context.principal) is None
]
```

---

## 发送回执（`core.sdk.delivery`）

假设插件要把一条提醒标成“已发送”。如果先改状态、再发送，发送失败后提醒就丢了。发送回执让插件等到实际结果，再更新业务状态：

| 接口 | 说明 |
|---|---|
| `DeliveryReceipt(*, expected_actions, commit, rollback, unknown)` | 一条逻辑回复的回执，四个参数都按关键字传入。全部物理消息确认后调用 `commit`，明确失败时调用 `rollback`，结果未知时调用 `unknown`。最多结算一次。一条逻辑回复的 `expected_actions` 写 1，Core 拆分消息时会自动增加数量 |
| `await receipt.record(delivered)` | 记录一次传输结果，可以传 `True`、`False` 或 `None`（未知）。其他值抛出 `TypeError` |
| `receipt.message_ids` | 已确认发出的各条物理消息的 ID，按发送顺序排列。长回复拆成几条时每条都有，可以在提交回调里读取。结果未知时可能为空，或只有其中几条 |
| `receipt.resolved` / `committed` / `outcome` | 是否已结算、提交回调是否成功、最终结果。先检查 `resolved`，再读取 `outcome` |
| `receipt.callback_error` | 结算回调抛出的异常，没有异常时为 `None`。它不会改变已记录的传输结果 |
| `DeliverySegments(values, receipt=None, *, outcome=None)` | 带回执的消息段。插件入口返回它后，Core 按实际发送结果结算。回执和命令结果分别在 `delivery_receipt`、`command_outcome` 属性上 |
| `CommandOutcome(state, next_command="", result_text="", has_more=None, page=None, confirmation_command="", record_id="")` | 命令的执行状态与程序可读取的结果，通过 `DeliverySegments` 的 `outcome` 传出，字段见下表 |
| `merge_delivery_outcomes(outcomes)` | 合并几部分的发送结果。任一部分明确失败时为 `False`，全部明确送达时为 `True`，其余情况为 `None` |
| `await send_with_receipt(send_action, action, receipt)` | 主动发送一条带回执的 Action，返回 `send_action` 的结果。Core 已接管回执时，由 Core 按实际结果结算，函数不会重复结算 |

`send_with_receipt()` 会原样抛出 `send_action` 的异常。例如超时可能表示结果未知，你要按传输方式决定怎样结算。下面的三个回调分别把提醒标成已发送、恢复成待发送，或标成待确认：

```python
from core.sdk.delivery import DeliveryReceipt, send_with_receipt
from core.sdk.plugin_base import build_action, segments

# 按真实投递结果分别提交、回滚或标记未知，避免未送达就改业务状态
receipt = DeliveryReceipt(
    expected_actions = 1,
    commit           = mark_sent,
    rollback         = restore_pending,
    unknown          = mark_unknown,
)
action = build_action(segments("提醒时间到了"), user_id, None)
if action is not None:
    delivered = await send_with_receipt(context.send_action, action, receipt)
```

> [!WARNING]
> `unknown` 表示消息可能已经发出。不要在这个回调里恢复成可自动重发的状态。完整示例和取舍见 [消息返回](03-plugin-development.md#消息返回)。

`CommandOutcome` 的字段如下：

| 字段 | 含义 |
|---|---|
| `state` | `completed` 完成，`accepted` 后台已接收并由插件通知，`error` 失败，`incomplete` 尚有待办，`unknown` 结果待核对 |
| `next_command` | 用来读取下一页的命令 |
| `result_text` | 程序可以直接读取的结果文字 |
| `has_more` | 是否还有下一页。`False` 表示末页，`None` 表示不知道分页是否完整 |
| `page` | 当前页码 |
| `record_id` | 插件返回的业务记录编号，用于标识已提交的写入。留空表示未提供编号 |
| `confirmation_command` | 用户明确同意后，原样继续待确认操作的命令 |

写命令用 `core.sdk.delivery.command_result(content, state="completed")` 返回文本或消息段。记录编号等细节可写入 `CommandOutcome(..., result_text=...).segments()`。验证失败可用 `core.sdk.public_errors.command_error(message)`。部分写入、超时或回读失败导致结果存疑时返回 `unknown`。Agent 遇到该状态或缺失结构化写入结果时，暂停后续操作并防止同一任务重复提交。

---

## 日志（`core.shared.log`）

`LogEvent` 把一件事写成日志，并在构造时隐藏字段里的正文和凭据。先用 `logging.getLogger(__name__)` 取得 logger，再把它作为日志消息传入：

```python
import logging

from core.shared.log import LogEvent

# 用模块名作为 logger，事件字段由 Core 自动脱敏并关联 request_id
log = logging.getLogger(__name__)
log.info(LogEvent("reply.done", chat_id=1))
```

字段规则、request ID 和级别约定见 [插件开发指南的日志与指标](03-plugin-development.md#日志与指标)。

| 接口 | 说明 |
|---|---|
| `LogEvent(name, /, **fields)` | 生成一条已脱敏的日志，例如 `log.info(LogEvent("reply.done", chat_id=1))` |
| `event.name` | 事件名 |
| `event.fields` | `Mapping[str, object]`，保存脱敏并展开后的字段，供测试读取 |
| `str(event)` / `repr(event)` | 日志文字，格式是 `name k1=v1 k2=v2`，不含原始值 |
| `log_scope(request_id)` | 上下文管理器。块内的日志带上 `request_id`，传 `None` 表示清空，退出时恢复原来的值。插件只在常驻循环里使用 |
| `current_request_id()` | 当前作用域的 request ID，不在作用域内时返回 `None` |
| `new_request_id()` | 生成新的 8 位十六进制 request ID。Core 为每条入站消息（连同回复）和每次定时任务运行各生成一个，插件不需要调用 |
| `summarize_exception(exc)` | 返回 `ExceptionSummary`，只保留异常里可以安全记录的部分，不含异常消息 |
| `ExceptionSummary(type_name, location, cause, details)` | 异常摘要，字段见下表。作为 `LogEvent` 的字段时，它与原异常生成相同的日志字段 |
| `exception_chain(exc)` | 按从外到里的顺序，返回 `exc` 和它的 `__cause__` / 未抑制的 `__context__`，最多 8 个 |

| `ExceptionSummary` 字段 | 含义 |
|---|---|
| `type_name` | 异常类型名 |
| `location` | 出错位置，格式是 `文件:行`，选择规则与 `error.at` 相同。没有回溯时为 `None` |
| `cause` | 异常链最里层的类型名，没有异常链时为 `None` |
| `details` | 状态码等信息，可能有 `status`、`errno`、`winerror`、`returncode`、`lineno`、`colno`、`sqlite`、`module` |

`LoggingSettings`、`setup_logging()`、`bootstrap_logging()` 和 `asyncio_exception_handler()` 由进程启动流程使用，插件不调用它们：

1. 进程读配置前，`bootstrap_logging()` 只打开控制台输出，并把未捕获的异常记成日志事件。
2. `XiaoQingApp` 读完配置后，调用 `setup_logging(settings, log_dir)` 切换到配置的日志输出。
3. `app.start()` 把 `asyncio_exception_handler` 装到事件循环上。没人处理的异常会记成 `asyncio.unhandled`。

配置字段见 [配置详解的日志配置](06-configuration.md#日志配置)。

---

## 公开错误（`core.sdk.public_errors`）

插件遇到意外错误时，这组函数可以记录诊断日志，再给用户一句能看懂的说明：

```text
command_error(message: str) -> DeliverySegments
public_error_response(context, exc: BaseException, *, component: str) -> DeliverySegments
public_error_message(context, exc: BaseException, *, component: str) -> str
log_public_error(context, exc: BaseException, *, component: str) -> None
PUBLIC_ERROR_PREFIX = "操作失败："
```

| 接口 | 什么时候使用 |
|---|---|
| `public_error_message()` | 要自己组织回复时使用。记一条 ERROR 级的 `public_error` 日志，并返回 `操作失败：<原因>（<异常类型> @ <位置>；request_id：…）` |
| `command_error()` | 返回可公开展示的校验提示与 `CommandOutcome("error")` |
| `public_error_response()` | 要直接回复用户时使用。它做同样的记录，返回含这段文字的消息段，并带上 `CommandOutcome("error")` |
| `log_public_error()` | 后台任务等失败不该打扰用户时使用。只记日志，不返回说明 |
| `PUBLIC_ERROR_PREFIX` | 每条公开错误说明的开头。只能读取回复文字的程序（例如命令矩阵）靠它识别错误 |

```python
from core.sdk.public_errors import public_error_response

# 把意外异常转成带 request_id 的公开提示并写一条 public_error 日志
try:
    return await perform_operation()
except Exception as exc:
    return public_error_response(context, exc, component="hello.handle")
```

函数按异常链判断原因。错误类别、说明和日志字段见 [插件开发指南的错误处理](03-plugin-development.md#错误处理)。异常消息既不会写进回复，也不会写进日志。

`component` 是写进日志的固定组件名，例如 `hello.handle`。日志使用 `plugins.<插件名>` logger。`context` 没有合法插件名时，使用 `core.sdk.public_errors`。

request ID 优先取自 `context.request_id`。它不符合格式时，使用当前日志作用域的 ID，再没有就生成一个。回复和日志带有相同的 ID。

---

## Session API

### Context 方法

Session 让插件记住这个人的当前步骤，并继续处理他的下一条消息。`create_session()` 创建一个会话：

```text
await context.create_session(
    initial_data: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Session
```

`timeout` 是空闲多少秒后结束会话。不传时使用全局 `session_timeout`，默认是 300 秒。到期后，你可以再次调用 `create_session()`。

`initial_data` 里可以有字典、列表、元组、字符串、字节、整数、小数、布尔值和 `None`，字典的键必须是字符串。数据最多嵌套 64 层、包含 100000 个节点，不能循环引用。类型、大小或超时设置不合规时，抛出 `TypeError` 或 `ValueError`。没有当前用户或会话服务时，抛出 `RuntimeError`。

> [!WARNING]
> 私聊中每个用户只有一个会话，群聊中同一用户在每个群只有一个会话。插件之间共用这个位置，创建新会话会替换当前位置的旧会话。读写前，请检查 `session.plugin_name` 是不是你的插件。

其他方法用于读取、修改、结束或检查当前会话：

```text
await context.get_session() -> Session | None
await context.update_session(callback: Callable[[Session], Any]) -> Any
await context.end_session() -> bool
await context.has_session() -> bool
```

| 方法 | 作用 |
|---|---|
| `get_session()` | 返回当前会话的独立副本，并重新计算空闲超时。没有会话时返回 `None`。修改副本不会保存 |
| `update_session()` | 把会话的工作副本交给回调。回调可以是同步或异步函数。它成功返回后，Core 一次保存全部修改，并返回它的结果。回调失败或被取消时，修改不会保存。没有会话时返回 `None` |
| `end_session()` | 结束会话。成功时返回 `True`，没有会话时返回 `False` |
| `has_session()` | 检查当前有没有会话，不会刷新空闲超时 |

在命令入口或后台任务里修改会话时，使用 `update_session()`：

```python
# 在命令入口或后台任务中原子更新会话：返回 False 可放弃提交
def confirm(session):
    if session.plugin_name != context.plugin_name:
        return False
    session.set("step", "confirm")
    return True


saved = await context.update_session(confirm)
```

回调里不能再调用 `update_session()`，也不能访问其他会话，否则抛出 `RuntimeError`。回调返回已经启动的 Task 或 Future 时，Core 会取消它，并抛出 `TypeError`。需要协调多个会话时，把协调代码放在回调外面。

> [!WARNING]
> 在 `handle_session()` 里，直接修改 `request.session`。Core 已经为这次调用准备了要保存的副本，正常返回后就会保存修改。在这里直接调用 `context.update_session()` 会抛出 `RuntimeError`。入口抛出异常时，Core 丢弃这次修改，并结束会话。

### `Session` 属性

| 属性 | 类型 | 说明 |
|---|---|---|
| `channel_id` | `str` | 主体或会话所属的通道实例名 |
| `user_id` | `PeerId` | 用户 ID |
| `group_id` | `PeerId \| None` | 群 ID |
| `plugin_name` | `str` | 会话所属插件 |
| `session_id` | `str` | 会话的唯一 ID |
| `state` | `str` | 业务状态，初始值是 `active` |
| `data` | `dict[str, Any]` | 业务数据 |
| `created_at` | `float` | 创建时间戳 |
| `updated_at` | `float` | 更新时间戳 |
| `timeout` | `float` | 空闲超时秒数 |
| `version` | `int` | 版本计数，每次成功保存时加一 |

### `Session` 方法

```text
session.get(key, default=None) -> Any
session.set(key, value) -> None
session.delete(key) -> bool
session.clear() -> None
session.update() -> None
session.is_expired() -> bool
```

| 方法 | 作用 |
|---|---|
| `get()` | 读取一项业务数据，没有时返回 `default` |
| `set()` | 写入一项业务数据 |
| `delete()` | 删除一项业务数据。删到时返回 `True`，没有这项时返回 `False` |
| `clear()` | 清空全部业务数据，不会结束会话 |
| `update()` | 刷新当前对象的更新时间，并将本地版本计数加一。它不会保存会话 |
| `is_expired()` | 检查会话是否超过空闲时限 |

修改 `handle_session()` 收到的 `session`，或 `update_session()` 回调里的副本，正常返回后会保存。修改 `get_session()` 返回的副本不会保存。

---

## 人设卡（`core.sdk.persona`）

聊天、办事和生活插件用同一个解析器读取人设卡。标题末尾的〔聊天〕〔办事〕〔心境〕〔作息〕决定一节交给谁，不带标记的是人物事实：

```python
from core.sdk.persona import PersonaCard

config = context.get_settings_snapshot().config
card   = PersonaCard.configured(config)

card.facts(config.get("bot_name"))      # 人物事实
card.for_agent(config.get("bot_name"))  # 人物事实和〔办事〕各节
card.slot_at(context.now())             # 此刻的作息时段，自由时间为 None
```

卡片是空的、标记不认识或作息条目写错时抛出 `ValueError`。

---

## 参数解析

命令需要带引号的文字、选项或整数范围时，使用这组函数：

```python
from core.sdk.args import chinese_number, parse, parse_int, quote_token, tokenize
```

### `parse()`

`parse(raw: str, *, strict: bool = False) -> ParsedArgs` 把参数分成普通词和选项。传入 `strict=True` 时，未配对的引号会引发 `ValueError`。

```python
args = parse('alpha "two words" --limit 5 -v')

args.tokens        # ["alpha", "two words"]
args.first         # "alpha"
args.second        # "two words"
args.get(0)        # "alpha"
args.rest(1)       # "two words"
args.opt("limit")  # "5"
args.has("v")      # True
```

- 支持单字母短选项、ASCII 长选项和 `--key=value`。遇到单独的 `--` 后，后面的词都按普通参数处理。
- 选项后面紧跟普通词时，这个词就是选项的值，例如 `--limit 5`。没有值的选项会成为开关，取值是 `FLAG_VALUE`（`"true"`）。
- `raw` 是原始字符串，`options` 是选项名到值的字典。`len(args)` 返回位置参数个数。原始字符串去掉空白后为空时，`bool(args)` 为 `False`。
- `get()`、`first`、`second` 或 `opt()` 找不到值时返回空串，`get()` 和 `opt()` 也可以传入自己的默认值。

### `parse_int()`

`parse_int()` 把 ASCII 十进制整数字符串转换成整数，并检查可选的范围：

```text
parse_int(text, *, minimum=None, maximum=None) -> int | None
```

格式不对或超出范围时返回 `None`。例如 `parse_int("42", minimum=1, maximum=100)` 返回 42，`parse_int("101", maximum=100)` 返回 `None`。

### `chinese_number()`

`chinese_number()` 把中文数字转换成整数：

```text
chinese_number(text: str) -> int | None
```

它支持“八百”“一百零五”“十二万”这类写法。空文字或其他字符返回 `None`。末尾省掉单位时，按上一级单位的下一位计算：“一百二”是 120，“一千五”是 1500，“三万五”是 35000。

### `tokenize()`

`tokenize()` 按空白切分文字，并把引号包住的内容当成一个词：

```text
tokenize(text: str, *, strict: bool = False) -> list[str]
```

`parse()` 用它切分参数。引号没有闭合时，默认改按空白切分。`strict=True` 时抛出 `ValueError`，适合必须写对引号的命令。例如 `tokenize('a "b c" d')` 返回 `["a", "b c", "d"]`。

### `quote_token()`

`quote_token()` 把任意一段文字变成一个词，`tokenize()` 可以把它原样还原：

```text
quote_token(value: str) -> str
```

不含空白、引号和反斜杠的非空串会原样返回，其他文字会加引号。参数不是 `str` 时抛出 `TypeError`。例如，`tokenize(quote_token("上海 天气"))` 返回 `["上海 天气"]`。

---

## 插件入口签名

Core 按名称调用下面的入口，或按 Manifest 中填写的函数名调用。推荐使用 `async def`。参数相同时，Core 也接受同步 `def`，并使用插件的同步线程预算运行它。如果同步函数返回 awaitable，Core 会继续等待结果。

声明式服务使用 `callback(payload, context)`，由具体服务定义载荷和返回值类型。参见[声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。

消息钩子统一接收 `(request, context)`。`PluginRequest` 从 `core.sdk.message` 导入。`request.text` 是清理前缀后的正文，`request.event` 是标准化事件的插件视图。命令入口从 `request.command` 和 `request.args` 读取顶层命令规范名与实参。`request.user_id`、`request.group_id` 和 `request.message_id` 有值时为整数或字符串。

| 入口 | 返回值 |
|---|---|
| `handle`、`handle_smalltalk`、`call_bot_name_only` | 标准消息段列表。文字用 `segments("文字")`，无回复用 `[]`，需要发送回执时用 `DeliverySegments` |
| `handle_session` | 同上，也可以返回 `None` 继续匹配命令。用 `request.session` 读写当前会话工作副本 |
| `observe_message`、`close_session` | 返回 `None`。前者观察可见消息，后者通过 `request.session` 释放会话资源 |

每个消息段包括非空字符串 `type` 和字典 `data`。Core 校验列表，生成标准动作。主动发送时使用 `context.send_action()`。分发顺序和会话异常处理见[插件开发指南](03-plugin-development.md#运行入口)。

### 生命周期

Core 在插件开始处理请求前调用 `init(context)`，在插件关闭前调用 `shutdown(context)`。每次调用最多等待 30 秒：

```python
async def init(context: PluginContextProtocol) -> None: ...


async def shutdown(context: PluginContextProtocol) -> None: ...
```

### 调度

插件的定时任务到点时，Core 调用 Manifest 中填写的函数：

```python
async def scheduled_handler(
    context: PluginContextProtocol,
) -> Segments | list[ScheduledDelivery] | None: ...
```

返回什么取决于 Manifest 中的 `delivery`：

| `delivery` | 返回值 |
|---|---|
| `broadcast` | 标准消息段列表，返回 `[]` 时跳过本次发送 |
| `targeted` | `list[ScheduledDelivery]`。群目标必须属于当前 schedule 的 `group_ids` |
| `reply` | `list[ScheduledDelivery]`。群目标是插件记下的请求所在群，不受上述限制 |
| `silent` | `None` |

`targeted` 和 `reply` 返回 `[]` 表示本次没有投递。Core 检查各项目标、生成标准动作并发送。

`targeted` 与 `reply` 用这些方法指定接收人：

```text
ScheduledDelivery.group(group_id, message, *, receipt=None, channel_id=None)
ScheduledDelivery.private(user_id, message, *, receipt=None, channel_id=None, reply_owner="")
ScheduledDelivery(target, message, receipt=None, confirm="", settle="", payload={}, timeout_seconds=None, reply_owner="")
```

`targeted` 的个人通知在执行时解析主账号，包括通过 `context.send_action` 发送的私聊。私聊 `reply` 必须将原请求端写入 `target`，将请求时的 `principal.person_id` 写入 `reply_owner`。缺少归属时按未送达结算。Core 以归属范围索引回执，在确认后、交付前复核绑定。解绑后终止旧回话。遗忘该范围会撤销仍在确认的投递并移除回执。群回复保留原通道和群号。

默认按列表顺序发送。需要限定某条消息的发送时长时，在 `ScheduledDelivery(..., timeout_seconds=秒数)` 中指定有限正数。带独立时限的消息可以并发发送。Core 保留传输已确定的结果，到期仍无法确定是否送达时按结果未知结算。

例如，`targeted` 任务可以给每个目标群生成一条消息：

```python
from core.sdk.delivery import ScheduledDelivery
from core.sdk.plugin_base import segments


async def scheduled_group_status(context):
    # targeted 模式下逐群构造要发送的 ScheduledDelivery
    return [
        ScheduledDelivery(target, tuple(segments("今天的检查已完成")))
        for target in context.principal.delivery_targets
        if target.kind == "group"
    ]
```

目标使用平台原始用户或群标识，消息内容必须非空。

发送成功后还要更新数据时，从下面两种方式中选一种：

- 使用 `receipt`：由交出消息时的那份插件代码处理结果。
- 使用 `settle`：填写插件入口模块里的函数名。Core 恢复时按此名称调用结算函数。

消息还在排队时，用户可能会关闭提醒。想在实际发送前再检查一次，可以把 `confirm` 设为入口模块里的另一个函数名。Core 每次都调用插件此刻加载的代码。两个函数按这样的参数编写：

```python
async def confirm(payload, context): ...


async def settle(payload, delivered, message_ids, ticket, context): ...
```

确认和结算按下面的顺序进行：

1. 使用 `settle` 时，Core 先保存这条消息的待结算记录，再调用 `confirm`。没有写 `confirm` 时，直接进入下一步。
2. `confirm` 返回 True 或一份普通数据时，Core 才发送。普通数据使用 `Mapping`，可以记下发送前认领的编号，称为票据。返回其他值、抛出异常或插件没有加载时，Core 不发送，并按未投递结算。
3. 使用 `settle` 时，Core 在消息交给传输前保存票据。传输结束后，Core 先保存结果和消息 ID，再调用 `settle`。

`settle` 收到的参数含义如下：

| 参数 | 含义 |
|---|---|
| `payload` | 交出消息时保存的普通数据 |
| `delivered` | True 表示送达，False 表示没有发出，None 表示结果未知 |
| `message_ids` | 已发出的各条消息的 ID，按发送顺序排列 |
| `ticket` | `confirm` 返回的票据。返回 True 或没有 `confirm` 时是 `{}`，没有交给传输时是 None |

使用 `settle` 时，`payload` 和票据均须可序列化为 JSON。Core 持久保存结算记录，插件加载时按已记录的三态结果重放。动作已进入传输层且没有最终确认时，结果为未知。

> [!WARNING]
> `settle` 可能因为恢复或重试而再次运行。请用 `payload` 中的消息键识别重复结算，同一结果处理多次也不能重复改数据。`settle` 和 `receipt` 只能选一种，同时使用会抛出 `ValueError`。

---

## 标准事件字段

通过 `request.user_id`、`request.group_id`、`request.message_id` 和 `request.text` 获取身份与正文。读取图片段、发送者资料等 标准事件字段时，使用 `request.event`。

```python
from core.sdk.message import iter_message_segments, sender_display_name

images = [part for part in iter_message_segments(request.event) if part["type"] == "image"]
sender_name = sender_display_name(request.event.get("sender"))
```

`sender_display_name()` 读取通道解析出的标准显示名，缺省时返回空串。

---

## Inbound API

### `POST /event`

OneBot 实现通过这个接口把事件发给小青：

- 请求体是 OneBot v11 事件的 JSON 对象，媒体类型为 `application/json` 或 `application/*+json`。
- 用 `Authorization: Bearer <inbound_token>` 验证身份。
- 标准请求成功时返回 `{}`。小青通过 OneBot action API 发送回复，并等待送达确认。
- 自定义请求显式发送 `X-XiaoQing-Response-Mode: actions` 时，返回 `{"actions": [...]}`，由调用者自己执行这些动作。命令矩阵使用这种方式。

| 状态码 | 含义 |
|---|---|
| `200` | 成功 |
| `400` | JSON 或事件结构错误 |
| `401` | 身份验证失败 |
| `413` | 请求体超过 1 MiB |
| `415` | 媒体类型错误 |
| `500` | 处理时抛出异常，或标准请求的回复没有确认送达 |
| `503` | 服务正在关闭，或接收队列已满 |

### `WebSocket /ws`

这个连接可以接收 OneBot v11 事件 JSON，也可以返回 OneBot Action JSON。它与 HTTP Inbound 使用同一套 token 规则。`/ws` 是默认路径，你可以在 `inbound_ws_uri` 中修改。

握手时验证失败会返回 `401`，服务停止接收事件时返回 `503`。收到不合法的 JSON 帧时，Core 会跳过它。JSON 不是对象或事件结构不对时，返回带 `error` 的 JSON。队列已满时，返回 `{"error": "Inbound event queue overloaded"}`。

### `GET /health`

用它检查服务是否在运行。返回值包含服务状态、运行时版本、在线时长、请求数和 WebSocket 连接数。能读取时，还会附上插件、Session 与任务的数量。

### `GET /metrics`

用它查看插件执行的统计。Core 会记录每次命令执行，插件也可以主动记录自己的执行情况。这里没有消息数和队列指标：

- `uptime_seconds`：指标收集器已经运行多少秒。
- `global`：已记录的调用次数、总耗时、平均耗时、最短和最长耗时、慢调用、错误、取消次数和成功率。
- `plugins_count`、`commands_count`：有统计数据的插件数和命令数。
- `top_slow_plugins`：平均耗时最长的 5 个插件。

没有设置指标来源时返回 `501`，读取指标失败时返回 `500`。

开启 HTTP Inbound 后，`/health`、`/metrics` 和 `POST /event` 才能使用。它们与 WebSocket 握手使用同一个 Bearer token。开启 HTTP 或 WebSocket Listener 时，`inbound_token` 不能为空。

---

## 出站动作

群聊和私聊目标均使用当前通道。

```python
from core.sdk.plugin_base import build_action, segments

channel = context.current_channel_id
group = build_action(segments("Hi"), None, 123456789, channel)
private = build_action(segments("Hi"), 123456789, None, channel)
```

## 下一步

- 按步骤编写插件：[插件开发指南](03-plugin-development.md)
- 查看配置字段和范围：[配置详解](06-configuration.md)
- 了解权限、后台任务和并发：[高级主题](07-advanced.md)
