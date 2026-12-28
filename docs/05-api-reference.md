# 05 - API 参考

中文 | [English](en/05-api-reference.md)

本篇是 `core` 公开类和函数签名的唯一出处，面向写插件的人。通道把入站消息转为 `CanonicalEvent`，应用按原通道交回 `CanonicalAction`，这两种结构和 `Sender`、`CanonicalSegment` 都由 `core.sdk.types` 定义。`DeliveryTarget`、`PluginPrincipal` 和 `OwnerMigration` 在 `core.sdk.interfaces` 中。插件通过 `core.sdk.message` 的 `PluginRequest` 接收请求，使用 `core.sdk.plugin_base` 构造消息或发送敏感私聊。账号、范围和回复目标的约定见[系统架构](02-architecture.md#账号范围与回复目标)，写插件的步骤见[插件开发指南](03-plugin-development.md)。

写插件时，你可以在这里查一个接口能做什么、要传什么、返回什么，以及失败时会怎样。`text` 代码块是签名，`python` 代码块是用法示例。没有写函数定义的示例要放进插件的异步函数里，其中的 `context` 由 Core 传入。

> [!TIP]
> 第一次写插件时，先照[插件开发指南](03-plugin-development.md)的示例跑通一条命令，再回来查接口。

`core` 导出 `VERSION` 和 `get_runtime_version()`，后者在源码目录读取 `pyproject.toml` 的版本，在安装环境读取发行元数据。插件从具体子模块导入接口，例如 `from core.sdk.args import parse`、`from core.sdk.plugin_base import text`。

---

## 基础类型

小青收发的消息由消息段组成。一段文字是一个消息段，一张图片也是一个消息段。`Segments` 是消息段列表，可以从 `core.sdk.plugin_base` 导入：

```python
Segments = list[dict[str, Any]]
```

每个消息段都用 `type` 说明类型，用 `data` 存放内容。一段文字写成这样：

```python
{
    "type": "text",
    "data": {"text": "你好"},
}
```

`PeerId` 是 `int | str`，表示通道内的用户或群编号，从 `core.sdk.address` 导入。下文的 `PeerId` 都指它。

`core.sdk.types` 定义通道和 Core 之间交换的四个模型：

| 类型 | 字段 |
|---|---|
| `CanonicalSegment` | `type: str`（非空）、`data: dict[str, Any] = {}` |
| `Sender` | `user_id: PeerId`、`name: str = ""`、`role: "member" \| "admin" \| "owner" \| "unknown" = "unknown"` |
| `CanonicalEvent` | `channel_id: str`、`platform: str`、`event_type: str = "message"`、`chat_type: "private" \| "group"`、`user_id: PeerId`、`group_id: PeerId \| None = None`、`self_id: PeerId \| None = None`、`message_id: PeerId \| None = None`、`timestamp: float \| None = None`、`sender: Sender \| None = None`、`segments: list[CanonicalSegment] = []`（最多 4096 段）、`raw_text: str = ""`、`direct_replies: bool = False`。私聊没有 `group_id`，群聊必须有，两者不一致时校验失败 |
| `CanonicalAction` | `channel_id: str`（默认是当前通道）、`kind: "send_message" \| "upload_file" \| "recall_message"`、`target: DeliveryTarget \| None = None`、`segments: list[CanonicalSegment] = []`、`file_path: str = ""`、`file_name: str = ""`、`message_id: PeerId \| None = None`、`sensitive: bool = False`、`source_plugin: str = ""`。`send_message` 和 `upload_file` 必须有 `target`，且 `target.channel_id` 与 `channel_id` 相同 |

`CanonicalAction` 还带三个只在进程内使用、不参与序列化的字段：`receipt`（见[发送回执](#发送回执coresdkdelivery)）、`result_message_id` 和 `bypass_sink`。传输层用 `action.record_message_id(value)` 记下实际发出的消息 ID，并同步给回执。`CanonicalEvent.plugin_event()` 生成插件读到的 `request.event`，字段见[标准事件字段](#标准事件字段)。

---

## 通道地址（`core.sdk.address`）

通道名、账号、会话范围和主账号都由这个模块编码和解码。账号写作 `channel_id:peer_id`，例如 `qq:123456789`。会话范围键形如 `u-2-qq-gezdg`（私聊）和 `g-2-qq-gq2tm`（群）：`u` 表示私聊，`g` 表示群，后面依次是通道名长度、通道名和原始编号的小写 Base32 编码。绑定后的主账号和副账号规则见[系统架构](02-architecture.md)。

| 接口 | 说明 |
|---|---|
| `channel_name(value=None) -> str` | 校验通道名并返回它。通道名由小写字母、数字、`_` 和 `-` 组成，以字母或数字开头，最长 32 个字符。不传时取当前通道，不合格时抛出 `ValueError` |
| `channel_context(channel_id)` | 上下文管理器。块内的当前通道是 `channel_id` |
| `peer_text(value) -> str` | 把用户或群编号转成字符串。不是 `int` 或 `str` 时抛出 `TypeError`；空串、超过 105 个 UTF-8 字节或含控制字符时抛出 `ValueError` |
| `format_scope(channel_id, kind, target_id) -> str` | 生成会话范围键，`kind` 是 `"private"` 或 `"group"` |
| `parse_scope(scope) -> ParsedScope` | 拆回 `ParsedScope(channel_id, kind, target_id)`。写法不对时抛出 `ValueError` |
| `is_private_scope(scope) -> bool`、`is_group_scope(scope) -> bool` | 判断范围键的类型。写法不对时返回 `False` |
| `format_owner_id(channel_id, user_id) -> str` | 生成账号 `channel_id:peer_id` |
| `parse_owner_id(owner) -> tuple[str, str]` | 拆出通道名和编号。没有通道名时抛出 `ValueError` |
| `owner_scope(owner_id) -> str` | 账号对应的私聊范围键 |
| `scoped_owner(channel, person) -> str` | 这个账号现在归属的主账号。在 Core 调用插件的任一入口里按当前绑定换算，包括命令、消息钩子、会话、服务、定时任务及其确认和结算、`forget()`、`init`、`shutdown` 和 `WebVisitor.run()`，从这些入口发起的 `run_sync()` 也一样；入口之外原样返回 `channel:person` |
| `current_scope(scope) -> str` | 私聊范围换成这个人现在的主账号的范围，群范围不变 |
| `owner_context(resolve)` | Core 设置主账号换算函数时使用，插件不调用 |

保存个人数据时，按 `principal.scope` 取范围，不需要自己换算。只有手里是文件里保存的范围键或账号时，才用 `current_scope()` 或 `scoped_owner()` 得到现在的主账号。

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

`file_uri_to_path()` 做相反的转换，把消息段里的 `file://` URI 还原成本地路径：

```text
file_uri_to_path(value: str) -> Path | None
```

它接受 `file:///C:/x`、`file://C:/x`、`file://localhost/x` 和 UNC。其他类型的 URI 返回 `None`。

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

有 `group_id` 时生成群聊目标，单独提供 `user_id` 时生成私聊目标。`channel_id` 不传时用当前通道；要发到别的通道，就显式传入通道名。消息段为空，或 `group_id` 与 `user_id` 都是 `None` 时，函数返回 `None`。

```python
from core.sdk.plugin_base import build_action, segments

# 按当前群或私聊构造发送 Action；无有效目标时返回 None
action = build_action(segments("处理完成"), context.current_user_id, context.current_group_id)
if action is not None:
    delivered = await context.send_action(action)
```

`build_file_upload()` 生成上传文件的 Action：

```text
build_file_upload(
    path: str,
    name: str,
    user_id: PeerId,
    group_id: PeerId | None = None,
    channel_id: str | None = None,
) -> CanonicalAction
```

传了 `group_id` 时文件上传到这个群，否则上传给 `user_id` 的私聊。`path` 是本地文件路径，`name` 是对方看到的文件名。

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
    strip: bool = True,
    truncate: bool = True,
) -> str
```

- 函数接受字符串和有限数字。布尔值、容器、NaN、无穷和其他类型会换成 `default`。整理后为空的文字也会换成 `default`。
- 删除 ANSI 终端控制序列。其他控制字符换成空格，制表符和换行保留。
- 文字超过任一上限时，函数会截断并加上 `suffix`。后缀也算在上限内。
- 不传 `max_bytes` 时，字节上限是 `max_chars * 4`，足够放下这些字符的 UTF-8 编码。只有需要更小的字节上限时才传它。
- `truncate=False` 时，过长的值会换成 `default`。`default` 自己也超限时，函数仍会截断它。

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

`redact()` 把记录里出现的凭据换成 `REDACTED`（`"〔已隐去〕"`）：

```text
redact(value: Any, secrets: Collection[str]) -> Any
```

`value` 可以是字符串，也可以是嵌套着字符串的列表、元组和字典。函数返回替换后的新值，字典的键不动，其他类型原样返回。`secrets` 里一个值包含另一个时先换长的，不会只换掉里面那一段。agent、聊天记录和统一记忆用它隐去[带凭据的参数](03-plugin-development.md#带凭据的参数)，它们只收不少于 `MIN_REDACT_CHARS`（6）个字符的值：更短的值换掉会把记录里的普通文字一起换掉。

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
    stdin: bytes | None = None,
) -> ProcessResult
```

`argv` 是程序名和参数的列表，函数不会另外启动 Shell 来解释它。Windows 上的 `.cmd` 和 `.bat` 例外，系统总会交给 `cmd.exe` 执行，它会重新解析参数里的 `&`、`%` 等字符，所以路径和用户输入不要放进这类命令的参数。`timeout` 的单位是秒。`max_capture_bytes` 是 stdout 与 stderr 合起来最多保留的字节数。`stdin` 是交给命令的全部标准输入，写入和读取输出同时进行，写完就关闭，写入的时间也算在 `timeout` 里；不给时命令读到空输入。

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

函数用 Windows Job 对象或 POSIX 进程组管理整棵进程树。超时、输出超限或调用方取消时，整棵树都会结束。命令自己退出后留下的后台子进程也会被停掉，不能借收尾多运行一段时间。命令为空，或 `timeout` 不是有限正数时，函数抛出 `ValueError`；找不到程序时抛出 `FileNotFoundError`。

要让一条命令一直跑着，边跑边读它的输出，例如本地服务，用 `start_process()`。它启动命令后立即返回，超时、输出上限和回收都由你负责：

```text
await start_process(
    argv: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    merge_stderr: bool = False,
    stdin: bytes | None = None,
) -> ProcessTree
```

`merge_stderr` 为真时，stderr 并进 stdout 的管道。`stdin` 在后台写入，写完就关闭，函数不等命令读完就返回。下面的 `save_output` 和 `use_service` 是插件自己的函数：

```python
from core.shared.process_tree import start_process

# 启动本地服务，一边跑一边把输出读走，用完回收整棵进程树
tree   = await start_process(argv, cwd=workdir, merge_stderr=True)
reader = asyncio.create_task(save_output(tree.process.stdout))
try:
    await use_service()
finally:
    await tree.terminate()
    await reader
```

| `ProcessTree` 的成员 | 说明 |
|---|---|
| `process` | asyncio 的 `Process`，从它的 `stdout`、`stderr` 读输出，看 `pid` 和 `returncode` |
| `await wait_exit()` | 等命令自己退出。命令留下的子进程还占着输出管道时，它也会返回 |
| `kill()` | 立即杀掉整棵进程树，不等它退出 |
| `await terminate()` | 杀掉整棵进程树并等命令退出，可以重复调用。等的时候要有代码接着读输出管道，读到头才算退出 |

命令自己退出后，它留下的子孙进程照常运行，所以用完一定要调用 `terminate()`。找不到程序时，POSIX 上抛出 `FileNotFoundError`；Windows 上照常返回，进程以退出码 `core.shared.windows_job.COMMAND_NOT_FOUND` 结束。读到的字节用 `core.shared.process_tree.smart_decode()` 转成文字：先按 UTF-8，Windows 上不成时再按 GBK。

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

它返回同步函数的结果，也会原样抛出同步函数的异常。同步线程池和排队预算由所有插件共用，大小见[插件执行配置](06-configuration.md#插件执行配置)。队列已满时抛出 `PluginExecutionOverloaded`，插件正在关闭或这次调用已经返回时抛出 `PluginExecutionClosed`，两者都定义在 `core.sdk.execution`。

```python
from core.sdk.plugin_base import run_sync

# 把阻塞的文件读取放到 Core 管理的线程池，避免卡住事件循环
report = await run_sync((context.data_dir / "report.txt").read_text, encoding="utf-8")
```

> [!WARNING]
> Python 不能安全地停止正在运行的线程。调用超时或被取消后，线程里的函数仍会继续运行，并一直占着这次调用的一个名额。名额用完后（`parallel` 插件按 `parallel_limit`，`sequential` 插件只有一个），Core 会拒绝这个插件的新请求。请给同步函数里的网络请求或其他长操作设置时限。

`gather_bounded()` 等待一组异步任务，并限制同时运行几个：

```text
await gather_bounded(awaitables, *, limit: int)
```

结果按输入顺序返回，与谁先完成无关。`limit` 小于 1 时抛出 `ValueError`。任一任务失败或调用方被取消时，函数会取消并等待同批已经开始的任务，关闭还没开始的协程，再抛出那个异常。使用示例见[并发与背压](07-advanced.md#并发与背压)。

`offer_material()` 把小青可以主动提起的一件事交给 `xiaoqing_companion`，记进对应的素材账本：

```text
await offer_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

先在插件的 `uses_services` 里声明 `companion.offer`。函数会返回账本的回答：

- 账本收下时，返回 `{"accepted": True, "id": 编号}`。
- 账本关闭、内容重复、已过期或达到上限时，返回 `{"accepted": False, "reason": ...}`。这些是正常结果，不记日志。
- 载荷写错时，账本返回 `{"error": 说明}`，函数记一条警告。
- 没有声明服务、账本插件不在、超时（5 秒）或调用出错时，函数返回 `None`。你的插件可以照常继续。

示例见[递素材给主动开口](03-plugin-development.md#递素材给主动开口)，载荷字段见 [XiaoQing Companion 的递素材](../plugins/xiaoqing_companion/README.md#递素材companionoffer)。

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
load_json(path: Path, default: T) -> T
write_json(path: Path, value: Any) -> None
```

| 函数 | 作用 |
|---|---|
| `atomic_write_bytes()` | 先写同目录的临时文件，执行 `fsync`，再一次性替换目标文件。POSIX 上目标文件的权限是 0600 |
| `atomic_write_text()` | 把文字编码成 UTF-8，再用同样的方法保存 |
| `load_json()` | 读取 JSON。文件不存在时返回 `default`，内容不是合法 JSON 时抛出 `json.JSONDecodeError`（`ValueError` 的子类） |
| `write_json()` | 用 `atomic_write_text()` 保存 JSON：`ensure_ascii=False`、缩进 2 个空格，值里有 NaN 或无穷时抛出 `ValueError` |

这四个函数从 `core.sdk.plugin_base` 导入。`core.shared.atomic_store` 还提供下面几项：

| 接口 | 作用 |
|---|---|
| `keyed_path_lock(path)` | 上下文管理器，按规范化后的路径加线程锁，最后一个使用者退出后回收锁。同一进程里读写同一个文件的代码共用它，`load_json()` 和 `write_json()` 已经在内部使用 |
| `protect_directory(directory)` | 创建目录并收紧权限：POSIX 为 0700，Windows 去掉继承、只给当前用户完全控制。保存凭据时先用它收紧所在目录，再用 `write_json()` 写入 |
| `FileCacheLimits(max_entries, max_bytes, ttl_seconds)`、`BoundedFileCache(directory, limits)` | 有界磁盘缓存，见[高级主题的磁盘缓存](07-advanced.md#磁盘缓存) |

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
| `current_channel_id` | `str` | 当前通道的实例名。系统主体和生命周期主体为空串 |
| `current_user_id` | `PeerId \| None` | 当前用户。生命周期和定时任务里为 `None` |
| `current_group_id` | `PeerId \| None` | 当前群。私聊和没有群的调用为 `None` |
| `request_id` | `str \| None` | 这次请求的追踪 ID，用来对应日志和回复 |
| `principal` | `PluginPrincipal` | Core 签发的当前调用身份 |
| `command_invocation` | `CommandInvocation \| None` | Core 解析出的命令路径和剩余参数 |
| `request_texts` | `tuple[str, ...]` | 命令执行器替用户调用命令时，用户本人的原话，按先后排列。用户直接发命令时为空 |
| `caller` | `str` | 经服务调用时，发起调用的插件名。其他回调里是空串 |
| `state` | `dict[str, Any]` | 这个插件各次调用共用的内存字典，每个插件各有一份。插件卸载或进程重启后清空 |
| `config`、`secrets` | `Mapping[str, Any]` | 只读视图，只含当前插件的配置或密钥。`config` 另带 `bot_name`、`persona_file`、`command_prefixes`、`timezone` 和 `require_bot_name_in_group` 这几项公开的全局设置 |

### 共享服务属性

这些属性让你的插件使用 Core 提供的网络、发送、指标和其他功能：

| 属性 | 类型 | 说明 |
|---|---|---|
| `http_session` | `aiohttp.ClientSession \| None` | 所有插件共用的 HTTP Session |
| `send_action` | `Callable[[CanonicalAction], Awaitable[bool \| None]]` | 主动发送标准动作，并返回发送结果 |
| `get_command_catalog` | `() -> tuple[CommandCatalogNode, ...]` | 当前已发布的全部命令目录，见[命令目录类型](#命令目录类型) |
| `list_plugins` | `() -> list[str]` | 已加载插件的名字 |
| `session_manager` | `SessionManager` | Core 管理的会话存储。插件通过上下文的会话方法操作当前会话 |
| `metrics` | `MetricsCollector` | 运行指标。`await context.metrics.record_plugin_execution(plugin_name, command_name, duration, is_error=False)` 记一次执行，`context.metrics.summary_snapshot()` 读取汇总 |
| `capabilities` | `PluginCapabilities` | Core 按 Manifest 和当前身份交给插件使用的功能 |

共享 HTTP Session 由应用创建和关闭。你在处理请求时直接使用它，不要自己关闭。

`send_action()` 主动发送一条标准动作：

```text
await context.send_action(action: CanonicalAction) -> bool | None
```

传入的不是 `CanonicalAction`，或用户主体发往别的通道时，函数直接返回 `False`。文字太长时，Core 会把一条消息拆成几条 Action。返回值反映全部几条的结果：

| 返回值 | 含义 |
|---|---|
| `True` | 全部 Action 都已确认交给投递边界 |
| `False` | 没有发出去：单条 Action 被拒绝，或拆分后的第一条就被拒绝 |
| `None` | 至少有一条的结果未知，或拆分后第一条之后有失败。对方可能已经收到一部分 |

> [!WARNING]
> 返回 `None` 时不要自动重发，否则对方可能收到重复消息。把业务状态标成待确认。

Core 处理一条消息期间，会先收集插件发出的 Action。这时 `True` 只表示 Core 已经收下 Action，还没有确认送达。要等消息真正发出后再更新业务数据，请使用下面的[发送回执](#发送回执coresdkdelivery)。

定时任务主动发送时，Core 还会检查任务的投递模式。`broadcast` 和 `targeted` 可以向任务的目标群发消息，`targeted` 还可以向用户发私聊，私聊收件人按执行时的主账号确定。`reply` 和 `silent` 都不能主动发送。目标不符合规则，或 Action 不是发送群聊、私聊消息时，返回 `False`，并记下 `schedule.action_rejected`。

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

Core 不会把带标记的 Action 交给 `core.observe_outgoing_action` 观察者，因此聊天插件不会把它记进上下文。Generic 通道的动作 JSON 会带上 `sensitive` 字段，由 Bridge 决定怎样处理。Pendo 用这种方式发送 Web 登录码与 Widget Token。

### 配置方法

这些方法让你读取当前插件的配置、时间和投递目标：

```text
context.get_config(path: str) -> Any
context.get_secret(path: str) -> Any
context.get_settings_snapshot() -> PluginSettingsSnapshot
context.now() -> datetime
context.timezone() -> ZoneInfo
context.callback_deadline() -> float | None
context.default_groups() -> list[PeerId]
context.set_secret(path: str, value: Any) -> None
context.delete_secret(path: str) -> bool
```

| 方法 | 能做什么 |
|---|---|
| `get_config()` | 读取当前插件的一项公开配置 |
| `get_secret()` | 读取当前插件的一项敏感配置 |
| `get_settings_snapshot()` | 一次取得同一 revision 的公开配置和敏感配置，返回值只读 |
| `now()` | 按配置的时区返回当前时间 |
| `timezone()` | 返回配置的时区，没配 `timezone` 时是 `Asia/Shanghai` |
| `callback_deadline()` | 返回这次调用的截止时刻 |
| `default_groups()` | 返回默认群或当前定时任务的目标群 |
| `set_secret()` | 在当前插件自己的密钥里写入一项，保存到 `secrets.json` 的 `plugins.<插件名>` 下。路径中间的层不存在时会创建 |
| `delete_secret()` | 删除当前插件的一项密钥，删到时返回 `True`，没有这一项时返回 `False` |

`get_config()` 和 `get_secret()` 都用 `provider.model` 这样的点路径读取，路径从当前插件自己的配置开始，返回的是一份副本。没有这一项时返回 `None`。`get_secret()`、`set_secret()` 和 `delete_secret()` 的每段路径只能包含 ASCII 字母、数字、下划线和连字符，写错时抛出 `ValueError`。`set_secret()` 和 `delete_secret()` 在 `PluginContext` 上，不在 `PluginContextProtocol` 里。

```python
# 按点分路径读取当前插件的公开配置与凭据
model   = context.get_config("provider.model")
api_key = context.get_secret("provider.api_key")
```

`default_groups()` 在 `broadcast` 和 `targeted` 定时任务中返回当前任务的目标群，在 `reply` 和 `silent` 中返回空列表。在命令中，它返回当前通道的 `default_group_ids`。生命周期调用（`init`、`shutdown`、`forget`、`owner_data`）没有当前通道，返回空列表。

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

两个状态字段的值是 `valid`、`missing`、`invalid` 或 `unavailable`。Context 给你的快照只有公开的共用字段、当前插件的配置，以及 `ai` 里当前插件解析自己的 route 用得到的部分：`ai.models`，和 `ai.routes` 里全局的、属于当前插件的条目。`ai.providers` 和其他插件专属的 route 不在其中。查询其他插件时，两个方法都返回空映射。

### `PluginPrincipal`

`PluginPrincipal` 说明是谁触发了这次调用，以及调用发生在哪里：

| 属性 | 类型 | 说明 |
|---|---|---|
| `kind` | `Literal["user", "scheduled_system", "lifecycle"]` | 来源：用户（`user`）、插件的定时任务（`scheduled_system`）或生命周期（`lifecycle`）。下文分别称为用户主体、系统主体和生命周期主体 |
| `channel_id` | `str` | 用户主体所属的通道实例名。系统主体和生命周期主体为空串 |
| `person_id` | `str` | 用户主体的主账号地址 `channel_id:peer_id`，签发时按当时的绑定确定。其他主体为空串 |
| `scope` | `str` | 主账号的范围键。私聊时是主账号的私聊范围，群聊时是这个群的范围。个人资料和群资料都用它做键。其他主体为空串 |
| `conversation_scope` | `str` | 这条消息实际所在的会话的范围键，用消息来自的通道、私聊对象或群生成，不换成主账号。其他主体为空串 |
| `user_id` | `PeerId \| None` | 用户主体的用户标识 |
| `group_id` | `PeerId \| None` | 用户主体所在群 |
| `is_bot_admin` | `bool` | 签发时这个人是不是 Bot 管理员 |
| `is_private` | `bool` | 用户主体是否来自私聊 |
| `group_role` | `Literal["owner", "admin", "member", "unknown"]` | 这个人在当前群里的身份 |
| `delivery_targets` | `tuple[DeliveryTarget, ...]` | Core 校验过的主动投递目标。用户主体是这条消息所在的会话，插件的定时任务是解析出的目标群 |
| `schedule_delivery` | `ScheduleDeliveryMode \| None` | 插件定时任务的投递模式 |
| `unattended` | `bool` | Core 在没有入站消息时替这个人签发的用户主体，这一项为真，称为无人值守主体。用户自己的定时任务到点时，签发的是他在排这条任务的会话里的身份：私聊里排的是私聊身份，群里排的是他在那个群里的身份，`group_role` 是 `unknown`。他是不是 Bot 管理员，按签发时的配置判断 |

`DeliveryTarget(kind, target_id, channel_id)` 标识原始收件人。`kind` 取 `private` 或 `group`，`target_id` 使用通道内的标识，`channel_id` 不传时取当前通道。后台投递时显式传入保存的通道名。它有三个只读属性：`scope` 是这个会话的范围键，`user_id` 在私聊时是收件人，`group_id` 在群聊时是群，另一个为 `None`。持久化地址使用 `format_scope`，当前个人或群资料使用 `principal.scope`。

`principal.is_system` 表示这是系统主体。`principal.can_manage_group(group_id)` 检查用户是不是指定群的群主或管理员。它只对用户当前所在的群有效，私聊里和不是当前群时返回 `False`，不会因为用户是 Bot 管理员就返回 `True`。

### 静音方法

这些方法让小青在指定群里暂停普通闲聊和 URL 自动解析，命令和活动会话仍会处理：

```text
context.mute_group(group_id: PeerId, duration_minutes: float) -> None
context.unmute_group(group_id: PeerId) -> bool
context.get_mute_remaining(group_id: PeerId) -> float
```

群静音按通道隔离。`mute_group()` 校验群标识，时长须为有限正数，单位为分钟。`unmute_group()` 返回本次是否解除了静音，`get_mute_remaining()` 返回剩余分钟数，未静音时返回零。

### 应用操作

插件通过 `context.get_command_catalog()` 取得命令目录，通过 `context.list_plugins()` 取得已加载插件的名称。Bot Core 插件提供 `/help`、`/plugins`、`/reload`、`/metrics`、静音命令、`/set_secret`、`/get_secret`、`/link` 和 `/unlink`，权限和场景见 [Bot Core 的 README](../plugins/bot_core/README.md)。`/reload` 只提示重启进程。

完整列表见[插件使用手册的命令入口速查](09-plugins.md#命令入口速查)。

---

## Capability

`context.capabilities` 提供当前主体可用的核心能力。跨插件的服务都在只读服务表 `context.capabilities.services` 里。例如 `smalltalk` 可以请求语音合成。

```python
voice = context.capabilities.services.get("voice.synthesize_text")
if voice is None:
    return segments("现在不能合成语音")
audio = await voice({"text": "早上好"})
```

服务表只含插件声明过、当前主体可以调用、并且提供方此刻已经加载的服务，每次取用时按当时的状态判断：提供方没有安装、加载失败或已经卸载时，`get()` 返回 `None`。按人读取的摘要使用 `context.capabilities.person_services`，它同样只含提供方已经加载的项。`memory`、`companion` 和 `life_context` 方法组在有插件提供这些服务时签发，提供方此刻是否加载要查服务表。可选的核心能力在未授权时取值为 `None`。

取到的入口每次调用时再核对一次：提供方在这之后卸载了，调用抛出 `RuntimeError`；权限被收回了，调用抛出 `PermissionError`。下面没有写明失败时返回 `None` 或错误信息的，你都要处理异常。

### 基础状态与 AI

每次由应用创建的 Context 都有这三项：

| 属性 | 用途 |
|---|---|
| `is_bot_admin` | 当前用户主体是不是 Bot 管理员，类型是布尔值。它只用于判断能否操作某个对象，例如停止别人的任务。命令权限由 Manifest 声明、Core 判断 |
| `is_system` | 当前调用是不是由系统主体发起，类型是布尔值 |
| `ai` | `core.sdk.capabilities.AIService`，使用当前插件的统一 AI route。能否调用成功，由 route、provider、model 和凭据的配置决定 |

### Core 提供的能力

先在 Manifest 的 `capabilities` 中声明能力。属性名通常就是声明的名称，只有 `scope_forget` 对应 `forget_scope`。每项能力还限定了可以申请它的插件，见[声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。

表中的“跟随某条命令”表示：当前用户能在当前场景使用那条命令时，Core 才提供这项能力。每次调用前，Core 还会按最新配置复核。权限被收回后，调用会抛出 `PermissionError`。

| 属性 | 由谁使用 | 能做什么 | 什么时候提供 |
|---|---|---|---|
| `secret_admin` | Bot Core | 用 `get(path)` 和 `set(path, value)` 管理全局敏感配置，`set` 只更新已有的键 | 跟随 `/set_secret` |
| `identity_link` | Bot Core | `await identity_link(command, args)` 执行 `/link` 和 `/unlink`，返回 `(回复文字, 需要私密投递的认领码)` | 私聊里的用户主体，不含无人值守主体 |
| `channel_media` | XiaoQing Chat | `await get_message(message_id)`、`await get_image(*, file_id=None, file=None)` 读取媒体，`builtin_stickers`、`sticker_catalog`、`proxy_media_hosts` 描述通道能力 | 需在清单声明，且当前通道支持媒体查询 |
| `channel_actions` | XiaoQing Chat | `await channel_actions(action, params=None)` 请求通道原始动作并读取响应，结果未知时返回 `None` | 当前通道支持管理操作，且用户能用 `/channel`。Core 在签发和每次调用时检查 |
| `inbound_backlog` | XiaoQing Chat | 查询同一个人后面还排着哪些消息，见下文 | 用户主体 |
| `command_runner` | XiaoQing Agent | 以发起人身份执行已发布的命令，见下文 | 用户主体 |
| `local_tools` | XiaoQing Agent | 在本机执行代码或读写文件前，用 `local_tools()` 确认授权 | 跟随 `/shell` |
| `user_schedules` | XiaoQing Agent | 管理当前用户自己的定时任务，见下文 | 用户主体，私聊和群里都有，包括无人值守主体 |
| `scope_forget` | XiaoQing Chat 的 `/xc reset` | 忘掉当前会话范围的数据，见下文 | 私聊跟随 `/xc reset`，群聊跟随 `/xc reset confirm` |
| `web` | Pendo、XiaoQing Companion | 签发登录码、取得网页地址，见下文 | 清单的 `web` 写了 `path`，且网页服务开着 |

#### `inbound_backlog`

`context.capabilities.inbound_backlog()` 返回当前发送者在本会话里已经到达、还没开始处理的消息，按到达顺序排列，类型是元组。每条可能包含 `message_id`、`message`、`raw_message` 和 `time`。你看不到其他人和其他会话的消息，超过 60 秒的登记不再返回。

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
- `request_texts` 是发起人本人的原话，命令从 `context.request_texts` 读取。每条最多保留 4000 个字符，总共只留最近 16 条。

调用方插件自己的命令不会被执行。命令文字不能为空，最多 4000 个字符。`operation_id` 有值时，长度是 1 到 64 个字符，只能使用 ASCII 字母、数字、`.`、`_` 和 `-`。不合要求时，抛出 `ValueError`。命令返回 `DeliverySegments` 时，`command_runner()` 原样交回，调用方随实际发送结算回执。命令停在等待回复的交互步骤时，Core 结束这个会话，在结果后面追加一句说明，并把结果标为 `incomplete`，回执照样保留。

命令处理器收到的 `request.event` 里，`core.sdk.interfaces.COMMAND_RUNNER_EVENT_KEY`（`"_command_runner"`）有值，说明这条命令由 `command_runner` 代为执行。`command_request_texts(event)` 取出发起人的原话，不是代为执行的事件一律返回空元组，和 `context.request_texts` 一致。

#### `user_schedules`

| 方法 | 作用 |
|---|---|
| `await create(trigger, task, data)` | 在当前会话里创建定时任务，返回新建的这一条。条数、间隔或格式不符合规定时，抛出带说明的 `ValueError` |
| `await entries()` | 列出当前用户在这个会话里看得到的任务，按下次运行的先后排列。私聊里是他的全部任务，群里是他在这个群创建的 |
| `await cancel(id)` | 删除 `entries()` 里的一条任务。没有这一条时返回 `False` |

Core 根据当前用户的主账号确定任务属于谁，根据主体所在的会话确定任务是在哪里创建的，插件都不能改。每条任务的 `group` 记着创建它的群：私聊里创建的是 `None`，群里创建的是 `{"channel_id", "group_id", "user_id"}`。时间格式、上限和到点后的处理见[用户的定时任务](03-plugin-development.md#用户的定时任务)。

#### `scope_forget`

`await context.capabilities.scope_forget()` 让 Core 忘掉当前用户所在会话的范围，返回 `ForgetOutcome`：

- `failed`：已经加载、但这次没清成的插件名。Core 会定时重试。
- `unloaded`：现在没加载、数据目录里有内容的插件名。它们下次加载时再清理。没有存过数据的插件不在这里。

权限与 `/xc reset` 相同，群里使用 `/xc reset confirm` 的权限。Core 在提供能力时和每次调用前都会检查。清理规则见 [`forget()`](03-plugin-development.md#forgetscope-context)。

#### `web`

| 成员 | 说明 |
|---|---|
| `url` | 这个插件的网页地址，以 `/` 或插件的位置结尾 |
| `running` | 登录站点有没有成功监听 |
| `await issue_login_code()` | 给当前用户签发一次性登录码，用户主体失效后抛出 `PermissionError`。登录码只能私聊发给本人 |
| `resolve_owner(account)` | 账号现在绑定到的主账号 |
| `cookie` | 站点自己写 Cookie 时用的属性：`httponly`、`secure`、`samesite` |

这就是 `core.sdk.web.WebAccess`，网页一侧的接口见[网页接口](#网页接口coresdkweb)，网页代码怎样取得登录的人见[插件网页](07-advanced.md#插件网页)。

### 其他插件提供的能力

在 `uses_services` 声明依赖。下表列出服务键和参数。一般用 `await context.capabilities.services[name](payload)` 调用。`memory`、`companion` 和 `life_context` 同时提供方法组。

| 服务或方法组 | 使用方 | 输入和用途 | 条件 |
|---|---|---|---|
| `codex.enqueue_arxiv_summary` | arXiv Filter | `{"date": date, "links": links}` 提交论文摘要 | 系统任务或有 `/codex` 权限的用户 |
| `voice.synthesize_text` | Smalltalk | `{"text": text}`，返回语音段或 `None` | 不限身份 |
| `chat.reply` | Smalltalk | `{"text": text}`，返回回复消息段 | 不限身份 |
| `agent.handle_turn`、`agent.report_delivery`、`agent.schedules` | Chat | 接管对话、回报投递、查询任务 | 用户主体 |
| `codex.agent_task` | Agent | `prompt`、必填的 `timeout_seconds`（(0, 86400] 秒）和可选的 `cwd` | `/codex` 权限 |
| `codex.travel_postcards` | Life | `prompt` 和 `references`，返回旅行图和文字 | 系统主体 |
| `qingssh.agent_command` | Agent | `{"op": "list"}` 或 `op="run"` 加 `server`、`command` 和必填的 `timeout_seconds`（(0, 86400] 秒） | `/ssh` 权限 |
| `chat.history` | XiaoQing Agent 使用 XiaoQing Chat | 读取当前会话的聊天记录，见下文 | 用户主体 |
| `chat.finish_text`、`chat.redact` | XiaoQing Agent 使用 XiaoQing Chat | 给 agent 自己发出的话收尾，隐去当前会话聊天记录里的凭据，见下文 | 用户主体 |
| `agent.overview`、`agent.decide_approval`、`agent.cancel_schedule` | Companion | 个人任务、审批与取消，见下文 | 本人当面的私聊 |
| `arxiv.feedback`、`chat.rhythm` | XiaoQing Companion 使用 arXiv Filter 与 XiaoQing Chat | 给 `/companion status` 取两段当前范围的摘要，见下文 | 用户主体 |
| `person_services` | Companion | 私聊范围内的 `arxiv.feedback` 和 `agent.summary` | 私聊范围 |
| `pendo.day_summary` | XiaoQing Companion 使用 Pendo | 查询私聊对象今天的安排，见下文 | 不限身份，包括系统主体 |
| `pendo.current_items` | XiaoQing Memory 使用 Pendo | 读取发起人自己近期的日程和待办，见下文 | 私聊里的用户主体，包括无人值守主体 |
| `pendo.secretary_capture` | WeChat Secretary 使用 Pendo | 查机主的忙闲，记待办和日程，见下文 | 系统主体 |
| `chat.ledger_switched` | XiaoQing Companion 使用 XiaoQing Chat | 通知聊天账本已开启或关闭，见下文 | 不限身份，包括系统主体 |
| `chat.urgent_offer` | XiaoQing Companion 使用 XiaoQing Chat | 通知聊天有一条急事，见下文 | 不限身份，包括系统主体 |
| `life_context` | XiaoQing Chat 使用 XiaoQing Life | 读取小青自己的网上生活，见下文 | 包括系统主体，不按用户身份限制 |
| `chat.day` | XiaoQing Life 使用 XiaoQing Chat | 读取小青某一天的生活小事和手头的事的进展，见下文 | 不限身份，包括系统主体 |
| `memory` | XiaoQing Chat、Agent、Life 和 Companion 使用 XiaoQing Memory | 读写或查看统一记忆，见下文 | 不限身份，包括系统主体 |
| `companion` | 使用 XiaoQing Companion | 读写小青的主动素材账本，见下文 | 不限身份，包括系统主体 |

#### `agent.handle_turn`

| 方法 | 作用 |
|---|---|
| `context.capabilities.services["agent.handle_turn"](turn)` | 让 agent 判断是否接手。`turn` 的 `phase` 为 `decide` 时只判断，为 `act` 时带着判断结果去执行，不写就一次做完。返回 `None` 时照常聊天 |
| `context.capabilities.services["agent.report_delivery"]({"task_id": task_id, "delivered": delivered})` | 告诉 agent 当轮回复是否发出。`delivered` 使用 `True`、`False` 或 `None` |
| `context.capabilities.services["agent.schedules"]({})` | 列出说话人在当前会话里看得到的定时任务：私聊里是他的全部任务，群里是他在这个群创建的。每项有任务内容 `task`、下次运行的 Unix 秒 `next_run_at` 和重复方式 `repeat`。agent 关闭时返回空列表 |

这三个方法都要 `await`。

#### `chat.history`

`await context.capabilities.services["chat.history"](payload)` 只读取发起人所在的会话。下面的字段都是可选的：

- `query`、`sender`：按文字或发言人筛选。
- `count`：要读取的条数，范围是 1 到 50，默认 20。超出范围时使用默认值。
- `before`：从指定的消息或翻页位置往前找。
- `images_only`：设为 `True` 时，只看带图的消息。

返回值包含会话范围键 `chat`、`messages`、`total`、`matched`、`earlier` 和下一页要传的 `before`。翻页位置失效时，只返回 `chat`、`total`、`matched`（为 0）、空的 `messages` 和说明原因的 `error`。

#### `chat.finish_text` 与 `chat.redact`

这两项服务都只处理发起人所在的会话，会话取自 `context.principal`，调用方不能指定：

- `await context.capabilities.services["chat.finish_text"]({"text": text})` 返回 `{"text": 整理后的文字}`。聊天对照这个会话最近的记录，用聊天回复的收尾函数整理这段话：去掉句尾带出来的多余词、开头误带的“你：”或角色名、首尾引号、落单的【】和多余空白，她最近几条用过波浪号或 emoji 时这一条不带。她写的表情标记和句尾当文字打出来的表情名也去掉，返回值只有文字；整段只剩这些内容时是空串。不超过 80 字的一段还会去掉行尾的单个句号。agent 用它整理自己发回会话的话，也就是后台任务的结果、定时任务的回报和进度。`text` 缺失或为空时抛出 `ValueError`。
- `await context.capabilities.services["chat.redact"]({"values": values})` 把这个会话聊天记录里出现的这些文字换成 `〔已隐去〕` 并保存，等着推给统一记忆的事件和笔记操作里同样的文字也一并换掉。它没有返回值。`values` 是字符串的列表，每项至少 6 个字符（`core.shared.text.MIN_REDACT_CHARS`），写错时抛出 `ValueError`。agent 执行了[带凭据的参数](03-plugin-development.md#带凭据的参数)的命令后调用它。

#### `agent.overview`

`await context.capabilities.services["agent.overview"]({})` 返回这个人私聊中的任务、待批准的事和定时任务。agent 关闭时返回 `None`。返回值有四部分：

- `running`：正在运行的任务。
- `recent`：最近结束的任务。
- `approvals`：等他批准的事，每条都有完整的 `what`。
- `schedules`：排着的定时任务，每条有 `id`、`task`、下次运行的 Unix 秒 `next_run_at`、重复方式 `repeat` 和 `where`。群里排的任务，`where` 写着到点在哪个群办；私聊里排的是空串。

XiaoQing Companion 的网页还使用两个方法：

- `await context.capabilities.services["agent.decide_approval"]({"id": id, "approve": approve})` 批准或拒绝待批准项。批准时，agent 按当初保存的内容执行，不改参数。成功时返回 `{"state", "text"}`。项目不存在、已过期或 agent 不可用时，返回 `{"error": 说明}`。
- `await context.capabilities.services["agent.cancel_schedule"]({"id": id})` 删除这个人自己的定时任务，返回 `{"cancelled": 删没删}`。

服务表只包含已声明并通过授权的键。

提供服务的插件读取载荷时可以用 `core.sdk.capabilities` 的两个函数：`service_text(fields, name) -> str` 取一项必填的非空文字（去掉首尾空白，缺失时抛出 `ValueError`），`service_timeout(fields, maximum) -> float` 取 `timeout_seconds`，必须是 0 到 `maximum` 之间的数（不含 0），否则抛出 `ValueError`。

#### `arxiv.feedback` 与 `chat.rhythm`

- `await context.capabilities.services["arxiv.feedback"]({})` 返回 `{"relevant", "irrelevant"}`，值是两类论文的篇数。
- `await context.capabilities.services["chat.rhythm"]({})` 返回 `{"messages", "hours"}`，值是记录的消息条数，以及通常有人说话的钟点。

拥有数据的插件根据用户主体确定范围，调用方不能指定。

#### `person_services`

- `await context.capabilities.person_services["arxiv.feedback"](scope)` 返回 `{"relevant", "irrelevant"}` 两个论文篇数。
- `await context.capabilities.person_services["agent.summary"](scope)` 返回 `{"schedules", "approvals"}` 两个条数。agent 关闭时返回 `None`。

任何主体都可以调用，但 `scope` 只接受私聊范围（例如 `u-2-qq-gezdg`），写错时抛出 `ValueError`。Core 先为这个人签发此刻的无人值守私聊主体，再调用拥有数据的插件。插件根据主体，只返回他本人的数据。

#### `pendo.day_summary`

`await context.capabilities.services["pendo.day_summary"]({"scope": scope})` 查询 `scope` 指定的私聊对象（例如 `u-2-qq-gezdg`）今天的日程与待办。它返回 `{"date", "event_count", "upcoming", "open_tasks", "overdue_tasks", "busy_now", "next_event_in_minutes"}`。此刻有日程，或下一场会在 30 分钟内开始时，`busy_now` 为真。`next_event_in_minutes` 是离下一场开始的分钟数，今天后面没有日程时为 `None`。`scope` 写错时返回 `{"error": 说明}`。

#### `pendo.current_items`

`await context.capabilities.services["pendo.current_items"]({})` 返回 `{"items": [...]}`，内容是发起人自己近期的日程和待办。发起人不是私聊时返回 `{"error": "private_scope_required"}`，数据库读不了时返回 `{"error": "database_unavailable"}`。

#### `pendo.secretary_capture`

`await context.capabilities.services["pendo.secretary_capture"]({"scope": scope, "action": action, ...})` 读写 `scope` 指定的私聊对象的账本，返回 `{"status", "summary"}`，`summary` 是可以直接给人看的一句话。`title` 是事项名，`start` 和 `end` 按对方的时区写成 `YYYY-MM-DDTHH:MM`：

| `action` | 需要的字段 | 可能的 `status` |
|---|---|---|
| `query` | 可选 `start`、`end`，不写时列出近期安排 | `ok`、`conflict` |
| `todo` | `title`，可选 `start`（计划日期）和 `end`（截止时间） | `created`、`duplicate` |
| `event` | `title`、`start`、`end` | `created`、`duplicate`、`conflict` |

字段缺失或写错时返回 `invalid`。查重、查冲突和写入在同一个事务里完成。

#### `chat.ledger_switched` 与 `chat.urgent_offer`

Companion 改完账本开关后，调用 `await context.capabilities.services["chat.ledger_switched"]({"scope": scope, "on": on})`。`scope` 是私聊或群的范围键（例如 `u-2-qq-gezdg`、`g-2-qq-gq2tm`），`on` 是改完的状态。聊天马上开始或停止记录这个会话的节律。

账本收下一条高优或快到期的素材后，Companion 调用 `await context.capabilities.services["chat.urgent_offer"]({"scope": scope, "offer_id": offer_id})`。聊天会尽快检查是否要主动开口。聊天插件不在时，这两个调用都会抛出异常。

载荷里的 `scope` 是私聊范围时，Core 先把它换成这个人现在的主账号的范围，再交给提供方。

#### `life_context`

`await turn_context(payload)` 返回这一轮聊天能用的内容，`await export_memes(payload)` 返回一页供聊天导入的梗图。没有内容时，两者都返回 `None`。数据只与小青自己有关。没有声明 `life.export_memes` 时，这个方法不存在，访问它抛出 `AttributeError`，和 `memory` 一样。

#### `chat.day`

`await context.capabilities.services["chat.day"]({"day": day})` 返回小青 `day` 这一天的线下生活。`day` 写成 `YYYY-MM-DD`，按她的一天算，也就是[人设卡](#人设卡coresdkpersona)的 `day_key()` 给出的日期。返回值有两项：

- `events`：这一天到此刻为止已经发生的生活小事，每件有钟点 `at`（`HH:MM`）、`text` 和 `detail`。这一天没有安排过小事时是空列表。
- `pursuits`：她手头的事此刻的进展，每件有 `name` 和 `progress`，和 `day` 无关。

XiaoQing Life 每次上网、执行 `/life watch` 和写日记前调用它：`pursuits` 接在提示词的人设后面，`events` 是日记的材料。写日记时，`day` 是要写的那一天，可以是今天，也可以是补写的前一天。数据只与小青自己有关，不按用户身份限制。

#### `memory`

`record`、`recall`、`search` 和 `page` 都接收一个载荷映射，返回映射或 `None`。记忆插件关闭时，四个方法都返回 `None`。插件内部处理出错时，`recall`、`search` 和 `page` 也返回 `None`，`record` 返回 `{"error": "failed"}`，调用方由此知道这次没写成。范围或载荷不合规时，返回带 `error` 的映射。四个方法都要 `await`。

- XiaoQing Chat、Agent 和 Life 可以使用各自声明的读写方法。
- XiaoQing Companion 用 `page` 查看用户主体所在范围的页面。`page` 只用于用户主体。
- `recall` 只读取，不改任何记录。结果里的 `note_ids` 是实际用到的笔记。带着这些内容的话确认发出后，调用方在 `record` 的 `ops` 里用 `{"op": "use", "ids": note_ids}` 给它们记一次使用，没发出去就不记。
- 群聊里为回复取记忆时，可以在 `recall` 的 `others` 里给出这段对话里另外几个人（每项是 `{"user_id", "name"}`），结果的 `blocks["others"]` 是他们在这个群的简短页面。
- `record` 的 `redact` 是一组要隐去的文字，个数不限，每项不少于 6 个字符（`core.shared.text.MIN_REDACT_CHARS`）。这个范围里已经存下的事件（文字和附加字段）、笔记（文字、摘录和附加字段）和页面（简介和各行）里出现的都换成 `〔已隐去〕`，同一次请求里的事件和操作也照样替换，返回值的 `redacted` 是改写的记录数。只有能往这个范围写事件的调用方可以带，格式不对时整次请求被拒绝，返回 `{"error": "bad_redact"}`，什么也不写。

Core 只提供 `uses_services` 中声明的方法。没有声明的方法不存在，访问时抛出 `AttributeError`。载荷的其余字段见 [XiaoQing Memory](../plugins/xiaoqing_memory/README.md)。

#### `companion`

这些方法各接收一个载荷映射，返回一个映射，都要 `await`：

| 方法 | 谁可以用 | 用途 |
|---|---|---|
| `offer`、`retract` | 任何声明了服务的插件 | 交出素材，或撤回自己交出的素材 |
| `material`、`context`、`claim`、`report_outcome`、`enabled_scopes` | XiaoQing Chat | 取得排好序的素材、读取状态快照、在发送前认领、报告结果、列出已开启的账本 |

载荷写错时，账本返回 `{"error": 说明}`。素材的来源是调用方的插件名，由 Core 提供。插件交出素材时，优先使用前面的 `offer_material()`，它还会处理超时和账本不在的情况。`available()` 在账本服务此刻可调用时返回 `True`，`has_companion()` 用的就是它。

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

多数调用只需传 `route` 和 `messages`。固定的采样和超时设置放在 route 中，只有这次任务确实需要不同设置时才传参数。取值顺序是调用参数、主配置里这条 route 写明的值、插件用 `declare_route_defaults()` 声明的默认值、Core 的默认值。可用范围和默认值见[插件 route](06-configuration.md#插件-route)。下面的 `chat` 要换成插件已经配置的 route 名：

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

- `required_modalities` 写明消息用到的输入类型，可用 `text` 和 `image`。route 中任一要使用的模型不支持它，就会抛出 `AIConfigError`。
- `pinned_model` 只使用指定的一个模型，不会换用别的模型。它可以是 route 里写着的模型标识，也可以是 `ai.models` 里登记的简称，末尾可以带 `@<思考档位>`，例如 `gpt-terra@medium`。两种都不是，或者这个模型没有密钥时，抛出 `AIConfigError`。
- `extra_payload` 用来添加其他请求字段。不能用它改模型、消息、`stream`、采样参数、输出上限或工具字段，否则抛出 `AIConfigError`。
- `adapt_messages` 是异步函数，接收消息和当前模型支持的模态，返回要发送的消息。Core 在请求每个模型前调用一次，重试同一模型时不再调用。
- route 没有配置、route 或模型配置无效、数值参数超出范围时，抛出 `AIConfigError`。`messages` 原样发给模型，Core 不检查它的内容。
- 模型请求失败时，抛出 `AIRequestError`，可以从 `category` 查看错误类别，从 `status` 查看 HTTP 状态码（没有时为 `None`）。这次调用超过 route 的总时限时，类别是 `route_timeout`。
- 共享 HTTP Session 不可用时，抛出 `RuntimeError`。

`openai` 家族的模型经 Responses 接口请求，Core 把响应换成 Chat Completions 的形状（见[思考档位](06-configuration.md#思考档位)），所以 `response` 的结构不随接口变化。`choices[0].message` 里是 `content` 和 `tool_calls`；输出撞到 `max_tokens` 上限、已经有正文或工具调用时，`finish_reason` 是 `length`，什么都还没输出时这次调用以 `empty_response` 失败；`usage` 里是 `prompt_tokens`、`prompt_tokens_details.cached_tokens`、`completion_tokens`、`completion_tokens_details.reasoning_tokens` 和 `total_tokens`。工具定义照 Chat Completions 的写法传，可选参数保持可选。

经 Responses 接口得到的模型消息多一个键 `reasoning_items`（常量 `core.sdk.ai.REASONING_ITEMS`），值是 `{"model": 上游模型名, "items": [加密的推理项, …]}`。把历史发回模型的插件要把这个键留在消息上，例如带工具的多步调用。Core 只在请求发给同一个上游模型时把推理项带回去，发往 `/chat/completions` 的请求里没有这个键。这类请求带工具，并且目标模型开了思考或历史里已有 `reasoning_content` 时，Core 给缺少 `reasoning_content` 的工具调用消息补一个空串，DeepSeek 的思考模式要求这类消息都带这个键。同一份历史因此可以在 route 里不同接口的模型之间接着用。

`list_models()` 按 route 中的顺序，返回有密钥的模型：

```text
context.capabilities.ai.list_models(
    route: str,
    *,
    pinned_model: str | None = None,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]
```

没有密钥的供应商会自动跳过。route 无效、route 里任一模型不支持 `required_modalities`，或 route 里的模型都没有密钥时，抛出 `AIConfigError`。它不会按模态筛掉模型。传了 `pinned_model` 时只核对并返回这一个模型，规则和 `complete()` 的同名参数相同。整个过程只看配置，不发请求，所以可以用它在保存用户选的模型之前，先确认这个模型配置好了、有密钥。

`transcribe()` 把音频交给 route 里模型的语音转写接口（`/audio/transcriptions`），转成文字：

```text
await context.capabilities.ai.transcribe(
    route: str,
    audio: bytes,
) -> str
```

音频是 MP3，最多 25,000,000 字节，不能为空。静音音频可能得到空字符串。大小或 route 配置不对时，抛出 `AIConfigError`。请求失败时，抛出 `AIRequestError`。

`embed()` 把几段文字交给 route 里模型的向量接口（`/embeddings`），各算成一条向量：

```text
await context.capabilities.ai.embed(
    route: str,
    texts: Sequence[str],
    *,
    dimensions: int | None = None,
) -> list[list[float]]
```

一次传 1 到 64 段文字（`core.sdk.ai.MAX_EMBED_TEXTS`），返回的向量和 `texts` 条数相同、顺序相同。`dimensions` 让接口把向量降到这个维数，模型不支持降维时不要传。route 没有配置或条数不对时，抛出 `AIConfigError`。请求失败，或者响应里向量的条数和内容不对时，抛出 `AIRequestError`。超时、重试和换用后备模型的规则与 `complete()` 相同。

### AI 异常与 route 声明

`core.sdk.ai` 的三个异常都继承自 `RuntimeError`：`AIError` 是基类，`AIConfigError` 表示 registry、route 或凭据配置无效，`AIRequestError(category, *, status=None)` 表示远程请求失败。`AIRequestError` 的文字不含 URL、密钥或响应正文。

| 接口 | 说明 |
|---|---|
| `declare_route_defaults(plugin_name, routes)` | 插件在导入时声明自己各条 route 的默认调用参数。`routes` 是 `{route 名: {参数: 值}}`，参数只能是 `temperature`、`top_p`、`max_tokens`、`timeout_seconds`、`total_timeout_seconds`、`max_retry`、`retry_interval_seconds`、`fallback_on` 和 `request_defaults`，多写的参数抛出 `AIConfigError`。用哪些模型只能写在主配置里。同一个插件再次声明时整份覆盖 |
| `resolve_route_config(config, plugin_name, route_name) -> AIRouteConfig` | 从主配置解析一条 route，供插件按 route 的超时算自己的预算。`config` 可以是插件自己的配置视图 `settings.config`。`AIRouteConfig` 的字段有 `plugin`、`name`、`model_names`（route 里写的模型标识）、`fallback_on`、`request_defaults`、`temperature`、`top_p`、`max_tokens`、`timeout_seconds`、`total_timeout_seconds`、`max_retry` 和 `retry_interval_seconds`，默认值见[插件 route](06-configuration.md#插件-route) |
| `route_configured(context, route_name) -> bool` | 主配置的 `ai.routes` 里有没有给当前插件的这条 route 写模型，专属的 `<插件名>.<route_name>` 和全局的 `<route_name>` 都算。没写时插件可以不去调用这条 route，也不必等 `AIConfigError` |
| `route_in_config(config, plugin_name, route_name) -> bool` | 和 `route_configured()` 判断同一件事，直接查一份配置映射，给手里没有 Context 的代码用，例如加载插件配置时 |
| `REASONING_ITEMS` | 模型消息里存放 Responses 推理项的键名 `"reasoning_items"`，用法见 [AI Capability](#ai-capability) |
| `without_reasoning_ciphertext(messages) -> list[dict[str, Any]]` | 返回消息的副本，其中推理项去掉了密文 `encrypted_content`。密文只有上游读得懂，每个推理 token 约占 110 个字符，把消息存成记录时用它 |

### 图片转写

插件要把图片交给可能不支持图片的模型时，用这组接口。`ImageEvidence` 让同一轮的生成和复核共用图片与转写，图片只读取一次，每轮最多转写一次：

| 接口 | 说明 |
|---|---|
| `await load_image_evidence(ai, paths, *, description_available) -> ImageEvidence \| None` | 读取最多 4 张图片，编码后合计不超过 6 MiB，读不了或不合格的图片跳过。没有可用图片时返回 `None`。`description_available` 为真表示原消息已经带了文字描述 |
| `await image_message_adapter(ai, paths, anchor, *, description_available) -> ImageAdapter \| None` | 在 `load_image_evidence()` 的基础上返回能传给 `complete(adapt_messages=...)` 的适配器。`anchor` 是要附上图片的那条消息，必须是 `messages` 列表里的同一个对象 |
| `await evidence.text(*, fresh=False) -> str` | 用 `vision` route 转写图片。已有描述且 `fresh` 为假时返回空串，转写失败时返回空串 |
| `evidence.adapter(anchor) -> ImageAdapter` | 为一条消息生成适配器。路由首次成功后，`adapter.mode` 是最后一个目标实际收到的内容：`pixels` 表示图片本身，`text` 表示转写文字，空串表示没改消息 |
| `image_data_url(path) -> str` | 校验静态图片（最大 8 MiB、2000 万像素），长边超过 `MAX_IMAGE_EDGE`（2048）或超过 1 MiB 时缩小，再编码成 `data:` URL。图片不合格时抛出 `ImageValidationError` |

### `AIModelInfo`

`list_models()` 用它说明一个可用模型：

| 属性 | 类型 | 说明 |
|---|---|---|
| `name` | `str` | 模型标识，照 route 或 `pinned_model` 里的写法，例如 `gpt-terra@medium` |
| `provider` | `str` | Provider 名 |
| `model` | `str` | 发送给 Provider 的模型名 |
| `modalities` | `tuple[str, ...]` | 模型接受的输入类型：`("text",)`，能看图时是 `("text", "image")` |

### `AICompletionResult`

`complete()` 成功后返回这些信息：

| 属性 | 类型 | 说明 |
|---|---|---|
| `response` | `dict[str, Any]` | Chat Completions 形状的响应对象。经 Responses 接口的调用由 Core 换成这个形状 |
| `profile` | `str` | 最终成功的模型，写法同 `AIModelInfo.name` |
| `finish_reason` | `str` | 模型结束回答的原因 |
| `content` | `str` | 常见 Chat Completions 响应里的文字，没有文字时是空串 |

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

## 个人数据迁移（`OwnerMigration`）

账号绑定、换主账号时，Core 在一个事务里让每个声明了 `owner_data` 的插件迁移这个人的数据。插件的入口是 `def migrate_owner(migration, *, context) -> int`，在工作线程里运行，返回副账号的记录数。步骤和合并规则见[插件开发指南的个人数据归属](03-plugin-development.md#个人数据归属)。`core.sdk.interfaces` 提供 `OwnerMigration` 和钩子类型 `OwnerHook = Callable[[OwnerMigration], int]`。

| 成员 | 说明 |
|---|---|
| `alias`、`primary` | 被并入的账号和并入后的主账号。换主账号时，`alias` 是原来的主账号 |
| `source_scope`、`target_scope` | `alias` 和 `primary` 的私聊范围键 |
| `merge` | 为真表示用户用 `--merge` 确认合并两边已有的数据。为假时插件只读取，返回 `alias` 已有的记录数，记录数不为零时 Core 拒绝绑定，并提示用 `--merge` |
| `switching` | 为真表示两个账号本来属于同一个人，只是更换主账号 |
| `conn` | 绑定事务使用的 `sqlite3.Connection` |
| `locks` | `ExitStack`，迁移期间持有的锁都登记在这里 |
| `loop` | 应用的事件循环 |
| `files` | `dict[Path, bytes \| None]`，`stage()` 登记的待写文件，值为 `None` 表示删除 |
| `after` | `list[Callable[[], None]]`，事务提交后依次调用，用来刷新缓存，要能重复执行 |
| `hold_async(lock)` | 在事件循环里取得插件的 `asyncio.Lock`，迁移结束后归还。锁已被占用时抛出 `ValueError` |
| `attach(schema, path)` | 把插件的 SQLite 库接进绑定事务。库的日志模式必须是 `delete`、`truncate` 或 `persist`，文件不存在或名字不合法时抛出 `ValueError` |
| `stage(path, data)` | 暂存要写入或删除（`data` 为 `None`）的文件，并锁住这个路径。所有检查通过后一起写出 |
| `json(path, value)` | 把 `value` 按 JSON 暂存到 `path` |

迁移遇到冲突时抛出 `ValueError`，说明会返回给用户，绑定整体撤销。

---

## 网页接口（`core.sdk.web`）

插件网页用到的接口。怎样声明页面、取得登录的人，见[高级主题的插件网页](07-advanced.md#插件网页)。

| 接口 | 说明 |
|---|---|
| `web_visitor(request) -> WebVisitor \| None` | 登录站点里的请求使用它取得登录的人，没有登录时为 `None`。公开站点没有登录，不要调用它 |
| `WebVisitor` | 登录了网页的人，身份只来自登录会话。属性 `account`（登录时用的账号）、`owner`（数据归属的主账号，每次请求按当时的绑定换算）、`csrf_token`，方法 `await run(work)` 执行 `work(context)`，`context` 和他此刻私聊这个插件时拿到的一样，网页断开后也会做完 |
| `WebAccess` | 插件通过 `capabilities.web` 拿到的能力，字段见 [`web`](#web) |
| `CSRF_HEADER` | 写请求携带令牌的头名，值是 `"X-CSRF-Token"` |
| `csrf_token(session_id) -> str` | 由会话编号算出的防跨站令牌 |
| `csrf_accepted(request, expected) -> bool` | 读请求（`GET`、`HEAD`、`OPTIONS`）直接放行，写请求要带正确的令牌 |
| `SHARED_ASSETS` | Starlette 的 `Mount("/shared")`，提供各网页共用的像素字体和 `theme.css` |
| `SITE_HEADERS` | 站点默认响应头，`{"Cache-Control": "no-cache"}` |
| `ResponseHeaders(site, headers)` | ASGI 中间件，给响应补上站点自己没有写的头 |
| `public_site(site) -> ASGIApp` | 把插件的 ASGI 应用包成公开站点：挂上 `SHARED_ASSETS` 并补上 `SITE_HEADERS`。独立端口上的公开站点由 Core 用它包装，插件单独预览自己的页面时也可以用 |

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
| `list_in_agent` | `bool` | 命令是否出现在 agent 的命令清单里 |
| `secret_args` | `int \| None` | 从第几个参数起到行尾是凭据，参数按空白分隔、从 1 数起。只看这个节点自己的声明，没有声明时为 `None`。见[带凭据的参数](03-plugin-development.md#带凭据的参数) |
| `shortcuts` | `tuple[str, ...]` | 直达这个节点的顶层快捷词，根命令没有。见[快捷入口](03-plugin-development.md#快捷入口) |

```text
node.walk() -> tuple[CommandCatalogNode, ...]
node.resolve_child(token: str) -> CommandCatalogNode | None
node.to_dict() -> dict[str, Any]
```

- `walk()` 按目录顺序返回当前节点和它下面的全部节点。
- `resolve_child()` 按规范名或别名查找一个直接子节点，找不到时返回 `None`。
- `to_dict()` 返回可以直接序列化成 JSON 的公开目录，也包含全部子节点。`help`、`match`、`subcommands` 对应属性 `help_text`、`match_mode`、`children`，其他键与属性同名，`list_in_agent` 不在其中。

### `CommandInvocation`

`CommandInvocation(root, chain, remainders)` 记录 Core 匹配到的命令路径，以及每一层后面还剩什么文字：

| 属性或方法 | 类型 | 说明 |
|---|---|---|
| `root` | `CommandCatalogNode` | 顶层命令节点 |
| `chain` | `tuple[CommandCatalogNode, ...]` | 实际匹配到的节点，从根到叶排列 |
| `remainders` | `tuple[str, ...]` | 匹配到每一层后剩下的文字 |
| `node` | `CommandCatalogNode` | 匹配到的最深一层 |
| `arguments` | `str` | 最深一层后面的业务参数 |
| `remainder_after(depth)` | `str` | 指定层级后面的文字，根节点的 `depth` 是 0。层级超出范围时抛出 `IndexError` |

### 解析命令路径

`core.sdk.router` 里的这组函数让插件复用 Core 的解析结果：

| 接口 | 说明 |
|---|---|
| `resolve_context_command_invocation(context, code, args) -> CommandInvocation \| None` | 取得这次调用的命令路径。Dispatcher 已经解析过时直接复用，直接调用处理器时按同一份目录解析。读不到命令目录时返回 `None` |
| `get_context_command_root(context, code) -> CommandCatalogNode \| None` | 取得指定根命令的目录节点，`code` 写成 `"<插件名>.<命令名>"` |
| `resolve_catalog_invocation(root, args) -> CommandInvocation` | 从 `root` 开始按空白逐级匹配最长的子命令，并保留每一级之后的文字。`exact` 命令后面还有文字时停在这一级 |
| `resolve_command_text(catalog, text) -> CommandInvocation \| None` | 按整份目录解析一条不带前缀的命令文本。第一个词可以是根命令的名字或别名，也可以是某个节点的快捷词，都不分大小写；快捷词解析到的节点和写出完整路径时相同。第一个词不是任何入口时返回 `None` |
| `subcommand_name(node, word) -> str` | `word` 在 `node` 下对应的直接子命令规范名，名字和别名都认，不分大小写。不是子命令或 `node` 为 `None` 时返回空串 |
| `format_command_catalog(root, *, title) -> str` | 把一棵目录子树渲染成可读的帮助文字，命令码和用法完整保留。节点有别名、快捷入口，或者权限和场景有限制时，各多一行 |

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
| `DeliveryReceipt(*, commit, rollback, unknown)` | 一条逻辑回复的回执，三个参数都按关键字传入，可以是同步或异步的无参函数。全部物理消息确认后调用 `commit`，没有发出去时调用 `rollback`，结果未知或只发出一部分时调用 `unknown`。最多结算一次，回调抛出的异常只记日志。Core 把长消息拆开时，全部发出才算成功。Core 结算回执时，回调在这条动作所在通道的上下文里运行，即使结算发生在处理事件的任务之外。回执只在事件循环线程里读写 |
| `await receipt.record(delivered)` | 记录一次传输结果：`True`、`False` 或 `None`（未知）。第一次失败或未知就结算，成功要等齐全部物理消息 |
| `receipt.message_ids` | 已确认发出的各条物理消息的 ID，按发送顺序排列。长回复拆成几条时每条都有，可以在提交回调里读取。结果未知时可能为空，或只有其中几条 |
| `receipt.resolved` | 是否已结算 |
| `DeliverySegments(values, receipt=None, *, outcome=None)` | 带回执的消息段。插件入口返回它后，Core 按实际发送结果结算。回执和命令结果分别在 `delivery_receipt`、`command_outcome` 属性上 |
| `CommandOutcome(state, next_command="", result_text="", has_more=None, page=None, confirmation_command="", record_id="")` | 命令的执行状态与程序可读取的结果，通过 `DeliverySegments` 的 `outcome` 传出，字段见下表 |
| `merge_delivery_outcomes(outcomes)` | 合并几部分的发送结果。任一部分明确失败时为 `False`，全部明确送达时为 `True`，其余情况为 `None` |
| `await send_with_receipt(send_action, action, receipt)` | 主动发送一条带回执的 Action，返回 `send_action` 的结果。Core 已接管回执时，由 Core 按实际结果结算，函数不会重复结算 |
| `command_result(content, state="completed")` | 把文字或消息段包成带 `CommandOutcome(state)` 的 `DeliverySegments` |

`send_with_receipt()` 会原样抛出 `send_action` 的异常。例如超时可能表示结果未知，你要按传输方式决定怎样结算。下面的三个回调分别把提醒标成已发送、恢复成待发送，或标成待确认：

```python
from core.sdk.delivery import DeliveryReceipt, send_with_receipt
from core.sdk.plugin_base import build_action, segments

# 按真实投递结果分别提交、回滚或标记未知，避免未送达就改业务状态
receipt = DeliveryReceipt(
    commit           = mark_sent,
    rollback         = restore_pending,
    unknown          = mark_unknown,
)
action = build_action(segments("提醒时间到了"), user_id, None)
if action is not None:
    delivered = await send_with_receipt(context.send_action, action, receipt)
```

> [!WARNING]
> `unknown` 表示消息可能已经发出。不要在这个回调里恢复成可自动重发的状态。完整示例和取舍见[消息返回](03-plugin-development.md#消息返回)。

`CommandOutcome` 的字段如下：

| 字段 | 含义 |
|---|---|
| `state` | `CommandState`：`completed` 完成，`accepted` 后台已接收并由插件通知，`error` 失败，`incomplete` 尚有待办，`unknown` 结果待核对 |
| `next_command` | 用来读取下一页的命令 |
| `result_text` | 程序可以直接读取的结果文字 |
| `has_more` | 是否还有下一页。`False` 表示末页，`None` 表示不知道分页是否完整 |
| `page` | 当前页码 |
| `record_id` | 插件返回的业务记录编号，用于标识已提交的写入。留空表示未提供编号 |
| `confirmation_command` | 用户明确同意后，原样继续待确认操作的命令 |

写命令用 `command_result(content, state="completed")` 返回文本或消息段。记录编号等细节可写入 `CommandOutcome(..., result_text=...).segments()`，它生成一段内容为 `result_text` 的 `DeliverySegments`。验证失败可用 `core.sdk.public_errors.command_error(message)`。部分写入、超时或回读失败导致结果存疑时返回 `unknown`。Agent 遇到该状态或缺失结构化写入结果时，暂停后续操作并防止同一任务重复提交。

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

哪些字段会显示原值、哪些会写成 `<redacted>`，以及 request ID 和级别约定，见[插件开发指南的日志与指标](03-plugin-development.md#日志与指标)。

| 接口 | 说明 |
|---|---|
| `LogEvent(name, /, **fields)` | 生成一条已脱敏的日志，例如 `log.info(LogEvent("reply.done", chat_id=1))` |
| `event.name` | 事件名 |
| `event.fields` | `Mapping[str, object]`，保存处理后的字段，供测试读取 |
| `str(event)` / `repr(event)` | 日志文字，格式是 `name k1=v1 k2=v2`，不含原始值 |
| `log_scope(request_id)` | 上下文管理器。块内的日志带上 `request_id`，传 `None` 表示清空，退出时恢复原来的值。插件只在常驻循环里使用 |
| `current_request_id()` | 当前作用域的 request ID，不在作用域内时返回 `None` |
| `new_request_id()` | 生成新的 8 位十六进制 request ID。Core 为每条入站消息（连同回复）和每次定时任务运行各生成一个，插件不需要调用 |
| `exception_chain(exc)` | 按从外到里的顺序，返回 `exc` 和它的 `__cause__` / 未抑制的 `__context__`，最多 8 个 |
| `exception_location(exc)` | 最深一层出错帧的 `文件:行`，项目内的文件写仓库相对路径，其他文件只写文件名。没有回溯时为 `None` |

`LoggingSettings`、`setup_logging()`、`bootstrap_logging()` 和 `asyncio_exception_handler()` 由进程启动流程使用，插件不调用它们：

1. 进程读配置前，`bootstrap_logging()` 只打开控制台输出，并把未捕获的异常记成日志事件。
2. `XiaoQingApp` 读完配置后，调用 `setup_logging(settings, log_dir)` 切换到配置的日志输出。
3. `app.start()` 把 `asyncio_exception_handler` 装到事件循环上。没人处理的异常会记成 `asyncio.unhandled`。

配置字段见[配置详解的日志配置](06-configuration.md#日志配置)。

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
| `PUBLIC_ERROR_PREFIX` | 每条公开错误说明的开头 |

```python
from core.sdk.public_errors import public_error_response

# 把意外异常转成带 request_id 的公开提示并写一条 public_error 日志
try:
    return await perform_operation()
except Exception as exc:
    return public_error_response(context, exc, component="hello.handle")
```

函数按异常链判断原因。错误类别、说明和日志字段见[插件开发指南的错误处理](03-plugin-development.md#错误处理)。异常消息既不会写进回复，也不会写进日志。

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

`timeout` 是空闲多少秒后结束会话。不传时使用全局的 [`session_timeout`](06-configuration.md#运行时与数据)。到期后，你可以再次调用 `create_session()`。

`initial_data` 会深拷贝一份保存，所以里面的对象要能被 `copy.deepcopy` 复制。没有当前用户时，抛出 `RuntimeError`。

> [!WARNING]
> 私聊中每个用户只有一个会话，群聊中同一用户在每个群只有一个会话。插件之间共用这个位置，创建新会话会替换当前位置的旧会话。读写前，请检查 `session.plugin_name` 是不是你的插件。

其他方法用于读取、修改、结束或检查当前会话：

```text
await context.get_session() -> Session | None
await context.update_session(callback: Callable[[Session], Any]) -> Any
await context.end_session() -> bool
```

| 方法 | 作用 |
|---|---|
| `get_session()` | 返回当前会话的独立副本，并重新计算空闲超时。没有会话或没有当前用户时返回 `None`。修改副本不会保存 |
| `update_session()` | 把会话的工作副本交给回调。回调可以是同步或异步函数。它成功返回后，Core 一次保存全部修改，并返回它的结果，返回什么值都会保存。回调抛出异常或被取消时，修改不会保存。没有会话或没有当前用户时返回 `None` |
| `end_session()` | 结束会话。成功时返回 `True`，没有会话或没有当前用户时返回 `False` |

在命令入口或后台任务里修改会话时，使用 `update_session()`：

```python
# 在命令入口或后台任务中原子更新会话：回调正常返回才保存，返回值交回调用方
def confirm(session):
    if session.plugin_name != context.plugin_name:
        return False
    session.set("step", "confirm")
    return True


changed = await context.update_session(confirm)
```

回调里不能再调用 `update_session()`，也不能访问其他会话，否则抛出 `RuntimeError`。需要协调多个会话时，把协调代码放在回调外面。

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

### `Session` 方法

```text
session.get(key, default=None) -> Any
session.set(key, value) -> None
session.is_expired() -> bool
```

| 方法 | 作用 |
|---|---|
| `get()` | 读取一项业务数据，没有时返回 `default` |
| `set()` | 写入一项业务数据 |
| `is_expired()` | 检查会话是否超过空闲时限 |

`session["key"]` 读写 `session.data` 里的一项，读不到时抛出 `KeyError`，`"key" in session` 检查有没有这一项。需要删除一项或清空时，直接操作 `session.data`。

修改 `handle_session()` 收到的 `session`，或 `update_session()` 回调里的副本，正常返回后会保存。修改 `get_session()` 返回的副本不会保存。

---

## 人设卡（`core.sdk.persona`）

聊天、办事和生活插件用同一个解析器读取人设卡。标题末尾的〔聊天〕〔办事〕〔心境〕〔作息〕〔手头〕决定一节交给谁，不带标记的是人物事实：

```python
from core.sdk.persona import PersonaCard

config = context.get_settings_snapshot().config
card   = PersonaCard.configured(config)

card.facts(config.get("bot_name"))      # 人物事实
card.for_agent(config.get("bot_name"))  # 人物事实和〔办事〕各节
card.slot_at(context.now())             # 此刻的作息时段，自由时间为 None
```

〔作息〕每条写成“日子 开始-结束 在做什么（忙/睡/闲）”。时段后面写 `±分钟` 的条目每天浮动：起和止各在这个范围内偏一点，偏多少由日期和这条作息定下来，所以同一天不管哪个插件、哪个进程来读都是同一份。她的一天从凌晨 5 点（`DAY_START_HOUR`）算到次日凌晨 5 点。〔手头〕每条写成“名字：进展”，是她手头的一件事的起点。

卡片是空的、标记不认识，或者作息、手头的事的条目写错时抛出 `ValueError`。

| 接口 | 说明 |
|---|---|
| `PersonaCard.parse(text)`、`PersonaCard.load(path)` | 从文字或文件解析人设卡 |
| `PersonaCard.configured(config)` | 部署配置 `persona_file` 指定的人设卡，没写时用自带的 `core/persona.md`（`BUNDLED_PERSONA_FILE`） |
| `card.facts(bot_name)` | 人物事实：名字加上不带标记的各节。文字里的 `{{name}}` 换成当前名字 |
| `card.scoped(scope, bot_name)` | 带某个标记的各节。`scope` 取 `SCOPE_CHAT`（聊天）或 `SCOPE_AGENT`（办事）。〔心境〕〔作息〕〔手头〕三节不作为正文返回，按条目读下面的 `card.moods`、`card.slots`、`card.pursuits` |
| `card.for_agent(bot_name)` | 人物事实加上〔办事〕各节 |
| `card.day_plan(day)` | 她 `day` 这一天从凌晨 5 点到次日凌晨 5 点相连的各段，带着当天的浮动，前面的条目优先。每段是 `DaySpan`：`start`、`end` 从这一天 0 点起按分钟算（凌晨 5 点前的时段接在前一天后面，落在 300 到 1740 之间），`slot` 是这一段的 `RoutineSlot`，自由时间为 `None` |
| `card.slot_at(moment)` | 此刻按当天的 `day_plan` 命中的作息 `RoutineSlot`，自由时间和没写作息时为 `None`。`RoutineSlot` 有 `when`（卡片上写的日子，例如 `周一至周五`）、`days`（解析出的星期，周一为 0）、`start`、`end`（当天的第几分钟，卡片上写的基准）、`drift`（起止每天各浮动多少分钟以内，没写为 0）、`activity`、`availability`（`Availability`：`free`、`busy` 或 `asleep`） |
| `life_day(moment) -> date` | `moment` 落在她的哪一天，凌晨 5 点前算前一天 |
| `day_key(moment) -> str` | 同一个日期写成 `YYYY-MM-DD`，按天存取记录时用作键 |
| `day_minute(day, moment) -> int` | `moment` 是从 `day` 那天 0 点起的第几分钟，过了午夜接着往上数，和 `DaySpan` 的起止同一把尺 |
| `clock_text(minute) -> str` | 这一天的第几分钟写成 `HH:MM`，过了午夜接着数的分钟数回到 00 点起。一天的分钟数是 `DAY_MINUTES`（1440） |
| `parse_clock(value) -> int` | `HH:MM` 转成当天的第几分钟，`24:00` 算一天的末尾 |
| `card.moods`、`card.slots` | 〔心境〕一节的条目，和〔作息〕一节解析好的 `RoutineSlot` 元组 |
| `card.pursuits` | 〔手头〕一节的条目，每条是 `(名字, 进展)` |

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

不含空白、引号和反斜杠的非空串会原样返回，其他文字会加引号。例如，`tokenize(quote_token("上海 天气"))` 返回 `["上海 天气"]`。

---

## 共享工具（`core.shared`）

这一组工具来自 `core.shared`，在插件里按需导入。

### 有界网络请求（`core.shared.bounded_http`）

请求固定的上游用 `aiohttp_request_bounded()` 或 `requests_request_bounded()`，地址由聊天内容决定时用 `fetch_public_html()`、`fetch_public_bytes()` 或 `fetch_public_redirect()`。选择方法和完整示例见[插件开发指南的 HTTP](03-plugin-development.md#http)。

| 接口 | 说明 |
|---|---|
| `BodyLimits(max_wire_bytes=2 MiB, max_decoded_bytes=4 MiB, max_decompression_ratio=20, ratio_grace_bytes=65536, chunk_bytes=65536)` | 传输字节、解压后字节和解压倍数的上限 |
| `MimePolicy(exact, type_prefixes, structured_suffixes, allow_missing=False)` | 允许的响应类型，`accepts(media_type)` 判断是否允许。现成的有 `JSON_MIME_POLICY`、`HTML_MIME_POLICY` 和 `XML_MIME_POLICY` |
| `RedirectPolicy(max_hops=0, allowed_schemes={"https"}, allowed_origins=None, same_origin_only=True, allow_https_upgrade_same_host=False)` | 重定向规则，`NO_REDIRECTS` 是默认的不跟随 |
| `JsonLimits(max_bytes=4 MiB, max_depth=32, max_nodes=20000, max_string_chars=256000, max_number_chars=4096)`、`XmlLimits(...)` | 解析结构化数据时的字节、深度、节点和字符上限 |
| `await aiohttp_request_bounded(session, method, url, *, limits, mime_policy=None, redirect_policy=NO_REDIRECTS, success_statuses={200}, headers=None, request_kwargs=None, accept_encoding="gzip, deflate") -> BoundedHttpResponse` | 用共享 Session 发请求并限制响应。不检查目标是不是内网地址 |
| `requests_request_bounded(method, url, *, limits, mime_policy=None, redirect_policy=NO_REDIRECTS, headers=None, request_kwargs=None, session=None, total_timeout_seconds=None) -> BoundedHttpResponse` | 同步版本，用 `requests`，放进 `run_sync()` 调用 |
| `await read_aiohttp_response(response, *, limits, mime_policy=None)` | 读取已经拿到的 `aiohttp` 响应并限制大小 |
| `parse_bounded_json(source, *, limits=JsonLimits())`、`validate_bounded_xml(source, *, limits=XmlLimits()) -> bytes` | 先限制字节数，再检查结构。`source` 是 `BoundedHttpResponse` 或字节 |
| `await fetch_public_html(url, *, headers=None, timeout_seconds=10, allowed_hosts=None, allow_transparent_proxy_fake_dns=False) -> BoundedHttpResponse \| None` | 抓公开网页。每一跳都检查目标是公网地址并固定连接地址，最多跳 3 次。状态码不是 200 或不是 HTML 时返回 `None` |
| `await fetch_public_bytes(url, *, headers=None, timeout_seconds=10, max_bytes=2 MiB, allowed_content_type_prefixes=("image/",), allowed_content_types=None, allowed_hosts=None, allowed_schemes=None, allow_transparent_proxy_fake_dns=False, byte_range=None) -> BoundedHttpResponse \| None` | 抓公开的二进制内容，默认只收图片。`allowed_hosts` 每一跳都检查，以点开头的项（`.example.com`）放行这个域名和它的子域 |
| `await fetch_public_redirect(url, *, allowed_hosts, timeout_seconds=10) -> str \| None` | 跟随重定向，返回最终的 https 地址 |
| `validate_public_url(url) -> SplitResult`、`await validate_public_fetch_target(url)`、`await resolve_public_host(host, port, *, allow_transparent_proxy_fake_dns=False)` | 检查地址和解析结果都在公网。不安全时抛出 `UnsafeUrlError` |
| `validated_proxy_url(value, *, allow_path=False) -> str` | 检查代理地址的长度、协议、端口、主机和路径，原值返回。错误信息不含地址，避免泄露口令 |
| `split_https_url_on_hosts(url, hosts) -> SplitResult \| None` | `url` 是指向 `hosts` 之一的 https 地址时返回拆开的结果，否则返回 `None` |
| `BoundedHttpResponse(url, status, body, charset, headers, media_type=None)` | 响应：地址、状态码、正文字节、字符集、头和媒体类型 |
| `BROWSER_USER_AGENT` | 抓网页时使用的浏览器 User-Agent 字符串 |

异常分两支：`BoundedHttpError`（继承 `RuntimeError`）有子类 `ResponseLimitError`（内容太大）、`ResponseFormatError`（类型或结构不对）、`ResponseTransportError`（传输出错）、`HttpStatusError`（带 `status`）和 `RedirectPolicyError`。`fetch_public_html()`、`fetch_public_bytes()` 和 `fetch_public_redirect()` 抛出的是 `UnsafeUrlError`（继承 `ValueError`，目标不安全）和 `SafeHttpError`（继承 `RuntimeError`，响应过大或格式不对）。

### 图片校验（`core.shared.image_validation`）

读用户发来或网上取得的图片之前，先在资源预算内完整解码一遍，防止伪造的图片和压缩炸弹：

| 接口 | 说明 |
|---|---|
| `ImageValidationLimits(max_bytes, max_pixels, max_frames=120, max_dimension=None, max_decoded_bytes=None)` | 字节、像素、帧数、边长和解码后字节的上限 |
| `validate_image_bytes(payload, *, limits, format_extensions=DEFAULT_IMAGE_FORMAT_EXTENSIONS, expected_format=None, allowed_modes=None, allow_animation=True) -> ValidatedImage` | 解码每一帧并核对容器结束位置，防止图片后面附着其他内容 |
| `validate_image_path(path, *, limits, format_extensions=...)` | 打开文件后核对它的实际身份再解码，避免检查和读取之间被替换 |
| `validate_image_fd(fd, *, limits, expected_suffix=None, format_extensions=...)` | 对已经打开的文件描述符做同样的检查 |
| `stat_identity(info) -> tuple` | 从 `os.stat_result` 取出设备、inode、类型、大小和修改时间，比较前后两次的结果可以发现文件被替换 |
| `ValidatedImage(format, extension, width, height, frames, mode)` | 校验结果，元数据取自完整解码，文件名不参与判定 |
| `ImageValidationError(reason, message)` | 校验不过时抛出，继承 `ValueError`，`reason` 是机器可读的原因 |
| `DEFAULT_IMAGE_FORMAT_EXTENSIONS`、`WEB_IMAGE_MIME_FORMATS`、`WEB_IMAGE_FORMAT_EXTENSIONS` | 格式名到扩展名、网页允许的 MIME 到格式名的对照表 |

### 后台工作与锁（`core.shared.lifecycle`）

| 接口 | 说明 |
|---|---|
| `await await_owned(awaitable)` | 等收尾工作做完，再传播期间收到的取消，反复取消也等到它结束 |
| `await to_thread_owned(function, /, *args, **kwargs)` | 在线程里运行阻塞函数，调用方被取消时仍等线程结束，再传播取消 |
| `BackgroundTasks()` | 登记一个对象启动的后台任务。`spawn(coro)` 登记并启动，关闭中返回 `None`；`await close()` 取消全部任务并等它们结束 |
| `AsyncKeyedLockPool()` | 按键的互斥锁池，`async with pool.hold(key)` 持有一个键的锁，没人使用的键自动回收 |

`core.shared.windows_job.WindowsJob.try_attach(pid)` 把已经启动的进程放进 Windows Job，`close()` 回收整个进程树，系统不提供 Job 时返回 `None`。插件执行外部命令用 [`run_process()` 或 `start_process()`](#外部命令)，不直接使用它。

### 常量（`core.shared.constants`）

当前时间和配置的时区从 Context 取，见[配置方法](#配置方法)。

| 接口 | 说明 |
|---|---|
| `DEFAULT_CONFIG_TIMEZONE` | 没配 `timezone` 时的时区，`Asia/Shanghai` |
| `WEEKDAY_NAMES` | `"一二三四五六日"`，按星期一到星期日的顺序取字 |
| `DEFAULT_BOT_NAME`、`DEFAULT_COMMAND_PREFIX` | 默认的机器人名字 `小青` 和命令前缀 `/` |
| `MAX_MESSAGE_TEXT_LENGTH` | `split_message_segments()` 默认的单条文字上限，`3000` 个字符 |
| `core.shared.config.default_root()` | 默认的运行目录：源码运行时是仓库目录，安装后是启动目录 |

---

## 插件入口签名

Core 按名称调用下面的入口，或按 Manifest 中填写的函数名调用。这些入口都写成 `async def`，Core 直接等待它们的返回值；`init` 不是 `async def` 时插件加载失败。阻塞的工作放进 `run_sync()`。`owner_data` 指定的迁移函数和 `web` 的 `app` 函数是普通函数。

声明式服务使用 `callback(payload, context)`，由具体服务定义载荷和返回值类型。参见[声明式服务与 capability](03-plugin-development.md#声明式服务与-capability)。

消息钩子统一接收 `(request, context)`。`PluginRequest` 从 `core.sdk.message` 导入。`request.text` 是清理前缀后的正文，`request.event` 是标准化事件的插件视图。命令入口从 `request.command` 读取 `plugin.json` 里这条顶层命令的 `name`，从 `request.args` 读取实参。`request.user_id`、`request.group_id` 和 `request.message_id` 有值时为整数或字符串。

| 入口 | 返回值 |
|---|---|
| `handle`、`handle_smalltalk`、`call_bot_name_only` | 标准消息段列表。文字用 `segments("文字")`，无回复用 `[]`，需要发送回执时用 `DeliverySegments` |
| `handle_session` | 同上，也可以返回 `None` 继续匹配命令。用 `request.session` 读写当前会话工作副本 |
| `observe_message`、`close_session` | 返回 `None`。前者观察可见消息，后者通过 `request.session` 释放会话资源 |

`request.session` 在当前消息没有活动会话时抛出 `RuntimeError`，`request.active_session` 则是 `None`。每个消息段包括非空字符串 `type` 和字典 `data`。Core 校验列表，生成标准动作，返回的不是消息段列表时抛出 `TypeError`。主动发送时使用 `context.send_action()`。分发顺序和会话异常处理见[插件开发指南](03-plugin-development.md#运行入口)。

### 生命周期

Core 在插件开始处理请求前调用 `init(context)`，在插件关闭前调用 `shutdown(context)`，两者都要写成 `async def`。`init` 最多等待 30 秒，超时或抛出异常时这个插件加载失败，不影响其他插件。`shutdown` 在 Core 收回命令和服务、在途调用退出以后运行，和排空共用 `plugin_execution.drain_timeout_seconds`，见[插件执行配置](06-configuration.md#插件执行配置)：

```python
async def init(context: PluginContextProtocol) -> None: ...


async def shutdown(context: PluginContextProtocol) -> None: ...
```

### 调度

插件的定时任务到点时，Core 调用 Manifest 中填写的函数：

```python
async def scheduled_handler(
    context: PluginContextProtocol,
) -> list[ScheduledDelivery]: ...
```

所有定时处理函数都返回 `list[ScheduledDelivery]`，本次没有投递时返回 `[]`。返回其他类型时，Core 记一条 `schedule.targeted.invalid_result` 错误日志，什么也不发。Manifest 中的 `delivery` 决定可以投递到哪里：

| `delivery` | 可用的目标 |
|---|---|
| `broadcast` | 任务的目标群。用 `scheduled_broadcast(context, message)` 为每个目标群生成一条投递 |
| `targeted` | 任务的目标群，以及按主账号解析的私聊 |
| `reply` | 插件记下的请求所在的群或私聊，不受目标群限制 |
| `silent` | 没有目标，返回 `[]` |

Core 检查各项目标、生成标准动作并发送。`ScheduledDelivery` 用这些方法指定接收人：

```text
ScheduledDelivery.group(group_id, message, *, receipt=None, channel_id=None)
ScheduledDelivery.private(user_id, message, *, receipt=None, channel_id=None, reply_owner="")
ScheduledDelivery(target, message, receipt=None, confirm="", settle="", payload={}, timeout_seconds=None, reply_owner="")
```

`targeted` 的私聊在发送时才换成收件人现在的主账号，经 `context.send_action` 发的私聊也一样。私聊 `reply` 要把原请求所在的账号写进 `target`，把请求时的 `principal.person_id` 写进 `reply_owner`；没写 `reply_owner` 时这条不发，按未送达结算。确认之后、发送之前，Core 再核对一次 `target` 现在是否仍归 `reply_owner`，账号已经解绑或换了主账号时也不发，按未送达结算。遗忘这个范围时，还在确认的投递撤销，回执删除。群回复发回原通道的原群。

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

目标使用平台原始用户或群标识。编号不是 `int` 或 `str` 时抛出 `TypeError`，编号为空或消息内容为空时抛出 `ValueError`。`reply_owner` 只能用在私聊目标上。

`core.sdk.delivery` 里和定时投递有关的其他接口如下：

| 接口 | 说明 |
|---|---|
| `await scheduled_broadcast(context, message) -> list[ScheduledDelivery]` | 为这次任务获准的每个群生成一项投递。`message` 是 `DeliverySegments` 时，它的回执在全部投递成功后才提交。没有目标群或消息为空时返回 `[]` |
| `ScheduledBroadcastError` | 在 `broadcast` 任务里用 `raise ScheduledBroadcastError from exc`，Core 把脱敏后的错误说明发到任务的目标群 |
| `default_group_targets(context)` | 定时任务里是解析出的目标群，命令里是当前通道的默认群，返回 `tuple[DeliveryTarget, ...]`。生命周期调用没有当前通道，这时抛出 `ValueError` |
| `resolve_schedule_targets(config, plugin_name, schedule_id, manifest_group_ids)` | 按部署配置的任务覆盖、清单里的 `group_ids`、默认群的顺序选目标，返回 `(目标账号元组, 来源说明)`。显式的空列表也覆盖默认群 |

一条通知要发到多个群，并且要记住每个群有没有发成时，用 `Fanout(filename, commit)`。它把通知和各群的进度保存在 `context.data_dir / filename`，每个实例有自己的 `asyncio.Lock`（`fanout.lock`），一次只有一条通知：

| 接口 | 说明 |
|---|---|
| `create_pending(path, *, event_id, payload, targets, commit) -> PendingFanout` | 保存一条新通知。`path` 用 `fanout.path(context)`，`payload` 是消息段列表，`targets` 是 `tuple[DeliveryTarget, ...]`，重复的目标只留一个，`commit` 是全部目标处理完后交给 `Fanout` 的 `commit(context, commit)` 回调的普通数据 |
| `await fanout.prepare(context) -> list[ScheduledDelivery] \| None` | 恢复未结束的通知，返回还没发成的群的投递。没有未结束的通知时返回 `None`，全部处理完时先调用一次 `commit` 再返回 `[]` |
| `fanout.confirm_delivery`、`fanout.settle_delivery`、`fanout.forget` | 插件入口模块导出它们，分别作为投递的 `confirm`、`settle` 和 Manifest 的 `forget` 入口。每次只占用一个目标，结算成功落盘后才开始下一个。明确送达和结果未知都记为这个群已完成，明确失败留到下一轮。`forget(scope, context)` 把被遗忘的会话从通知里移除 |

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

通过 `request.user_id`、`request.group_id`、`request.message_id` 和 `request.text` 获取身份与正文。读取图片段、发送者资料等标准事件字段时，使用 `request.event`。它是一个字典，键如下：

| 键 | 内容 |
|---|---|
| `channel_id`、`platform` | 通道实例名和平台名 |
| `post_type`、`message_type` | 事件类型（`message`）和 `private` 或 `group` |
| `user_id`、`group_id`、`self_id`、`message_id` | 发送者、群、机器人自己的账号和消息的编号，字符串或整数，没有时为 `None` |
| `time` | 事件时间戳 |
| `sender` | `{"user_id", "name", "role"}` |
| `message` | 消息段列表，每段是 `{"type", "data"}` |
| `raw_message` | 纯文字形式的消息 |
| `direct_replies` | 为真表示处理过程中可以用 `context.send_action()` 立即发出回复，不必等入站响应 |

```python
from core.sdk.message import iter_message_segments, sender_display_name

images = [part for part in iter_message_segments(request.event) if part["type"] == "image"]
sender_name = sender_display_name(request.event.get("sender"))
```

`core.sdk.message` 里常用的函数如下：

| 接口 | 说明 |
|---|---|
| `iter_message_segments(event_or_message)` | 取出事件或消息里的消息段，返回字典元组 |
| `extract_text(message)` | 提取消息里的纯文字 |
| `has_at_mention(event_or_message, *, self_id="")` | 消息是否 @ 了机器人 |
| `sender_display_name(sender)` | 读取通道解析出的标准显示名，缺省时返回空串 |
| `configured_command_prefixes(config)` | 配置的命令前缀元组，没配时是 `("/",)` |

---

## Inbound API

这一节是 OneBot 通道的入站接口。通道的 `enable_inbound_server` 不为 `false`，并且设置了 `inbound_http_base` 或 `inbound_ws_uri` 时才会监听。Telegram 和 Generic 通道的入站方式见[配置详解](06-configuration.md)里各通道的小节。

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
| `413` | 请求体超过 1 MiB（aiohttp 的默认上限） |
| `415` | 媒体类型错误 |
| `500` | 处理时抛出异常，或标准请求的回复没有确认送达 |
| `503` | 服务正在关闭，或接收队列已满 |

### `WebSocket /ws`

这个连接可以接收 OneBot v11 事件 JSON，也可以返回 OneBot Action JSON。它与 HTTP Inbound 使用同一套 token 规则。`/ws` 是默认路径，你可以在 `inbound_ws_uri` 中修改。

握手时验证失败会返回 `401`，服务停止时连接会关闭。收到不合法的 JSON 帧时，Core 会跳过它。JSON 不是对象或事件结构不对时，返回带 `error` 的 JSON。队列已满时，返回 `{"error": "Inbound event queue overloaded"}`。

### `GET /health`

用它检查服务是否在运行。返回值包含服务状态、运行时版本、在线时长、请求数和 WebSocket 连接数。能读取时，还会附上插件、Session 与任务的数量。

### `GET /metrics`

用它查看插件执行的统计。Core 会记录每次命令执行，插件也可以主动记录自己的执行情况。这里没有消息数和队列指标：

- `uptime_seconds`：指标收集器已经运行多少秒。
- `global`：已记录的调用次数、总耗时、平均耗时、最短和最长耗时、慢调用、错误和成功率。
- `plugins_count`、`commands_count`：有统计数据的插件数和命令数。
- `top_slow_plugins`：平均耗时最长的 5 个插件，每项是 `{"plugin", "avg_time"}`。

开启 HTTP Inbound 后，`/health`、`/metrics` 和 `POST /event` 才能使用。它们与 WebSocket 握手使用同一个 Bearer token。开启 HTTP 或 WebSocket Listener 时，`inbound_token` 不能为空。

---

## 下一步

- 按步骤编写插件：[插件开发指南](03-plugin-development.md)
- 查看配置字段和范围：[配置详解](06-configuration.md)
- 了解权限、后台任务和并发：[高级主题](07-advanced.md)
