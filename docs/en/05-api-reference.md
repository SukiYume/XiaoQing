# 05 - API reference

[中文](../05-api-reference.md) | English

This page is the only reference for the signatures of the public `core` classes and functions, written for plugin authors. Adapters turn incoming messages into `CanonicalEvent` objects. The application returns `CanonicalAction` objects through the original channel. `core.sdk.types` defines both, along with `Sender` and `CanonicalSegment`. `DeliveryTarget`, `PluginPrincipal` and `OwnerMigration` live in `core.sdk.interfaces`. Plugins receive `PluginRequest` from `core.sdk.message`. Use `core.sdk.plugin_base` for message construction and private delivery. See [System architecture](02-architecture.md#accounts-scopes-and-reply-targets) for accounts, scopes and reply targets, and the [plugin development guide](03-plugin-development.md) for the steps of writing a plugin.

Use this page while you write a plugin. For each interface, you can check what it does, what to pass, what it returns, and how it fails. `text` blocks show signatures, and `python` blocks show usage. If an example does not define a function, put it inside one of your plugin's async functions. Core supplies its `context`.

> [!TIP]
> If this is your first plugin, get one command working with the example in the [plugin development guide](03-plugin-development.md), then come back here to look things up.

The `core` package exports `VERSION` and `get_runtime_version()`, which reads the version from `pyproject.toml` in a source checkout and from the distribution metadata in an installed environment. Import from the specific submodule, for example `from core.sdk.args import parse` or `from core.sdk.plugin_base import text`.

---

## Basic types

Messages in XiaoQing are made of segments. A piece of text is one segment, and an image is another. `Segments` is a list of message segments. You can import it from `core.sdk.plugin_base`:

```python
Segments = list[dict[str, Any]]
```

Each segment gives its type in `type` and its content in `data`. Here is a text segment:

```python
{
    "type": "text",
    "data": {"text": "你好"},
}
```

`PeerId` is `int | str`, the ID of a user or group within a channel. Import it from `core.sdk.address`. `PeerId` below always means this type.

`core.sdk.types` defines four models that channels and Core exchange:

| Type | Fields |
|---|---|
| `CanonicalSegment` | `type: str` (non-empty), `data: dict[str, Any] = {}` |
| `Sender` | `user_id: PeerId`, `name: str = ""`, `role: "member" \| "admin" \| "owner" \| "unknown" = "unknown"` |
| `CanonicalEvent` | `channel_id: str`, `platform: str`, `event_type: str = "message"`, `chat_type: "private" \| "group"`, `user_id: PeerId`, `group_id: PeerId \| None = None`, `self_id: PeerId \| None = None`, `message_id: PeerId \| None = None`, `timestamp: float \| None = None`, `sender: Sender \| None = None`, `segments: list[CanonicalSegment] = []` (at most 4096), `raw_text: str = ""`, `direct_replies: bool = False`. A private event has no `group_id` and a group event must have one. Validation fails if they disagree |
| `CanonicalAction` | `channel_id: str` (the current channel by default), `kind: "send_message" \| "upload_file" \| "recall_message"`, `target: DeliveryTarget \| None = None`, `segments: list[CanonicalSegment] = []`, `file_path: str = ""`, `file_name: str = ""`, `message_id: PeerId \| None = None`, `sensitive: bool = False`, `source_plugin: str = ""`. `send_message` and `upload_file` need a `target`, and `target.channel_id` must equal `channel_id` |

`CanonicalAction` also has three in-process fields that are not serialized: `receipt` (see [send receipts](#send-receipts-coresdkdelivery)), `result_message_id` and `bypass_sink`. A transport calls `action.record_message_id(value)` to record the message ID it actually sent and passes it on to the receipt. `CanonicalEvent.plugin_event()` builds the `request.event` that plugins read. See [Standard event fields](#standard-event-fields) for its keys.

---

## Channel addresses (`core.sdk.address`)

This module encodes and decodes channel names, accounts, session scopes, and primary accounts. An account is written `channel_id:peer_id`, for example `qq:123456789`. A session scope key looks like `u-2-qq-gezdg` (private) or `g-2-qq-gq2tm` (group): `u` means private and `g` means group, followed by the length of the channel name, the channel name, and the original ID encoded as lowercase Base32. See [System architecture](02-architecture.md) for the rules about primary and secondary accounts.

| Interface | Description |
|---|---|
| `channel_name(value=None) -> str` | Validates a channel name and returns it. A channel name has lowercase letters, digits, `_` and `-`, starts with a letter or digit, and has at most 32 characters. Without an argument it returns the current channel. An invalid name raises `ValueError` |
| `channel_context(channel_id)` | Context manager. Inside the block the current channel is `channel_id` |
| `peer_text(value) -> str` | Turns a user or group ID into a string. A value that is not `int` or `str` raises `TypeError`. An empty string, more than 105 UTF-8 bytes, or a control character raises `ValueError` |
| `format_scope(channel_id, kind, target_id) -> str` | Builds a session scope key. `kind` is `"private"` or `"group"` |
| `parse_scope(scope) -> ParsedScope` | Splits a key back into `ParsedScope(channel_id, kind, target_id)`. A malformed key raises `ValueError` |
| `is_private_scope(scope) -> bool`, `is_group_scope(scope) -> bool` | Tell which kind a scope key is. A malformed key returns `False` |
| `format_owner_id(channel_id, user_id) -> str` | Builds an account `channel_id:peer_id` |
| `parse_owner_id(owner) -> tuple[str, str]` | Splits out the channel name and ID. A missing channel name raises `ValueError` |
| `owner_scope(owner_id) -> str` | The private scope key of an account |
| `scoped_owner(channel, person) -> str` | The primary account this account belongs to now. It resolves the current links inside any entry point Core calls, including commands, message hooks, sessions, services, scheduled tasks with their confirm and settle hooks, `forget()`, `init`, `shutdown` and `WebVisitor.run()`, and in `run_sync()` work started from them. Outside those it returns `channel:person` unchanged |
| `current_scope(scope) -> str` | Turns a private scope into the scope of that person's current primary account. A group scope stays the same |
| `owner_context(resolve)` | Core uses it to set the primary-account resolver. Plugins do not call it |

To save personal data, take the scope from `principal.scope`. You do not need to resolve it yourself. Use `current_scope()` or `scoped_owner()` only when you hold a scope key or account saved in a file and need the current primary account.

---

## `core.sdk.plugin_base`

### Message-segment construction

You don't need to write these dictionaries yourself. Pass the content to one of these functions to get the matching segment:

| Function | Returned segment | Purpose |
|---|---|---|
| `text(content)` | `text` | Text |
| `image(file_path)` | `image` | Local image |
| `emoji(file_path, *, summary="")` | `emoji` | Local emoji image, with an optional summary |
| `image_url(url)` | `image` | Remote image |
| `sticker(sticker_id)` | `sticker` | A channel-specific sticker on supported adapters |
| `audio(file_path)` | `audio` | Local audio |
| `qr_image(content)` | `image` | Turn text into a QR-code PNG and put it in the segment as `base64://` |
| `segments(payload)` | `Segments` | Turn a return value into a list of segments |

`image()`, `emoji()`, and `audio()` convert local paths to `file://` URIs. `segments()` turns a string into one text segment and returns a list unchanged. `None` and other types become an empty list.

```python
from core.sdk.plugin_base import image, segments, text

# Combine text and a local image (image() converts the path to a file:// URI)
reply = [
    text("结果如下"),
    image(str(context.data_dir / "result.png")),
]

# Wrap a plain text reply with segments()
plain_reply = segments("完成")
```

`file_uri_to_path()` does the reverse and turns a `file://` URI from a message segment back into a local path:

```text
file_uri_to_path(value: str) -> Path | None
```

It accepts `file:///C:/x`, `file://C:/x`, `file://localhost/x`, and UNC paths. It returns `None` for other URI types.

`qr_image()` imports the QR-code library only when you call it. If the library is missing, it raises `ImportError`. Catch the error and show your own message.

> [!WARNING]
> The QR content may be part of a login credential. Do not write it to logs. Before sending images, audio, or other media, your plugin must also check its path, size, type, and network source. Core only normalizes the segment format and does not make these checks.

### Action construction

`build_action()` combines message segments and a recipient into a canonical action you can send:

```text
build_action(
    segs: Segments,
    user_id: PeerId | None,
    group_id: PeerId | None,
    channel_id: str | None = None,
) -> CanonicalAction | None
```

A group ID selects a group target. A user ID alone selects a private target. Without `channel_id` it uses the current channel; pass a channel name to send on another channel. It returns `None` for empty segments, or when both `group_id` and `user_id` are `None`.

```python
from core.sdk.plugin_base import build_action, segments

# Build an outbound action for the current group or private chat; returns None if neither is set
action = build_action(segments("处理完成"), context.current_user_id, context.current_group_id)
if action is not None:
    delivered = await context.send_action(action)
```

`build_file_upload()` builds an action that uploads a file:

```text
build_file_upload(
    path: str,
    name: str,
    user_id: PeerId,
    group_id: PeerId | None = None,
    channel_id: str | None = None,
) -> CanonicalAction
```

With a `group_id`, the file goes to that group. Otherwise it goes to the private chat with `user_id`. `path` is a local file path, and `name` is the file name the recipient sees.

### Text boundaries

The following functions come from `core.shared.text`. Web page titles and terminal output can be long and may contain control characters. Check or clean this text with the functions below before you send it or put it in a summary.

`has_control_characters()` returns `True` when the text contains control characters:

```text
has_control_characters(
    value: str,
    *,
    allow_formatting_whitespace: bool = False,
    include_c1: bool = False,
) -> bool
```

By default, it checks code points below 32 and DEL. Use `allow_formatting_whitespace=True` if body text may contain tabs, line feeds, and carriage returns. `include_c1=True` also checks the C1 control characters, code points 128 to 159.

`bounded_external_text()` turns an external value into displayable text and limits its characters and bytes:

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

- It accepts strings and finite numbers. Booleans, containers, NaN, infinity, and other types become `default`. Text that is empty after cleaning also becomes `default`.
- It removes ANSI terminal sequences. Other control characters become spaces, while tabs and line feeds stay.
- If the text exceeds either limit, it is cut and `suffix` is added. The suffix counts toward both limits.
- Without `max_bytes`, the byte limit is `max_chars * 4`, which is enough for that many UTF-8 characters. Pass it only when you need a smaller byte limit.
- With `truncate=False`, text that is too long becomes `default`. If `default` is also too long, it is still cut.

```python
from core.shared.text import bounded_external_text

# Strip ANSI/control characters, cap at 200 chars, and fall back to default when missing or invalid
title = bounded_external_text(payload.get("title"), max_chars=200, default="（无标题）")
```

`head_tail_preview()` keeps the beginning and end of a long text, with `marker` between them:

```text
head_tail_preview(text: str, max_chars: int, *, marker: str) -> str
```

The result, including `marker`, has at most `max_chars` characters. Text within the limit is returned unchanged. If the limit is too small for `marker`, you get only the first `max_chars` characters. When `max_chars` is zero or less, the result is an empty string.

`quote_in()` checks whether an excerpt from a model is really one continuous part of the source text:

```text
quote_in(quote: object, source: object) -> bool
```

It removes all whitespace from both texts before comparing them. An empty excerpt gives `False`. Memory consolidation uses it to check note evidence. The agent uses it to check the initiator's answers to pending approvals.

`redact()` replaces credentials that appear in a record with `REDACTED` (`"〔已隐去〕"`):

```text
redact(value: Any, secrets: Collection[str]) -> Any
```

`value` can be a string, or lists, tuples, and dictionaries with strings nested inside. The function returns a new value with the replacements made. Dictionary keys stay as they are, and other types are returned unchanged. When one value in `secrets` contains another, the longer one is replaced first, so the function never replaces only the inner part. The agent, chat history, and unified memory use it to hide [arguments that carry credentials](03-plugin-development.md#arguments-that-carry-credentials). They accept only values of at least `MIN_REDACT_CHARS` (6) characters, because replacing a shorter value would also replace ordinary text in the records.

### External commands

`run_process()` runs an external command, collects its exit code and output, and stops every child process it started:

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

`argv` is a list with the program name and its arguments. The function does not start a shell to interpret it. `.cmd` and `.bat` files on Windows are the exception: the system always runs them through `cmd.exe`, which parses characters such as `&` and `%` in the arguments again, so keep paths and user input out of the arguments of such commands. `timeout` is in seconds. `max_capture_bytes` is the maximum number of bytes kept from standard output and standard error combined. `stdin` is the whole standard input for the command. It is written while the output is being read and then closed, and the time this takes counts towards `timeout`. Without it, the command reads empty input.

```python
from core.shared.process_tree import run_process

# Run an external command in its own process tree with timeout and output byte limits
result = await run_process(argv, timeout=30, cwd=workdir, max_capture_bytes=64 * 1024)
if result.timed_out:
    return segments("命令超时，已停止")
```

| `ProcessResult` field | Meaning |
|---|---|
| `exit_code` | The command's exit code, or `None` after a timeout or an output limit |
| `stdout`, `stderr` | The output collected so far. It is kept when Core stops the command |
| `timed_out` | Whether the command timed out |
| `output_limited` | Whether the output exceeded its limit |

Windows Job objects and POSIX process groups manage the full process tree. A timeout, too much output, or cancellation by the caller stops the full tree. Background children left after the command exits are also stopped, so cleanup never gives them extra time to run. An empty command, or a `timeout` that is not a positive finite number, raises `ValueError`. A program that cannot be found raises `FileNotFoundError`.

To keep a command running while you read its output, such as a local service, use `start_process()`. It returns as soon as the command has started, and you take care of timeouts, output limits, and cleanup:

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

When `merge_stderr` is true, standard error goes into the standard output pipe. `stdin` is written in the background and then closed, so the function returns without waiting for the command to read it. In the example below, `save_output` and `use_service` are functions in your plugin:

```python
from core.shared.process_tree import start_process

# Start a local service, keep reading its output, and reclaim the whole process tree at the end
tree   = await start_process(argv, cwd=workdir, merge_stderr=True)
reader = asyncio.create_task(save_output(tree.process.stdout))
try:
    await use_service()
finally:
    await tree.terminate()
    await reader
```

| `ProcessTree` member | Meaning |
|---|---|
| `process` | The asyncio `Process`. Read output from its `stdout` and `stderr`, and check its `pid` and `returncode` |
| `await wait_exit()` | Waits for the command itself to exit. It returns even when children the command left behind still hold the output pipe |
| `kill()` | Kills the whole process tree at once without waiting for it to exit |
| `await terminate()` | Kills the whole process tree and waits for the command to exit. You can call it more than once. Something must keep reading the output pipe while it waits, because the exit counts only after the pipe reaches its end |

Children left behind by a command that exits on its own keep running, so always call `terminate()` when you are done. When the program cannot be found, POSIX raises `FileNotFoundError`. On Windows the call returns normally and the process ends with the exit code `core.shared.windows_job.COMMAND_NOT_FOUND`. Use `core.shared.process_tree.smart_decode()` to turn the bytes into text: it tries UTF-8 first, then GBK on Windows.

### Configuration values

A configuration value may have the wrong type or be out of range. The first three functions return a value your plugin can use. `resolve_bot_name()` cleans up the bot's name:

```text
config_bool(value, default: bool) -> bool
config_int(value, default: int, *, minimum: int, maximum: int) -> int
config_float(value, default: float, *, minimum: float, maximum: float) -> float
resolve_bot_name(value: object) -> str
```

- `config_bool()` accepts only real booleans. Numbers and strings become `default`.
- `config_int()` accepts integers, and `config_float()` accepts integers and floats. Neither accepts booleans. A result outside `[minimum, maximum]` becomes the nearest limit.
- The first three functions return `default` for the wrong type. `config_float()` also returns `default` for NaN and infinity.
- `resolve_bot_name()` removes whitespace around `bot_name`. If the value is empty or unset, it returns `DEFAULT_BOT_NAME` (`小青`).

```python
from core.sdk.plugin_base import config_int

# Read an integer setting: fall back to 10 on invalid values and clamp to 1..50
limit = config_int(context.get_config("limit"), 10, minimum=1, maximum=50)
```

Here, the result is 10 if `limit` is unset or set to `"20"`. If it is set to 500, the result is 50.

### Asynchronous utilities

`run_sync()` runs a synchronous function in a worker thread so it doesn't hold up other messages:

```python
await run_sync(func, *args, **kwargs)
```

It returns the function's result and raises its exceptions unchanged. All plugins share one pool of worker threads and one queue budget. See [plugin execution settings](06-configuration.md#plugin-execution-settings). A full queue raises `PluginExecutionOverloaded`. A plugin that is shutting down, or a call that has already returned, raises `PluginExecutionClosed`. Both are defined in `core.sdk.execution`.

```python
from core.sdk.plugin_base import run_sync

# Run blocking file I/O on Core's managed thread pool so the event loop stays responsive
report = await run_sync((context.data_dir / "report.txt").read_text, encoding="utf-8")
```

> [!WARNING]
> Python cannot safely stop a running thread. After a timeout or cancellation, the function keeps running in its thread and keeps holding one slot of that call. Once the slots are used up (`parallel_limit` for a `parallel` plugin, one for a `sequential` plugin), Core refuses new requests for this plugin. Set a time limit for network requests and other long operations inside the synchronous function.

`gather_bounded()` waits for several async tasks and limits how many run at the same time:

```text
await gather_bounded(awaitables, *, limit: int)
```

Results stay in input order, whichever task finishes first. A `limit` below 1 raises `ValueError`. If a task fails or the caller is cancelled, the function cancels and awaits the tasks that have already started, closes coroutines that have not started, and then raises the exception. See [concurrency and backpressure](07-advanced.md#concurrency-and-backpressure) for an example.

`offer_material()` gives `xiaoqing_companion` something XiaoQing could bring up, and records it in the right material ledger:

```text
await offer_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

First, declare `companion.offer` in your plugin's `uses_services`. The function returns the ledger's answer:

- If the ledger accepts the material, you get `{"accepted": True, "id": ID}`.
- If the ledger is off or the material is a duplicate, expired, or over a limit, you get `{"accepted": False, "reason": ...}`. These are normal results and are not logged.
- If the payload is malformed, the ledger returns `{"error": description}` and the function logs a warning.
- If the service is not declared, the ledger plugin is not loaded, or the call fails or times out (5 seconds), you get `None`. Your plugin can continue normally.

See [Offering material for proactive messages](03-plugin-development.md#offering-material-for-proactive-messages) for an example, and [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md#递素材companionoffer) for the payload fields.

`retract_material()` withdraws one item your plugin gave to a ledger, as long as chat has not claimed it:

```text
await retract_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

Declare `companion.retract` in `uses_services`, then pass `{"scope", "dedupe_key"}`. On success, you get `{"retracted": count}`. It handles malformed payloads, missing declarations, and failed calls the same way as `offer_material`.

`has_companion()` tells you whether a ledger plugin can accept material right now:

```text
has_companion(context) -> bool
```

It returns `True` when your plugin declares the ledger services and `xiaoqing_companion` is installed, enabled, and loaded. When it returns `False`, `offer_material` always returns `None`. When `has_companion()` returns `True`, `offer_material` may still return `None` because of a timeout or error. If you retry later, use this check to tell “there is no ledger” from “it did not answer this time”.

### File utilities

These functions create directories and save files safely. Keep your plugin's long-term data under `context.data_dir`.

```text
atomic_write_bytes(path: Path, payload: bytes) -> None
atomic_write_text(path: Path, payload: str) -> None
load_json(path: Path, default: T) -> T
write_json(path: Path, value: Any) -> None
```

| Function | What it does |
|---|---|
| `atomic_write_bytes()` | Writes a temporary file in the same directory, calls `fsync`, then replaces the target in one step. On POSIX the target file has mode 0600 |
| `atomic_write_text()` | Encodes text as UTF-8 and saves it the same way |
| `load_json()` | Reads JSON. If the file is missing, it returns `default`. If the content is not valid JSON, it raises `json.JSONDecodeError` (a subclass of `ValueError`) |
| `write_json()` | Saves JSON with `atomic_write_text()`, using `ensure_ascii=False` and a two-space indent. A NaN or infinity in the value raises `ValueError` |

Import these four functions from `core.sdk.plugin_base`. `core.shared.atomic_store` also provides:

| Interface | What it does |
|---|---|
| `keyed_path_lock(path)` | Context manager that takes a thread lock on the normalized path and releases the lock entry after the last user leaves. Code in one process that reads and writes the same file shares it, and `load_json()` and `write_json()` already use it |
| `protect_directory(directory)` | Creates a directory and tightens its permissions: 0700 on POSIX, and on Windows inheritance is removed so only the current user has full control. To save credentials, tighten their directory with it first, then write them with `write_json()` |
| `FileCacheLimits(max_entries, max_bytes, ttl_seconds)`, `BoundedFileCache(directory, limits)` | A bounded disk cache. See [Disk cache in Advanced topics](07-advanced.md#disk-cache) |

### Long-message splitting

`split_message_segments()` splits a long reply into several messages and keeps text, images, and audio in their original order:

```text
split_message_segments(
    segs: Segments,
    max_length: int = MAX_MESSAGE_TEXT_LENGTH,
) -> list[Segments]
```

By default, each message has at most 3000 text characters. The function splits after the last newline that fits. If there isn't one, it splits by character. Images, audio, and other non-text segments are never lost or repeated. Core splits group and private messages when it sends them, so call this function only when you need to handle each part yourself. A `max_length` that is not a positive integer raises `ValueError`.

---

## `PluginContext`

Core puts information about the current call and the features you can use in `context`, then passes it to your plugin. `core.sdk.interfaces.PluginContextProtocol` defines its public interface.

### Identity and path properties

These properties tell you who started the call and where your plugin's files are:

| Property | Type | Description |
|---|---|---|
| `plugin_name` | `str` | The current plugin's name in its manifest |
| `plugin_dir` | `Path` | The current plugin's source directory |
| `data_dir` | `Path` | The directory where the current plugin keeps its long-term data |
| `runtime_root` | `Path` | Runtime directory that holds `config/` and `logs/`. Use `data_dir` for plugin data |
| `current_channel_id` | `str` | Channel instance ID. It is an empty string for system and lifecycle principals |
| `current_user_id` | `PeerId \| None` | Current user. `None` in lifecycle callbacks and scheduled tasks |
| `current_group_id` | `PeerId \| None` | Current group. `None` in private chats and calls without a group |
| `request_id` | `str \| None` | Tracking ID for this request, used to match its logs and reply |
| `principal` | `PluginPrincipal` | Identity Core issued for the current call |
| `command_invocation` | `CommandInvocation \| None` | Command path and remaining arguments parsed by Core |
| `request_texts` | `tuple[str, ...]` | When the command runner calls a command for a user, that user's own words, oldest first. It is empty when the user sends the command directly |
| `caller` | `str` | The name of the plugin that called this one through a service. An empty string in other callbacks |
| `state` | `dict[str, Any]` | In-memory dictionary shared by all calls of this plugin. Each plugin has its own. Unloading the plugin or restarting clears it |
| `config`, `secrets` | `Mapping[str, Any]` | Read-only views that hold only this plugin's settings or secrets. `config` also carries a few public global settings: `bot_name`, `persona_file`, `command_prefixes`, `timezone` and `require_bot_name_in_group` |

### Shared service properties

Use these properties for Core's network, sending, metrics, and other features:

| Property | Type | Description |
|---|---|---|
| `http_session` | `aiohttp.ClientSession \| None` | HTTP session shared by every plugin |
| `send_action` | `Callable[[CanonicalAction], Awaitable[bool \| None]]` | Send a canonical action and return the result |
| `get_command_catalog` | `() -> tuple[CommandCatalogNode, ...]` | The catalog of every published command. See [Command catalog types](#command-catalog-types) |
| `list_plugins` | `() -> list[str]` | Names of the loaded plugins |
| `session_manager` | `SessionManager` | Core-owned session storage. Plugins use the session methods on their context to work within the current conversation |
| `metrics` | `MetricsCollector` | Runtime metrics. `await context.metrics.record_plugin_execution(plugin_name, command_name, duration, is_error=False)` records one execution, and `context.metrics.summary_snapshot()` reads a summary |
| `capabilities` | `PluginCapabilities` | Features Core gives your plugin based on its manifest and the current identity |

The application creates and closes the shared HTTP session. Use it while handling a request, but don't close it yourself.

`send_action()` lets your plugin send a canonical action:

```text
await context.send_action(action: CanonicalAction) -> bool | None
```

If the argument is not a `CanonicalAction`, or a user principal sends to another channel, the call returns `False` at once. If the text is too long, Core splits the message into several actions. The return value covers all of them:

| Return value | Meaning |
|---|---|
| `True` | Core confirmed that every action reached the delivery boundary |
| `False` | Nothing was sent: a single action was rejected, or the first part of a split message was rejected |
| `None` | At least one result is unknown, or a part after the first one failed. The recipient may have received some of it |

> [!WARNING]
> Don't resend automatically after `None`, or the recipient may get the same message twice. Keep the business state pending.

While Core handles a message, it first collects the actions your plugins send. At this point, `True` only means that Core has accepted the action, not that it was delivered. If you need to update data after the message is actually sent, use a [send receipt](#send-receipts-coresdkdelivery).

When a scheduled task sends an action, Core also checks its delivery mode. `broadcast` and `targeted` can send to the task's target groups, and `targeted` can also send private messages, whose recipient is resolved to the primary account when it runs. `reply` and `silent` cannot use this method to send. If the target does not match these rules or the action is not a group or private message, the method returns `False` and Core logs `schedule.action_rejected`.

`send_sensitive_private()` sends login codes, tokens, and other credentials in a private message and marks the action as sensitive:

```python
from core.sdk.plugin_base import send_sensitive_private, segments

# Send sensitive private content through the originating channel, bypassing the event action collector
delivered = await send_sensitive_private(context, user_id, segments(message))
```

```text
await send_sensitive_private(context, recipient: PeerId, message: list[dict[str, Any]], channel_id: str | None = None) -> bool | None
```

It uses the same three return values as `send_action()`. If sending raises an exception, it also returns `False`. To build the action yourself, set the `CanonicalAction.sensitive` attribute to `True` for the same result.

Core does not pass marked actions to `core.observe_outgoing_action` observers, so the chat plugin does not add them to its context. Actions sent to a Generic bridge include the `sensitive` field in their JSON, and the bridge decides how to treat it. Pendo uses this method for Web login codes and widget tokens.

### Configuration methods

These methods give you the current plugin's settings, the time, and delivery targets:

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

| Method | What it does |
|---|---|
| `get_config()` | Reads one public setting for the current plugin |
| `get_secret()` | Reads one secret for the current plugin |
| `get_settings_snapshot()` | Returns read-only public settings and secrets from the same revision |
| `now()` | Returns the current time in the configured time zone |
| `timezone()` | Returns the configured time zone, `Asia/Shanghai` when `timezone` is not set |
| `callback_deadline()` | Returns the deadline for this call |
| `default_groups()` | Returns the default groups or the current scheduled task's target groups |
| `set_secret()` | Writes one secret under this plugin's own secrets, saved in `secrets.json` under `plugins.<plugin name>`. Missing levels in the path are created |
| `delete_secret()` | Deletes one of this plugin's secrets. Returns `True` if it existed and `False` otherwise |

Use dotted paths such as `provider.model` with `get_config()` and `get_secret()`. Paths start inside the current plugin's own settings, and the value returned is a copy. Both return `None` if the value does not exist. Each part of a `get_secret()`, `set_secret()` or `delete_secret()` path may contain only ASCII letters, digits, underscores, and hyphens. An invalid path raises `ValueError`. `set_secret()` and `delete_secret()` are on `PluginContext`, not on `PluginContextProtocol`.

```python
# Read this plugin's own public setting and secret by dotted path
model   = context.get_config("provider.model")
api_key = context.get_secret("provider.api_key")
```

`default_groups()` returns the current task's target groups in `broadcast` and `targeted` tasks, and an empty list in `reply` and `silent` tasks. In a command, it returns the current channel’s `default_group_ids`. Lifecycle calls (`init`, `shutdown`, `forget`, `owner_data`) have no current channel and get an empty list.

`callback_deadline()` uses the `asyncio` event loop's clock, `loop.time()`. Core sets the deadline from the plugin's execution time limit when the request starts waiting in the queue. If the call has not returned by then, Core cancels it and drops its result. The method returns `None` when the plugin has no time limit or the code is not running in a plugin call. Use it to work out how many seconds are left:

```python
import asyncio

# Compute how many seconds remain before Core's execution timeout fires
deadline  = context.callback_deadline()
remaining = None if deadline is None else deadline - asyncio.get_running_loop().time()
```

### `PluginSettingsSnapshot`

Read the service address and its credential from one settings snapshot so both belong to the same revision.

```python
# Take one snapshot so config and secrets stay on the same revision
settings = context.get_settings_snapshot()
config   = settings.plugin_config(context.plugin_name)
secrets  = settings.plugin_secrets(context.plugin_name)
```

| Property or method | Type | Description |
|---|---|---|
| `config` | `Mapping[str, Any]` | Public settings for the current revision |
| `secrets` | `Mapping[str, Any]` | Secrets for the current revision |
| `revision` | `int` | Version number of this snapshot. Public settings and secrets are updated together |
| `config_status` | `str` | State of the public configuration source |
| `secrets_status` | `str` | State of the secret configuration source |
| `plugin_config(plugin_name)` | `Mapping[str, Any]` | Public settings for the given plugin |
| `plugin_secrets(plugin_name)` | `Mapping[str, Any]` | Secrets for the given plugin |

Each status is `valid`, `missing`, `invalid`, or `unavailable`. A snapshot from your context contains only shared public fields, the current plugin's settings, and the part of `ai` the plugin needs to resolve its own routes: `ai.models`, and the `ai.routes` entries that are global or belong to the plugin. It never contains `ai.providers` or routes specific to another plugin. Both methods return an empty mapping for another plugin.

### `PluginPrincipal`

`PluginPrincipal` tells you what started this call and where it came from:

| Property | Type | Description |
|---|---|---|
| `kind` | `Literal["user", "scheduled_system", "lifecycle"]` | Source: a user (`user`), a plugin's scheduled task (`scheduled_system`), or lifecycle work (`lifecycle`). This page calls them user, system, and lifecycle principals |
| `channel_id` | `str` | Channel instance of a user principal. An empty string for system and lifecycle principals |
| `person_id` | `str` | A user principal's primary account, written `channel_id:peer_id` and resolved from the links when Core issued it. An empty string for other principals |
| `scope` | `str` | The scope key of the primary account. In a private chat it is the primary account's private scope, and in a group it is the group's scope. Use it as the key for personal and group data. An empty string for other principals |
| `conversation_scope` | `str` | The scope key of the conversation this message actually came from. It keeps the original channel, private contact or group and is not replaced by the primary account. An empty string for other principals |
| `user_id` | `PeerId \| None` | The user principal's user ID |
| `group_id` | `PeerId \| None` | The user principal's group |
| `is_bot_admin` | `bool` | Whether this person was a Bot administrator when Core issued the principal |
| `is_private` | `bool` | Whether the user principal came from a private chat |
| `group_role` | `Literal["owner", "admin", "member", "unknown"]` | This person's role in the current group |
| `delivery_targets` | `tuple[DeliveryTarget, ...]` | Proactive delivery targets checked by Core. For a user principal it is the conversation the message came from, and for a plugin's scheduled task it is the resolved target groups |
| `schedule_delivery` | `ScheduleDeliveryMode \| None` | Delivery mode of the plugin's scheduled task |
| `unattended` | `bool` | True for a user principal that Core issues for a person when there is no inbound message. This is an unattended principal. When a user's own scheduled task is due, Core issues their identity for the chat where the task was scheduled: the private-chat identity for a task scheduled in private chat, or their identity in the group for a task scheduled there, with `group_role` set to `unknown`. Bot administrator status comes from the configuration when Core issues it |

`DeliveryTarget(kind, target_id, channel_id)` identifies the original recipient. Use `private` or `group`, and put the channel-specific ID in `target_id`. Without `channel_id` it uses the current channel. Pass the saved channel explicitly in background jobs. It has three read-only properties: `scope` is the scope key of that conversation, `user_id` is the recipient in a private chat, and `group_id` is the group in a group chat. The other one is `None`. Compute storage keys with `format_scope` or use `principal.scope` for the current person or group.

`principal.is_system` identifies a system principal. `principal.can_manage_group(group_id)` checks whether the user is an owner or administrator of that group. It only works for the user's current group and returns `False` in private chats or for another group. Being a Bot administrator does not make it return `True`.

### Mute methods

Use these methods to pause ordinary smalltalk and automatic URL previews in a group. Commands and active sessions still work:

```text
context.mute_group(group_id: PeerId, duration_minutes: float) -> None
context.unmute_group(group_id: PeerId) -> bool
context.get_mute_remaining(group_id: PeerId) -> float
```

Group mutes apply to the current channel. `mute_group()` validates the peer ID and requires a positive finite duration in minutes. `unmute_group()` returns whether it removed a mute. `get_mute_remaining()` returns the remaining minutes or zero.

### Application operations

Use `context.get_command_catalog()` for the command catalog and `context.list_plugins()` for loaded plugin names. The Bot Core plugin provides `/help`, `/plugins`, `/reload`, `/metrics`, the mute commands, `/set_secret`, `/get_secret`, `/link` and `/unlink`. See the [Bot Core README (Chinese)](../../plugins/bot_core/README.md) for their permissions and scopes. `/reload` only displays instructions to restart the process.

See the [command entry index](09-plugins.md#command-entry-index) for the full list.

---

## Capability

`context.capabilities` exposes core capabilities for the current principal. Services from other plugins are in the read-only mapping `context.capabilities.services`. For example, `smalltalk` requests speech synthesis as follows.

```python
voice = context.capabilities.services.get("voice.synthesize_text")
if voice is None:
    return segments("现在不能合成语音")
audio = await voice({"text": "早上好"})
```

The service mapping holds only the services your plugin declared, that the current principal may call, and whose provider is loaded right now. Each lookup checks the current state: when the provider is not installed, failed to load, or has been unloaded, `get()` returns `None`. Use `context.capabilities.person_services` for per-person summaries; it also holds only entries whose provider is loaded. The `memory`, `companion` and `life_context` groups are issued when some plugin provides those services; check the service mapping to see whether the provider is loaded right now. Optional core capabilities have the value `None` when unavailable.

Each call through an entry you already have checks again: if the provider was unloaded since, the call raises `RuntimeError`; if the permission was revoked, it raises `PermissionError`. Handle exceptions unless the descriptions below say that failures return `None` or an error value.

### Basic state and AI

Every context created by the application has these three properties:

| Property | Purpose |
|---|---|
| `is_bot_admin` | Boolean showing whether the current user principal is a Bot administrator. Use it only for rules about a specific object, such as stopping someone else's task. Manifest declarations and Core decide command permissions |
| `is_system` | Boolean showing whether a system principal started this call |
| `ai` | A `core.sdk.capabilities.AIService` for the current plugin's AI routes. The route, provider, model, and credential settings determine whether a call can succeed |

### Capabilities provided by Core

First, declare the capability in the manifest's `capabilities`. Property and declaration names usually match. The exception is `scope_forget`, which uses `forget_scope`. Each capability also limits which plugins can request it. See [declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities).

In the table, “follows a command” means that Core provides the capability only if the current user can use that command in the current chat. Before every call, Core checks this again with the latest configuration. If they lose access, the call raises `PermissionError`.

| Property | Used by | What it does | When available |
|---|---|---|---|
| `secret_admin` | Bot Core | Manages global secrets with `get(path)` and `set(path, value)`. `set` only updates keys that already exist | Follows `/set_secret` |
| `identity_link` | Bot Core | `await identity_link(command, args)` runs `/link` and `/unlink` and returns `(reply text, claim code that must be delivered privately)` | User principals in private chats, not unattended principals |
| `channel_media` | XiaoQing Chat | `await get_message(message_id)` and `await get_image(*, file_id=None, file=None)` read media, `builtin_stickers`, `sticker_catalog` and `proxy_media_hosts` describe the adapter | Requires a declared capability and a channel with media support |
| `channel_actions` | XiaoQing Chat | `await channel_actions(action, params=None)` runs a raw channel action and returns the response, or `None` when the result is unknown | The channel supports administration and the user can use `/channel`. Core checks when issuing it and before every call |
| `inbound_backlog` | XiaoQing Chat | Looks up messages from the same person that are still waiting, as described below | User principals |
| `command_runner` | XiaoQing Agent | Runs published commands as the initiator, as described below | User principals |
| `local_tools` | XiaoQing Agent | Checks access with `local_tools()` before running local code or reading and writing files | Follows `/shell` |
| `user_schedules` | XiaoQing Agent | Manages the current user's own scheduled tasks, as described below | User principals, in private chats and in groups, including unattended principals |
| `scope_forget` | XiaoQing Chat's `/xc reset` | Forgets data for the current chat scope, as described below | Follows `/xc reset` in private chats and `/xc reset confirm` in groups |
| `web` | Pendo, XiaoQing Companion | Issues login codes and gives the page address, as described below | When the manifest's `web` has a `path` and the web service is on |

#### `inbound_backlog`

`context.capabilities.inbound_backlog()` returns messages from the current sender that have arrived in this chat but are not being handled yet. Each message may include `message_id`, `message`, `raw_message`, and `time`. It returns a tuple in arrival order. Messages from other people and chats are not visible, and entries older than 60 seconds are dropped.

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

`command_text` is the command to run. Core checks the initiator's access and chat type as if that person had sent the command. The other arguments are:

- `sender_name` is a display name. It does not affect permissions.
- `operation_id` identifies one call. Use different values for separate calls so plugins don't mistake them for retries.
- `request_texts` contains the initiator's own words. The command reads them from `context.request_texts`. Each item keeps at most 4000 characters, and only the latest 16 are kept.

Commands of the calling plugin itself are not run. The command cannot be empty or exceed 4000 characters. If set, `operation_id` must have 1 to 64 characters and use only ASCII letters, digits, `.`, `_`, and `-`. Invalid values raise `ValueError`. If the command returns `DeliverySegments`, `command_runner()` returns it unchanged. The caller settles its receipt based on the actual delivery. If the command stops at an interactive step that waits for a reply, Core ends that session, appends a note to the result and marks it `incomplete`, keeping the receipt.

In the `request.event` a command handler receives, `core.sdk.interfaces.COMMAND_RUNNER_EVENT_KEY` (`"_command_runner"`) is set when `command_runner` runs the command on someone's behalf. `command_request_texts(event)` returns the initiator's own words, and an empty tuple for any event that did not come from the runner, matching `context.request_texts`.

#### `user_schedules`

| Method | What it does |
|---|---|
| `await create(trigger, task, data)` | Creates a scheduled task in the current chat and returns the new entry. Raises `ValueError` with an explanation if its format or a count or interval limit is not allowed |
| `await entries()` | Lists the tasks the current user can see in this chat, in order of next run. In a private chat these are all of their tasks. In a group they are the ones created in that group |
| `await cancel(id)` | Deletes one of the tasks in `entries()`. Returns `False` if there is no such task |

Core uses the current user's primary account to set the task owner and the principal's chat to record where the task was created. Your plugin cannot change either. Each entry's `group` records the group it was created in: `None` for a private chat, or `{"channel_id", "group_id", "user_id"}` for a group. See [User scheduled tasks](03-plugin-development.md#user-scheduled-tasks) for trigger formats, limits, and what happens when a task is due.

#### `scope_forget`

`await context.capabilities.scope_forget()` asks Core to forget the scope of the current user's chat. It returns a `ForgetOutcome`:

- `failed`: Names of loaded plugins that did not clear their data this time. Core retries on a timer.
- `unloaded`: Names of plugins that are not loaded and have content in their data directories. They clear it the next time they load. Plugins that have never saved data are not listed.

It uses the permission of `/xc reset`, or `/xc reset confirm` in a group. Core checks it when providing the capability and before every call. See [`forget()`](03-plugin-development.md#forgetscope-context) for the cleanup rules.

#### `web`

| Member | Description |
|---|---|
| `url` | The address of this plugin's pages, ending in `/` or the plugin's path |
| `running` | Whether the login site is listening |
| `await issue_login_code()` | Issues a one-time login code for the current user. It raises `PermissionError` once the user principal is no longer valid. Send the code only to that person in private chat |
| `resolve_owner(account)` | The primary account that an account is linked to now |
| `cookie` | Attributes to use when a site writes its own cookies: `httponly`, `secure` and `samesite` |

This is `core.sdk.web.WebAccess`. See [Web interface](#web-interface-coresdkweb) for the page-side interfaces and [Plugin web pages](07-advanced.md#plugin-web-pages) for how page code gets the logged-in person.

### Capabilities provided by other plugins

Declare dependencies in `uses_services`. The table lists the keys and inputs for `await context.capabilities.services[name](payload)`. The `memory`, `companion` and `life_context` groups also expose named methods.

| Service or group | Consumer | Input and purpose | Conditions |
|---|---|---|---|
| `codex.enqueue_arxiv_summary` | arXiv Filter | `{"date": date, "links": links}` queues a summary | System or user with `/codex` access |
| `voice.synthesize_text` | Smalltalk | `{"text": text}`, returns audio segments or `None` | Any principal |
| `chat.reply` | Smalltalk | `{"text": text}`, returns reply segments | Any principal |
| `agent.handle_turn`, `agent.report_delivery`, `agent.schedules` | Chat | Delegate a turn, report delivery or read schedules | User |
| `codex.agent_task` | Agent | `prompt`, a required `timeout_seconds` in (0, 86400] and an optional `cwd` | `/codex` access |
| `codex.travel_postcards` | Life | `prompt` and `references` return travel images and text | System |
| `qingssh.agent_command` | Agent | `{"op": "list"}` or `op="run"` with `server`, `command` and a required `timeout_seconds` in (0, 86400] | `/ssh` access |
| `chat.history` | XiaoQing Agent uses XiaoQing Chat | Reads the current chat's history, as described below | User principals |
| `chat.finish_text`, `chat.redact` | XiaoQing Agent uses XiaoQing Chat | Finishes what the agent sends on its own, and hides credentials in the current chat's history, as described below | User principals |
| `agent.overview`, `agent.decide_approval`, `agent.cancel_schedule` | Companion | Owner tasks, approvals and cancellation, as described below | Attended private chat |
| `arxiv.feedback`, `chat.rhythm` | XiaoQing Companion uses arXiv Filter and XiaoQing Chat | Gets two summaries of the current scope for `/companion status`, as described below | User principals |
| `person_services` | Companion | `arxiv.feedback` and `agent.summary` for one person | Private scope |
| `pendo.day_summary` | XiaoQing Companion uses Pendo | Checks a private-chat person's plans for today, as described below | Any principal, including system principals |
| `pendo.current_items` | XiaoQing Memory uses Pendo | Reads the initiator's own upcoming events and to-dos, as described below | User principals in private chats, including unattended principals |
| `pendo.secretary_capture` | WeChat Secretary uses Pendo | Checks when the owner is busy, and records tasks and events, as described below | System principals |
| `chat.ledger_switched` | XiaoQing Companion uses XiaoQing Chat | Tells chat that a ledger was switched on or off, as described below | Any principal, including system principals |
| `chat.urgent_offer` | XiaoQing Companion uses XiaoQing Chat | Tells chat about an urgent item, as described below | Any principal, including system principals |
| `life_context` | XiaoQing Chat uses XiaoQing Life | Reads XiaoQing's own online life, as described below | Including system principals. User identity does not affect access |
| `chat.day` | XiaoQing Life uses XiaoQing Chat | Reads the small events of one of XiaoQing's days and where the things she has on hand stand, as described below | Any identity, including system principals |
| `memory` | XiaoQing Chat, Agent, Life, and Companion use XiaoQing Memory | Reads, writes, or views the unified memory, as described below | Any principal, including system principals |
| `companion` | Uses XiaoQing Companion | Reads and writes XiaoQing's proactive material ledger, as described below | Any principal, including system principals |

#### `agent.handle_turn`

| Method | What it does |
|---|---|
| `context.capabilities.services["agent.handle_turn"](turn)` | Asks the agent whether to take over. With `phase` set to `decide` in `turn` it only decides, with `act` it runs using that decision, and without `phase` it does both at once. A result of `None` means chat continues normally |
| `context.capabilities.services["agent.report_delivery"]({"task_id": task_id, "delivered": delivered})` | Tells the agent whether the current reply was sent. Pass `True`, `False`, or `None` for `delivered` |
| `context.capabilities.services["agent.schedules"]({})` | Lists the scheduled tasks the speaker can see in the current chat: all of theirs in a private chat, or the ones they created in this group. Each item has the task in `task`, the next run's Unix time in seconds in `next_run_at`, and the repeat schedule in `repeat`. It returns an empty list when the agent is off |

Await all three methods.

#### `chat.history`

`await context.capabilities.services["chat.history"](payload)` only reads the initiator's current chat. These fields are optional:

- `query` and `sender`: Filter by text or sender.
- `count`: Number of messages to read, from 1 to 50. The default is 20, which is also used for out-of-range values.
- `before`: Search before this message or page cursor.
- `images_only`: Set this to `True` to read only messages with images.

The result includes the scope key `chat`, `messages`, `total`, `matched`, `earlier`, and a `before` value for the next page. If the page cursor is invalid, it has only `chat`, `total`, `matched` (0), an empty `messages`, and an `error` that gives the reason.

#### `chat.finish_text` and `chat.redact`

Both services work only on the initiator's current chat. The chat comes from `context.principal`, and the caller cannot choose it:

- `await context.capabilities.services["chat.finish_text"]({"text": text})` returns `{"text": finished text}`. Chat checks the text against this chat's recent history and runs it through the function that finishes chat replies: it removes stray words carried at the end of a sentence, a leading “你：” or character name added by mistake, surrounding quotes, an unpaired `【` or `】`, and extra whitespace, and it drops the tilde or emoji when her last few messages already used one. It also removes any sticker marker she wrote and a sticker name typed as text at the end of a sentence, so the result is text only, and it is an empty string when nothing else is left. A text of up to 80 characters also loses a single full stop at the end of a line. The agent uses it for what it sends back to the chat on its own: background results, scheduled reports, and progress. A missing or empty `text` raises `ValueError`.
- `await context.capabilities.services["chat.redact"]({"values": values})` replaces these texts with `〔已隐去〕` wherever they appear in this chat's history and saves it. It replaces the same texts in the events and note operations that are waiting to be pushed to unified memory. It returns nothing. `values` is a list of strings of at least 6 characters each (`core.shared.text.MIN_REDACT_CHARS`), and anything else raises `ValueError`. The agent calls it after running a command with [arguments that carry credentials](03-plugin-development.md#arguments-that-carry-credentials).

#### `agent.overview`

`await context.capabilities.services["agent.overview"]({})` returns this person's private-chat tasks, pending approvals, and scheduled tasks. It returns `None` when the agent is off. The result has four parts:

- `running`: Tasks that are running.
- `recent`: Recently finished tasks.
- `approvals`: Items waiting for this person's approval, each with the full action in `what`.
- `schedules`: Their scheduled tasks. Each one has `id`, `task`, the next run time `next_run_at` in Unix seconds, how it repeats in `repeat`, and `where`. For a task scheduled in a group, `where` says which group it runs in. For one scheduled in a private chat, it is an empty string.

The XiaoQing Companion web page also uses two other methods:

- `await context.capabilities.services["agent.decide_approval"]({"id": id, "approve": approve})` approves or rejects a pending item. If approved, the agent runs the stored action without changing its arguments. On success, it returns `{"state", "text"}`. If the item does not exist or has expired, or the agent is unavailable, it returns `{"error": description}`.
- `await context.capabilities.services["agent.cancel_schedule"]({"id": id})` deletes one of the person's scheduled tasks and returns `{"cancelled": bool}`.

The mapping contains only declared and authorized keys.

A plugin that provides a service can read its payload with two functions from `core.sdk.capabilities`. `service_text(fields, name) -> str` returns a required, non-empty string with surrounding whitespace removed, and raises `ValueError` when it is missing. `service_timeout(fields, maximum) -> float` returns `timeout_seconds`, which must be greater than 0 and at most `maximum`, and raises `ValueError` otherwise.

#### `arxiv.feedback` and `chat.rhythm`

- `await context.capabilities.services["arxiv.feedback"]({})` returns `{"relevant", "irrelevant"}` with the number of papers in each group.
- `await context.capabilities.services["chat.rhythm"]({})` returns `{"messages", "hours"}` with the recorded message count and the hours when people usually talk.

The plugin that owns the data gets the scope from the user principal. The caller cannot choose it.

#### `person_services`

- `await context.capabilities.person_services["arxiv.feedback"](scope)` returns the paper counts `{"relevant", "irrelevant"}`.
- `await context.capabilities.person_services["agent.summary"](scope)` returns the counts `{"schedules", "approvals"}`, or `None` when the agent is off.

Any principal can call them, but `scope` must be a private scope such as `u-2-qq-gezdg`. Any other value raises `ValueError`. Core issues this person's current unattended private principal, then uses it to call the plugin that owns the data. Based on that principal, the plugin returns only the person's own data.

#### `pendo.day_summary`

`await context.capabilities.services["pendo.day_summary"]({"scope": scope})` checks today's events and to-dos for the private-chat person given by `scope` (for example `u-2-qq-gezdg`). It returns `{"date", "event_count", "upcoming", "open_tasks", "overdue_tasks", "busy_now", "next_event_in_minutes"}`. `busy_now` is true during an event or when the next one starts within 30 minutes. `next_event_in_minutes` is the number of minutes until the next event, or `None` if nothing else starts today. An invalid `scope` returns `{"error": description}`.

#### `pendo.current_items`

`await context.capabilities.services["pendo.current_items"]({})` returns `{"items": [...]}` with the initiator's own upcoming events and to-dos. It returns `{"error": "private_scope_required"}` when the initiator is not in a private chat, and `{"error": "database_unavailable"}` when the database cannot be read.

#### `pendo.secretary_capture`

`await context.capabilities.services["pendo.secretary_capture"]({"scope": scope, "action": action, ...})` reads and writes the ledger of the private-chat person given by `scope`. It returns `{"status", "summary"}`, where `summary` is a sentence you can show as is. `title` names the item, and `start` and `end` are written as `YYYY-MM-DDTHH:MM` in the person's timezone:

| `action` | Fields | Possible `status` |
|---|---|---|
| `query` | Optionally `start` and `end`. Without them, it lists upcoming plans | `ok`, `conflict` |
| `todo` | `title`, optionally `start` (the planned date) and `end` (the deadline) | `created`, `duplicate` |
| `event` | `title`, `start`, `end` | `created`, `duplicate`, `conflict` |

Missing or malformed fields return `invalid`. The duplicate check, the conflict check, and the write happen in one transaction.

#### `chat.ledger_switched` and `chat.urgent_offer`

After changing a ledger's switch, Companion calls `await context.capabilities.services["chat.ledger_switched"]({"scope": scope, "on": on})`. `scope` is a private or group scope key (for example `u-2-qq-gezdg` or `g-2-qq-gq2tm`), and `on` is the new state. Chat immediately starts or stops recording that chat's rhythm.

When a ledger accepts high-importance or soon-due material, Companion calls `await context.capabilities.services["chat.urgent_offer"]({"scope": scope, "offer_id": offer_id})`. Chat checks as soon as it can whether it should start a conversation. Both calls raise an exception if the chat plugin is absent.

When the `scope` in a payload is a private scope, Core first replaces it with the scope of that person's current primary account, then passes it to the provider.

#### `life_context`

`await turn_context(payload)` returns material for the current chat turn. `await export_memes(payload)` returns one page of meme images for chat to import. Both return `None` when nothing is available. The data is only about XiaoQing herself. Without declaring `life.export_memes`, the method does not exist and accessing it raises `AttributeError`, as with `memory`.

#### `chat.day`

`await context.capabilities.services["chat.day"]({"day": day})` returns XiaoQing's offline life for the day `day`. Write `day` as `YYYY-MM-DD`. It follows her own days, so it is the date that `day_key()` in [Persona card](#persona-card-coresdkpersona) gives. The result has two parts:

- `events`: the small events of that day that have already happened by now. Each has the clock time `at` (`HH:MM`), `text`, and `detail`. The list is empty when no events were planned for that day.
- `pursuits`: where the things she has on hand stand right now. Each has `name` and `progress`. They do not depend on `day`.

XiaoQing Life calls it before each browsing session, before running `/life watch`, and before writing the journal: `pursuits` follow the persona in its prompts, and `events` are material for the journal entry. When it writes the journal, `day` is the day the entry is about, which can be today or the previous day it is catching up on. The data is only about XiaoQing herself, and user identity does not affect access.

#### `memory`

`record`, `recall`, `search`, and `page` each take a payload mapping and return a mapping or `None`. All four return `None` if the memory plugin is disabled. On an internal error, `recall`, `search`, and `page` also return `None`, while `record` returns `{"error": "failed"}` so the caller knows nothing was written this time. An invalid scope or payload returns a mapping with `error`. Await all four methods.

- XiaoQing Chat, Agent, and Life can use the read and write methods they declare.
- XiaoQing Companion uses `page` to view the page for the user principal's scope. `page` works only for user principals.
- `recall` only reads and changes no record. `note_ids` in its result lists the notes it actually used. Once a message carrying that content is confirmed as sent, the caller marks them as used with `{"op": "use", "ids": note_ids}` in the `ops` of `record`. A message that is never sent marks nothing.
- When recalling for a reply in a group, the caller can list a few other people in the conversation in `others` of `recall`, each as `{"user_id", "name"}`. `blocks["others"]` in the result holds their short pages in that group.
- `redact` in `record` is a list of texts to hide. It can have any number of items, each of at least 6 characters (`core.shared.text.MIN_REDACT_CHARS`). Wherever they appear in what is already stored for the scope, they are replaced with `〔已隐去〕`: the text and extra fields of events, the text, quote, and extra fields of notes, and the brief and lines of pages. The events and operations in the same request are replaced the same way, and `redacted` in the result is the number of records changed. Only a caller that can write events to the scope may send it. If its format is wrong, the whole request is rejected with `{"error": "bad_redact"}` and nothing is written.

Core provides only methods declared in `uses_services`. Undeclared methods don't exist, and accessing one raises `AttributeError`. For the other payload fields, see [XiaoQing Memory (Chinese)](../../plugins/xiaoqing_memory/README.md).

#### `companion`

These methods each take a payload mapping and return a mapping. Await every call:

| Methods | Who can use them | Purpose |
|---|---|---|
| `offer`, `retract` | Any plugin that declares the service | Offer material, or withdraw your own material |
| `material`, `context`, `claim`, `report_outcome`, `enabled_scopes` | XiaoQing Chat | Get ranked material, read a state snapshot, claim an item before sending, report the result, and list enabled ledgers |

If a payload is malformed, the ledger returns `{"error": description}`. The source of an item is the calling plugin's name, which Core provides. To offer material, use `offer_material()` described above. It also handles timeouts and missing ledgers. `available()` returns `True` while the ledger service can be called, and `has_companion()` uses it.

### AI Capability

`complete()` uses one of your plugin's AI routes to call a model. It retries as configured and can use a fallback model when allowed:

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

Most calls only need `route` and `messages`. Keep regular sampling and timeout settings in the route, and pass arguments only when a task needs different values. A value is taken from the call arguments first, then from the route in the main configuration, then from the defaults the plugin declared with `declare_route_defaults()`, and finally from Core's defaults. See [plugin route](06-configuration.md#plugin-route) for ranges and defaults. Replace `chat` below with a route already configured for your plugin:

```python
from core.sdk.ai import AIConfigError, AIRequestError
from core.sdk.plugin_base import segments

# Handle configuration errors and upstream request failures separately for clear user feedback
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

Keep these rules in mind:

- `required_modalities` lists the input types your messages use, from `text` and `image`. If any model selected from the route does not support them, the call raises `AIConfigError`.
- `pinned_model` uses exactly one model and never tries another. It can be a model reference written in the route, or an alias from `ai.models`, optionally ending in `@<thinking level>`, such as `gpt-terra@medium`. If it is neither, or the model has no key, the call raises `AIConfigError`.
- `extra_payload` adds other request fields. It cannot change the model, messages, `stream`, sampling settings, output limit, or tool fields. Using one of these fields raises `AIConfigError`.
- `adapt_messages` is an async function. It receives the messages and the current model's supported modalities, then returns the messages to send. Core calls it once before trying each model. It does not call it again when retrying the same model.
- A missing route, an invalid route or model setting, or a numeric argument outside its range raises `AIConfigError`. Core does not check the contents of `messages` and sends them as they are.
- A failed model request raises `AIRequestError`. Check its `category` for the error type and its `status` for the HTTP status code (`None` when there is none). If the call runs past the route's total time limit, the category is `route_timeout`.
- If the shared HTTP session is unavailable, the call raises `RuntimeError`.

Core calls `openai`-family models through the Responses API and converts the response to the Chat Completions shape (see [Thinking level](06-configuration.md#thinking-level)), so the structure of `response` is the same for every API. `choices[0].message` holds `content` and `tool_calls`. `finish_reason` is `length` when the output hits the `max_tokens` limit after some text or a tool call has arrived. If nothing has arrived, the call fails with `empty_response`. `usage` holds `prompt_tokens`, `prompt_tokens_details.cached_tokens`, `completion_tokens`, `completion_tokens_details.reasoning_tokens`, and `total_tokens`. Pass tool definitions in the Chat Completions format. Optional parameters stay optional.

An assistant message that came through the Responses API has one more key, `reasoning_items` (the constant `core.sdk.ai.REASONING_ITEMS`). Its value is `{"model": upstream model name, "items": [encrypted reasoning item, …]}`. A plugin that sends the history back to the model, such as a multi-step call with tools, must keep this key on the message. Core sends the reasoning items back only when the request goes to the same upstream model, and a request to `/chat/completions` never carries the key. When such a request has tools, and the target model has thinking on or the history already contains `reasoning_content`, Core adds an empty `reasoning_content` to every tool-call message that lacks one, because DeepSeek's thinking mode requires the key on these messages. The same history can therefore continue across models in a route that use different APIs.

`list_models()` returns the models that have keys, in route order:

```text
context.capabilities.ai.list_models(
    route: str,
    *,
    pinned_model: str | None = None,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]
```

It skips providers without keys. It raises `AIConfigError` if the route is invalid, any model in the route does not support `required_modalities`, or none of its models has a key. It never filters models by modality. With `pinned_model`, it checks and returns only that model, following the same rules as the `complete()` argument. It reads only the configuration and sends no request, so you can use it to confirm that a model is configured and has a key before you save a user's choice.

`transcribe()` sends audio to the speech transcription endpoint (`/audio/transcriptions`) of the models in a route and returns the text:

```text
await context.capabilities.ai.transcribe(
    route: str,
    audio: bytes,
) -> str
```

The audio is MP3. It must not be empty and can have up to 25,000,000 bytes. Silent audio may return an empty string. A bad size or route configuration raises `AIConfigError`. A failed request raises `AIRequestError`.

`embed()` sends several texts to the embedding endpoint (`/embeddings`) of the models in a route and turns each into a vector:

```text
await context.capabilities.ai.embed(
    route: str,
    texts: Sequence[str],
    *,
    dimensions: int | None = None,
) -> list[list[float]]
```

Pass 1 to 64 texts at a time (`core.sdk.ai.MAX_EMBED_TEXTS`). The result has one vector per text, in the same order as `texts`. `dimensions` asks the endpoint to shorten the vectors to that many dimensions. Leave it out for a model that can't do that. An unconfigured route or a wrong number of texts raises `AIConfigError`. A failed request, or a response with the wrong number of vectors or invalid ones, raises `AIRequestError`. Timeouts, retries, and fallback models follow the same rules as `complete()`.

### AI exceptions and route declarations

The three exceptions in `core.sdk.ai` all inherit from `RuntimeError`. `AIError` is the base class, `AIConfigError` means the registry, route or credentials are invalid, and `AIRequestError(category, *, status=None)` means a remote request failed. The text of an `AIRequestError` never contains a URL, key or response body.

| Interface | Description |
|---|---|
| `declare_route_defaults(plugin_name, routes)` | A plugin declares default call arguments for each of its routes when it is imported. `routes` is `{route name: {argument: value}}`. The arguments can only be `temperature`, `top_p`, `max_tokens`, `timeout_seconds`, `total_timeout_seconds`, `max_retry`, `retry_interval_seconds`, `fallback_on` and `request_defaults`, and any other argument raises `AIConfigError`. Which models to use can only be set in the main configuration. Declaring again for the same plugin replaces the whole set |
| `resolve_route_config(config, plugin_name, route_name) -> AIRouteConfig` | Resolves a route from the main configuration, so a plugin can plan its own budget from the route's timeouts. `config` can be the plugin's own settings view, `settings.config`. `AIRouteConfig` has the fields `plugin`, `name`, `model_names` (the model references as written in the route), `fallback_on`, `request_defaults`, `temperature`, `top_p`, `max_tokens`, `timeout_seconds`, `total_timeout_seconds`, `max_retry` and `retry_interval_seconds`. Their defaults are in [Plugin route](06-configuration.md#plugin-route) |
| `route_configured(context, route_name) -> bool` | Whether `ai.routes` in the main configuration sets models for this route of the current plugin. Both the plugin-specific `<plugin name>.<route_name>` and the global `<route_name>` count. When neither is set, the plugin can skip calling that route instead of waiting for `AIConfigError` |
| `route_in_config(config, plugin_name, route_name) -> bool` | Answers the same question as `route_configured()` from a configuration mapping, for code that has no Context, such as code that loads a plugin's settings |
| `REASONING_ITEMS` | The key `"reasoning_items"` that holds Responses reasoning items on an assistant message. See [AI Capability](#ai-capability) |
| `without_reasoning_ciphertext(messages) -> list[dict[str, Any]]` | Returns a copy of the messages whose reasoning items have no `encrypted_content`. Only the upstream service can read that ciphertext, and it takes about 110 characters per reasoning token. Use this function when you save messages as a record |

### Image transcription

Use these interfaces to give images to a model that may not accept them. `ImageEvidence` lets generation and review in the same turn share the images and the transcription. The images are read once and transcribed at most once per turn:

| Interface | Description |
|---|---|
| `await load_image_evidence(ai, paths, *, description_available) -> ImageEvidence \| None` | Reads up to 4 images, at most 6 MiB once encoded. Images that cannot be read or fail validation are skipped. It returns `None` when no image is usable. `description_available` is true when the original message already has a text description |
| `await image_message_adapter(ai, paths, anchor, *, description_available) -> ImageAdapter \| None` | Builds on `load_image_evidence()` and returns an adapter you can pass to `complete(adapt_messages=...)`. `anchor` is the message to attach the images to, and it must be the same object as in the `messages` list |
| `await evidence.text(*, fresh=False) -> str` | Transcribes the images with the `vision` route. It returns an empty string when a description already exists and `fresh` is false, or when transcription fails |
| `evidence.adapter(anchor) -> ImageAdapter` | Builds an adapter for one message. After the route first succeeds, `adapter.mode` tells what the last target actually received: `pixels` for the images themselves, `text` for the transcription, and an empty string when the message was not changed |
| `image_data_url(path) -> str` | Validates a still image (at most 8 MiB and 20 million pixels), shrinks it when its long edge exceeds `MAX_IMAGE_EDGE` (2048) or it is over 1 MiB, and encodes it as a `data:` URL. An invalid image raises `ImageValidationError` |

### `AIModelInfo`

`list_models()` uses this type to describe an available model:

| Property | Type | Description |
|---|---|---|
| `name` | `str` | The model reference as written in the route or in `pinned_model`, such as `gpt-terra@medium` |
| `provider` | `str` | Provider name |
| `model` | `str` | Model name sent to the provider |
| `modalities` | `tuple[str, ...]` | Input types the model accepts: `("text",)`, or `("text", "image")` when it accepts images |

### `AICompletionResult`

When `complete()` succeeds, it returns these values:

| Property | Type | Description |
|---|---|---|
| `response` | `dict[str, Any]` | Response object in the Chat Completions shape. Core converts a Responses API result to this shape |
| `profile` | `str` | The model that succeeded, written like `AIModelInfo.name` |
| `finish_reason` | `str` | Why the model stopped |
| `content` | `str` | Text from a common Chat Completions response. An empty string when there is no text |

Use `content` if you only need text. Read `response` for tool calls and other structures.

### `first_json_object()`

`first_json_object()` finds the first JSON object in a model's output:

```text
from core.sdk.ai import first_json_object

first_json_object(text: str) -> dict[str, Any] | None
```

Models often add an explanation around JSON or put their answer in a ``` code fence. The function checks each complete fenced block first. If none contains an object, it removes fence markers from the beginning and end, then searches the whole text. It tries to parse from each `{` and returns the first object. If there isn't one, it returns `None` and your code decides what to do.

```python
from core.sdk.ai import first_json_object

answer = first_json_object('结果是：{"score": 8}')
score = None if answer is None else answer.get("score")  # 8
```

---

## Personal data migration (`OwnerMigration`)

When accounts are linked or the primary account changes, Core makes every plugin that declares `owner_data` migrate that person's data in one transaction. The plugin entry is `def migrate_owner(migration, *, context) -> int`. It runs in a worker thread and returns the number of records of the secondary account. See [personal data ownership in the plugin guide](03-plugin-development.md#personal-data-ownership) for the steps and merge rules. `core.sdk.interfaces` provides `OwnerMigration` and the hook type `OwnerHook = Callable[[OwnerMigration], int]`.

| Member | Description |
|---|---|
| `alias`, `primary` | The account being merged in and the primary account after the merge. When the primary account changes, `alias` is the previous primary account |
| `source_scope`, `target_scope` | The private scope keys of `alias` and `primary` |
| `merge` | When true, the user confirmed merging the data on both sides with `--merge`. When false, the plugin only reads and returns the number of records `alias` already has, and if that number is not zero Core refuses the link and suggests `--merge` |
| `switching` | When true, the two accounts already belong to the same person and only the primary account changes |
| `conn` | The `sqlite3.Connection` used by the linking transaction |
| `locks` | An `ExitStack` that holds every lock taken during the migration |
| `loop` | The application's event loop |
| `files` | `dict[Path, bytes \| None]` of files staged by `stage()`. A value of `None` means delete |
| `after` | `list[Callable[[], None]]` called in order after the transaction commits. Use it to refresh caches, and make each callback safe to repeat |
| `hold_async(lock)` | Acquires the plugin's `asyncio.Lock` in the event loop and releases it when the migration ends. It raises `ValueError` if the lock is already held |
| `attach(schema, path)` | Attaches the plugin's SQLite database to the linking transaction. Its journal mode must be `delete`, `truncate` or `persist`. A missing file or an invalid name raises `ValueError` |
| `stage(path, data)` | Stages a file to write, or to delete when `data` is `None`, and locks that path. All files are written together after every check passes |
| `json(path, value)` | Stages `value` as JSON at `path` |

When the migration hits a conflict, raise `ValueError`. The message goes back to the user and the whole link is cancelled.

---

## Web interface (`core.sdk.web`)

These are the interfaces plugin web pages use. See [Plugin web pages in Advanced topics](07-advanced.md#plugin-web-pages) for how to declare pages and get the logged-in person.

| Interface | Description |
|---|---|
| `web_visitor(request) -> WebVisitor \| None` | Requests in the login site use it to get the logged-in person, or `None` when nobody is logged in. Public sites have no login, so do not call it there |
| `WebVisitor` | A person logged in to the pages. Identity comes only from the login session. Attributes: `account` (the account used to log in), `owner` (the primary account that owns the data, resolved from the current links on every request) and `csrf_token`. `await run(work)` runs `work(context)` with the same `context` the person would get messaging the plugin privately right now, and it finishes even if the page disconnects |
| `WebAccess` | The capability a plugin gets as `capabilities.web`. See [`web`](#web) for its fields |
| `CSRF_HEADER` | The header that carries the token on write requests, `"X-CSRF-Token"` |
| `csrf_token(session_id) -> str` | The anti-forgery token computed from a session ID |
| `csrf_accepted(request, expected) -> bool` | Read requests (`GET`, `HEAD`, `OPTIONS`) pass. Write requests need the right token |
| `SHARED_ASSETS` | A Starlette `Mount("/shared")` that serves the pixel font and `theme.css` shared by the pages |
| `SITE_HEADERS` | Default response headers for sites, `{"Cache-Control": "no-cache"}` |
| `ResponseHeaders(site, headers)` | ASGI middleware that adds headers the site did not set |
| `public_site(site) -> ASGIApp` | Wraps a plugin's ASGI app as a public site: it mounts `SHARED_ASSETS` and adds `SITE_HEADERS`. Core wraps public sites on their own ports this way, and a plugin can use it to preview its own pages |

---

## Command catalog types

### `CommandCatalogNode`

`CommandCatalogNode` describes a command's usage, permissions, and subcommands. Core builds the command catalog after checking each manifest. A published catalog never changes in place. Help, export, permission checks, and plugin calls all use it.

| Property | Type | Description |
|---|---|---|
| `code` | `str` | Stable command code that does not depend on triggers or aliases |
| `plugin` | `str` | The owning plugin's name in its manifest |
| `path` | `tuple[str, ...]` | Canonical names from the root command to this node |
| `name` | `str` | This node's canonical name |
| `aliases` | `tuple[str, ...]` | This node's aliases |
| `help_text` | `str` | Short help |
| `usage` | `str` | Full usage |
| `match_mode` | `str` | `prefix` or `exact` |
| `permission` | `str` | `public`, `bot_admin`, or `group_admin` |
| `contexts` | `tuple[str, ...]` | Where it can be used: `private` and `group` |
| `examples` | `tuple[str, ...]` | Valid examples |
| `invalid_examples` | `tuple[str, ...]` | Invalid examples |
| `children` | `tuple[CommandCatalogNode, ...]` | Direct subcommands |
| `effect` | `str \| None` | What the command does: `read` / `write` / `send` / `delete` / `execute`. If a node without subcommands does not declare it, it inherits its parent's value. A node with subcommands uses only its own value. It is `None` when undeclared |
| `list_in_agent` | `bool` | Whether the command appears in the agent's command list |
| `secret_args` | `int \| None` | The position of the first argument that is a credential; everything from there to the end of the line is one. Arguments are separated by whitespace and counted from 1. Only the node's own declaration counts, and an undeclared node has `None`. See [Arguments that carry credentials](03-plugin-development.md#arguments-that-carry-credentials) |
| `shortcuts` | `tuple[str, ...]` | Top-level shortcut words that lead straight to this node. A root command has none. See [Shortcuts](03-plugin-development.md#shortcuts) |

```text
node.walk() -> tuple[CommandCatalogNode, ...]
node.resolve_child(token: str) -> CommandCatalogNode | None
node.to_dict() -> dict[str, Any]
```

- `walk()` returns this node and every node below it in catalog order.
- `resolve_child()` finds a direct child by its canonical name or alias, or returns `None` if it doesn't exist.
- `to_dict()` returns the public catalog, including all child nodes, in a form you can serialize directly to JSON. `help`, `match`, and `subcommands` match the properties `help_text`, `match_mode`, and `children`. Other keys use the same names as their properties, and `list_in_agent` is left out.

### `CommandInvocation`

`CommandInvocation(root, chain, remainders)` records the command path Core matched and the text left after each level:

| Property or method | Type | Description |
|---|---|---|
| `root` | `CommandCatalogNode` | Top-level command node |
| `chain` | `tuple[CommandCatalogNode, ...]` | Matched nodes, from root to leaf |
| `remainders` | `tuple[str, ...]` | Text left after matching each level |
| `node` | `CommandCatalogNode` | The deepest match |
| `arguments` | `str` | Business arguments after the deepest match |
| `remainder_after(depth)` | `str` | Text after a given level. The root's `depth` is 0. An out-of-range level raises `IndexError` |

### Resolving command paths

These functions in `core.sdk.router` let a plugin reuse Core's parse result:

| Interface | Description |
|---|---|
| `resolve_context_command_invocation(context, code, args) -> CommandInvocation \| None` | Gets the command path of this call. If the Dispatcher already parsed it, it reuses that result. When a handler is called directly, it parses with the same catalog. It returns `None` if the catalog cannot be read |
| `get_context_command_root(context, code) -> CommandCatalogNode \| None` | Gets the catalog node of a root command. Write `code` as `"<plugin name>.<command name>"` |
| `resolve_catalog_invocation(root, args) -> CommandInvocation` | Starting at `root`, matches the longest chain of subcommands by whitespace and keeps the text left after each level. It stops at an `exact` command that still has text after it |
| `resolve_command_text(catalog, text) -> CommandInvocation \| None` | Resolves a command text without its prefix against the whole catalog. The first word can be a root command's name or alias, or a shortcut of any node, all case-insensitive. A shortcut resolves to the same node as the full path. Returns `None` when the first word is not an entry word |
| `subcommand_name(node, word) -> str` | The canonical name of the direct subcommand of `node` that `word` names, by name or alias, in any case. It returns an empty string when `word` is not a subcommand or `node` is `None` |
| `format_command_catalog(root, *, title) -> str` | Renders a catalog subtree as readable help, keeping every command code and usage. A node gets one more line each for its aliases, its shortcuts, and a restricted permission or context |

### `resolve_context_subcommand()`

`resolve_context_subcommand()` gives you the first-level subcommand Core has already checked, along with its arguments:

```text
from core.sdk.router import resolve_context_subcommand

resolve_context_subcommand(context, code: str, args: str) -> tuple[str, str]
```

Write `code` as `"<plugin name>.<command name>"`. If there is no matching subcommand, or the command catalog cannot be read, the subcommand name is empty and whitespace is removed from both ends of `args`.

```python
from core.sdk.router import resolve_context_subcommand

subcommand, arguments = resolve_context_subcommand(context, "greet_demo.greet_demo", request.args)
```

> [!WARNING]
> Don't split the text again yourself to choose a subcommand with different permissions. If your parser gives a different result, you may enter a branch whose permissions Core has not checked.

### `command_access()`

`command_access()` decides whether someone can use a command in the current private chat or group. The whole project uses this one check:

```text
from core.sdk.router import command_access

command_access(node, principal, *, is_bot_admin=None) -> str | None
```

It checks the command's `permission`, then its `contexts`:

| Return value | Meaning |
|---|---|
| `None` | Allowed |
| `"bot_admin"` | Bot administrator access is required |
| `"group_admin"` | Permission to manage the current group is required |
| `"context"` | The person has permission but cannot use the command in this chat |

If you pass `is_bot_admin`, it replaces the administrator status saved when Core issued the principal. Long tasks can use this to check the current configuration. Command execution, session continuation, capabilities based on command permissions, and the agent's command list all use this function.

```python
from core.sdk.router import command_access

# Collect every command node the current principal is allowed to invoke
available = [
    node
    for root in context.get_command_catalog()
    for node in root.walk()
    if command_access(node, context.principal) is None
]
```

---

## Send receipts (`core.sdk.delivery`)

Suppose your plugin needs to mark a reminder as sent. If it changes the state first and sending then fails, the reminder is lost. A send receipt lets your plugin wait for the actual result before it updates the state:

| Interface | Description |
|---|---|
| `DeliveryReceipt(*, commit, rollback, unknown)` | Receipt for one logical reply. Pass all three arguments by keyword. Each is a synchronous or asynchronous function without arguments. It calls `commit` after every physical message is confirmed, `rollback` when nothing was sent, or `unknown` when the result is unknown or only part of the message went out. It settles at most once, and an exception in a callback is only logged. When Core splits a long message, every part must be sent for it to succeed. When Core settles a receipt, the callbacks run in the channel context of the action, even if settlement happens outside the task that handled the event. A receipt is read and written only on the event-loop thread |
| `await receipt.record(delivered)` | Records a transport result: `True`, `False`, or `None` for unknown. The first failure or unknown result settles it, and success waits for every physical message |
| `receipt.message_ids` | IDs of the physical messages confirmed as sent, in sending order. It includes every part of a long reply and can be read in the commit callback. When the result is unknown, it may be empty or incomplete |
| `receipt.resolved` | Whether the receipt is settled |
| `DeliverySegments(values, receipt=None, *, outcome=None)` | Message segments with a receipt. When a plugin entry returns them, Core settles the receipt based on the actual result. The receipt and command outcome are in `delivery_receipt` and `command_outcome` |
| `CommandOutcome(state, next_command="", result_text="", has_more=None, page=None, confirmation_command="", record_id="")` | Command status and results that code can read. It is sent through the `outcome` of `DeliverySegments`. The next table explains its fields |
| `merge_delivery_outcomes(outcomes)` | Combines delivery results from several parts. It is `False` if any part definitely failed, `True` if every part was definitely delivered, and otherwise `None` |
| `await send_with_receipt(send_action, action, receipt)` | Sends one action with a receipt and returns the result of `send_action`. If Core has taken over the receipt, Core settles it based on the actual result. The function does not settle it again |
| `command_result(content, state="completed")` | Wraps text or segments in `DeliverySegments` with `CommandOutcome(state)` |

`send_with_receipt()` raises exceptions from `send_action` unchanged. A timeout, for example, may mean that the result is unknown. You must decide how to settle it for your transport. In this example, the three callbacks mark a reminder as sent, put it back in the queue, or leave it for review:

```python
from core.sdk.delivery import DeliveryReceipt, send_with_receipt
from core.sdk.plugin_base import build_action, segments

# Commit, roll back, or mark unknown based on real delivery acknowledgement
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
> With `unknown`, the message may already have been sent. Don't put it back in a state where it can be resent automatically. See [message returns](03-plugin-development.md#message-returns) for a complete example and how to choose a policy.

`CommandOutcome` has these fields:

| Field | Meaning |
|---|---|
| `state` | A `CommandState`: `completed` means done, `accepted` delegates completion to the plugin, `error` means failed, `incomplete` requires another step and `unknown` needs verification |
| `next_command` | Command for the next page |
| `result_text` | Result text that code can read directly |
| `has_more` | Whether there is another page. `False` means this is the last page. `None` means it is not known whether all pages were found |
| `page` | Current page number |
| `record_id` | Provider-supplied ID of the submitted record. An empty string means the provider omitted the ID |
| `confirmation_command` | Command that continues a pending action unchanged after the user explicitly agrees |

Use `command_result(content, state="completed")` for text or segments. Use `CommandOutcome(..., result_text=...).segments()` for details such as record IDs. It builds a `DeliverySegments` with one segment holding `result_text`. Use `core.sdk.public_errors.command_error(message)` for validation failures. Return `unknown` for uncertain partial writes, timeouts or failed readbacks. Agent pauses subsequent actions and blocks repeat submissions in the same task when the outcome is unknown or missing.

---

## Logging (`core.shared.log`)

`LogEvent` records one event and hides message content and credentials when you create it. Get a logger with `logging.getLogger(__name__)`, then pass the event as its message:

```python
import logging

from core.shared.log import LogEvent

# Use module loggers; Core redacts structured fields and attaches the request_id automatically
log = logging.getLogger(__name__)
log.info(LogEvent("reply.done", chat_id=1))
```

See [logs and metrics in the plugin guide](03-plugin-development.md#logs-and-metrics) for which fields show their value and which are written as `<redacted>`, and for request IDs and log levels.

| Interface | Description |
|---|---|
| `LogEvent(name, /, **fields)` | Creates a redacted log event, for example `log.info(LogEvent("reply.done", chat_id=1))` |
| `event.name` | Event name |
| `event.fields` | `Mapping[str, object]` with redacted fields for tests to read |
| `str(event)` / `repr(event)` | Log text in the form `name k1=v1 k2=v2`, without original values |
| `log_scope(request_id)` | Context manager that adds `request_id` to logs inside the block. `None` clears it. Leaving the block restores the previous value. Plugins only use it in long-running loops |
| `current_request_id()` | Request ID for the current scope, or `None` outside any scope |
| `new_request_id()` | Creates an 8-character hexadecimal request ID. Core creates one for every inbound message, including its replies, and every scheduled run. Plugins do not call this function |
| `exception_chain(exc)` | Returns `exc` and its `__cause__` / unsuppressed `__context__`, from outermost to innermost, with at most 8 exceptions |
| `exception_location(exc)` | The `file:line` of the deepest frame. A file inside the project is shown relative to the repository, and any other file by name only. `None` when there is no traceback |

The process startup code uses `LoggingSettings`, `setup_logging()`, `bootstrap_logging()`, and `asyncio_exception_handler()`. Plugins do not call them:

1. Before the process reads its configuration, `bootstrap_logging()` turns on console output only. It also records uncaught exceptions as log events.
2. After reading the configuration, `XiaoQingApp` calls `setup_logging(settings, log_dir)` to switch to the configured outputs.
3. `app.start()` installs `asyncio_exception_handler` on the event loop. Exceptions nobody handles are logged as `asyncio.unhandled`.

See [logging settings](06-configuration.md#logging-settings) for the configuration fields.

---

## Public errors (`core.sdk.public_errors`)

When your plugin hits an unexpected error, these functions record a diagnostic log and give the user a clear explanation:

```text
command_error(message: str) -> DeliverySegments
public_error_response(context, exc: BaseException, *, component: str) -> DeliverySegments
public_error_message(context, exc: BaseException, *, component: str) -> str
log_public_error(context, exc: BaseException, *, component: str) -> None
PUBLIC_ERROR_PREFIX = "操作失败："
```

| Interface | When to use it |
|---|---|
| `public_error_message()` | Use this to build your own reply. It records one ERROR-level `public_error` log and returns `操作失败：<reason>（<exception type> @ <location>；request_id：…）` |
| `command_error()` | Return safe, user-facing validation feedback with `CommandOutcome("error")` |
| `public_error_response()` | Use this to reply directly. It records the same log and returns segments with that text and `CommandOutcome("error")` |
| `log_public_error()` | Use this when the user should not be interrupted, for example after a background task fails. It logs the error but returns no explanation |
| `PUBLIC_ERROR_PREFIX` | Start of every public error message |

```python
from core.sdk.public_errors import public_error_response

# Turn an unexpected exception into a redacted reply with request_id and a public_error log line
try:
    return await perform_operation()
except Exception as exc:
    return public_error_response(context, exc, component="hello.handle")
```

The functions use the exception chain to find the reason. See [error handling in the plugin guide](03-plugin-development.md#error-handling) for categories, messages, and log fields. Exception messages are never included in replies or logs.

`component` is the fixed component name written to the log, for example `hello.handle`. The log uses the `plugins.<plugin>` logger. If `context` has no valid plugin name, it uses `core.sdk.public_errors`.

The request ID comes from `context.request_id` first. If its format is invalid, Core uses the ID from the current log scope, then creates a new one if needed. The reply and log have the same ID.

---

## Session API

### Context methods

A session lets your plugin remember where this person left off and handle their next message. Use `create_session()` to start one:

```text
await context.create_session(
    initial_data: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Session
```

`timeout` is how many idle seconds pass before the session ends. If you don't set it, Core uses the global [`session_timeout`](06-configuration.md#runtime-and-data). After it expires, you can call `create_session()` again.

`initial_data` is deep-copied before it is saved, so its contents must work with `copy.deepcopy`. If there is no current user, the call raises `RuntimeError`.

> [!WARNING]
> A user has one private session. In groups, the same user has one session per group. All plugins share these sessions, and starting a new one replaces any existing one in the same place. Check that `session.plugin_name` is your plugin before you read or change it.

Use these methods to read, change, end, or check the current session:

```text
await context.get_session() -> Session | None
await context.update_session(callback: Callable[[Session], Any]) -> Any
await context.end_session() -> bool
```

| Method | What it does |
|---|---|
| `get_session()` | Returns a separate copy of the current session and restarts its idle timeout. It returns `None` if there is no session or no current user. Changes to the copy are not saved |
| `update_session()` | Gives your callback a working copy. The callback can be synchronous or asynchronous. If it returns successfully, Core saves all its changes together and returns its result, whatever value that is. If it raises an exception or is canceled, its changes are not saved. The method returns `None` if there is no session or no current user |
| `end_session()` | Ends the session. It returns `True` on success, or `False` if there is no session or no current user |

Use `update_session()` to change a session from a command entry or background task:

```python
# Update an existing session atomically from a command handler or background task; changes are saved only if the callback returns normally
def confirm(session):
    if session.plugin_name != context.plugin_name:
        return False
    session.set("step", "confirm")
    return True


changed = await context.update_session(confirm)
```

Inside the callback, you cannot call `update_session()` again or access another session. Doing so raises `RuntimeError`. If you need to coordinate several sessions, do it outside the callback.

> [!WARNING]
> In `handle_session()`, change `request.session` directly. Core has already prepared a copy to save for this call and saves your changes when the function returns normally. Calling `context.update_session()` directly here raises `RuntimeError`. If the entry raises an exception, Core discards its changes and ends the session.

### `Session` properties

| Property | Type | Description |
|---|---|---|
| `channel_id` | `str` | Channel instance for this call or session |
| `user_id` | `PeerId` | User ID |
| `group_id` | `PeerId \| None` | Group ID |
| `plugin_name` | `str` | Plugin that owns the session |
| `session_id` | `str` | Unique session ID |
| `state` | `str` | Business state, initially `active` |
| `data` | `dict[str, Any]` | Business data |
| `created_at` | `float` | Creation timestamp |
| `updated_at` | `float` | Update timestamp |
| `timeout` | `float` | Idle timeout in seconds |

### `Session` methods

```text
session.get(key, default=None) -> Any
session.set(key, value) -> None
session.is_expired() -> bool
```

| Method | What it does |
|---|---|
| `get()` | Reads a business value, or returns `default` if it doesn't exist |
| `set()` | Sets a business value |
| `is_expired()` | Checks whether the session has passed its idle timeout |

`session["key"]` reads or writes one item in `session.data` and raises `KeyError` for a missing key, and `"key" in session` checks whether an item exists. To delete one item or clear everything, work on `session.data` directly.

Changes to the `session` passed to `handle_session()` or to the copy in an `update_session()` callback are saved when the function returns normally. Changes to the copy from `get_session()` are not saved.

---

## Persona card (`core.sdk.persona`)

The Chat, Agent and Life plugins read the persona card with the same parser. A tag at the end of a heading, 〔聊天〕 (chat), 〔办事〕 (tasks), 〔心境〕 (moods), 〔作息〕 (routine) or 〔手头〕 (things on hand), decides who receives the section. Sections without a tag are facts about the character:

```python
from core.sdk.persona import PersonaCard

config = context.get_settings_snapshot().config
card   = PersonaCard.configured(config)

card.facts(config.get("bot_name"))      # facts about the character
card.for_agent(config.get("bot_name"))  # facts plus the 〔办事〕 sections
card.slot_at(context.now())             # the current routine slot, None in free time
```

Each routine entry reads "days start-end activity (忙/睡/闲)". An entry with `±minutes` after the time range drifts every day: its start and its end each move by up to that many minutes. The offsets are derived from the date and the entry, so every plugin and every process reads the same plan for a given day. Her day runs from 05:00 (`DAY_START_HOUR`) to 05:00 the next morning. Each 〔手头〕 entry reads "name：progress" and is the starting point of one thing she has on hand.

An empty card, an unknown tag, or a malformed routine or 〔手头〕 entry raises `ValueError`.

| Interface | Description |
|---|---|
| `PersonaCard.parse(text)`, `PersonaCard.load(path)` | Parse a persona card from text or a file |
| `PersonaCard.configured(config)` | The card named by the deployment setting `persona_file`, or the bundled `core/persona.md` (`BUNDLED_PERSONA_FILE`) when it is unset |
| `card.facts(bot_name)` | Facts about the character: the name plus every untagged section. `{{name}}` in the text becomes the current name |
| `card.scoped(scope, bot_name)` | The sections that carry one tag. `scope` is `SCOPE_CHAT` or `SCOPE_AGENT`, which select the chat and task sections. The mood, routine and 〔手头〕 sections are never returned as text; read their entries from `card.moods`, `card.slots` and `card.pursuits` below |
| `card.for_agent(bot_name)` | Facts plus the tasks sections |
| `card.day_plan(day)` | Her day `day`, from 05:00 to 05:00 the next morning, as consecutive spans with that day's drift applied; earlier entries win. Each span is a `DaySpan`: `start` and `end` count minutes from midnight of that day (hours before 05:00 continue after the previous day, so they lie between 300 and 1740), and `slot` is the span's `RoutineSlot`, or `None` in free time |
| `card.slot_at(moment)` | The routine entry that the day's `day_plan` gives for now, as a `RoutineSlot`. `None` in free time or when no routine is written. A `RoutineSlot` has `when` (the days as written on the card, such as `周一至周五`), `days` (the parsed weekdays, Monday is 0), `start` and `end` (minute of the day, the baseline written on the card), `drift` (how many minutes the start and the end may each move per day, 0 when unset), `activity` and `availability` (an `Availability`: `free`, `busy` or `asleep`) |
| `life_day(moment) -> date` | Which of her days `moment` falls in; times before 05:00 belong to the previous day |
| `day_key(moment) -> str` | The same date written as `YYYY-MM-DD`, used as the key when records are stored by day |
| `day_minute(day, moment) -> int` | The minute `moment` falls on, counted from midnight of `day` and continuing past the next midnight, on the same scale as `DaySpan` |
| `clock_text(minute) -> str` | A minute of the day written as `HH:MM`; minutes counted past midnight start again from 00. A day has `DAY_MINUTES` (1440) minutes |
| `parse_clock(value) -> int` | Turns `HH:MM` into the minute of the day. `24:00` is the end of the day |
| `card.moods`, `card.slots` | The entries of the moods section, and the routine section parsed into a tuple of `RoutineSlot` |
| `card.pursuits` | The entries of the 〔手头〕 section, each as `(name, progress)` |

---

## Argument parsing

Use these functions when a command needs quoted text, options, or integer ranges:

```python
from core.sdk.args import chinese_number, parse, parse_int, quote_token, tokenize
```

### `parse()`

`parse(raw: str, *, strict: bool = False) -> ParsedArgs` separates positional arguments from options. With `strict=True`, an unmatched quotation mark raises `ValueError`.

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

- It supports single-letter short options, ASCII long options, and `--key=value`. After a separate `--`, every word is an ordinary argument.
- If an ordinary word follows an option, it becomes the option's value, as in `--limit 5`. An option without a value is a switch set to `FLAG_VALUE` (`"true"`).
- `raw` is the original string, and `options` is a dictionary of option names and values. `len(args)` is the number of ordinary arguments. If the original text is blank after removing whitespace, `bool(args)` is `False`.
- `get()`, `first`, `second`, and `opt()` return an empty string for a missing value. You can give `get()` and `opt()` another default.

### `parse_int()`

`parse_int()` turns an ASCII decimal integer string into an integer and checks an optional range:

```text
parse_int(text, *, minimum=None, maximum=None) -> int | None
```

It returns `None` if the format is wrong or the number is out of range. For example, `parse_int("42", minimum=1, maximum=100)` returns 42, and `parse_int("101", maximum=100)` returns `None`.

### `chinese_number()`

`chinese_number()` turns Chinese numerals into an integer:

```text
chinese_number(text: str) -> int | None
```

It accepts values such as “八百”, “一百零五”, and “十二万”. Empty text and other characters return `None`. If the final unit is left out, the next lower unit is used: “一百二” is 120, “一千五” is 1500, and “三万五” is 35000.

### `tokenize()`

`tokenize()` splits text at whitespace and keeps quoted text as one word:

```text
tokenize(text: str, *, strict: bool = False) -> list[str]
```

`parse()` uses it to split arguments. If a quote is not closed, it normally splits at whitespace instead. With `strict=True`, it raises `ValueError`, which is useful for commands that require correct quotes. For example, `tokenize('a "b c" d')` returns `["a", "b c", "d"]`.

### `quote_token()`

`quote_token()` turns any text into one word that `tokenize()` can restore exactly:

```text
quote_token(value: str) -> str
```

Nonempty text without whitespace, quotes, or backslashes is returned unchanged. Other text is quoted. For example, `tokenize(quote_token("上海 天气"))` returns `["上海 天气"]`.

---

## Shared utilities (`core.shared`)

These utilities come from `core.shared`. Import them in a plugin as you need them.

### Bounded network requests (`core.shared.bounded_http`)

Use `aiohttp_request_bounded()` or `requests_request_bounded()` for fixed upstreams, and `fetch_public_html()`, `fetch_public_bytes()` or `fetch_public_redirect()` when chat content decides the address. See [HTTP in the plugin guide](03-plugin-development.md#http) for how to choose and for complete examples.

| Interface | Description |
|---|---|
| `BodyLimits(max_wire_bytes=2 MiB, max_decoded_bytes=4 MiB, max_decompression_ratio=20, ratio_grace_bytes=65536, chunk_bytes=65536)` | Limits on transferred bytes, decoded bytes and decompression ratio |
| `MimePolicy(exact, type_prefixes, structured_suffixes, allow_missing=False)` | Allowed response types. `accepts(media_type)` tells whether one is allowed. Ready-made policies are `JSON_MIME_POLICY`, `HTML_MIME_POLICY` and `XML_MIME_POLICY` |
| `RedirectPolicy(max_hops=0, allowed_schemes={"https"}, allowed_origins=None, same_origin_only=True, allow_https_upgrade_same_host=False)` | Redirect rules. `NO_REDIRECTS` is the default that follows none |
| `JsonLimits(max_bytes=4 MiB, max_depth=32, max_nodes=20000, max_string_chars=256000, max_number_chars=4096)`, `XmlLimits(...)` | Byte, depth, node and character limits for parsing structured data |
| `await aiohttp_request_bounded(session, method, url, *, limits, mime_policy=None, redirect_policy=NO_REDIRECTS, success_statuses={200}, headers=None, request_kwargs=None, accept_encoding="gzip, deflate") -> BoundedHttpResponse` | Sends a request on the shared session and limits the response. It does not check whether the target is an internal address |
| `requests_request_bounded(method, url, *, limits, mime_policy=None, redirect_policy=NO_REDIRECTS, headers=None, request_kwargs=None, session=None, total_timeout_seconds=None) -> BoundedHttpResponse` | The synchronous version, built on `requests`. Call it through `run_sync()` |
| `await read_aiohttp_response(response, *, limits, mime_policy=None)` | Reads an `aiohttp` response you already have and limits its size |
| `parse_bounded_json(source, *, limits=JsonLimits())`, `validate_bounded_xml(source, *, limits=XmlLimits()) -> bytes` | Limit the bytes first, then check the structure. `source` is a `BoundedHttpResponse` or bytes |
| `await fetch_public_html(url, *, headers=None, timeout_seconds=10, allowed_hosts=None, allow_transparent_proxy_fake_dns=False) -> BoundedHttpResponse \| None` | Fetches a public web page. Every hop is checked to be a public address and the connection address is pinned. It follows at most 3 redirects. It returns `None` when the status is not 200 or the page is not HTML |
| `await fetch_public_bytes(url, *, headers=None, timeout_seconds=10, max_bytes=2 MiB, allowed_content_type_prefixes=("image/",), allowed_content_types=None, allowed_hosts=None, allowed_schemes=None, allow_transparent_proxy_fake_dns=False, byte_range=None) -> BoundedHttpResponse \| None` | Fetches public binary content, images by default. `allowed_hosts` is checked on every hop, and an entry that starts with a dot (`.example.com`) allows that domain and its subdomains |
| `await fetch_public_redirect(url, *, allowed_hosts, timeout_seconds=10) -> str \| None` | Follows redirects and returns the final https address |
| `validate_public_url(url) -> SplitResult`, `await validate_public_fetch_target(url)`, `await resolve_public_host(host, port, *, allow_transparent_proxy_fake_dns=False)` | Check that the address and its resolution are public. An unsafe address raises `UnsafeUrlError` |
| `validated_proxy_url(value, *, allow_path=False) -> str` | Checks the length, scheme, port, host and path of a proxy address and returns it unchanged. Error messages never include the address, so a password cannot leak |
| `split_https_url_on_hosts(url, hosts) -> SplitResult \| None` | Returns the split result when `url` is an https address on one of `hosts`, otherwise `None` |
| `BoundedHttpResponse(url, status, body, charset, headers, media_type=None)` | The response: address, status code, body bytes, charset, headers and media type |
| `BROWSER_USER_AGENT` | The browser User-Agent string used when fetching web pages |

The exceptions form two branches. `BoundedHttpError` (a `RuntimeError`) has the subclasses `ResponseLimitError` (content too large), `ResponseFormatError` (wrong type or structure), `ResponseTransportError` (transport failed), `HttpStatusError` (with `status`) and `RedirectPolicyError`. `fetch_public_html()`, `fetch_public_bytes()` and `fetch_public_redirect()` raise `UnsafeUrlError` (a `ValueError`, for an unsafe target) and `SafeHttpError` (a `RuntimeError`, for an oversized or malformed response).

### Image validation (`core.shared.image_validation`)

Before you read an image that a user sent or that came from the web, decode it fully within a resource budget. This stops forged images and decompression bombs:

| Interface | Description |
|---|---|
| `ImageValidationLimits(max_bytes, max_pixels, max_frames=120, max_dimension=None, max_decoded_bytes=None)` | Limits on bytes, pixels, frames, edge length and decoded bytes |
| `validate_image_bytes(payload, *, limits, format_extensions=DEFAULT_IMAGE_FORMAT_EXTENSIONS, expected_format=None, allowed_modes=None, allow_animation=True) -> ValidatedImage` | Decodes every frame and checks where the container ends, so other content cannot be appended to an image |
| `validate_image_path(path, *, limits, format_extensions=...)` | Opens the file and checks its actual identity before decoding, so it cannot be swapped between the check and the read |
| `validate_image_fd(fd, *, limits, expected_suffix=None, format_extensions=...)` | The same checks on an open file descriptor |
| `stat_identity(info) -> tuple` | Takes the device, inode, file type, size and modification time from an `os.stat_result`. Comparing two results shows whether the file was replaced |
| `ValidatedImage(format, extension, width, height, frames, mode)` | The result. Its metadata comes from the full decode, and the file name plays no part |
| `ImageValidationError(reason, message)` | Raised when validation fails. It is a `ValueError`, and `reason` is a machine-readable cause |
| `DEFAULT_IMAGE_FORMAT_EXTENSIONS`, `WEB_IMAGE_MIME_FORMATS`, `WEB_IMAGE_FORMAT_EXTENSIONS` | Lookup tables from format names to extensions and from the MIME types pages allow to format names |

### Background work and locks (`core.shared.lifecycle`)

| Interface | Description |
|---|---|
| `await await_owned(awaitable)` | Waits for cleanup work to finish, then propagates any cancellation received meanwhile. Repeated cancellation still waits for it |
| `await to_thread_owned(function, /, *args, **kwargs)` | Runs blocking work in a thread. If the caller is cancelled, it still waits for the thread to finish and then propagates the cancellation |
| `BackgroundTasks()` | Tracks the background tasks one object starts. `spawn(coro)` registers and starts a task, and returns `None` while closing. `await close()` cancels every task and waits for them |
| `AsyncKeyedLockPool()` | A pool of mutexes by key. `async with pool.hold(key)` holds one key's lock, and keys nobody uses are removed |

`core.shared.windows_job.WindowsJob.try_attach(pid)` puts a process that has already started into a Windows Job, and `close()` reclaims the whole process tree. It returns `None` when the system gives no Job. Plugins run external commands with [`run_process()` or `start_process()`](#external-commands) and do not use it directly.

### Constants (`core.shared.constants`)

Get the current time and the configured time zone from Context. See [Configuration methods](#configuration-methods).

| Interface | Description |
|---|---|
| `DEFAULT_CONFIG_TIMEZONE` | The time zone used when `timezone` is unset, `Asia/Shanghai` |
| `WEEKDAY_NAMES` | `"一二三四五六日"`, one character per day from Monday to Sunday |
| `DEFAULT_BOT_NAME`, `DEFAULT_COMMAND_PREFIX` | The default bot name `小青` and command prefix `/` |
| `MAX_MESSAGE_TEXT_LENGTH` | The default text limit per message for `split_message_segments()`, `3000` characters |
| `core.shared.config.default_root()` | The default runtime directory: the repository when running from source, and the launch directory after installation |

---

## Plugin entry signatures

Core calls the entries below by their fixed names, or by the names in your manifest. Write them all as `async def`; Core awaits their return values, and a plugin whose `init` is not `async def` does not load. Put blocking work in `run_sync()`. The migration function named by `owner_data` and the `app` function of `web` are ordinary functions.

A declared service receives `callback(payload, context)`. Each service defines the type of its payload and result. See [Declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities).

All message hooks receive `(request, context)`. Import `PluginRequest` from `core.sdk.message`. Read normalized message text from `request.text`, and the standard event view from `request.event`. The command handler reads the `name` of the top-level command in `plugin.json` from `request.command`, and its arguments from `request.args`. The identifiers `request.user_id`, `request.group_id` and `request.message_id` are integers or strings when present.

| Hook | Result |
|---|---|
| `handle`, `handle_smalltalk`, `call_bot_name_only` | standard segment list. Use `segments("text")` for text, `[]` for no reply or `DeliverySegments` to attach a receipt |
| `handle_session` | The same replies, or `None` to continue command matching. The working session is `request.session` |
| `observe_message`, `close_session` | Return `None`. The first observes eligible messages. The second releases session resources using `request.session` |

`request.session` raises `RuntimeError` when the current message has no active session, while `request.active_session` is `None`. Each segment has a nonempty string `type` and a dictionary `data`. Core validates the list and constructs the canonical action, and a return value that is not a segment list raises `TypeError`. Use `context.send_action()` for an explicit action. The [plugin guide](03-plugin-development.md#runtime-entry-points) covers routing order and session error handling.

### Lifecycle

Core calls `init(context)` before your plugin starts handling requests and `shutdown(context)` before it closes. Write both as `async def`. `init` has up to 30 seconds, and if it times out or raises an exception, this plugin fails to load and the others are not affected. `shutdown` runs after Core has withdrawn the commands and services and the calls in flight have exited. It shares `plugin_execution.drain_timeout_seconds` with draining, see [plugin execution settings](06-configuration.md#plugin-execution-settings):

```python
async def init(context: PluginContextProtocol) -> None: ...


async def shutdown(context: PluginContextProtocol) -> None: ...
```

### Schedule

When a plugin's scheduled task is due, Core calls the function named in its manifest:

```python
async def scheduled_handler(
    context: PluginContextProtocol,
) -> list[ScheduledDelivery]: ...
```

Every scheduled handler returns `list[ScheduledDelivery]`, or `[]` when there is nothing to deliver. Any other return type makes Core log a `schedule.targeted.invalid_result` error and send nothing. `delivery` in the manifest decides where a delivery may go:

| `delivery` | Allowed targets |
|---|---|
| `broadcast` | The task's target groups. Use `scheduled_broadcast(context, message)` to build one delivery per target group |
| `targeted` | The task's target groups, and private chats resolved to the primary account |
| `reply` | The group or private chat where the plugin recorded the request. The target-group limit does not apply |
| `silent` | No targets. Return `[]` |

Core checks the targets, builds canonical actions, and sends them. Use these methods to choose the recipient of a `ScheduledDelivery`:

```text
ScheduledDelivery.group(group_id, message, *, receipt=None, channel_id=None)
ScheduledDelivery.private(user_id, message, *, receipt=None, channel_id=None, reply_owner="")
ScheduledDelivery(target, message, receipt=None, confirm="", settle="", payload={}, timeout_seconds=None, reply_owner="")
```

A private `targeted` message goes to the recipient's current primary account, worked out when it is sent. Private sends through `context.send_action` work the same way. A private `reply` puts the account of the original request in `target` and the request-time `principal.person_id` in `reply_owner`. Without `reply_owner` the message is not sent and settles as not delivered. After confirmation and before sending, Core checks again that `target` still belongs to `reply_owner`. If the account was unlinked or has a different primary account now, the message is not sent and settles as not delivered. Forgetting that scope cancels deliveries still being confirmed and removes their receipts. A group reply goes back to the original group on the original channel.

Core sends messages in list order by default. To set a send deadline for one message, pass a positive finite number of seconds as `ScheduledDelivery(..., timeout_seconds=seconds)`. Messages with individual deadlines can be sent concurrently. Core preserves an outcome already established by the transport. If delivery is still uncertain at the deadline, Core settles it as unknown.

For example, a `targeted` task can create a message for each target group:

```python
from core.sdk.delivery import ScheduledDelivery
from core.sdk.plugin_base import segments


async def scheduled_group_status(context):
    # Under targeted delivery, return one ScheduledDelivery per target group
    return [
        ScheduledDelivery(target, tuple(segments("今天的检查已完成")))
        for target in context.principal.delivery_targets
        if target.kind == "group"
    ]
```

Targets use the channel's own identifier format. An ID that is not `int` or `str` raises `TypeError`, and an empty ID or an empty message raises `ValueError`. `reply_owner` can only be used with a private target.

The other interfaces in `core.sdk.delivery` that relate to scheduled delivery are:

| Interface | Description |
|---|---|
| `await scheduled_broadcast(context, message) -> list[ScheduledDelivery]` | Builds one delivery for every group this task may send to. When `message` is a `DeliverySegments`, its receipt is committed only after every delivery succeeds. It returns `[]` when there are no target groups or the message is empty |
| `ScheduledBroadcastError` | In a `broadcast` task, `raise ScheduledBroadcastError from exc` makes Core send a redacted error description to the task's target groups |
| `default_group_targets(context)` | The resolved target groups in a scheduled task, and the current channel's default groups in a command. It returns `tuple[DeliveryTarget, ...]`. A lifecycle call has no current channel, so it raises `ValueError` |
| `resolve_schedule_targets(config, plugin_name, schedule_id, manifest_group_ids)` | Picks targets from the deployment's task override, then the manifest's `group_ids`, then the default groups. It returns `(tuple of target accounts, source description)`. An explicit empty list also overrides the default groups |

When one notice goes to several groups and you need to remember which groups it reached, use `Fanout(filename, commit)`. It saves the notice and each group's progress in `context.data_dir / filename`. Each instance has its own `asyncio.Lock` (`fanout.lock`), and it holds one notice at a time:

| Interface | Description |
|---|---|
| `create_pending(path, *, event_id, payload, targets, commit) -> PendingFanout` | Saves a new notice. `path` is `fanout.path(context)`, `payload` is a list of segments, `targets` is a `tuple[DeliveryTarget, ...]` in which repeated targets are kept once, and `commit` is the plain data handed to the `Fanout`'s `commit(context, commit)` callback after every target is done |
| `await fanout.prepare(context) -> list[ScheduledDelivery] \| None` | Resumes an unfinished notice and returns the deliveries for groups that have not been reached. It returns `None` when no notice is pending. When every group is done it calls `commit` once and returns `[]` |
| `fanout.confirm_delivery`, `fanout.settle_delivery`, `fanout.forget` | Export them from the plugin entry module as the delivery's `confirm` and `settle` and the manifest's `forget` entry. Only one target is claimed at a time, and the next starts after the previous settlement is saved. Confirmed and unknown results both mark the group done, and a definite failure waits for the next run. `forget(scope, context)` removes a forgotten conversation from the notice |

If you also need to update data after sending, choose one of these methods:

- `receipt`: the plugin code that returned the message handles the result.
- For `settle`, provide a function name from the plugin entry module. Core resolves this name when it restores a settlement.

A user may turn off reminders while a message is waiting in the queue. To check again right before sending, set `confirm` to the name of another function in the entry module. Core always calls the plugin code that is loaded at that moment. Write the two functions with these arguments:

```python
async def confirm(payload, context): ...


async def settle(payload, delivered, message_ids, ticket, context): ...
```

Confirmation and settlement happen in this order:

1. With `settle`, Core first saves a pending settlement record, then calls `confirm`. If there is no `confirm`, it continues directly.
2. Core sends only if `confirm` returns True or plain data. Use a `Mapping` for the data, which can hold an ID you claimed before sending. This is called the ticket. If it returns something else, raises an exception, or the plugin is not loaded, Core does not send the message and settles it as undelivered.
3. With `settle`, Core saves the ticket before giving the message to the transport. When sending ends, Core saves the result and message IDs before it calls `settle`.

The arguments for `settle` are:

| Argument | Meaning |
|---|---|
| `payload` | Plain data saved when your plugin returned the message |
| `delivered` | True means delivered, False means not sent, and None means unknown |
| `message_ids` | IDs of the messages already sent, in sending order |
| `ticket` | Ticket returned by `confirm`. It is `{}` if `confirm` returned True or was not used, and None if the message was never given to the transport |

For `settle`, both the payload and ticket must be JSON-serializable. Core persists the settlement record and replays the saved outcome when the plugin loads. A send interrupted after transport handoff with no final acknowledgment has an unknown outcome.

> [!WARNING]
> Recovery and retries can call `settle` more than once. Use a message key in `payload` to recognize repeated calls, and make sure the same result never changes your data twice. Use either `settle` or `receipt`. Using both raises `ValueError`.

---

## Standard event fields

Use `request.user_id`, `request.group_id`, `request.message_id` and `request.text` for identity and normalized text. Read standard fields such as the sender profile or attached images from `request.event`. It is a dictionary with these keys:

| Key | Content |
|---|---|
| `channel_id`, `platform` | The channel instance name and the platform name |
| `post_type`, `message_type` | The event type (`message`) and `private` or `group` |
| `user_id`, `group_id`, `self_id`, `message_id` | The IDs of the sender, group, the bot's own account and the message, as strings or integers, or `None` when absent |
| `time` | The event timestamp |
| `sender` | `{"user_id", "name", "role"}` |
| `message` | The list of segments, each `{"type", "data"}` |
| `raw_message` | The message as plain text |
| `direct_replies` | When true, you can send a reply during processing with `context.send_action()` instead of waiting for the inbound response |

```python
from core.sdk.message import iter_message_segments, sender_display_name

images = [part for part in iter_message_segments(request.event) if part["type"] == "image"]
sender_name = sender_display_name(request.event.get("sender"))
```

These functions in `core.sdk.message` are used often:

| Interface | Description |
|---|---|
| `iter_message_segments(event_or_message)` | Returns the segments of an event or message as a tuple of dictionaries |
| `extract_text(message)` | Extracts the plain text of a message |
| `has_at_mention(event_or_message, *, self_id="")` | Whether the message mentions the bot |
| `sender_display_name(sender)` | Reads the standard display name supplied by the adapter, or an empty string when it is missing |
| `configured_command_prefixes(config)` | The configured command prefixes as a tuple, `("/",)` when unset |

---

## Inbound API

This section describes the inbound interface of the OneBot channel. It listens when the channel's `enable_inbound_server` is not `false` and `inbound_http_base` or `inbound_ws_uri` is set. See the sections for the Telegram and Generic channels in the [configuration reference](06-configuration.md) for how they receive events.

### `POST /event`

A OneBot implementation uses this endpoint to send events to XiaoQing:

- The request body is an OneBot v11 event as a JSON object. Its media type is `application/json` or `application/*+json`.
- Authenticate with `Authorization: Bearer <inbound_token>`.
- A successful standard request returns `{}`. XiaoQing sends replies through the OneBot action API and waits for delivery confirmation.
- If a custom request explicitly sends `X-XiaoQing-Response-Mode: actions`, it gets `{"actions": [...]}` and the caller runs those actions. The command matrix uses this mode.

| Status | Meaning |
|---|---|
| `200` | Success |
| `400` | Invalid JSON or event structure |
| `401` | Authentication failed |
| `413` | The request body is larger than 1 MiB (aiohttp's default limit) |
| `415` | Unsupported media type |
| `500` | The handler raised an exception, or delivery of a standard request's reply was not confirmed |
| `503` | The service is shutting down or its receive queue is full |

### `WebSocket /ws`

This connection can receive OneBot v11 event JSON and send OneBot action JSON. It uses the same token rules as HTTP inbound. `/ws` is the default path, which you can change in `inbound_ws_uri`.

A failed authentication during the handshake returns `401`. The connection closes when the server stops. Core skips frames that are not valid JSON. If JSON is not an object or an event is invalid, it sends JSON with an `error`. If the queue is full, it sends `{"error": "Inbound event queue overloaded"}`.

### `GET /health`

Use this endpoint to check whether the service is running. It returns the service state, runtime version, uptime, request count, and WebSocket connection count. It also includes plugin, session, and task counts when they can be read.

### `GET /metrics`

Use this endpoint to check plugin execution statistics. Core records every command execution, and plugins can record their own work too. It does not include message counts or queue metrics:

- `uptime_seconds`: How many seconds the metrics collector has been running.
- `global`: Recorded call count, total time, average time, shortest and longest times, slow calls, errors, and success rate.
- `plugins_count`, `commands_count`: Number of plugins and commands with recorded data.
- `top_slow_plugins`: The 5 plugins with the longest average times, each as `{"plugin", "avg_time"}`.

`/health`, `/metrics`, and `POST /event` work only when HTTP inbound is enabled. They use the same Bearer token as WebSocket handshakes. `inbound_token` cannot be empty when an HTTP or WebSocket listener is enabled.

---

## Next steps

- Build a plugin step by step: [plugin development](03-plugin-development.md)
- Check configuration fields and ranges: [configuration](06-configuration.md)
- Learn about permissions, background tasks, and concurrency: [advanced topics](07-advanced.md)
