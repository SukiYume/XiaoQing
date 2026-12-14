# 07 - Advanced topics

[中文](../07-advanced.md) | English

Some features take more than one command. XiaoQing may need to wait for a user's next answer, run something in the background for a few minutes, or send a message at a set time. This chapter covers these tasks, then explains concurrency, saved data, errors, testing, and deployment.

> [!TIP]
> Build a basic plugin with the [plugin development guide](03-plugin-development.md) first, then use this chapter as you need it. See the [API reference](05-api-reference.md) for full signatures.

## Private API register

Third-party libraries promise stability only for their public APIs. An upgrade may rename an internal method or change how it works. XiaoQing still needs a few private APIs, so they are all listed here. Check this table when you upgrade a dependency to find the code you need to test again.

| Location | Private API | Purpose | If it is unavailable or fails |
|---|---|---|---|
| `core/shared/bounded_http.py` | The socket under a urllib3 response (`_fp.fp.raw._sock`) | When streaming with `requests`, shorten each read timeout to the time left in the total limit | If the socket cannot be reached, only the configured read timeout applies. The total limit is still checked between chunks |

After upgrading `requests` or `urllib3`, run `tests/transport/test_bounded_http.py`.

## Permission model

Suppose group administrators can clear a group's chat history, but only Bot administrators can run server commands. If each plugin made its own checks, a command could get different results when someone sends it directly and when the agent runs it.

The project uses one permission system instead. Each command says who can use it and where in `plugin.json`, and Core's `core.sdk.router.command_access` checks these rules for every plugin.

| Declaration | Meaning |
|---|---|
| `permission` | `public` is for everyone. `group_admin` is for the current group's owner, its administrators, and Bot administrators. `bot_admin` is only for Bot administrators. Child commands can only be more restrictive |
| `contexts` | Where the command can be used: `private`, `group`. A child can be used only where both it and its parent allow |

Core uses this check when:

- A command runs. The rules are the same when a user sends it and when the agent uses `command_runner`.
- A session continues. Before each later message, Core checks that this person can use at least one top-level command from the plugin that owns the session. If not, it closes the session. This does not affect plugins without top-level commands.
- It provides other capabilities. Secret management follows `/set_secret`, QQ operations (`channel_actions`) follow `/channel`, and arXiv summaries started by users follow `/codex`. The agent's local tools, SSH, and Codex follow `/shell`, `/ssh`, and `/codex`. Forgetting a scope (`scope_forget`) follows `/xc reset` in private chats and `/xc reset confirm` in groups. Core checks the current configuration before every use. The plugin's own scheduled arXiv task runs as the system, so it can use summaries directly.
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
from core.sdk.router import resolve_context_subcommand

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

from core.sdk.args import parse_int
from core.sdk.plugin_base import segments


async def handle(request, context):
    # Open a 5-minute session with the secret answer and initial attempt counter
    await context.create_session(
        {"answer": random.randint(1, 100), "attempts": 0},
        timeout=300.0,
    )
    return segments("请输入 1 到 100 的整数")


async def handle_session(request, context):
    text, session = request.text, request.session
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
- **Shutdown** calls the plugin’s `shutdown(context)`. Persist recoverable jobs and wait for resources owned by the plugin to close.
- **Completion**: Update the business state after delivery is confirmed. Handle definite failures and unknown results separately. Never resend automatically when the result is unknown.

See the Codex plugin and XiaoQing Agent for complete implementations.

The agent also handles a special case. A command may reserve an image and return a send receipt before the agent sends the attachment. The agent keeps the receipt and updates the business state when the attachment is actually sent. If sending fails or the task ends first, it releases the reservation. See [send receipts](05-api-reference.md#send-receipts-coresdkdelivery) for how to use them.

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

At startup Core registers schedules from loaded plugin manifests. Shutdown stops scheduling and waits for running jobs.

For a notice going to several groups, `core.sdk.delivery` stores the notice and each group’s progress on disk. The scheduled handler resumes the pending batch and returns a `list[ScheduledDelivery]` for the remaining groups. It returns `[]` when there is nothing to deliver. Core checks each target, sends its message, and passes the outcome to the message’s named `settle` function.

CHIME and Earthquake mark a group complete on confirmed or unknown delivery and keep definite failures pending for a later run. A group with an unknown outcome may miss the notice. Once all groups are complete, the plugin advances its notification baseline or reading position and clears the batch. See [CHIME scheduled notifications (Chinese)](../../plugins/chime/README.md#定时通知) and [Earthquake scheduled delivery (Chinese)](../../plugins/earthquake/README.md#定时投递).

CHIME and Earthquake each construct their own `core.sdk.delivery.Fanout(filename, commit)`. Each instance has a separate lock, progress file and commit callback. While holding the lock, call `await fanout.prepare(context)` and return any result other than `None`, including an empty list. Only `None` permits creating a new notice. Export the bound `confirm_delivery`, `settle_delivery` and `forget` methods from the entry module. Each file holds one notice with up to 1,000 unique targets, up to 1,000 segments and an event ID of at most 256 characters.

## Declared services

For example, `smalltalk` can ask the `voice` service to synthesize a reply. Core checks the provider’s availability and both plugin declarations.

The plugin that provides a service exports a function in `services` and states who can call it. See [declared services and capabilities](03-plugin-development.md#declared-services-and-capabilities) for its fields. The plugin that uses it adds `uses_services`:

```json
{
  "uses_services": ["voice.synthesize_text"]
}
```

Call authorized services through `context.services`. For example, `smalltalk` uses `await context.services["voice.synthesize_text"]({"text": text})`.

On every call, Core checks the caller, the person's identity and their command permission against the provider's declaration. The provider’s queue, concurrency and timeout policies apply.

A service without `callers` is open. `companion.offer` and `companion.retract` work this way: any plugin that lists them in `uses_services` can call them. Any plugin may send bad data to an open service. The provider should return an error description, not raise an exception. Repeated exceptions make Core pause the whole provider plugin, which also stops every other plugin from using it.

Calls between plugins only need changes in the two manifests. Core's own privileged capabilities, such as managing secrets or running local commands, go only to the plugins named in `_CAPABILITY_CONTRACTS` in `core/runtime/models.py`. When you add one, update how it is issued and its tests as well.

## Plugin web pages

Some plugins need a web page as well as chat commands. Pendo, for example, lets you manage your schedule in a browser. The plugin writes only the pages and their API. Core handles the listener, login, CSRF checks, and security headers.

Declare the pages in `plugin.json`:

```json
{"web": {"app": "create_web", "path": "/notes", "title": "便签"}}
```

| Field | Description |
|---|---|
| `app` | The function `create_web(context)` in the entry module. It returns an ASGI app, such as Starlette or FastAPI |
| `path` and `title` | Pages that need a login. `path` is `/` or one lowercase segment, and no two plugins can use the same one. Other pages show `title` in their navigation |
| `port` | Public pages with their own port and no login. `plugins.<plugin>.web_port` overrides it |

Use either `path` or `port`. Public pages have their own port, so they can be deployed on a different domain from the login pages. See [Web service](06-configuration.md#web-service) for the reason.

Core calls `create_web` once, after all plugins have loaded. When XiaoQing stops, the pages stop before the plugins. If the function raises an exception, Core logs it and only this page is unavailable. Pages run on the bot's event loop. Write slow synchronous work as a plain function endpoint, which the framework runs in a thread, or use `run_sync`.

### The logged-in person

```python
from core.sdk.web import web_visitor


async def my_notes(request):
    visitor = web_visitor(request)
    if visitor is None:
        return JSONResponse({"message": "请先登录"}, 401)

    async def work(context):
        return await load_notes(context, context.principal.person_id)

    return JSONResponse({"data": await visitor.run(work)})
```

`web_visitor()` returns `None` if nobody is logged in. Your plugin decides which endpoints need a login. Static files usually don't. A visitor has these attributes:

| Attribute | Description |
|---|---|
| `owner` | The primary account that owns the data. Core resolves it from the current links on every request |
| `account` | The account used to log in. Store it when you issue a long-lived credential, so that the credential loses access to the primary account's data after unlinking |
| `run(work)` | Runs `work(context)`. The `context` is the same as when this person messages the plugin privately right now, including administrator status and available services |

> [!WARNING]
> Get the user only from `web_visitor()`. Do not trust a user ID in request parameters.

### Login and write requests

`session` at the root of the login site is shared by every page that needs a login:

| Request | What it does |
|---|---|
| `GET session` | Returns `{"owner_id", "csrf_token", "sites"}`, or 401 without a login. `sites` lists the available pages, with `path` relative to the root of the login site |
| `POST session` with `{"code": login code}` | Logs in and returns the same data |
| `DELETE session` | Logs out |

Write requests from a logged-in browser must send `csrf_token` in the `X-CSRF-Token` header. Core checks it before the request reaches the plugin and returns 403 if it is wrong. A plugin command sends the login code privately. See [`capabilities.web`](05-api-reference.md#web).

Use relative addresses in pages, such as `api/notes` and `../session`, so they also work under a reverse proxy's subpath. Every site has a shared pixel font and `theme.css` under `shared/`, with colors, base elements, and buttons.

For complete examples, see `plugins/xiaoqing_companion/website.py` and the [Pendo architecture (Chinese)](../../plugins/pendo/ARCHITECTURE.md).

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
from core.shared.bounded_http import fetch_public_html

# Validate untrusted URLs and redirects through fetch_public_html before building a preview
response = await fetch_public_html(url, timeout_seconds=10)
if response is None:
    return segments("这个网页没有可用的预览")
```

The function returns `None` if the HTTP status is not successful or the response is not HTML. An unsafe target or too many redirects raises `UnsafeUrlError`. A response that is too large or has an invalid format raises `SafeHttpError`. Timeouts and other network errors also raise exceptions, which your plugin must handle.

`core.shared.bounded_http` checks targets and redirects and limits the download size. For a fixed API address, you can use `core.shared.bounded_http` to limit the response. If users or outside content choose the address, use `core.shared.bounded_http`. Your business code should only handle content that has passed these checks.

> [!WARNING]
> Don't use `context.http_session.get()` directly for an address sent by a user. It does not check internal addresses, DNS, or redirects for you. See [HTTP](03-plugin-development.md#http) for a complete example.

## Smalltalk Provider

Plugins declare routing roles in the `message_roles` array in `plugin.json`. `default_chat` handles chat when configuration omits a provider. `ambient_chat` lets the selected provider decide when to join group conversations. `url` handles single links. Each role has one active provider. Unloading releases the role. Ordinary chat stays silent if the explicitly configured provider is unavailable.

`plugins.smalltalk_provider` selects a plugin that implements `handle_smalltalk()`.

```python
async def handle_smalltalk(request, context): ...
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
3. `run_sync()` sends blocking work to four shared worker threads. `global_sync_queue_limit` bounds the waiting capacity. A running thread holds its slot until it actually exits, including after its caller times out.

The message a user sees depends on which entry reaches a limit. When a command is busy, they see `⚠️ 插件繁忙，请稍后重试（request_id：3f9a1c2e）` ("Plugin busy. Please try again later"). Other states are "执行超时" (timed out), "正在重载或已卸载" (reloading or unloaded), and "当前不可用" (unavailable). For sessions, "插件" becomes "会话插件". URLs and ordinary chat do not send this message. They only add a log entry. Use the request ID to find it.

Queue overload and call timeout are distinct outcomes. Use the request ID to find the affected entry point and check its limits. [Plugin execution settings](06-configuration.md#plugin-execution-settings)

`gather_bounded()` returns results in input order. On the first failure or caller cancellation it cancels and awaits the workers and closes unused coroutines. This example limits concurrent requests.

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

You can keep parsed settings, task objects, and short-lived caches in `context.state`. For example, later messages can reuse a template that your plugin has already parsed. These values belong only to the currently loaded plugin. After a restart, the new code creates them again. Save anything that must survive a restart under `context.data_dir`.

### Disk cache

Downloading the same image every time wastes time and bandwidth, but keeping every copy can fill your disk. `BoundedFileCache` saves images and other files and limits the cache size:

- **TTL**: Deletes expired files.
- **LRU**: If the cache is too large, deletes files that have not been used for the longest time first.
- Limits the number of files and total bytes.
- Writes files atomically, so readers never see a partly written one.

```python
from core.shared.atomic_store import BoundedFileCache, FileCacheLimits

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

Run the plugin’s focused tests after a change. Command routing and local overload recovery have separate checks.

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

### Local acceptance checks

```bash
python scripts/run_command_matrix.py
```

It checks the replies and destinations of three read-only commands in a temporary runtime.

## Production operation

Administrators can update an existing credential with `/set_secret` in a private chat. For changes to files, transport tokens or plugin code, stop the service, save the complete files, restart and verify the connection. [Activation matrix](06-configuration.md#activation-matrix)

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
