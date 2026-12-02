# 04 - Core modules

[中文](../04-core-modules.md) | English

Start here when you need to change Core or trace an error and aren't sure which file to open. Think of this page as a layered source map: look under networking when a port won't bind, and under scheduling and delivery when a scheduled message was sent but its state didn't update. Any `.py` file listed without a directory lives in `core/`.

> [!TIP]
> Before reading this chapter, skim [System architecture](02-architecture.md) to see how the layers fit together. If you already have a concrete symptom, jump straight to the [troubleshooting index](#troubleshooting-index); for public plugin signatures, see the [API reference](05-api-reference.md).

## Application assembly and lifecycle

These modules create, start, and stop the parts of the application:

| Module | What it does |
|---|---|
| `app.py` | Creates `XiaoQingApp`, connects its components, and provides the public startup entry points |
| `app_support.py` | Contains configuration parsing and helper functions used while creating the application |
| `app_config_apply.py` | Applies configuration, credential state, and runtime settings in revision order |
| `app_plugin_context.py` | Creates plugin contexts, caller identities (principals), capabilities, and limited access to services |
| `app_lifecycle.py` | Starts everything in order and undoes completed steps if startup fails. At shutdown, stops background tasks and releases resources in dependency order |
| `app_ingress.py` | Starts a new inbound listener, switches to it, and stops the old one. If the switch fails, tries to restore the old listener |
| `app_delivery.py` | Sends OneBot actions, handles delivery receipts, and collects actions produced by an event. Also supports action lists for test clients |
| `app_identity.py` | Stores the administrator list and identity state, and creates and checks principals |
| `app_scheduling.py` | Adds, replaces, and removes scheduled plugin tasks. Adds user tasks, creates the unattended user identity when one is due, and passes it to `agent.run_schedule` |
| `app_forget.py` | Forgets a scope (`u<QQ>` / `g<group>`) and keeps track of plugins whose cleanup hasn't finished; see below |
| `app_plugin_watch.py` | Starts and stops the plugin watcher, and restarts it after a delay if it stops unexpectedly |
| `lifecycle.py` | Provides async locks created on first use and shared tools for finishing cleanup after cancellation |

`app_forget.py` first removes scheduled tasks for a private-chat scope. Then it finds every plugin on disk that declares `forget`:

- It calls the plugins that are loaded.
- It records unloaded plugins whose data directory has content, along with any cleanup failures, in `data_root/forget_pending.json`.
- It retries loaded plugins on a timer, and retries unloaded plugins when they load.

`XiaoQingApp` coordinates how resources are created and closed, while the related modules do the work. Start with `app_lifecycle.py` to see the full startup and shutdown order.

## Message dispatch and commands

Use these files when a message goes to the wrong plugin, a command isn't found, or a permission check has an unexpected result:

| Module | What it does |
|---|---|
| `message.py` | Normalizes OneBot message segments, extracts text and sender display names, and detects names, mentions, images, and other properties |
| `dispatcher.py` | Creates `MessageContext`, runs stages A–G, and calls sessions and plugins. `run_command_text` runs commands for the agent |
| `router.py` | Builds the command tree and trigger index from manifests, finds subcommands, and checks for conflicts. `command_access` makes every command permission decision in the project |
| `args.py` | Uses `ParsedArgs` to parse text arguments and options |
| `models.py` | Defines data structures for OneBot, manifests, commands, and services |
| `auth.py` | Checks inbound Bearer credentials with a constant-time comparison, so response time doesn't reveal how much of a token matched |
| `public_errors.py` | Turns unexpected plugin exceptions into safe public replies and writes a `public_error` log line. It finds the reason from the exception chain, then logs the exception type, location, and request ID without the exception message |

Dispatcher always checks in the same order: processing gates, URL, Bot name, session, command, command fallback, then smalltalk. Router builds a read-only command catalog from validated manifests and adds the matching result to the plugin context.

## Plugin management

Use these files when a plugin won't load or reload, its permissions aren't right, or it runs too slowly:

| Module | What it does |
|---|---|
| `plugin_manager.py` | Provides the main entry point for plugin management and combines the modules below |
| `plugin_manager_support.py` | Defines plugin information, loading records, manifest-related types, and shared utilities |
| `plugin_watcher.py` | Finds plugin directories, validates manifests, captures a stable copy of the source, and applies file changes |
| `plugin_generation.py` | Creates, activates, and stops plugin generations. If loading fails, undoes the new generation and tries to restore the old one |
| `plugin_runtime.py` | Manages services declared by plugins, checks who can call them, and stops others from calling an inactive generation |
| `plugin_execution.py` | Limits each plugin's concurrency, queues, timeouts, and synchronous tasks. Pauses calls after repeated failures and gives plugins turns on the synchronous threads |
| `plugin_data.py` | Creates and verifies each plugin's data directory at `data_root/<plugin name>/`, and controls who can use those paths |

Plugins load in order of their canonical directory names. `plugin_watcher.py` captures stable file contents, `plugin_generation.py` activates each generation's commands and services together, `plugin_runtime.py` checks service access, and `plugin_execution.py` limits the resources each call can use. See [plugin runtime in the architecture guide](02-architecture.md#plugin-runtime) for the full process.

`plugin_execution.py` uses `concurrency` in the manifest to decide whether plugin entry points can run at the same time:

- `parallel` allows as many calls at once as the plugin's configured limit.
- `sequential` runs one entry point at a time.

Core checks required Python modules before importing plugin code. Before activating a new command catalog, it also checks for trigger conflicts and reports any it finds.

## Public plugin capabilities

Most plugin work starts with the context. These files show how plugins send messages, work with files, and use the agent:

| Module | What it does |
|---|---|
| `context.py` | Implements `PluginContext`, limits each plugin to its own configuration and secrets, and provides common helper methods |
| `interfaces.py` | Defines Protocols (interfaces for objects that plugins can use), principals, capabilities, and interfaces shared between modules |
| `capabilities.py` | Implements capabilities Core gives plugins, including agent command execution, permission to use local tools, and access to Codex and SSH |
| `plugin_base.py` | Provides tools for message segments, actions, synchronous tasks, files, and splitting long messages. Converts between `file://` URIs and local paths |

Core creates a context for the current plugin, user, group, request ID, and principal. A plugin can read shared public settings and its own configuration, but only its own secrets. A capability declared in the manifest corresponds to a limited object created by Core. Whether the plugin can use it also depends on the current caller and their permissions.

## Sessions, scheduling, and delivery

Use this table to find the code for multi-step conversations, scheduled tasks, and delivery results:

| Module | What it does |
|---|---|
| `session.py` | Stores copies of session data, session keys, and timeouts. Runs updates to each session one at a time and saves each complete update together |
| `scheduler.py` | Uses APScheduler to register cron jobs from manifests and tasks that run once. Chooses a time-limited shutdown method that works with the installed APScheduler version |
| `scheduled_settlements.py` | Saves unfinished settlement callbacks for scheduled deliveries, resumes them after recovery, and deletes each record after its callback succeeds |
| `user_schedules.py` | Manages user tasks in `data_root/user_schedules.json`: creates, lists, and removes tasks; calculates when they run next; checks the task count, interval, and daily limit; and handles runs missed while XiaoQing was stopped |
| `delivery.py` | Defines in-process delivery receipts and targeted messages for scheduled tasks. State is committed only after delivery is confirmed (commit-after-ack) |
| `durable_fanout.py` | Lets plugins save progress while notifying several targets, then continue with the unfinished targets after recovery |
| `async_keyed_lock.py` | Provides async locks that run operations for each business key one at a time |
| `inbound_backlog.py` | Records messages that have arrived but haven't started processing, separately for each sender, for the `inbound_backlog` capability |

Session handles multi-step conversations driven by a user. Scheduler starts tasks at the right time. `app_scheduling.py` handles broadcast, targeted, reply, or silent delivery. Delivery passes the actual sending result back to business code. Plugins use Durable Fanout when they need to save progress across several targets.

## OneBot and networking

Use these files when XiaoQing doesn't receive a message, can't reply, or fails to download remote content:

| Module | What it does |
|---|---|
| `onebot.py` | Sends HTTP actions and manages the active WebSocket connection, waiting longer between attempts after repeated connection failures |
| `server.py` | Provides HTTP `/event`, WebSocket `/ws`, `/health`, and `/metrics`, and manages the inbound queue |
| `inbound_policy.py` | Checks listener addresses, whether they're loopback addresses, and proxy settings. `server.py` checks whether inbound needs a token |
| `safe_http.py` | Checks the URL, DNS results, target network, and every redirect before making a request, and blocks disallowed targets |
| `bounded_http.py` | Reads responses in chunks, checks status codes and content types, and limits response size |
| `image_validation.py` | Checks image types, dimensions, pixel counts, and the resources needed to decode them |

Inbound HTTP and WebSocket use the same authentication and conversation ordering. When someone in chat can choose a remote address, `safe_http.py` checks it before `bounded_http.py` limits how much is read. A fixed service or an address configured by an administrator can use `bounded_http.py` directly. That module limits the response, but doesn't decide whether an address is safe.

## Configuration, AI, and security

Use these files when configuration changes don't apply, a model won't respond, or a plugin needs private files or an external process:

| Module | What it does |
|---|---|
| `config.py` | Reads and validates JSON, tracks file status, creates read-only snapshots with revisions, and watches for changes |
| `ai.py` | Selects providers, model profiles, and plugin routes. Handles retries, fallback models, and total time limits |
| `ai_images.py` | Resizes and encodes images for models that accept them, or provides image descriptions to text-only models |
| `atomic_store.py` | Replaces complete JSON or byte files to prevent partial writes, and restores JSON from a backup when needed |
| `private_files.py` | Creates files only the current operating-system user can use, restricts directory permissions, and safely writes credential JSON with 0600 permissions |
| `process_tree.py`, `windows_job.py` | Run external commands for plugins in their own process trees, using Job objects on Windows and process groups on POSIX. Standard output and standard error share one output limit. If a command times out or is cancelled, the whole process tree stops. `/shell` and the XiaoQing agent share this code |
| `bounded_file_cache.py` | Manages files cached on disk and removes them based on expiry time (TTL), recent use (LRU), number of entries, and total size |

Public settings and secrets are stored separately. The application applies new snapshots by revision. Each AI call reads its provider, model, plugin route, and credentials from the same revision, so old and new settings aren't mixed.

## Infrastructure

Other parts of Core use these modules:

| Module | What it does |
|---|---|
| `log.py` | Writes logs, hides sensitive content, and links entries from the same request; see below |
| `metrics.py` | Tracks call counts, duration, slow calls, errors, cancellations, and success rates by plugin, command, and overall |
| `clock.py` | Gets the current time in the configured timezone |
| `constants.py` | Stores defaults and limits shared across Core |
| `exceptions.py` | Defines exceptions used by Core |
| `version.py` | Reads the current version from the project or the installed wheel |
| `__init__.py` | Marks Core as a package. The text at the top groups its modules by purpose |

`log.py` handles the following:

- Creates `LogEvent` entries and replaces sensitive text with its length and an HMAC fingerprint used only by the current process.
- Summarizes exceptions, writes tracebacks without exception messages, and hides sensitive arguments in third-party library logs.
- Links log entries with the same request ID.
- Reads the `logging` settings, sets levels and formats, writes to the console and `logs/xiaoqing.log`, and creates a new file each day.
- Records failures to write logs, uncaught exceptions, and event-loop exceptions.

## Key ownership

If a resource doesn't close, or you're adding a long-running resource, use this table to see who creates and closes each one:

| Resource | Creator | Closer |
|---|---|---|
| Shared HTTP session | `XiaoQingApp` | `app_lifecycle.py` |
| Inbound Server | `app_ingress.py` | `app_lifecycle.py` |
| Active WebSocket Client | `app_ingress.py` | `app_lifecycle.py` |
| Plugin Generation | `plugin_generation.py` | `plugin_generation.py` |
| Embedded plugin service | Plugin `init()` | Plugin `shutdown()` |
| Scheduler | `app_lifecycle.py` | `app_lifecycle.py` |
| Config Watcher | `app_lifecycle.py` calls `ConfigManager.watch()` | `app_lifecycle.py` |
| Plugin Watcher | `app_plugin_watch.py` | `app_plugin_watch.py`; when the application shuts down, `app_lifecycle.py` cancels its tasks and waits for them |

Every resource needs a clear owner that closes it. During shutdown, the application stops any task that still uses a resource before closing that resource.

`DeliveryReceipt` tracks every physical action needed to send one reply. It commits the state when everything succeeds, rolls it back after a definite failure, or records an unknown result when it can't tell whether the message was sent. See [receipts in the message-flow guide](08-message-flow.md#receipts) to learn how it handles queued replies, message IDs when a long reply is split, HTTP event responses, and active WebSocket notifications.

## Troubleshooting index

Find the closest symptom and start with the main module. Check the related files if you need more context:

| Symptom | Main module | Related modules |
|---|---|---|
| OneBot won't connect or reconnect | `onebot.py` | `app_ingress.py`, `app_config_apply.py`, `app_lifecycle.py` |
| Inbound authentication or ports don't work | `server.py` | `inbound_policy.py`, `app_ingress.py` |
| A command doesn't match | `router.py` | `dispatcher.py`, `models.py` |
| A command or session is refused because of permissions or where it's used | `command_access` in `router.py` | The plugin's `plugin.json` |
| A capability provided by Core is missing | `app_plugin_context.py` | The related command's `plugin.json` |
| The agent can't run a command for someone | `run_command_text` in `dispatcher.py` | `app_plugin_context.py`, `plugins/xiaoqing_agent/tools.py` |
| Chat doesn't receive anything from XiaoQing's online life | `LifeContextService` in `capabilities.py` | `app_plugin_context.py`, `plugins/xiaoqing_chat/life/online.py`, `plugins/xiaoqing_life/turn_context.py` |
| Memory can't be read or written, or returns nothing | `MemoryService` in `capabilities.py` | `app_plugin_context.py`, `plugins/xiaoqing_memory/scopes.py`, `plugins/xiaoqing_chat/memory/client.py` |
| `/qq` can't look up a group or recall a message, or a OneBot action returns no result | `OneBotActionsService` in `capabilities.py` | `app_plugin_context.py`, `_request_onebot_action` in `app_delivery.py`, `plugins/xiaoqing_chat/qq.py` |
| XiaoQing doesn't join a group chat as expected | `dispatcher.py` | Smalltalk Provider plugin |
| A plugin won't load or reload | `plugin_watcher.py` | `plugin_generation.py`, `plugin_runtime.py` |
| A plugin times out or is overloaded | `plugin_execution.py` | `dispatcher.py` |
| Session state is wrong | `session.py` | The plugin's session handler |
| A scheduled message has a problem | `app_scheduling.py` | `scheduler.py`, `durable_fanout.py`, and the plugin's handler |
| An AI route doesn't work | `ai.py` | `config.py`, `context.py` |
| An external URL can't be reached | `safe_http.py` | `bounded_http.py` and the related plugin |

## Next steps

- Public interface signatures: [API reference](05-api-reference.md)
- Full message flow: [message flow](08-message-flow.md)
- Configuration fields: [configuration](06-configuration.md)
