# 07 - Advanced topics

[中文](../07-advanced.md) | English

Some features take more than one command. XiaoQing may need to wait for a user's next answer, run something in the background for a few minutes, or send a message at a set time. This chapter covers these tasks, then explains concurrency, saved data, errors, testing, and deployment.

> [!TIP]
> Build a basic plugin with the [plugin development guide](03-plugin-development.md) first, then use this chapter as you need it. See the [API reference](05-api-reference.md) for full signatures.

## Private API register

Third-party libraries promise stability only for their public APIs. An upgrade may rename an internal method or change how it works. XiaoQing still needs a few private APIs, so they are all listed here. Check this table when you upgrade a dependency to find the code you need to test again.

| Location | Private API | Purpose | If it is unavailable or fails |
|---|---|---|---|
| `core/plugin_manager_support.py` | `importlib._bootstrap._get_module_lock` | Wait for related module imports before reloading a plugin | Find it with `getattr`, then check that its module lock really blocks imports. If not, use restart-only mode. Plugin changes then need a process restart |
| `core/scheduler.py` | APScheduler's internal job store, executor, timer, and pending future | Wait for running jobs when the scheduler shuts down or its time zone changes | Check the required attributes, methods, and data types. If they cannot be used, switch to the public shutdown method and wait up to 5 seconds |
| `plugins/jupyter/jupyter_manager.py` | Jupyter's `_kill_kernel` and cleanup methods that may differ between versions | Stop a kernel across different Jupyter versions | `_invoke_cleanup` reads each method's signature and passes only the keyword arguments it accepts. If one method fails, try the next and record the result in the cleanup report |
| `plugins/codex/runner.py` | `process._transport.get_pipe_transport` | Close remaining pipes if output could not be fully read after stopping a child process | Check that the method is callable. If one pipe fails to close, still close the others. Stopping the process tree and waiting for it is a separate step |

Each use must check the API, keep errors from stopping other cleanup steps, provide another cleanup method, and have upgrade tests. After upgrading a dependency, run the private API probe tests and test a full shutdown.

## Permission model

Suppose group administrators can clear a group's chat history, but only Bot administrators can run server commands. If each plugin made its own checks, a command could get different results when someone sends it directly and when the agent runs it.

The project uses one permission system instead. Each command says who can use it and where in `plugin.json`, and Core's `core.router.command_access` checks these rules for every plugin.

| Declaration | Meaning |
|---|---|
| `admin_only: true` | Only Bot administrators can use this top-level command. Core turns it into `permission: bot_admin` |
| `permission` | `public` is for everyone. `group_admin` is for the current group's owner, its administrators, and Bot administrators. `bot_admin` is only for Bot administrators. Child commands can only be more restrictive |
| `contexts` | Where the command can be used: `private`, `group`. A child can be used only where both it and its parent allow |

Core uses this check when:

- A command runs. The rules are the same when a user sends it and when the agent uses `command_runner`.
- A session continues. Before each later message, Core checks that this person can use at least one top-level command from the plugin that owns the session. If not, it closes the session. This does not affect plugins without top-level commands.
- It provides other capabilities. Secret management follows `/set_secret`, QQ operations (`onebot_actions`) follow `/qq`, and arXiv summaries started by users follow `/codex`. The agent's local tools, SSH, and Codex follow `/shell`, `/ssh`, and `/codex`. Forgetting a scope (`scope_forget`) follows `/xc reset` in private chats and `/xc reset confirm` in groups. Core checks the current configuration before every use. The plugin's own scheduled arXiv task runs as the system, so it can use summaries directly.
- The model sees the agent's command list. It includes only commands the initiator can use now.

If one command has actions with different permissions, make them separate subcommands. For example, everyone can use Minecraft's `/mc`, but only Bot administrators can use `/mc run`:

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

The public `/mc say` is another subcommand. `/xc reset confirm` is also separate from `/xc reset`, which can be used in private chats. The confirmation command works only in groups and needs group administrator permission.

When handling a command, use the subcommand whose permission Core has checked:

```python
# plugins/minecraft/main.py
from core.router import resolve_context_subcommand

# Dispatch by Core's permission-checked subcommand instead of re-parsing args yourself
subcommand, arguments = resolve_context_subcommand(context, "minecraft.mc", args)
if subcommand == "run":
    return await run_server_command(arguments)
```

Your plugin supplies `run_server_command()`. Before changing data, also check which subcommand started the call. For example, color only accepts writes through its `add` and `delete` nodes.

> [!WARNING]
> Don't use `is_bot_admin` in place of command declarations, and don't parse the text again to choose a restricted action. `context.capabilities.is_bot_admin` is only for rules about specific objects. For example, only the person who started an agent task or a Bot administrator can stop it.

## Multi-turn session pattern

In a number-guessing game, your plugin needs to remember the answer and number of guesses while it waits for the next message. A session sends later messages to the same plugin and saves data between steps:

```mermaid
flowchart TD
    A["Command entry"] --> B["create_session()"]
    B --> C["Later user message"]
    C --> D["handle_session()"]
    D --> E["Save changes on return"]
    E --> F["end_session()"]
```

In this example, the user guesses a number from 1 to 100. The session ends when they find the answer:

```python
# plugins/guess_number/main.py
import random

from core.args import parse_int
from core.plugin_base import segments


async def handle(command, args, event, context):
    # Open a 5-minute session with the secret answer and initial attempt counter
    await context.create_session(
        {"answer": random.randint(1, 100), "attempts": 0},
        timeout=300.0,
    )
    return segments("请输入 1 到 100 的整数")


async def handle_session(text, event, context, session):
    # Mutate the working copy directly; Core commits all changes when this returns normally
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

When it calls `handle_session()`, Core locks the session and gives your plugin a working copy. Change `session` directly. Your changes are saved only when the function returns normally. If it raises an exception, Core discards the changes, calls the plugin's `close_session()`, and ends the session. If it returns `None`, the changes are still saved, but the message can go on to match a command.

> [!WARNING]
> Don't call `context.update_session()` inside `handle_session()`. It tries to change the session that is already locked and raises `RuntimeError`. Use `update_session()` from a command entry or separate background task. It waits until Core finishes handling the current message.

Each update can access only one session. Don't read or change another session in its callback. To coordinate several users or groups, do that work outside the callback. Save the result with a business database or a dedicated lock.

Core checks the permission rules above every time a session continues. If the user has lost access or cannot use the plugin in this chat, Core calls the plugin's `close_session()`, ends the session, and replies `你在这里已经不能再用这个功能，会话已关闭` ("You can't use this feature here any more. The session is closed"). See [`close_session()`](03-plugin-development.md#close_session) for exit words and cleanup after errors. See the [Session API](05-api-reference.md#session-api) for all session methods.

## Background-task pattern

An analysis may need 10 minutes, but a plugin entry normally has 60 seconds. Let the command save the task and reply with its ID right away. Your plugin's own background program can then finish the work:

```mermaid
flowchart LR
    subgraph Cmd["Command entry"]
        A1["Validate task"] --> A2["Write queue and persistent state"] --> A3["Return job ID"]
    end
    subgraph Worker["Background worker"]
        B1["Execute task"] --> B2["Save artifacts"] --> B3["context.send_action()"] --> B4["Commit completion state"]
    end
    A2 -.-> B1
```

The worker is the background program that takes tasks from the queue and runs them. Decide these points before you build it. Otherwise, the queue may grow without a limit or a restart may run the same task twice:

- **Queue size**: Limit queued tasks per user, per label, and for the whole plugin. If the queue is full, tell the user right away.
- **Running tasks**: Limit how many tasks run at the same time.
- **Cancellation**: Handle queued and running tasks separately, and stop the full process tree a task started.
- **Restarts**: Decide which tasks continue and which are marked as interrupted. Use idempotency keys to recognize the same task and avoid running it twice.
- **Output**: Limit output bytes, files, and messages.
- **Reloads**: After checking the new manifest and files, Core cancels entries running in the old version and waits up to 5 seconds by default (`drain_timeout_seconds`). Once they have finished, it calls `shutdown()` and waits up to 30 seconds. Your plugin must stop taking new tasks and handle background tasks there. Core imports and initializes the new version only after the old one shuts down successfully. If old entries don't finish in time or `shutdown()` fails, Core quarantines the plugin and does not load the new version.
- **Completion**: Update the business state after delivery is confirmed. Handle definite failures and unknown results separately. Never resend automatically when the result is unknown.

See the Codex plugin and XiaoQing Agent for complete implementations.

The agent also handles a special case. A command may reserve an image and return a send receipt before the agent sends the attachment. The agent keeps the receipt and updates the business state when the attachment is actually sent. If sending fails or the task ends first, it releases the reservation. See [send receipts](05-api-reference.md#send-receipts-coredelivery) for how to use them.

## Scheduled tasks

If you want to send the weather at 8 a.m. every day, a command cannot keep running until tomorrow. Put the time and handler name in the manifest's `schedule`, and Core will call the function when it is due.

See [schedule fields](03-plugin-development.md#schedule-fields) for all fields, delivery modes, and target-group rules. See [schedule functions](03-plugin-development.md#schedule-functions) for how to write the handler. These common CronTrigger values use the configured time zone:

| Schedule | `cron` |
|---|---|
| Daily at 08:00 | `{"hour": 8, "minute": 0}` |
| Every two hours | `{"hour": "*/2"}` |
| Weekdays at 09:00 | `{"day_of_week": "mon-fri", "hour": 9}` |
| First day of each month | `{"day": 1, "hour": 0}` |

Core does not start another copy of a plugin task that is still running. If several runs were missed, it combines them into one. It does not run one that is more than 60 seconds late.

Core updates a plugin's scheduled tasks after it loads, reloads, or unloads the plugin. It checks every new task before replacing the old set. If a task is invalid, the plugin's commands still work, but the scheduled tasks from this update do not run. Core logs `plugin.change_handler.failed`.

Suppose you send a notice to ten groups and it fails at the fourth. If you start over next time, the first three get it twice. `core.durable_fanout` records progress for each group, so the next run handles only the groups left:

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
    # Resume unfinished deliveries if a pending file exists; otherwise create a new batch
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

    # Send one group at a time and record progress only after delivery confirmation or unknown outcome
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

    # Remove the progress file once every target has been handled
    if pending.complete:
        await to_thread_owned(clear_pending, path)
```

Register this function as a `targeted` scheduled task. Use a `sequential` plugin or your own lock to keep it from running more than once at the same time. The function sends its own messages, so it returns none at the end. File work runs in a thread, and the function waits until each write is really finished.

This example also marks unknown results as handled. It is for announcements where missing one is better than sending it twice. If missing one is worse, save a separate “unknown” state for someone to check. Never resend it directly. Handle sending exceptions according to your transport. See `plugins/chime/main.py` for a complete example.

Each progress file keeps one pending notice. Creating another replaces it, so call `load_pending()` first. Each notice can have up to 1000 targets and 1000 message segments. Targets cannot be empty or repeated, and `event_id` has a limit of 256 characters. Invalid data in an existing file raises `DurableFanoutStateError`. Damaged JSON raises its parse error.

## Declared services

Suppose `smalltalk` wants `voice` to turn a reply into audio. If it imports the `voice` function directly, it skips plugin loading and usage checks. It may also keep calling old code after a reload. Through a Core service, it finds the plugin currently loaded and Core checks both plugins' declarations.

Core defines every available service. The plugin that provides a service exports a function in `services`. See [declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities) for its fields. The plugin that uses it adds `uses_services`:

```json
{
  "uses_services": ["voice.synthesize_text"]
}
```

Call the service through `capabilities`. For example, `smalltalk` uses `context.capabilities.voice_synthesis.synthesize_text(text)`.

Core checks the service name, provider, caller, callback, and required capability. The call uses the provider plugin's queue, concurrency, and time limits. During a reload, Core first checks the new manifest and files. If they pass, it stops the old version from accepting calls, cancels running calls, and waits up to 5 seconds by default for them to finish. After the old version's `shutdown()` completes, Core imports and initializes the new one, so the service is unavailable during this time. See [generation publication](02-architecture.md#generation-publication) for when Core can restore the old version or must quarantine the plugin.

Each service is provided by one specific plugin. Most also limit who can call them, but `companion.offer` and `companion.retract` are open services. Their callers in the service catalog are `None`, so any plugin can use them if it declares them in its own `uses_services`. The provider leaves out `callers` when it exports them. Core checks the caller's currently loaded `plugin.json` on every call.

Any plugin may send bad data to an open service. The provider should return an error description, not raise an exception. Repeated exceptions make Core pause the whole provider plugin, which also stops every other plugin from using it.

Change all of these when you add a service or capability:

1. Add its name to `PluginServiceName` or `PluginCapabilityName`.
2. Define who provides and uses the service. Use `None` as the callers for an open service. For a capability, define which plugins can request it.
3. Add its Protocol or capability type.
4. Update the manifest.
5. Test authorization and the plugin lifecycle.

## Embedded Web services

Some plugins need a web page as well as QQ commands. Pendo, for example, lets you manage your schedule in a browser. A plugin can start FastAPI or another async service in `init()` and stop it in `shutdown()`:

```python
# plugins/example_web/main.py
async def init(context):
    # Attach the embedded server to generation-local state so shutdown() stops it on reload
    server = await start_web_server(context)
    context.state["web_server"] = server


async def shutdown(context):
    server = context.state.get("web_server")
    if server is not None:
        await server.stop()
```

Your plugin supplies `start_web_server()`. If it cannot start, it should release any port, connection, or background task it already started, then raise an error. This lets the plugin start again after a reload.

If there is a lot of Web code, you can divide it like this:

```text
plugin/
├── main.py  Core lifecycle
├── config.py  Config parsing
├── services/  Business services
├── web/
│   ├── server.py  Web lifecycle
│   ├── api/  Routes
│   ├── auth.py  Auth and sessions
│   └── static/  Frontend resources
└── data access  DB and repositories
```

Each part manages its own data and resources:

- The plugin starts and stops the Web server as part of its lifecycle.
- Database code starts, commits, and rolls back transactions.
- Authentication code manages credentials and login sessions.
- Routes check request values and format responses.

See the [Pendo architecture (Chinese)](../../plugins/pendo/ARCHITECTURE.md) for a complete example.

## URL processing extensions

A message may link to a public web page or to a device on the internal network. If your plugin opens any link directly, it could share internal content with a group or get stuck on a huge page. Messages that contain only one URL are checked in the Dispatcher's URL stage before URL Parser handles them:

1. Normalize the URL.
2. Check its scheme, DNS, target network, and every redirect.
3. Limit connection time, total time, and response size.
4. Check the content type.
5. Extract a title and summary within their length limits, along with supported media.
6. Create OneBot segments.

Use the same safe client when your plugin reads public web pages:

```python
from core.safe_http import fetch_public_html

# Validate untrusted URLs and redirects through safe_http before building a preview
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个网页没有可用的预览")
```

The function returns `None` if the HTTP status is not successful or the response is not HTML. An unsafe target or too many redirects raises `UnsafeUrlError`. A response that is too large or has an invalid format raises `SafeHttpError`. Timeouts and other network errors also raise exceptions, which your plugin must handle.

`core.safe_http` checks targets and redirects and limits the download size. For a fixed API address, you can use `core.bounded_http` to limit the response. If users or outside content choose the address, use `core.safe_http`. Your business code should only handle content that has passed these checks.

> [!WARNING]
> Don't use `context.http_session.get()` directly for an address sent by a user. It does not check internal addresses, DNS, or redirects for you. See [HTTP](03-plugin-development.md#http) for a complete example.

## Smalltalk Provider

One plugin should reply to ordinary chat. Otherwise, every plugin could try to answer the same message. Use `plugins.smalltalk_provider` to choose that plugin. It needs a `handle_smalltalk()` function:

```python
async def handle_smalltalk(text, event, context): ...
```

Your smalltalk plugin can add these steps as needed:

- Decide whether to reply
- Limit replies by user, group, and session
- Prepare chat context and images
- Decide how to reply
- Generate content with an AI route
- Check the reply before sending it
- Return or send segments
- Learn memories and ways of speaking

Commands, URLs, sessions, and ordinary chat are handled separately. A smalltalk plugin only replies to ordinary chat and does not need to match commands again. See [how messages are handled](08-message-flow.md#5-dispatcher-ag-stages).

When someone clearly calls XiaoQing, `xiaoqing_chat` uses `agent.handle_turn` to ask whether `xiaoqing_agent` should take over. It also starts generating a chat reply. If the agent takes over, chat drops its reply. If not, it uses the reply it already started, so it does not need to begin again.

## Concurrency and backpressure

When several groups send slow requests at once, they could use up all the threads, memory, or external service quota. Core limits work at three levels. When there is too much work, it makes new requests wait or rejects them:

1. `max_concurrency` limits how many messages Dispatcher handles at once. The default is 5. Extra messages wait.
2. `plugin_execution` limits active calls, waiting calls, and time for each plugin. A `parallel` plugin handles 4 calls by default, with space for 64 more to wait. Waiting and running together have a default limit of 60 seconds.
3. `run_sync()` limits blocking work. Core has 4 synchronous threads. A plugin uses 1 by default and can be set to use up to 3. Each plugin has space for 16 waiting tasks by default, with 256 across all plugins. If several plugins are waiting, Core takes turns between them.

The message a user sees depends on which entry reaches a limit. When a command is busy, they see `⚠️ 插件繁忙，请稍后重试（request_id：3f9a1c2e）` ("Plugin busy. Please try again later"). Other states are "执行超时" (timed out), "正在重载或已卸载" (reloading or unloaded), and "当前不可用" (unavailable). For sessions, "插件" becomes "会话插件". URLs and ordinary chat do not send this message. They only add a log entry. Use the request ID to find it.

`plugin_execution` also pauses a plugin that keeps failing. By default, it is paused for 60 seconds after 3 failures in a row. This is called opening its circuit. A timeout opens the circuit immediately. One successful call resets the failure count. See [plugin execution settings](06-configuration.md#plugin-execution-settings) to check or change every limit and default.

> [!WARNING]
> Catch `TimeoutError` from external services inside your plugin entry. If it reaches Core directly, Core treats the entire entry as timed out and pauses your plugin right away.

Your plugin may also run several operations at once. If it needs data from 20 addresses, use `gather_bounded()` to limit how many requests run at the same time:

```python
# Cap concurrent outbound requests so batch lookups cannot saturate connections or time out
results = await gather_bounded(
    (fetch_one(item) for item in items),
    limit=4,
)
```

Set a count or byte limit for background queues, HTTP connection pools, caches, file reads, and output. When you reach a limit, make new work wait or reject it with a clear reason. Don't let data keep growing in memory.

## Caches and persistent state

Some data only makes the next request faster. Other data must survive a restart. Choose where to keep it first, then decide how to clean it up or recover it.

### Memory cache

You can keep parsed settings, task objects, and short-lived caches in `context.state`. For example, later messages can reuse a template that your plugin has already parsed. These values belong only to the currently loaded plugin. After a reload, the new code creates them again. Save anything that must survive a restart under `context.data_dir`.

### Disk cache

Downloading the same image every time wastes time and bandwidth, but keeping every copy can fill your disk. `BoundedFileCache` saves images and other files and limits the cache size:

- **TTL**: Deletes expired files.
- **LRU**: If the cache is too large, deletes files that have not been used for the longest time first.
- Limits the number of files and total bytes.
- Writes files atomically, so readers never see a partly written one.

```python
from core.bounded_file_cache import BoundedFileCache, FileCacheLimits

# Bound the disk cache by entry count, total bytes, and TTL at the same time
cache = BoundedFileCache(
    context.data_dir / "cache",
    FileCacheLimits(max_entries=200, max_bytes=50 * 1024 * 1024, ttl_seconds=24 * 3600),
)
path = cache.put("preview.png", payload)
```

`put()` returns the saved path, or `None` if one file is larger than the total limit. Later, use `cache.get_any(("preview.png",))` to find it. A missing file returns `None`. Both methods use the disk. In an async entry, call them with `run_sync()`.

File modification times determine their age and expiry, so there is no separate metadata file. The cache key is a safe file name chosen by the caller. Plugins usually create it from a digest of normalized input. An unsafe name raises `ValueError`. Every operation checks the whole directory, so give each cache its own directory and keep the number of files in the low thousands. Keep caches away from business databases too. You can delete and rebuild a cache, but a business database needs backups and recovery.

### Database

Use SQLite when you have many records, need to search them in different ways, or must change several values together. For example, reducing stock and creating an order must both succeed. Set up your database with these rules:

- Let only one plugin manage its tables and files.
- Put changes that must succeed together in one explicit transaction.
- Keep the schema version in a table.
- Update old data to the current version when the plugin starts.
- Use `quick_check` to check the database, and make sure backups can be read.
- Always limit user-data queries to that user.
- When using WAL, use a consistent backup method supported by SQLite. Don't copy only the main database file.

## Error boundaries

A web request timing out, a user entering a bad value, and a damaged database need different responses. Handle each error where it happens, then tell the user what to do next:

| Error source | What to do |
|---|---|
| User input | Say which value is wrong, what range is allowed, and how to enter it |
| Third-party HTTP | Handle timeouts, HTTP status codes, content types, and large responses separately |
| AI provider | Retry or use a fallback as set in the route, keep to the total time limit, and record model details |
| Files and databases | Use atomic writes or roll back transactions to avoid partial changes. Check the data and keep backups |
| Background tasks | Record task state and handle cancellation, process-tree cleanup, and restart recovery |
| Lifecycle | Let the code that creates a resource close it. The application stops everything in reverse order |

In plugin logs, record the business identifier, current step, and upstream status. Core adds a request ID to logs from each request, so you can connect what the user saw to the matching log entry.

Use the public error functions for unexpected exceptions. They give the user one line with the reason, whether trying again may help, the exception type, its location, and the request ID. They never show the exception message. See [error handling in the plugin guide](03-plugin-development.md#error-handling) for all the rules.

## Debugging and verification

After a change, check the logs to find which step failed, then run the tests for that code. Before release, run the full UAT, or user acceptance testing.

### DEBUG logs

For more detail, set `level` to `DEBUG`. Core, plugins, and scripts will write DEBUG logs. Third-party libraries stay at `WARNING`:

```json
{
  "logging": {"level": "DEBUG"}
}
```

To check one module, plugin, or third-party library, leave `level` unchanged. Add the logger's name under `levels`:

```json
{
  "logging": {"level": "INFO", "levels": {"plugins.pendo": "DEBUG", "websockets": "DEBUG"}}
}
```

Third-party logs keep the message template from the library and process its arguments using the field rules. Arguments may become numbers, dates, exception type names, `[N items]`, or a length and fingerprint.

> [!WARNING]
> If a library puts values into its message instead of passing them separately, Core writes the whole message as is. Before turning on a third-party library's DEBUG logs, think about what sensitive information they may include.

Restart the main process after the change. See [logging settings](06-configuration.md#logging-settings) for log levels and the line format.

### Targeted tests

Run the tests for the plugin you changed first. Then check its code for lint and type errors:

```bash
python -m pytest tests/plugins/<plugin> -q
python -m ruff check plugins/<plugin> tests/plugins/<plugin>
python -m mypy plugins/<plugin>
```

Replace `<plugin>` with the plugin name. This check passes only if all three commands succeed.

### Full UAT

The first command only shows the test plan and does not start the service. Check its steps before you run the second command:

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py
```

The full test starts an isolated copy of XiaoQing. It then runs the command matrix, Core load tests, and code checks. It does not change the repository's `config/`. By default, it skips external services and chat tests that use model quota. Add `--include-chat-quality` for the chat tests. To test external services, add `--include-external` and use `--scenario-fixtures` to choose a test data file.

## Production operation

A bad production setting could disconnect XiaoQing or remove its credentials. Use the right method for each change:

- **Update one existing secret**: A Bot administrator can use `/set_secret` in a private chat.
- **Replace the whole `secrets.json` file only**: Write the complete file first, then replace the old one in a single step. The watcher holds it for review only if it is valid and there are no unconfirmed changes to the public configuration. Current administrators receive a list of changed field paths. Check the list, then use `/reload` to confirm. Until then, XiaoQing keeps using the original secrets. If the file is missing or invalid, or changes along with an unconfirmed public configuration, Core removes the credentials and XiaoQing may disconnect.
- **Change the public configuration or replace both files**: Schedule downtime and stop the service before you update them. When it starts again, Core uses the two files as one confirmed revision.

See [configuration live reload](06-configuration.md#configuration-live-reload) for all the steps and what to do if one fails.

Run the bot with its own system user. Give it only the file permissions it needs, and limit which external networks it can reach. Rotate logs, back up data, and check the service regularly.

### Windows

For the Windows background launcher chain (`run-bot.vbs` → `run-bot-monitor.ps1` → `run_process_with_rotating_logs.py`) and start/stop steps, see [Start in production on Windows](01-getting-started.md#start-in-production-on-windows). For required settings, see [Windows production startup in Configuration](06-configuration.md#windows-production-startup).

To prevent `stop-bot.vbs` from stopping an unrelated process or racing with a monitor restart, the scripts apply four safeguards:

- The stop process and monitor share the same repository-level mutex, so another monitor cannot start during shutdown.
- Before stopping a process, they verify its PID, name, and absolute command path again.
- When reading process information through CIM, they retry up to three times with short pauses.
- If a process was started with higher privileges, the script requests UAC approval once and re-verifies the process after elevation before stopping it.

### systemd

On a Linux server, systemd can start XiaoQing after a reboot and run it again if it fails:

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

Replace `WorkingDirectory` with XiaoQing's directory, and choose a user to run the service. In that user's environment, `python` and all dependencies must be available. If you use a virtual environment, replace `python` in `ExecStart` with the full path to its Python. This still starts XiaoQing with `python main.py`.

### Docker

With Docker, the image contains Python and the project dependencies. Keep configuration, data, and logs outside the container so they remain when you create a new one. Build the image from the repository root:

```bash
docker build -t xiaoqing .
```

The image runs `python main.py` in `/app`. `.dockerignore` keeps your local `config.json`, `secrets.json`, runtime data, and logs out of the image.

When you start a container, mount your prepared configuration at `/app/config`. Mount `/app/data` and `/app/logs` in persistent storage.

> [!WARNING]
> Inside a container, `127.0.0.1` means that container itself. If OneBot is in another container, set the outbound API to an OneBot address XiaoQing can reach. Connect the inbound listener to a protected proxy network, not directly to the public internet. If it listens on a non-loopback address, also set `inbound_trusted_tls_proxy: true` and limit who can connect. See [inbound network boundary](06-configuration.md#inbound-network-boundary) for all the steps.

## Next steps

- See what each component does: [architecture](02-architecture.md)
- Check configuration limits: [configuration](06-configuration.md)
- Learn about each plugin's features: [plugin manual](09-plugins.md)
