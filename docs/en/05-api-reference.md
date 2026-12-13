# 05 - API reference

Adapters turn incoming messages into `CanonicalEvent` objects. The backend returns `CanonicalAction` objects through the original channel. `core.sdk.types` also defines `Sender` and `CanonicalSegment`. `DeliveryTarget` and the owner migration hooks live in `core.sdk.interfaces`. Plugins receive `PluginRequest` from `core.sdk.message`. Use `core.sdk.plugin_base` for message construction and private delivery.

See [System architecture](02-architecture.md) for accounts, scopes and reply targets.

[中文](../05-api-reference.md) | English

Use this page while you write a plugin. For each interface, you can check what it does, what to pass, what it returns, and how it fails. `text` blocks show signatures, and `python` blocks show usage. If an example does not define a function, put it inside one of your plugin's async functions. Core supplies its `context`.

> [!TIP]
> If this is your first plugin, get one command working with the example in the [plugin development guide](03-plugin-development.md), then come back here to look things up.

The `core` package exports `VERSION` and `get_runtime_version`. Import from the specific submodule, for example `from core.sdk.args import parse` or `from core.sdk.plugin_base import text`.

## Basic types

Messages in XiaoQing are made of segments. A piece of text is one segment, and an image is another. `Segments` is a list of message segments, and `Event` is the plugin view of a canonical event. You can import both from `core.sdk.plugin_base`:

```python
Segments = list[dict[str, Any]]
Event = dict[str, Any]
```

Each segment gives its type in `type` and its content in `data`. Here is a text segment:

```python
{
    "type": "text",
    "data": {"text": "你好"},
}
```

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

A group ID selects a group target. A user ID alone selects a private target. It returns `None` for empty segments, or when both `group_id` and `user_id` are `None`.

```python
from core.sdk.plugin_base import build_action, segments

# Build an outbound action for the current group or private chat; returns None if neither is set
action = build_action(segments("处理完成"), context.current_user_id, context.current_group_id)
if action is not None:
    delivered = await context.send_action(action)
```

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
    strip_ansi: bool = True,
    strip: bool = True,
    truncate: bool = True,
) -> str
```

- It accepts strings and finite numbers. Booleans, containers, NaN, infinity, and other types become `default`. Text that is empty after cleaning also becomes `default`.
- By default, it removes ANSI terminal sequences. Other control characters become spaces, while tabs and line feeds stay.
- If the text exceeds either limit, it is cut and `suffix` is added. The suffix counts toward both limits.
- Without `max_bytes`, the byte limit is `max_chars * 4`, which is enough for that many UTF-8 characters. Pass it only when you need a smaller byte limit.
- With `truncate=False`, text that is too long becomes `default`. If `default` is also too long, it is still cut.
- A limit that is not a positive integer raises `ValueError`. A `default` or `suffix` that is not a string raises `TypeError`.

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

`file_uri_to_path()` turns a `file://` URI from a message segment back into a local path:

```text
file_uri_to_path(value: str) -> Path | None
```

It accepts `file:///C:/x`, `file://C:/x`, `file://localhost/x`, and UNC paths. It returns `None` for other URI types. To turn a local path into a URI, use `image()`, `emoji()`, or `audio()`.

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
) -> ProcessResult
```

`argv` is a list with the program name and its arguments. The function does not start a shell to interpret it. `timeout` is in seconds. `max_capture_bytes` is the maximum number of bytes kept from standard output and standard error combined.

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

Windows Job objects and POSIX process groups manage the full process tree. A timeout, too much output, or cancellation by the caller stops the full tree. Background children left after the command exits are also stopped, so cleanup never gives them extra time to run. An empty command, or a `timeout` that is not a positive finite number, raises `ValueError`.

### Command requester

Core supplies the command sender’s user ID through `context.current_user_id`. Contexts without a sender, including scheduled jobs, use `None`.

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

It returns the function's result and raises its exceptions unchanged. Each plugin has limits for worker threads and queued calls. See [plugin execution settings](06-configuration.md#plugin-execution-settings). A full queue raises `PluginExecutionOverloaded`. A plugin that is unloading raises `PluginExecutionClosed`.

```python
from core.sdk.plugin_base import run_sync

# Run blocking file I/O on Core's managed thread pool so the event loop stays responsive
report = await run_sync((context.data_dir / "report.txt").read_text, encoding="utf-8")
```

> [!WARNING]
> Python cannot safely stop a running thread. After a timeout or cancellation, the function keeps running in its thread. Until it finishes, Core refuses new requests for this plugin. Set a time limit for network requests and other long operations inside the synchronous function.

`gather_bounded()` waits for several async tasks and limits how many run at the same time:

```text
await gather_bounded(awaitables, *, limit: int)
```

Results stay in input order, whichever task finishes first. A `limit` that is not a positive integer raises `ValueError`. If a task fails, its exception is raised and coroutines that have not started are closed. That failure does not cancel tasks that have already started. See [concurrency and backpressure](07-advanced.md#concurrency-and-backpressure) for an example.

`offer_material()` gives `xiaoqing_companion` something XiaoQing could bring up, and records it in the right material ledger:

```text
await offer_material(context, payload: dict[str, Any]) -> dict[str, Any] | None
```

First, declare `companion.offer` in your plugin's `uses_services`. The function returns the ledger's answer:

- If the ledger accepts the material, you get `{"accepted": True, "id": ID}`.
- If the ledger is off or the material is a duplicate, expired, or over a limit, you get `{"accepted": False, "reason": ...}`. These are normal results and are not logged.
- If the payload is malformed, the ledger returns `{"error": description}` and the function logs a warning.
- If the service is not declared, the ledger plugin is not loaded, or the call fails or times out (5 seconds), you get `None`. Your plugin can continue normally.

See [Offering material for proactive messages](03-plugin-development.md#offering-material-for-proactive-messages) for the payload and a complete example.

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
load_json(path: Path, default=None, *, raise_on_error=False)
write_json(path: Path, data: Any) -> None
```

| Function | What it does |
|---|---|
| `atomic_write_bytes()` | Writes a temporary file in the same directory, calls `fsync`, then replaces the target in one step |
| `atomic_write_text()` | Encodes text as UTF-8 and saves it the same way |
| `load_json()` | Reads JSON with `AtomicJsonStore`. If the file is missing, it returns `default`, or an empty dictionary if you gave no default |
| `write_json()` | Saves JSON with `AtomicJsonStore.write()` |

If a main file is damaged and there is no backup, its data is lost. Besides writing atomically, `AtomicJsonStore` keeps `<file name>.bak` in the same directory:

```python
from core.shared.atomic_store import AtomicJsonStore

# Write to a temp file, replace atomically, and keep a .bak copy to avoid partial JSON writes
store = AtomicJsonStore(context.data_dir / "preferences.json")
preferences = store.read(default={})
preferences["theme"] = "dark"
store.write(preferences)
```

The write method decides what the backup contains:

| Method | Main file | `.bak` backup |
|---|---|---|
| `write()` | New content | Content from before the write. If the old main file could not be parsed, the backup is not updated |
| `write_with_backup()` | New content | The same new content as the main file |

`read()` follows these rules:

- If the main file does not exist, it returns `default`.
- If it cannot parse the main file, it reads the backup and copies it back to the main file.
- If there is no usable backup, it returns `default`.
- With `raise_on_error=True`, it never uses the backup. If it cannot parse the main file, it raises the parse error. Use this for authorization records, which must not quietly go back to an older state.

`read_shared(default)` reads a collection shared by several users. It checks the main file and then the backup, and their data type must match `default`. If one is damaged or has the wrong type and there is no usable alternative, it raises `ValueError`. You won't mistake a failed read for an empty collection and overwrite someone else's data. It returns `default` only when neither file exists.

`quarantine_corrupt_file()` renames a state file that cannot be read, so your plugin can start from an empty state:

```text
from core.shared.atomic_store import quarantine_corrupt_file

quarantine_corrupt_file(path: Path, *, suffix: str | None = None) -> Path | None
```

Later saves then cannot overwrite the only copy of the original. The function adds `suffix` to the file name and returns the new path. The default suffix, `.corrupt-<nanosecond timestamp>`, never repeats. If you use a fixed suffix, the file replaces an older one with the same name. It returns `None` if the original is already gone. Rename errors are raised unchanged.

```python
from core.shared.atomic_store import AtomicJsonStore, quarantine_corrupt_file

# Move an unreadable file aside for inspection when both main and backup files are corrupt
path = context.data_dir / "tasks.json"
try:
    tasks = AtomicJsonStore(path).read(default={}, raise_on_error=True)
except ValueError:
    quarantine_corrupt_file(path)
    tasks = {}
```

### Long-message splitting

`split_message_segments()` splits a long reply into several messages and keeps text, images, and audio in their original order:

```text
split_message_segments(
    segs: Segments,
    max_length: int = MAX_MESSAGE_TEXT_LENGTH,
) -> list[Segments]
```

By default, each message has at most 3000 text characters. The function splits after the last newline that fits. If there isn't one, it splits by character. Images, audio, and other non-text segments are never lost or repeated. Core splits group and private messages when it sends them, so call this function only when you need to handle each part yourself. A `max_length` that is not a positive integer raises `ValueError`.

<a id="plugincontext"></a>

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
| `current_channel_id` | `str` | Channel instance ID. `PeerId` means `int` or `str` |
| `current_user_id` | `PeerId \| None` | Current user |
| `current_group_id` | `PeerId \| None` | Current group |
| `request_id` | `str \| None` | Tracking ID for this request, used to match its logs and reply |
| `principal` | `PluginPrincipal` | Identity Core issued for the current call |
| `command_invocation` | `CommandInvocation \| None` | Command path and remaining arguments parsed by Core |
| `request_texts` | `tuple[str, ...]` | When the command runner calls a command for a user, that user's own words, oldest first. It is empty when the user sends the command directly |
| `state` | `dict[str, Any]` | In-memory dictionary shared while this plugin is loaded. A restart clears it |

### Shared service properties

Use these properties for Core's network, sending, metrics, and other features:

| Property | Type | Description |
|---|---|---|
| `http_session` | `aiohttp.ClientSession \| None` | HTTP session shared by every plugin |
| `send_action` | async callable | Send a canonical action and return the result |
| `session_manager` | `SessionManager \| None` | Core-owned session storage. Plugins use the session methods on their context to work within the current conversation. |
| `metrics` | `MetricsCollector` | Runtime metrics. Read a summary with `context.metrics.summary_snapshot()` |
| `capabilities` | `PluginCapabilities` | Features Core gives your plugin based on its manifest and the current identity |

The application creates and closes the shared HTTP session. Use it while handling a request, but don't close it yourself.

`send_action()` lets your plugin send a canonical action:

```text
await context.send_action(action: dict[str, Any]) -> bool | None
```

If the text is too long, Core splits the message into several actions. The return value covers all of them:

| Return value | Meaning |
|---|---|
| `True` | Core confirmed that every action reached the delivery boundary |
| `False` | At least one action definitely failed |
| `None` | Nothing definitely failed, but at least one result is unknown. The transport may have received that action |

> [!WARNING]
> Don't resend automatically after `None`, or the recipient may get the same message twice. Keep the business state pending.

While Core handles a message, it first collects the actions your plugins send. At this point, `True` only means that Core has accepted the action, not that it was delivered. If you need to update data after the message is actually sent, use a [send receipt](#send-receipts-coresdkdelivery).

When a scheduled task sends an action, Core also checks its delivery mode. `broadcast` and `targeted` can send to the task's target groups, and `targeted` can also send private messages. `reply` and `silent` cannot use this method to send. If the target does not match these rules or the action is not a group or private message, the method returns `False` and Core logs `schedule.action_rejected`.

`send_sensitive_private()` sends login codes, tokens, and other credentials in a private message and marks the action as sensitive:

```python
from core.sdk.plugin_base import send_sensitive_private, segments

# Send sensitive private content through the originating channel, bypassing the event action collector
delivered = await send_sensitive_private(context, user_id, segments(message))
```

```text
await send_sensitive_private(context, recipient: PeerId, message: list[dict[str, Any]], channel_id: str | None = None) -> bool | None
```

It uses the same three return values as `send_action()`. If sending raises an exception, it also returns `False`. To build the action yourself, set the `CanonicalAction.sensitive` key to `True` for the same result.

Core does not pass marked actions to `core.observe_outgoing_action` observers, so the chat plugin does not add them to its context. Before serialization, Core removes the sensitive marker and internal receipt fields. Pendo uses this method for Web login codes and widget tokens.

### Configuration methods

These methods give you the current plugin's settings, the time, and delivery targets:

```text
context.get_config(path: str) -> Any
context.get_secret(path: str) -> Any
context.get_settings_snapshot() -> PluginSettingsSnapshot
context.now() -> datetime
context.callback_deadline() -> float | None
context.default_groups() -> list[PeerId]
```

| Method | What it does |
|---|---|
| `get_config()` | Reads one public setting for the current plugin |
| `get_secret()` | Reads one secret for the current plugin |
| `get_settings_snapshot()` | Returns read-only public settings and secrets from the same revision |
| `now()` | Returns the current time in the configured time zone |
| `callback_deadline()` | Returns the deadline for this call |
| `default_groups()` | Returns the default groups or the current scheduled task's target groups |

Use dotted paths such as `provider.model` with `get_config()` and `get_secret()`. Paths start inside the current plugin's own settings. Both return `None` if the value does not exist. Each part of a `get_secret()` path may contain only ASCII letters, digits, underscores, and hyphens. An invalid path raises `ValueError`.

```python
# Read this plugin's own public setting and secret by dotted path
model   = context.get_config("provider.model")
api_key = context.get_secret("provider.api_key")
```

`default_groups()` returns the current task's target groups in `broadcast` and `targeted` tasks, and an empty list in `reply` and `silent` tasks. In command and lifecycle calls, it returns the current channel’s `default_group_ids`.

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

Each status is `valid`, `missing`, `invalid`, `unavailable`, or `inconsistent`. A snapshot from your context contains only shared public fields and the current plugin's settings. Both methods return an empty mapping for another plugin.

### `PluginPrincipal`

`PluginPrincipal` tells you what started this call and where it came from:

| Property | Type | Description |
|---|---|---|
| `kind` | `Literal["user", "scheduled_system", "lifecycle"]` | Source: a user (`user`), a plugin's scheduled task (`scheduled_system`), or lifecycle work (`lifecycle`). This page calls them user, system, and lifecycle principals |
| `channel_id` | `str` | Channel instance for this call or session |
| `person_id` | `str` | Resolved account key for the user |
| `conversation_scope` | `str` | Original chat address |
| `scope` | `str` | Linked owner in private chats, channel-specific address in groups |
| `user_id` | `PeerId \| None` | The user principal's user ID |
| `group_id` | `PeerId \| None` | The user principal's group |
| `is_bot_admin` | `bool` | Whether this person was a Bot administrator when Core issued the principal |
| `is_private` | `bool` | Whether the user principal came from a private chat |
| `group_role` | `Literal["owner", "admin", "member", "unknown"]` | This person's role in the current group |
| `delivery_targets` | `tuple[DeliveryTarget, ...]` | Proactive delivery targets checked by Core |
| `schedule_delivery` | `ScheduleDeliveryMode \| None` | Delivery mode of the plugin's scheduled task |
| `unattended` | `bool` | Core issues a private-chat identity with this set to true when a user's own scheduled task is due. This is an unattended principal. There is no inbound message. Bot administrator status comes from the configuration when Core issues it |

`DeliveryTarget(kind, target_id, channel_id)` identifies the original recipient. Use `private` or `group` and the channel-specific peer ID. Pass the saved channel explicitly in background jobs. Compute storage keys with `format_scope` or use `principal.scope` for the current person or group.

`principal.scope` returns the user principal's chat scope in this format. It is an empty string for other principals. `principal.is_system` identifies a system principal. `principal.can_manage_group(group_id)` checks whether the user is an owner or administrator of that group. It only works for the user's current group. Being a Bot administrator does not make it return `True`.

### Mute methods

Use these methods to pause ordinary smalltalk and automatic URL previews in a group. Commands and active sessions still work:

```text
context.mute_group(group_id: PeerId, duration_minutes: float) -> None
context.unmute_group(group_id: PeerId) -> bool
context.is_group_muted(group_id: PeerId) -> bool
context.get_mute_remaining(group_id: PeerId) -> float
```

Group mutes apply to the current channel. `mute_group()` validates the peer ID and requires a positive finite duration in minutes. `unmute_group()` returns whether it removed a mute. `is_group_muted()` reports the current state. `get_mute_remaining()` returns the remaining minutes or zero.

### Application operations

Use `context.get_command_catalog()` for the command catalog and `context.list_plugins()` for loaded plugin names. The administrator command `/reload` displays instructions to restart the process and apply changes.

| Command | Permission | Scope |
|---|---|---|
| `/help`, `/plugins` | Everyone | Private chats and groups |
| `/reload`, `/metrics` | Bot administrators | Private chats and groups |
| Mute commands | Bot administrators | Groups only |
| `/set_secret`, `/get_secret` | Bot administrators | Private chats only |

See the [command entry index](09-plugins.md#command-entry-index) for the full list.

## Capability

`context.capabilities` exposes core capabilities for the current principal. `context.services` and `context.capabilities.services` expose the same read-only service mapping. For example, `smalltalk` requests speech synthesis as follows.

```python
voice = context.services.get("voice.synthesize_text")
if voice is None:
    return segments("现在不能合成语音")
audio = await voice("早上好")
```

Declarations and permissions determine which service keys are present. Use `context.capabilities.person_services` for per-person summaries. Optional core capabilities have the value `None` when unavailable.

When a property has a value, this call meets its conditions. The plugin that provides the service may still be unloaded. If it is, the call raises `RuntimeError`. Handle exceptions unless the descriptions below say that failures return `None` or an error value.

### Basic state and AI

Every context created by the application has these three properties:

| Property | Purpose |
|---|---|
| `is_bot_admin` | Boolean showing whether the current user principal is a Bot administrator. Use it only for rules about a specific object, such as stopping someone else's task. Manifest declarations and Core decide command permissions |
| `is_system` | Boolean showing whether a system principal started this call |
| `ai` | AI routes for the current plugin. The route, provider, model, and credential settings determine whether a call can succeed |

### Capabilities provided by Core

First, declare the capability in the manifest's `capabilities`. Property and declaration names usually match. The exception is `scope_forget`, which uses `forget_scope`. Each capability also limits which plugins can request it. See [declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities).

In the table, “follows a command” means that Core provides the capability only if the current user can use that command in the current chat. Before every call, Core checks this again with the latest configuration. If they lose access, the call raises `PermissionError`.

| Property | Used by | What it does | When available |
|---|---|---|---|
| `secret_admin` | Bot Core | Manages secrets with `get(path)` and `set(path, value)` | Follows `/set_secret` |
| `channel_media` | XiaoQing Chat | `get_message` and `get_image` read media, `builtin_stickers` and `proxy_media_hosts` describe the adapter | Requires a declared capability and a channel with media support |
| `channel_actions` | XiaoQing Chat | Runs a raw channel action and returns the response when available | Requires an adapter permission and a fresh authorization check on each call |
| `inbound_backlog` | XiaoQing Chat | Looks up messages from the same person that are still waiting, as described below | User principals |
| `command_runner` | XiaoQing Agent | Runs published commands as the initiator, as described below | User principals |
| `local_tools` | XiaoQing Agent | Checks access with `local_tools()` before running local code or reading and writing files | Follows `/shell` |
| `user_schedules` | XiaoQing Agent | Manages the private-chat person's scheduled tasks, as described below | User principals in private chats, including unattended principals |
| `scope_forget` | XiaoQing Chat's `/xc reset` | Forgets data for the current chat scope, as described below | Follows `/xc reset` in private chats and `/xc reset confirm` in groups |
| `web_person` | Pendo | Uses Pendo's capabilities as the person logged in on the Web, as described below | When declared |

#### `inbound_backlog`

`context.capabilities.inbound_backlog()` returns messages from the current sender that have arrived in this chat but are not being handled yet. Each message may include `message_id`, `message`, `raw_message`, and `time`. Messages from other people and chats are not visible.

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
- `request_texts` contains the initiator's own words. The command reads them from `context.request_texts`.

The command cannot be empty or exceed 4000 characters. If set, `operation_id` must have 1 to 64 characters and use only ASCII letters, digits, `.`, `_`, and `-`. Invalid values raise `ValueError`. If the command returns `DeliverySegments`, `command_runner()` returns it unchanged. The caller settles its receipt based on the actual delivery.

#### `user_schedules`

| Method | What it does |
|---|---|
| `create(trigger, task, data)` | Creates a scheduled task. Raises `ValueError` with an explanation if its format or a count or interval limit is not allowed |
| `entries()` | Lists the current user's own tasks |
| `cancel(id)` | Deletes one of the user's tasks. Returns `False` if nothing was deleted |

Await all three methods. Core uses the current user to set the task owner. Your plugin cannot change it. See [User scheduled tasks](03-plugin-development.md#user-scheduled-tasks) for trigger formats, limits, and what happens when a task is due.

#### `scope_forget`

`await context.capabilities.scope_forget()` asks Core to forget the scope of the current user's chat. It returns a `ForgetOutcome`:

- `failed`: Names of loaded plugins that did not clear their data this time. Core retries on a timer.
- `unloaded`: Names of plugins that are not loaded and have content in their data directories. They clear it the next time they load. Plugins that have never saved data are not listed.

It uses the permission of `/xc reset`, or `/xc reset confirm` in a group. Core checks it when providing the capability and before every call. See [`forget()`](03-plugin-development.md#forget) for the cleanup rules.

#### `web_person`

Use `await run((channel_id, user_id), work)` for a verified channel account or `await run(owner_id=owner, work=work)` for a stored account key. Pendo derives this identity from the authenticated session. Core issues a private principal and executes `work(capabilities)` on the bot loop. Pass exactly one identity and a callback.

### Capabilities provided by other plugins

Declare dependencies in `uses_services`. The table lists the keys and inputs for `await context.services[name](payload)`. The `memory`, `companion` and `life_context` groups also expose named methods.

| Service or group | Consumer | Input and purpose | Conditions |
|---|---|---|---|
| `codex.enqueue_arxiv_summary` | arXiv Filter | `{"date": date, "links": links}` queues a summary | System or user with `/codex` access |
| `voice.synthesize_text` | Smalltalk | Text, returns audio segments or `None` | Declared |
| `chat.reply` | Smalltalk | Text, returns reply segments | Declared |
| `agent.handle_turn`, `agent.report_delivery`, `agent.schedules` | Chat | Delegate a turn, report delivery or read schedules | User |
| `codex.agent_task` | Agent | `prompt`, optional `cwd` and `timeout_seconds` in (0, 86400] | `/codex` access |
| `codex.travel_postcards` | Life | `prompt` and `references` return travel images and text | System |
| `qingssh.agent_command` | Agent | `{"op": "list"}` or `op="run"` with `server`, `command` and `timeout_seconds` in (0, 86400] | `/ssh` access |
| `chat.history` | XiaoQing Agent uses XiaoQing Chat | Reads the current chat's history, as described below | User principals |
| `agent.overview`, `agent.decide_approval`, `agent.cancel_schedule` | Companion reads the overview, Pendo uses all three | Owner tasks and approvals | Attended private chat |
| `arxiv.feedback`, `chat.rhythm` | XiaoQing Companion uses arXiv Filter and XiaoQing Chat | Gets two summaries of the current scope for `/companion status`, as described below | User principals |
| `person_services` | Companion | `arxiv.feedback` and `agent.summary` for one person | Private scope |
| `pendo.day_summary` | XiaoQing Companion uses Pendo | Checks a private-chat person's plans for today, as described below | When declared, including system principals |
| `chat.ledger_switched` | XiaoQing Companion uses XiaoQing Chat | Tells chat that a ledger was switched on or off, as described below | When declared, including system principals |
| `chat.urgent_offer` | XiaoQing Companion uses XiaoQing Chat | Tells chat about an urgent item, as described below | When declared, including system principals |
| `life_context` | XiaoQing Chat uses XiaoQing Life | Reads XiaoQing's own online life, as described below | When declared, including system principals. User identity does not affect access |
| `memory` | XiaoQing Chat, Agent, Life, Companion, and Pendo use XiaoQing Memory | Reads, writes, or views the unified memory, as described below | When declared, including system principals |
| `companion` | Uses XiaoQing Companion | Reads and writes XiaoQing's proactive material ledger, as described below | When declared, including system principals |

#### `agent.handle_turn`

| Method | What it does |
|---|---|
| `context.services["agent.handle_turn"](turn)` | Asks the agent whether to take over. You can split deciding and running into two steps or do both at once. A result of `None` means chat continues normally |
| `context.services["agent.report_delivery"]({"task_id": task_id, "delivered": delivered})` | Tells the agent whether the current reply was sent. Pass `True`, `False`, or `None` for `delivered` |
| `context.services["agent.schedules"]({})` | Lists the private-chat person's scheduled tasks. Each item has the task in `task`, the next run's Unix time in seconds in `next_run_at`, and the repeat schedule in `repeat`. It returns an empty list in groups and when the agent is off |

Await all three methods.

#### `chat.history`

`await context.services["chat.history"](payload)` only reads the initiator's current chat. Core sets `chat` and ignores your value for it. The other fields are optional:

- `query` and `sender`: Filter by text or sender.
- `count`: Number of messages to read, from 1 to 50. The default is 20, which is also used for out-of-range values.
- `before`: Search before this message or page cursor.
- `images_only`: Set this to `True` to read only messages with images.

The result includes `messages`, `total`, `matched`, `earlier`, and a `before` value for the next page. If the page cursor is invalid, it also includes `error`.

#### `agent.overview`

`await context.services["agent.overview"]({})` returns this person's private-chat tasks, pending approvals, and scheduled tasks. It returns `None` when the agent is off. The result has four parts:

- `running`: Tasks that are running.
- `recent`: Recently finished tasks.
- `approvals`: Items waiting for this person's approval, each with the full action in `what`.
- `schedules`: Their scheduled tasks.

Pendo can also use two other methods:

- `await context.services["agent.decide_approval"]({"id": id, "approve": approve})` approves or rejects a pending item. If approved, the agent runs the stored action without changing its arguments. On success, it returns `{"state", "text"}`. If the item does not exist or has expired, or the agent is unavailable, it returns `{"error": description}`.
- `await context.services["agent.cancel_schedule"]({"id": id})` deletes one of the person's scheduled tasks and returns `{"cancelled": bool}`.

The mapping contains only declared and authorized keys.

#### `arxiv.feedback` and `chat.rhythm`

- `await context.services["arxiv.feedback"]({})` returns `{"relevant", "irrelevant"}` with the number of papers in each group.
- `await context.services["chat.rhythm"]({})` returns `{"messages", "hours"}` with the recorded message count and the hours when people usually talk.

The plugin that owns the data gets the scope from the user principal. The caller cannot choose it.

#### `person_services`

- `await context.capabilities.person_services["arxiv.feedback"](scope)` returns the paper counts `{"relevant", "irrelevant"}`.
- `await context.capabilities.person_services["agent.summary"](scope)` returns the counts `{"schedules", "approvals"}`, or `None` when the agent is off.

Any principal can call them, but `scope` must be a private scope such as `u-2-qq-gezdg`. Any other value raises `ValueError`. Core issues this person's current unattended private principal, then uses it to call the plugin that owns the data. Based on that principal, the plugin returns only the person's own data.

#### `pendo.day_summary`

`await context.services["pendo.day_summary"]({"scope": scope})` checks today's events and to-dos for `u-2-qq-gezdg`. It returns `{"date", "event_count", "upcoming", "open_tasks", "overdue_tasks", "busy_now", "next_event_in_minutes"}`. `busy_now` is true during an event or when the next one starts within 30 minutes. `next_event_in_minutes` is the number of minutes until the next event, or `None` if nothing else starts today. An invalid `scope` returns `{"error": description}`.

#### `chat.ledger_switched` and `chat.urgent_offer`

After changing a ledger's switch, Companion calls `await context.services["chat.ledger_switched"]({"scope": scope, "on": on})`. `scope` is `u-2-qq-gezdg` / `g-2-qq-gq2tm`, and `on` is the new state. Chat immediately starts or stops recording that chat's rhythm.

When a ledger accepts high-importance or soon-due material, Companion calls `await context.services["chat.urgent_offer"]({"scope": scope, "offer_id": offer_id})`. Core turns the arguments into the payload `{"scope", "offer_id"}`. Chat checks as soon as it can whether it should start a conversation. Both calls raise an exception if the chat plugin is absent.

#### `life_context`

`await turn_context(payload)` returns material for the current chat turn. `await export_memes(payload)` returns one page of meme images for chat to import. Both return `None` when nothing is available. The data is only about XiaoQing herself. Calling `export_memes()` without declaring `life.export_memes` raises `RuntimeError`.

#### `memory`

`record`, `recall`, `search`, and `page` each take a payload mapping and return a mapping or `None`. They return `None` if the memory plugin is disabled or hits an internal error. An invalid scope or payload returns a mapping with `error`. Await all four methods.

- XiaoQing Chat, Agent, and Life can use the read and write methods they declare.
- XiaoQing Companion and Pendo can use `page` to view the page for the user principal's scope. `page` works only for user principals.

Core provides only methods declared in `uses_services`. Calling an undeclared method raises `RuntimeError`. Core sets the caller name, principal type, and user's chat, ignoring fields of the same name supplied by your plugin.

#### `companion`

These methods each take a payload mapping and return a mapping. Await every call:

| Methods | Who can use them | Purpose |
|---|---|---|
| `offer`, `retract` | Any plugin that declares the service | Offer material, or withdraw your own material |
| `material`, `context`, `claim`, `report_outcome`, `enabled_scopes` | XiaoQing Chat | Get ranked material, read a state snapshot, claim an item before sending, report the result, and list enabled ledgers |
| `ledger`, `switch` | Pendo | View or switch the user principal's own ledger |

If a payload is malformed, the ledger returns `{"error": description}`. Calling a method not declared in `uses_services` raises `RuntimeError`. Core puts the caller name in the payload's `caller` field and ignores a value supplied by your plugin. To offer material, use `offer_material()` described above. It also handles timeouts and missing ledgers.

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

Most calls only need `route` and `messages`. Keep regular sampling and timeout settings in the route, and pass arguments only when a task needs different values. See [plugin route](06-configuration.md#plugin-route) for ranges and defaults. Replace `chat` below with a route already configured for your plugin:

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

- `required_modalities` lists the modalities your messages use. If any model selected from the route does not support them, the call raises `AIConfigError`.
- `pinned_model` selects one model already listed in the route. If that model has no key, the call raises `AIConfigError` and does not try another model.
- `extra_payload` adds other request fields. It cannot change the model, messages, `stream`, sampling settings, output limit, or tool fields. Using one of these fields raises `AIConfigError`.
- `adapt_messages` is an async function. It receives the messages and the current model's supported modalities, then returns the messages to send. Core calls it once before trying each model. It does not call it again when retrying the same model.
- A missing route, messages that are not a nonempty list of dictionaries, or an invalid argument raises `AIConfigError`. A failed model request raises `AIRequestError`. Check its `category` for the error type. If the whole model chain runs out of time, the category is `route_timeout`.
- An empty route name raises `ValueError`. If the shared HTTP session is unavailable, the call raises `RuntimeError`.

`list_models()` returns models with keys and the modalities you need, in route order:

```text
context.capabilities.ai.list_models(
    route: str,
    *,
    required_modalities: tuple[str, ...] = ("text",),
) -> tuple[AIModelInfo, ...]
```

It skips providers without keys. It raises `AIConfigError` if the route is invalid, the requested modalities are not supported, or none of its models has a key.

`transcribe()` uses a route that supports audio to turn speech into text:

```text
await context.capabilities.ai.transcribe(
    route: str,
    audio: bytes,
    *,
    audio_format: str = "mp3",
) -> str
```

Audio must not be empty and can have up to 25,000,000 bytes. The supported formats are `flac`, `mp3`, `mp4`, `mpeg`, `mpga`, `m4a`, `ogg`, `wav`, and `webm`. Silent audio may return an empty string. A bad size, format, or route configuration raises `AIConfigError`. A failed request raises `AIRequestError`.

### `AIModelInfo`

`list_models()` uses this type to describe an available model:

| Property | Type | Description |
|---|---|---|
| `name` | `str` | Model name in the project configuration, also called its profile |
| `provider` | `str` | Provider name |
| `model` | `str` | Model name sent to the provider |
| `modalities` | `tuple[str, ...]` | Input modalities the model declares support for |

### `AICompletionResult`

When `complete()` succeeds, it returns these values:

| Property | Type | Description |
|---|---|---|
| `response` | `dict[str, Any]` | JSON object returned by the provider |
| `profile` | `str` | Name of the model profile that succeeded |
| `provider` | `str` | Provider that succeeded |
| `model` | `str` | Model name returned by the provider, or the configured name if none was returned |
| `finish_reason` | `str` | Why the model stopped |
| `attempts` | `int` | Number of requests across the whole model chain, including retries |
| `content` | `str` | Text from a common Chat Completions response |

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

```text
node.walk() -> tuple[CommandCatalogNode, ...]
node.resolve_child(token: str) -> CommandCatalogNode | None
node.to_dict() -> dict[str, Any]
```

- `walk()` returns this node and every node below it in catalog order.
- `resolve_child()` finds a direct child by its canonical name or alias, or returns `None` if it doesn't exist.
- `to_dict()` returns the public catalog, including all child nodes, in a form you can serialize directly to JSON. `help`, `match`, and `subcommands` match the properties `help_text`, `match_mode`, and `children`. Other keys use the same names as their properties.

### `CommandInvocation`

`CommandInvocation` records the command path Core matched and the text left after each level:

| Property or method | Type | Description |
|---|---|---|
| `root` | `CommandCatalogNode` | Top-level command node |
| `chain` | `tuple[CommandCatalogNode, ...]` | Matched nodes, from root to leaf |
| `remainders` | `tuple[str, ...]` | Text left after matching each level |
| `node` | `CommandCatalogNode` | The deepest match |
| `arguments` | `str` | Business arguments after the deepest match |
| `remainder_after(depth)` | `str` | Text after a given level. The root's `depth` is 0. An out-of-range level raises `IndexError` |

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

## Send receipts (`core.sdk.delivery`)

Suppose your plugin needs to mark a reminder as sent. If it changes the state first and sending then fails, the reminder is lost. A send receipt lets your plugin wait for the actual result before it updates the state:

| Interface | Description |
|---|---|
| `DeliveryReceipt(*, expected_actions, commit, rollback, unknown)` | Receipt for one logical reply. Pass all four arguments by keyword. It calls `commit` after every physical message is confirmed, `rollback` after a definite failure, or `unknown` when the result is unknown. It settles at most once. Set `expected_actions` to 1 for one logical reply. Core increases it when a message is split |
| `await receipt.record(delivered)` | Records a transport result: `True`, `False`, or `None` for unknown. Any other value raises `TypeError` |
| `receipt.message_ids` | IDs of the physical messages confirmed as sent, in sending order. It includes every part of a long reply and can be read in the commit callback. When the result is unknown, it may be empty or incomplete |
| `receipt.resolved` / `committed` / `outcome` | Whether the receipt is settled, whether its commit callback succeeded, and its final result. Check `resolved` before reading `outcome` |
| `receipt.callback_error` | Exception raised by a settlement callback, or `None` if there was none. It does not change the recorded transport result |
| `DeliverySegments(values, receipt=None, *, outcome=None)` | Message segments with a receipt. When a plugin entry returns them, Core settles the receipt based on the actual result. The receipt and command outcome are in `delivery_receipt` and `command_outcome` |
| `CommandOutcome(state, next_command="", result_text="", has_more=None, page=None, confirmation_command="", record_id="")` | Command status and results that code can read. It is sent through the `outcome` of `DeliverySegments`. The next table explains its fields |
| `merge_delivery_outcomes(outcomes)` | Combines delivery results from several parts. It is `False` if any part definitely failed, `True` if every part was definitely delivered, and otherwise `None` |
| `await send_with_receipt(send_action, action, receipt)` | Sends one action with a receipt and returns the result of `send_action`. If Core has taken over the receipt, Core settles it based on the actual result. The function does not settle it again |

`send_with_receipt()` raises exceptions from `send_action` unchanged. A timeout, for example, may mean that the result is unknown. You must decide how to settle it for your transport. In this example, the three callbacks mark a reminder as sent, put it back in the queue, or leave it for review:

```python
from core.sdk.delivery import DeliveryReceipt, send_with_receipt
from core.sdk.plugin_base import build_action, segments

# Commit, roll back, or mark unknown based on real delivery acknowledgement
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
> With `unknown`, the message may already have been sent. Don't put it back in a state where it can be resent automatically. See [message returns](03-plugin-development.md#message-returns) for a complete example and how to choose a policy.

`CommandOutcome` has these fields:

| Field | Meaning |
|---|---|
| `state` | `completed` means done, `accepted` delegates completion to the plugin, `error` means failed, `incomplete` requires another step and `unknown` needs verification |
| `next_command` | Command for the next page |
| `result_text` | Result text that code can read directly |
| `has_more` | Whether there is another page. `False` means this is the last page. `None` means it is not known whether all pages were found |
| `page` | Current page number |
| `record_id` | Provider-supplied ID of the submitted record. An empty string means the provider omitted the ID |
| `confirmation_command` | Command that continues a pending action unchanged after the user explicitly agrees |

Use `core.sdk.delivery.command_result(content, state="completed")` for text or segments. Use `CommandOutcome(..., result_text=...).segments()` for details such as record IDs. Use `core.sdk.public_errors.command_error(message)` for validation failures. Return `unknown` for uncertain partial writes, timeouts or failed readbacks. Agent pauses subsequent actions and blocks repeat submissions in the same task when the outcome is unknown or missing.

## Logging (`core.shared.log`)

`LogEvent` records one event and hides message content and credentials when you create it. Get a logger with `logging.getLogger(__name__)`, then pass the event as its message:

```python
import logging

from core.shared.log import LogEvent

# Use module loggers; Core redacts structured fields and attaches the request_id automatically
log = logging.getLogger(__name__)
log.info(LogEvent("reply.done", chat_id=1))
```

See [logs and metrics in the plugin guide](03-plugin-development.md#logs-and-metrics) for field rules, request IDs, and log levels.

| Interface | Description |
|---|---|
| `LogEvent(name, /, **fields)` | Creates a redacted log event, for example `log.info(LogEvent("reply.done", chat_id=1))` |
| `event.name` | Event name |
| `event.fields` | `Mapping[str, object]` with redacted, flattened fields for tests to read |
| `str(event)` / `repr(event)` | Log text in the form `name k1=v1 k2=v2`, without original values |
| `log_scope(request_id)` | Context manager that adds `request_id` to logs inside the block. `None` clears it. Leaving the block restores the previous value. Plugins only use it in long-running loops |
| `current_request_id()` | Request ID for the current scope, or `None` outside any scope |
| `new_request_id()` | Creates an 8-character hexadecimal request ID. Core creates one for every inbound message, including its replies, and every scheduled run. Plugins do not call this function |
| `summarize_exception(exc)` | Returns an `ExceptionSummary` with only the parts of an exception that are safe to log. It does not include the exception message |
| `ExceptionSummary(type_name, location, cause, details)` | Exception summary, explained in the next table. As a `LogEvent` field, it produces the same log fields as the original exception |
| `exception_chain(exc)` | Returns `exc` and its `__cause__` / unsuppressed `__context__`, from outermost to innermost, with at most 8 exceptions |

| `ExceptionSummary` field | Meaning |
|---|---|
| `type_name` | Exception type name |
| `location` | Error location in the form `file:line`, selected like `error.at`. It is `None` without a traceback |
| `cause` | Name of the innermost type in the exception chain, or `None` if there is no chain |
| `details` | Status codes and similar details. It may include `status`, `errno`, `winerror`, `returncode`, `lineno`, `colno`, `sqlite`, and `module` |

The process startup code uses `LoggingSettings`, `setup_logging()`, `bootstrap_logging()`, and `asyncio_exception_handler()`. Plugins do not call them:

1. Before the process reads its configuration, `bootstrap_logging()` turns on console output only. It also records uncaught exceptions as log events.
2. After reading the configuration, `XiaoQingApp` calls `setup_logging(settings, log_dir)` to switch to the configured outputs.
3. `app.start()` installs `asyncio_exception_handler` on the event loop. Exceptions nobody handles are logged as `asyncio.unhandled`.

See [logging settings](06-configuration.md#logging-settings) for the configuration fields.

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
| `PUBLIC_ERROR_PREFIX` | Start of every public error message. Programs that can only read reply text, such as the command matrix, use it to recognize errors |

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

## Session API

### Context methods

A session lets your plugin remember where this person left off and handle their next message. Use `create_session()` to start one:

```text
await context.create_session(
    initial_data: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Session
```

`timeout` is how many idle seconds pass before the session ends. If you don't set it, Core uses the global `session_timeout`, which defaults to 300 seconds. After it expires, you can call `create_session()` again.

`initial_data` can contain dictionaries, lists, tuples, strings, bytes, integers, floats, booleans, and `None`. Dictionary keys must be strings. The data can have up to 64 levels and 100000 nodes, but no reference cycles. An invalid type, size, or timeout raises `TypeError` or `ValueError`. If there is no current user or session service, the call raises `RuntimeError`.

> [!WARNING]
> A user has one private session. In groups, the same user has one session per group. All plugins share these sessions, and starting a new one replaces any existing one in the same place. Check that `session.plugin_name` is your plugin before you read or change it.

Use these methods to read, change, end, or check the current session:

```text
await context.get_session() -> Session | None
await context.update_session(callback: Callable[[Session], Any]) -> Any
await context.end_session() -> bool
await context.has_session() -> bool
```

| Method | What it does |
|---|---|
| `get_session()` | Returns a separate copy of the current session and restarts its idle timeout. It returns `None` if there is no session. Changes to the copy are not saved |
| `update_session()` | Gives your callback a working copy. The callback can be synchronous or asynchronous. If it returns successfully, Core saves all its changes together and returns its result. If it fails or is canceled, its changes are not saved. The method returns `None` if there is no session |
| `end_session()` | Ends the session. It returns `True` on success, or `False` if there is no session |
| `has_session()` | Checks whether there is an active session without resetting its idle timeout |

Use `update_session()` to change a session from a command entry or background task:

```python
# Update an existing session atomically from a command handler or background task; return False to abort
def confirm(session):
    if session.plugin_name != context.plugin_name:
        return False
    session.set("step", "confirm")
    return True


saved = await context.update_session(confirm)
```

Inside the callback, you cannot call `update_session()` again or access another session. Doing so raises `RuntimeError`. If the callback returns a Task or Future that is already scheduled, Core cancels it and raises `TypeError`. If you need to coordinate several sessions, do it outside the callback.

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
| `version` | `int` | Version count, which increases by one after each successful save |

### `Session` methods

```text
session.get(key, default=None) -> Any
session.set(key, value) -> None
session.delete(key) -> bool
session.clear() -> None
session.update() -> None
session.is_expired() -> bool
```

| Method | What it does |
|---|---|
| `get()` | Reads a business value, or returns `default` if it doesn't exist |
| `set()` | Sets a business value |
| `delete()` | Deletes a business value. Returns `True` if it existed and `False` if it did not |
| `clear()` | Clears all business data without ending the session |
| `update()` | Updates this object's timestamp and increases its local version count by one. It does not save the session |
| `is_expired()` | Checks whether the session has passed its idle timeout |

Changes to the `session` passed to `handle_session()` or to the copy in an `update_session()` callback are saved when the function returns normally. Changes to the copy from `get_session()` are not saved.

<a id="persona-card"></a>

## Persona card (`core.sdk.persona`)

The Chat, Agent and Life plugins read the persona card with the same parser. A tag at the end of a heading, 〔聊天〕 (chat), 〔办事〕 (tasks), 〔心境〕 (moods) or 〔作息〕 (routine), decides who receives the section. Sections without a tag are facts about the character:

```python
from core.sdk.persona import PersonaCard

config = context.get_settings_snapshot().config
card   = PersonaCard.configured(config)

card.facts(config.get("bot_name"))      # facts about the character
card.for_agent(config.get("bot_name"))  # facts plus the 〔办事〕 sections
card.slot_at(context.now())             # the current routine slot, None in free time
```

An empty card, an unknown tag or a malformed routine entry raises `ValueError`.

<a id="argument-parsing"></a>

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

Nonempty text without whitespace, quotes, or backslashes is returned unchanged. Other text is quoted. An argument that is not a `str` raises `TypeError`. For example, `tokenize(quote_token("上海 天气"))` returns `["上海 天气"]`.

## Plugin entry signatures

Core calls the entries below by their fixed names, or by the names in your manifest. We recommend `async def`. Core also accepts a synchronous `def` with the same arguments and runs it under the plugin's synchronous thread limits. If that function returns an awaitable, Core awaits the result.

A declared service receives `callback(payload, context)`. Each service defines the type of its payload and result. See [Declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities).

All message hooks receive `(request, context)`. Import `PluginRequest` from `core.sdk.message`. Read normalized message text from `request.text`, and the standard event view from `request.event`. The command handler also receives the canonical top-level name and arguments in `request.command` and `request.args`. The identifiers `request.user_id`, `request.group_id` and `request.message_id` are integers or strings when present.

| Hook | Result |
|---|---|
| `handle`, `handle_smalltalk`, `call_bot_name_only` | standard segment list. Use `segments("text")` for text, `[]` for no reply or `DeliverySegments` to attach a receipt |
| `handle_session` | The same replies, or `None` to continue command matching. The working session is `request.session` |
| `observe_message`, `close_session` | Return `None`. The first observes eligible messages. The second releases session resources using `request.session` |

Each segment has a nonempty string `type` and a dictionary `data`. Core validates the list and constructs the canonical action. Use `context.send_action()` for an explicit action. The [plugin guide](03-plugin-development.md#runtime-entry-points) covers routing order and session error handling.

### Lifecycle

Core calls `init(context)` before your plugin starts handling requests and `shutdown(context)` before it closes. Each call has up to 30 seconds:

```python
async def init(context: PluginContextProtocol) -> None: ...


async def shutdown(context: PluginContextProtocol) -> None: ...
```

### Schedule

When a plugin's scheduled task is due, Core calls the function named in its manifest:

```python
async def scheduled_handler(
    context: PluginContextProtocol,
) -> Segments | list[ScheduledDelivery] | None: ...
```

What to return depends on `delivery` in the manifest:

| `delivery` | Return value |
|---|---|
| `broadcast` | A list of standard segments, or `[]` to skip this run |
| `targeted` | `list[ScheduledDelivery]`. Group targets must be in the current schedule's `group_ids` |
| `reply` | `list[ScheduledDelivery]`. Group targets are the groups where the plugin recorded requests, so the limit above does not apply |
| `silent` | `None` |

Return `[]` from a `targeted` or `reply` task when there is nothing to deliver. Core checks the targets, builds canonical actions, and sends them.

For `targeted` and `reply`, use these methods to choose the recipient:

```text
ScheduledDelivery.group(group_id, message, *, receipt=None, channel_id=None)
ScheduledDelivery.private(user_id, message, *, receipt=None, channel_id=None, reply_owner="")
ScheduledDelivery(target, message, receipt=None, confirm="", settle="", payload={}, timeout_seconds=None, reply_owner="")
```

Personal `targeted` notifications resolve the primary account at execution time, including private sends through `context.send_action`. A private `reply` requires the original endpoint in `target` and the request-time `principal.person_id` in `reply_owner`. Missing ownership settles as undelivered. Core indexes receipts by owner scope and rechecks the binding after confirmation, before transport. Unlinking cancels pending replies. Forgetting that scope removes its receipts and stops sends still in confirmation. Group replies retain their original channel and group.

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

Targets use the channel’s own identifier format. Messages must contain content. A target or ID of the wrong type raises `TypeError`. An ID of zero or less, or an empty message, raises `ValueError`.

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

## Standard event fields

Use `request.user_id`, `request.group_id`, `request.message_id` and `request.text` for identity and normalized text. Standard fields such as the sender profile or attached images is available in `request.event`.

```python
from core.sdk.message import iter_message_segments, sender_display_name

images = [part for part in iter_message_segments(request.event) if part["type"] == "image"]
sender_name = sender_display_name(request.event.get("sender"))
```

`sender_display_name()` reads the standard display name supplied by the adapter.

## Inbound API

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
| `413` | The request body is larger than 1 MiB |
| `415` | Unsupported media type |
| `500` | The handler raised an exception, or delivery of a standard request's reply was not confirmed |
| `503` | The service is shutting down or its receive queue is full |

### `WebSocket /ws`

This connection can receive OneBot v11 event JSON and send OneBot action JSON. It uses the same token rules as HTTP inbound. `/ws` is the default path, which you can change in `inbound_ws_uri`.

A failed authentication during the handshake returns `401`. If the server has stopped accepting events, it returns `503`. Core skips frames that are not valid JSON. If JSON is not an object or an event is invalid, it sends JSON with an `error`. If the queue is full, it sends `{"error": "Inbound event queue overloaded"}`.

### `GET /health`

Use this endpoint to check whether the service is running. It returns the service state, runtime version, uptime, request count, and WebSocket connection count. It also includes plugin, session, and task counts when they can be read.

### `GET /metrics`

Use this endpoint to check plugin execution statistics. Core records every command execution, and plugins can record their own work too. It does not include message counts or queue metrics:

- `uptime_seconds`: How many seconds the metrics collector has been running.
- `global`: Recorded call count, total time, average time, shortest and longest times, slow calls, errors, cancellations, and success rate.
- `plugins_count`, `commands_count`: Number of plugins and commands with recorded data.
- `top_slow_plugins`: The 5 plugins with the longest average times.

It returns `501` if no metrics source is set, or `500` if the metrics cannot be read.

`/health`, `/metrics`, and `POST /event` work only when HTTP inbound is enabled. They use the same Bearer token as WebSocket handshakes. `inbound_token` cannot be empty when an HTTP or WebSocket listener is enabled.

## Outbound actions

Both targets below use the current channel.

```python
from core.sdk.plugin_base import build_action, segments

channel = context.current_channel_id
group = build_action(segments("Hi"), None, 123456789, channel)
private = build_action(segments("Hi"), 123456789, None, channel)
```

## Next steps

- Build a plugin step by step: [plugin development](03-plugin-development.md)
- Check configuration fields and ranges: [configuration](06-configuration.md)
- Learn about permissions, background tasks, and concurrency: [advanced topics](07-advanced.md)
