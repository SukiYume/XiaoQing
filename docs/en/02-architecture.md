# 02 - Architecture

[中文](../02-architecture.md) | English

A QQ message arrives over the network, finds the right plugin, runs that plugin's code, and sends back a reply. This chapter explains which part handles each step, who manages the data, what happens when something fails, and how the five XiaoQing plugins work together. Use the [Core module index](04-core-modules.md) to find source files, or the [plugin API](05-api-reference.md) to find interfaces plugins can use.

> [!TIP]
> If this is your first time reading the code, follow one complete message through the [message-flow guide](08-message-flow.md) before coming back here.

## Architecture overview

```mermaid
flowchart TD
    OB["OneBot v11\n(HTTP / WS)"]
    subgraph Core["XiaoQing Core (XiaoQingApp)"]
        CFG["Config +\nsecrets snapshot"]
        DR["Dispatcher +\nRouter"]
        PM["PluginManager\n(generations)"]
        SCH["Scheduler\n(fan-out)"]
    end
    PL["Plugins\ncommands / services\nsessions / web / jobs"]
    OB -->|"events"| Core
    Core -->|"actions"| OB
    Core -->|"capabilities"| PL
```

You'll see these three terms throughout the chapter:

- A **generation** is one loaded version of a plugin. Each load or reload creates a new generation with its own code, runtime state, and entry points.
- A **gate** controls calls to a plugin. It limits how many can run at once, how many can wait, and how long each one can take.
- A **capability** is a limited set of operations Core gives a plugin, such as sending messages, calling an AI model, or looking up queued messages.

Core runs asynchronously in one process. Plugins run in that same process.

> [!WARNING]
> Plugins are trusted Python code with access to the same process and system permissions as Core. Gates, generations, and capabilities help keep XiaoQing available, manage plugin loading, and organize interfaces. They don't isolate malicious code. Install only plugins you trust.

## Application facade and internal services

`XiaoQingApp` represents the running application. `core/app.py` creates its components, connects them, and provides a small set of public entry points. The `app_*` modules handle the individual jobs:

| Module | What it does |
|---|---|
| `app_config_apply.py` | Applies new configuration, credentials, and runtime settings in order |
| `app_plugin_context.py` | Creates contexts and capabilities for plugins, along with limited access to services |
| `app_lifecycle.py` | Starts components in order, undoes completed steps if startup fails, and releases resources in dependency order at shutdown |
| `app_ingress.py` | Switches inbound listeners, and restores the old one when possible if the switch fails |
| `app_delivery.py` | Sends OneBot actions, handles delivery receipts, and holds replies produced while processing events |
| `app_identity.py` | Stores the administrator list, and creates and checks caller identities (principals) |
| `app_scheduling.py` | Adds and removes scheduled plugin tasks |
| `app_plugin_watch.py` | Manages the plugin file watcher and restarts it after a failure |

All of these modules belong to one `XiaoQingApp`, so they start and stop together. Keeping them separate makes each part easier to test and makes it easier to find what creates or closes a resource.

## Configuration publication

`ConfigManager` reads `config.json` and `secrets.json` from disk. After checking them, it combines them into one read-only snapshot. Each new snapshot that takes effect increases the `revision` number. This lets an AI call, for example, use settings from one snapshot instead of mixing old and new values.

When configuration reloads, XiaoQing applies the new snapshot in this order:

1. Check the format and status of both files.
2. Update the administrator list, inbound token, and OneBot token right away, so invalid credentials stop working immediately.
3. Update command prefixes, plugin execution limits, plugin file watching, session timeouts, and the limit on messages being processed at once.
4. If the timezone changed, recreate the scheduler and add its tasks again.
5. Update the HTTP reply address, active WebSocket, and inbound listener, in that order.

When a plugin reads its configuration or secrets through the settings interface, it gets the current snapshot. Every AI call also reads the current model settings and credentials. If a newer snapshot appears while an older one is being applied, the older task is cancelled so it can't overwrite the new result.

XiaoQing handles errors in the two files differently:

| File with an error | What XiaoQing does |
|---|---|
| `config.json` while she is running | Keeps using the last valid configuration (last known good) |
| `secrets.json` | Immediately turns off network credentials and administrator permissions instead of keeping the old ones (fail-closed) |

The configuration watcher automatically applies valid public configuration changes. It can't safely activate new secrets just because the file changed. For example, if you edit only `secrets.json` while the Bot is running, XiaoQing checks that the change was intentional:

1. If the new file is complete and valid, public configuration hasn't changed, and both files currently in use were already confirmed, Core holds the new secrets for approval. Plugins, administrator permissions, and network connections keep using the old secrets.
2. Core privately sends the current administrators the paths of the changed fields, but never their values.
3. After an administrator checks the paths and sends `/reload`, Core reads both files from disk again, checks them, and applies them together.

Core immediately revokes network credentials and administrator permissions if the secrets file is deleted, damaged, unreadable, or not yet confirmed for use with new public configuration. When secrets change through `ConfigManager`'s write methods, Core locks and writes the file, then applies the change directly. You don't need to send `/reload` afterward.

> [!WARNING]
> If you change public configuration or need to update both files, stop XiaoQing, save both complete files, and then start her again. If you save `config.json` while she is running, administrator access and all network credentials stop working, so you can't send `/reload` even through a separate inbound connection. Stop her and check both files in this case too. See [configuration live reload](06-configuration.md#configuration-live-reload) for the steps.

## Network input and output

### Inbound Server

`server.py` provides four entry points. The first two receive messages, and the other two show the current status:

- `POST /event`
- `WebSocket /ws`
- `GET /health`
- `GET /metrics`

HTTP and WebSocket inbound use the same token checks, conversation keys, queue, and ordering rules. Messages in the same conversation are processed in the order they entered the queue, no matter which entry point received them.

Both entry points also use one record of queued messages in `inbound_backlog.py`. A message is recorded for its sender after it arrives and before processing starts. Plugins can use the `inbound_backlog` capability to check which messages are waiting from the current sender. For example, the chat plugin can tell whether someone has sent more messages to finish their thought.

When inbound listener settings change, Core prevents the old and new listeners from processing events at the same time:

- **If they use different ports**, Core starts the new listener without letting it accept events. It starts accepting them only after the old listener stops.
- **If any port is the same**, Core stops the old listener before starting the new one on that port.

When stopping an old listener, Core immediately cancels WebSocket events that no worker has picked up. It waits up to 5 seconds for the other accepted events to finish. If any remain, Core cancels them and waits up to another 5 seconds for them to stop. If the new listener can't start, the old one keeps running or starts again at its original address. It accepts only the token currently in use. Without a trusted current token, it doesn't accept any events.

For standard HTTP event reports, XiaoQing sends replies through OneBot's action API and returns `{}` after OneBot actually confirms them. Development clients can use `X-XiaoQing-Response-Mode: actions` to receive a list of actions to perform instead. The inbound Bearer token and outbound OneBot token are managed separately.

### Active WebSocket Client

The WebSocket client in `onebot.py` connects to OneBot. It receives events and sends actions over the same connection.

After a disconnect, the first wait before reconnecting is about 5 seconds. After repeated failures, the wait doubles each time up to 60 seconds. XiaoQing randomly adds or subtracts up to 20%, but never waits longer than 60 seconds. If a connection stays up for at least 30 seconds and then drops, the delay starts again at 5 seconds. A configuration or credential change immediately ends the wait.

After connecting, XiaoQing may send an online notification and wait for OneBot to return the same `echo` ID. She receives messages while sending that notification. Otherwise, the notification would never see its result. When the connection closes, Core cancels its notification task and waits for it to finish.

### Outbound delivery

Plugin replies and proactive messages both go through the application's delivery layer:

```mermaid
flowchart LR
    A["Plugin message\nsegments"] --> B["Delivery"]
    B --> C["WebSocket or\nHTTP Action"]
    C --> D["Send result /\nreceipt"]
```

A plugin shouldn't treat a message as sent just because it finished writing the text. For example, it should mark a reminder as sent only after QQ's side confirms delivery. A delivery receipt tells the plugin what really happened so it can respond correctly:

| Result | What the receipt does |
|---|---|
| Everything was sent | Calls the commit callback, which saves the completed state |
| Any part definitely failed | Calls the rollback callback, which undoes the reserved state |
| The message may have been sent, but there's no confirmed result | Calls the unknown-result callback, so the plugin doesn't risk sending it again |

Long messages are sent as several separate messages. The receipt commits only after every physical message is confirmed. It stores each message's ID in sending order in `message_ids`. A plugin can read these IDs in its commit callback and match its records to the actual messages.

Core checks the structure of message segments and splits long text. The plugin that creates an image or file must check its path, size, type, and how much data is read. It can use shared tools such as `core.image_validation`.

A plugin may create several replies while handling an event. Core first adds them to that event's queue. **Being in the queue doesn't mean a reply has been sent.** Its receipt commits, rolls back, or records an unknown result only after the queued actions are actually sent.

## Message dispatch

Dispatcher decides who should handle each message. It turns a OneBot event into a `MessageContext`, then checks stages A–G in order:

- A. Processing gates: should this message continue?
- B. URL parsing: is the message just a link?
- C. Bot-name response: is someone only calling XiaoQing's name?
- D. Active session: is this person already in a multi-step conversation with a plugin?
- E. Command: does the message match a command?
- F. Command fallback message: if it looks like a command but doesn't match one, show a hint.
- G. Smalltalk Provider: send ordinary conversation to the configured chat plugin.

Once a stage handles the message, the later stages usually don't run. For example, an active session comes before global commands. If that session explicitly returns `None`, Dispatcher can still look for a matching command.

Router builds a read-only command catalog from manifests and uses it to match triggers and subcommands. A manifest is a plugin's `plugin.json` file. If two plugins use the same trigger at the same priority, whichever one is activated later won't load, and Core logs the conflict.

Before calling a command, Dispatcher uses `command_access` to check whether this person can use it in this chat right now. This function makes every command permission decision in the project, whether someone runs a command, continues a session, uses a capability that depends on a command, or asks which commands the agent can use. Plugins don't need their own administrator checks.

The [message-flow guide](08-message-flow.md) follows real messages through each stage. It shows what each stage receives, when it stops processing, and how to investigate problems.

## Plugin runtime

### Discovery and loading

`PluginManager` looks for plugins in directory-name order. Before a plugin can receive messages, Core:

1. Reads and checks `plugin.json`, including the plugin name and required Python dependencies, then checks the entry path.
2. Takes a stable snapshot of its source and selected resources.
3. Imports the code from that snapshot. Each generation has its own module objects.
4. Creates the plugin's context.
5. Runs `init()` for up to 30 seconds.
6. Checks that the files didn't change while loading and that no command or service names conflict, then activates the generation's commands and services together.
7. Registers its scheduled tasks.

At startup, Core registers scheduled tasks after it has processed every plugin. If one plugin fails while loading, Core logs the reason and keeps loading the others.

### Generation publication

Suppose a plugin is replying to a message when you send `/reload`. The old and new versions can't update the same state at once, so Core stops the old generation before starting the new one:

1. While the old generation is still running, Core reads and checks the new manifest and file snapshot. If the manifest is invalid or the plugin is now disabled, Core unloads the old generation. If the manifest can't currently be read or a required dependency is missing, Core keeps using the old generation. If the file snapshot can't be read, Core keeps the old generation only if the manifest hasn't changed. Otherwise, it unloads it.
2. Once the new version passes those checks, the old generation stops accepting calls. Core cancels the calls in progress and waits up to 5 seconds by default for them to stop. Change `drain_timeout_seconds` to set a different limit. A cancelled message may not get a reply.
3. After every old call has stopped, Core runs the old generation's `shutdown()` for up to 30 seconds. Plugins should close resources in the reverse order they created them.
4. After the old generation closes successfully, Core imports and initializes the new one. Once initialization finishes and the files pass another check, Core activates the new commands and services, then updates scheduled tasks.

Before `/reload` reloads each plugin, it also clears that plugin's active sessions.

If the new generation fails to load, Core cleans it up and decides whether the old generation can be restored:

- If the manifest hasn't changed, and the files and code can be restored safely, Core initializes and activates the old generation again.
- If the manifest changed, the new code started importing but didn't finish, or rollback is incomplete, Core disables and **quarantines** the plugin. Quarantine keeps the failed version available for investigation but prevents calls to it.
- If the old generation doesn't stop in time or `shutdown()` fails, Core also quarantines the plugin.

> [!WARNING]
> Reloading can make a plugin unavailable for more than a moment. If any plugin is still quarantined, `/reload` updates configuration but doesn't reload any plugins. Use the logs to find and fix the cause, then restart the process.

### File watching

By default, changing plugin files doesn't reload them automatically. When you turn on the plugin watcher, it regularly checks Python source, JSON in the plugin root, and `watch_files` from the manifest. If a file changes while being read, that result isn't used. The watcher tries again during its next check.

To switch code safely, live reload needs to pause code imports. At startup, Core checks whether the current Python's module lock can do this (the module-lock capability probe). If it can't, plugins still load normally at startup but can't reload while the process is running. This is called restart-only mode, so you need to restart the process after changing the source.

### Execution limits

Suppose a plugin calls a slow website and receives many commands at once. Without limits, one plugin could slow XiaoQing down for everyone. Each plugin therefore has its own limits:

1. A `parallel` plugin handles up to 4 calls at once and keeps up to 64 more waiting by default. When there's no room, Core refuses new calls and tells the user that the plugin is busy.
2. Waiting and running can take up to 60 seconds combined by default. After that, Core cancels the call. If a user sent the command, they're told it timed out.
3. Three failures in a row, or a single timeout, activate a **circuit breaker**. Core pauses calls to that plugin for 60 seconds by default so it doesn't keep failing. Commands sent during this time say that the plugin isn't currently available.

Use `run_sync()` for blocking functions so they don't hold up other asynchronous work. All plugins share 4 worker threads. By default, each plugin can use 1 at a time, and you can allow up to 3. Core gives plugins turns so no plugin can take all the threads. Each plugin can have up to 16 waiting synchronous tasks by default, with up to 256 across all plugins. When either queue is full, `run_sync()` is refused. If the plugin doesn't handle that error, a user who ran a command is told it's busy.

Together, these limits create a *bulkhead*. If one plugin becomes slow, they help keep it from affecting the others.

> [!NOTE]
> Python can't safely stop a thread that's already running. If a synchronous task times out, the user may get the result before the work in that thread finishes. The same plugin generation won't accept more normal calls until it does.

`concurrency` in the manifest controls whether one generation can handle several calls at once. It applies to plugin entry points such as sessions, commands, scheduled tasks, and services. If you don't set it, the default is `parallel`:

- `parallel` lets plugin calls run at the same time, up to the configured limit.
- `sequential` handles one plugin call at a time.

If a plugin declares the `execution_timeout_exempt` capability, its calls have no total time limit by default. That plugin must manage its own long-running work. See [plugin execution settings](06-configuration.md#plugin-execution-settings) for defaults, ranges, and settings for individual plugins. See [plugin execution](08-message-flow.md#8-plugin-execution) for the messages users receive.

## Plugin context and capabilities

Plugins don't need to find administrators, data directories, or network connections themselves. Core gives each call a context containing only what it needs:

- Public configuration and secret snapshots for that plugin
- A private data directory and runtime state for the current generation. Reloading starts the new generation with fresh runtime state.
- Metrics and an HTTP session
- Session API
- Proactive delivery and receipts
- AI routes
- Declared service calls
- Scheduling operations and mute-state lookups. What a plugin can do depends on the capabilities given to that plugin and caller.

Logging doesn't use the context. Plugins use a standard-library logger with `core.log.LogEvent`. Core's logging system adds request IDs and handles redaction, formats, and levels.

The identity in a context is called a *principal*. It shows whether a person or the system made the call, and whether it happened in a private or group chat. Core keeps a record of every principal it creates. If a plugin makes a matching object itself, Core won't accept it.

Core uses that identity, the plugin's declarations, and the current permissions to decide which capabilities to provide. Through the public interface, a plugin can read only its own configuration and secrets. Core manages sensitive state such as the administrator list. Some capabilities use the same permission as a command, and Core checks the current configuration again every time they're used:

| Capability | Uses the same permission as |
|---|---|
| Managing secrets | `/set_secret` |
| arXiv summaries through Codex requested by a user | `/codex` |
| The agent's local tools | `/shell` |
| The agent's SSH access | `/ssh` |
| The agent's Codex access | `/codex` |

When the system sends arXiv recommendations, Core doesn't check for a user's `/codex` permission. It still checks the system identity and whether the calling plugin is allowed to use the service.

## Session management

Some tasks need several messages, such as entering an account name and then confirming it. `SessionManager` remembers where each conversation is up to and keeps users separate:

- Private chat: user ID
- Group chat: group ID and user ID

Messages in the same conversation are processed in the order they entered the queue. A plugin reads a separate copy of the session, then makes changes in a callback. If the callback finishes, Core saves all its changes together. If it fails or is cancelled, Core doesn't save the unfinished changes, but keeps anything that was already saved. If the session handler raises an ordinary exception, Core sends an explanation and tries to close the failed session.

Before each new message continues the session, Dispatcher calls `command_access` again. For a plugin with commands, the person must still be able to use at least one of its top-level commands in this chat. If their permission was removed or the current chat is no longer allowed, the session closes.

Sessions are best for short conversations that move forward with each user's message. Longer Codex or XiaoQing Agent tasks use the plugin's own queue, then send the result when they finish.

## Scheduling and durable delivery

`SchedulerManager` runs tasks at the cron times in manifest `schedule` and links them to the current plugin generation. When a task is due, `app_scheduling.py` checks its targets and then uses its delivery mode:

| Delivery mode | What it does |
|---|---|
| `broadcast` | Sends the same result to every target group |
| `targeted` | Sends a different message to each target. Groups must be in the allowed target list; private-chat targets can also be returned |
| `reply` | Sends the result to the original chat the plugin recorded. Group targets aren't restricted by the allowed target list. The task's context can't send proactive messages |
| `silent` | Runs the task without sending its return value. Its context can't send proactive messages either |

See [schedule fields](03-plugin-development.md#schedule-fields) for how to choose target groups.

The Bot might restart while sending a notification to several groups. A plugin that uses `durable_fanout.py` records each target after delivery is confirmed, so it can continue with the rest after recovery. This is a progress tool that plugins choose to use. It doesn't automatically save progress for every broadcast task.

When a plugin stops or reloads, an old task may still be running. Core first stops calls to the old generation, finishes cleanup, and only then removes or updates its schedule. If an old scheduled task is triggered during this time, the gate refuses the call.

## Embedded plugin services

Some plugins also have websites, databases, or background tasks. They can start internal services in `init()` and close them in `shutdown()`. Pendo uses this approach to run FastAPI, SQLite, its frontend, reminders, and chat commands together.

The parts are managed as follows:

- The plugin lifecycle starts and stops the service.
- Databases and saved files stay in the plugin's data directory.
- Core's context provides configuration, secrets, and message delivery.
- The service keeps its database, authentication, API, tasks, and frontend in separate modules.

## The XiaoQing runtime

`xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, and `xiaoqing_companion` are ordinary plugins. They load and run using the rules above. Together, they give XiaoQing her personality: one handles conversation, one does tasks, one records her online life, and the others keep her memory and ideas for messages she can start herself.

XiaoQing can use other plugins through the command catalog. Other plugins can add something worth saying to a ledger in `xiaoqing_companion`. When these five plugins need to work together, they use services and capabilities supplied by Core.

This section covers their roles, where they keep data, and the services they provide to each other. For setup, commands, settings, and behavior, see [intelligent chat and voice in the plugin manual](09-plugins.md#intelligent-chat-and-voice) and each plugin's README and ARCHITECTURE file.

| Plugin | What it keeps | Services it provides | If it's disabled or missing |
|---|---|---|---|
| `xiaoqing_chat` | Chat history, when to reply, personality, and the rhythm of messages she starts herself | `core.observe_outgoing_action`, `chat.history`, `chat.rhythm`, `chat.ledger_switched`, `chat.urgent_offer`; receives messages as the `smalltalk_provider` | XiaoQing doesn't take part in chat |
| `xiaoqing_agent` | Tasks, working directories, task records, pending approvals, and the list of approval exemptions | `agent.handle_turn`, `agent.report_delivery`, `agent.schedules`; `agent.run_schedule` for Core; `agent.overview`, `agent.decide_approval`, `agent.cancel_schedule` for the person themselves; `agent.summary` for the ledger's current-state snapshot | Chat works as usual but can't do tasks. Scheduled tasks don't run when due |
| `xiaoqing_life` | Experiences, vocabulary, expressions, small research projects, creative works, records, and memes | `life.turn_context`, `life.export_memes` | Chat uses the same prompt as it would without this plugin |
| `xiaoqing_memory` | Original records, notes, and pages | `memory.record`, `memory.recall`, `memory.search`, `memory.page` | The other three plugins keep working, but without long-term memory |
| `xiaoqing_companion` | One ledger for each person and group, with its on/off setting, unsaid items, items being sent, items already said, and outcome statistics | `companion.offer`, `companion.retract` (open), `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes`, `companion.ledger`, `companion.switch` | Nobody receives private messages that XiaoQing starts herself. She can still start group messages, but without material from a ledger |

### Chat and the agent

When you ask XiaoQing for help, the chat plugin asks the agent whether you're just chatting or want it to do something. Meanwhile, the chat plugin prepares a normal reply. If the agent takes over, XiaoQing uses its result.

The diagram shows how they call each other. The agent uses tools through Core's capabilities. A command in parentheses shows which command's permissions the tool follows:

```mermaid
flowchart LR
    CHAT["xiaoqing_chat"] -->|"agent.handle_turn\n(decide / act)"| AGENT["xiaoqing_agent"]
    CHAT -->|"agent.report_delivery"| AGENT
    AGENT --> CR["command_runner\nrun_command_text"]
    AGENT --> LT["local_tools\n(/shell)"]
    AGENT --> SSH["qingssh\nagent_command (/ssh)"]
    AGENT --> CDX["codex\nagent_task (/codex)"]
```

- When you directly call XiaoQing, chat sends the agent this turn, XiaoQing's personality, and her speaking style. The agent makes its decision while chat generates a reply, and it uses the same personality if it takes over. Chat still sends and records that turn's reply, then tells the agent whether delivery succeeded.
- The agent can do exactly what the person who called it can do. `command_runner` runs the command stage as that person in a separate, one-time session space, so it doesn't affect an existing session. It returns the command's delivery receipt unchanged so the agent can settle it when the attachment is actually sent. Each call has its own operation ID.
- Long-running Codex and QingSSH work doesn't keep either plugin's execution slot occupied. Even a sequential plugin can handle other calls while a long command runs.

### Scheduled tasks and approvals

In a private chat, you can ask XiaoQing to do something later, such as “look this up tomorrow morning” or “check every Monday morning.” A task can also wake itself up later and keep working:

```mermaid
flowchart LR
    subgraph Create["Create task in private chat"]
        A1["xiaoqing_agent"] -->|"user_schedules\n.create"| J["data_root/\nuser_schedules.json"]
    end
    subgraph Due["When task is due"]
        S["Core scheduler"] -->|"agent.run_schedule"| A2["xiaoqing_agent"]
        A2 --> R1["Reply in\nprivate chat"]
        A2 -->|"companion.offer"| R2["User's ledger"]
    end
    subgraph Query["Before private-chat reply"]
        C["xiaoqing_chat"] -->|"agent.schedules"| A3["xiaoqing_agent"]
    end
```

Before replying in a private chat, the chat plugin checks existing tasks through `agent.schedules`. This helps it decide whether it can promise to do something later.

Core schedules and starts these tasks:

- Core only lets people create them in private chats and links each task to the person who requested it. There are limits on each person's number of tasks, the shortest interval, and the total runs across all users each day.
- After a restart, Core schedules the tasks again. If a run was missed while XiaoQing was stopped and is still within the catch-up period, it runs after startup. If the agent isn't loaded when a task is due, Core keeps the task and reschedules it when the agent comes back.
- When a task is due, Core creates that person's private-chat user principal with `unattended` set to true, meaning they aren't present. The task can do whatever that person could do **right now** if they sent the message themselves. Whether they were a Bot administrator when they created the task doesn't matter.

When nobody is there to approve an action, only read operations can run. The following need the person's approval first:

- Writing, deleting, sending something as XiaoQing outside the current chat, and commands that don't declare their effect.
- `execute` commands that run code from their arguments, local code or file writes, server commands, and Codex.

For these actions, the agent saves the complete call exactly as it is and adds it to the pending approvals. After sending the task result, it sends the complete call in a separate private message. If the call doesn't fit in one message, the agent neither saves nor runs it. When the person replies while present, the agent runs the exact call it saved earlier.

Approvals follow two rules:

- For a private-chat reply, a separate check reads only the person's own words and the pending approvals. The words it selects must appear exactly in their message. The model running the task can't decide for them.
- `/agent approve`, `/agent reject`, and the Pendo Web buttons never use a model.

A task running without someone present can't approve its own saved actions. If the person approves an action and asks XiaoQing not to ask next time, these rules apply:

| Action | What can skip approval next time |
|---|---|
| Write commands | The write command with the same command code in the same series of scheduled tasks |
| `execute` commands | Only the exact same command text |
| Local tools, server tools, and Codex | Only the exact same call with exactly the same arguments |
| Deleting, sending outside the current chat, and commands with no declared effect | Approval is always required |

The agent stores both pending approvals and the list of approval exemptions.

### Chat and online life

`xiaoqing_life` browses the web and saves XiaoQing's experiences. `xiaoqing_chat` only reads the results it can use in a conversation:

```mermaid
flowchart LR
    SCH["Core scheduler"] -->|"xiaoqing_life.tick"| LIFE["xiaoqing_life"]
    SCH -->|"xiaoqing_life.travel"| LIFE
    LIFE -->|"background GET"| HOSTS["Fixed hosts"]
    LIFE -->|"codex.travel_\npostcards"| CDX["codex"]
    CHAT["xiaoqing_chat"] -->|"life.turn_context\nlife.export_memes"| LIFE
    BR["Browser"] -->|"127.0.0.1:12002"| OBS["XiaoQing\nObservatory"]
```

Every 15 minutes, Core checks whether XiaoQing should go online. It checks for travel postcards at the start of every hour in Beijing time. Before each reply, chat uses `life.turn_context` to read information in memory. At 07 and 37 minutes past each hour, it calls `life.export_memes` to read memes. The observatory shows saved records and the daily routine in XiaoQing's personality.

- Before each reply, chat picks one or two related experiences to include in the prompt. If the request times out, fails, or the feature is off, chat continues as if there were no results. The same happens if the plugin isn't available.
- Requests don't include a user ID or group ID. The data is only about XiaoQing, so access doesn't depend on the user and the system can use it too. Core provides `capabilities.life_context` only when the caller declares this service in `uses_services`.
- The XiaoQing observatory is a read-only website at the local loopback address, run by `xiaoqing_life`. It starts when the plugin loads and frees its port when the plugin unloads. Existing records remain visible even when life simulation is off.
- A scheduled task asks Codex to draw travel postcards through `codex.travel_postcards`. It only starts a background task, so waiting for Codex doesn't keep either plugin's execution slot occupied.

### Unified memory

Chat, tasks, and XiaoQing's online life use the same services to read and write memories in `xiaoqing_memory`:

```mermaid
flowchart LR
    subgraph Write["Write (memory.record)"]
        W1["xiaoqing_chat\nafter store / reply"]
        W2["xiaoqing_agent\non task end"]
        W3["xiaoqing_life\nafter each tick"]
    end
    subgraph Consolidate["Consolidate (memory.tick)"]
        EV["Events"] --> NT["Notes"] --> PG["Pages"]
    end
    subgraph Read["Read"]
        R1["xiaoqing_chat\nrecall / search"]
        R2["xiaoqing_agent\nmemory.recall"]
        R3["companion / pendo\nmemory.page"]
    end
    W1 --> EV
    W2 --> EV
    W3 --> NT
    PG --> R1
    PG --> R2
    PG --> R3
```

Core checks every 30 minutes and organizes memories at night or when there are enough unprocessed records. Chat reads them from memory without calling a model, while the agent reads them when a new task session starts. `/companion status` and Pendo Web use `memory.page` to show the page for the current scope.

- There are three scopes: `global` for XiaoQing herself, `g<group>` for a group, and `u<user>` for a person. Things said privately don't appear in a group, and one group's information doesn't appear in another. If someone talks about themselves in a group, XiaoQing can use that in a private chat with the same person. The memory plugin decides what can be seen in every case.
- When providing `capabilities.memory`, Core adds the caller name, principal type, and the chat the user principal belongs to. A caller can't change these by adding fields with the same names. Calls made as a user can only work with memories for that person's current chat. The memory plugin also sets which record types each caller can write.
- If any original source contains text from a webpage, that memory is never given to `xiaoqing_agent`.
- `life.turn_context` selects the online experiences for each chat turn without reading memory. XiaoQing's own page is organized from memory and may also mention what she saw online. If both mention the same experience, something she learned, or a diary entry, chat matches them by life's item key and keeps only life's details. Memory also saves topic words from the group's last two or three days. Chat sends these to life to suggest what XiaoQing might look up next.

### Proactive messages and the ledger

When a plugin finds something worth telling someone, it first adds the material to that person's ledger in `xiaoqing_companion`. `xiaoqing_chat` decides when and how to say it:

```mermaid
flowchart LR
    SRC["Source plugin"] -->|"companion.offer\ncompanion.retract"| COMP["xiaoqing_companion"]
    COMP -->|"chat.urgent_offer"| CHAT["xiaoqing_chat"]
    SCH["Core scheduler"] -->|"proactive /\nurgent_proactive"| CHAT
    CHAT -->|"enabled_scopes / material\nclaim / report_outcome"| COMP
    CHAT -->|"companion.context"| COMP
    COMP --> P["pendo.day_summary"]
    COMP --> AX["arxiv.feedback"]
    COMP --> AG["agent.summary"]
```

A source plugin can add material or withdraw it if the original item changes. Chat first checks which ledgers are on, then chooses material for each conversation. In private chat, it also checks the current state before drafting a reply or a message it starts itself. Before passing a message to the delivery layer, it claims the material. After sending, it updates the ledger with the delivery result and how the person responded.

**Where material can be used**

- Ledgers use the same scopes as memory: `u<QQ ID>` for a person and `g<group ID>` for a group. A person's ledger is used only in their private chat, and a group's ledger only in that group. Material never moves between them.
- XiaoQing starts private chats only with people whose ledgers are on. If a group's ledger is off, she can still start messages in that group using the same rules as without this plugin, but not with ledger material.
- The material comes from tools. It can only be used for that draft and the check before it is sent. It's never saved as a memory.

**What happens after something is said**

- Chat records which material it used and reports it after delivery is confirmed.
- Three hours after XiaoQing says something, chat gives `checker` the messages other people sent during that time. It decides whether they continued the conversation, pushed the topic away, or talked about something else. Chat reports when they continued or pushed the topic away. The ledger uses this to adjust the order of material by source plugin and type, as well as by tag. When someone clearly states a preference, chat also records it in shared memory as `person.pref`.
- After chat claims an item, the item is **in flight**. Chat won't receive it again, and limits won't remove it. After delivery is confirmed, chat reports that it was said. If sending is refused or the result is unknown, chat puts it back. If no result ever comes back, the ledger puts it back in the inbox after two minutes.
- A source plugin can offer an item again after it expires. The response says whether XiaoQing has already said it, it's still being handled, or it has expired. The plugin can use this to tell whether she mentioned it.

**How chat decides whether now is a good time**

`companion.context` gives a snapshot of the current conversation. In a private chat, it checks these three sources at the same time. Each one can take up to 2 seconds, and anything unavailable is left empty:

- `pendo.day_summary` for today's schedule and whether the person is busy now
- `arxiv.feedback` for feedback about papers
- `agent.summary` for the number of scheduled tasks and pending approvals

The snapshot also shows how the person tended to respond over the last 30 days. Group snapshots contain only that information. Chat's scheduled task doesn't have the person's principal, so Core uses their **current** unattended principal in private chat for the last two checks.

If the person is busy, XiaoQing starts a private message only for material due within the interval set by `private_min_interval_minutes`. In a private-chat reply, chat adds the first 3 lines of the snapshot summary to what it knows about the person.

**How urgent items are handled sooner**

When the ledger receives an item with an importance of at least 0.9, or one due within 30 minutes, it calls `chat.urgent_offer` to wake the related chat. Chat keeps the notice in memory and adds at most one every 5 minutes for the same chat. `xiaoqing_chat.urgent_proactive` runs every minute and checks only chats with notices, using the same process as the regular check. If a notice is missed, the check every 20 minutes still handles the item.

**Which plugins can call these services**

| Service | Who can call it |
|---|---|
| `companion.offer`, `companion.retract` | Plugins that declare the service in `uses_services`. Core adds the calling plugin's name to each request |
| `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes` | `xiaoqing_chat` |
| `companion.ledger`, `companion.switch` | `pendo` |
| `chat.ledger_switched`, `chat.urgent_offer`, `agent.summary` | `xiaoqing_companion` |

### Forgetting a scope

Information about one person or group can be stored in several plugins. When someone resets that scope, every plugin with its data needs to clean it up:

```mermaid
flowchart LR
    CMD["/xc 重置"] --> CHAT["xiaoqing_chat"]
    CHAT -->|"capabilities\n.scope_forget"| CORE["Core cleans up\ncurrent scope"]
    CORE -->|"private chat"| US["Remove user\nschedules"]
    CORE -->|"loaded plugins"| FG["forget(scope)"]
    CORE -->|"pending work"| PEND["Persist for retry\nforget_pending.json"]
```

Core calls the declared `forget` function in all loaded plugins at the same time. Each call can take up to 10 seconds.

> [!WARNING]
> A reset deletes the current scope's memories and related data, including its backups. In a private chat, each person can reset only their own data. In a group, the owner, a group administrator, or a Bot administrator must send `/xc reset confirm`. Permissions are the same as for `/xc reset`.

Scopes use the same format as memory and ledgers: `u<QQ ID>` for a private chat and `g<group ID>` for a group.

These plugins declare `forget`, and a reset removes the following data:

| Plugin | What it removes |
|---|---|
| `xiaoqing_chat` | Conversation state and rhythm, plus this chat's data in old files from retired features |
| `xiaoqing_memory` | Memories for that scope |
| `xiaoqing_companion` | That ledger |
| `arxiv_filter` | Feedback about papers |
| `ads_paper` | Author identities and research interests |
| `xiaoqing_agent` | Task and run records, task sessions, and working directories for that chat. In private chats, it also removes the person's pending approvals and approval exemptions |
| `codex` | The Codex session used by the agent in that chat |
| `xiaoqing_life` | `/life watch` tasks and progress records started from that chat |
| `example_source` (not loaded by default) | Messages saved for that person |

Backups are cleaned up too. If a file holds only one scope, it's deleted together with its `.bak`. If several scopes share a file, `write_with_backup()` rewrites it so neither the file nor its backup contains the deleted data. Core handles its task list and `forget_pending.json` in the same way. See [`forget()`](03-plugin-development.md#forget) for the rules plugin developers need to follow.

Core checks every `plugin.json` in the plugin directory that declares `forget`, not just those for loaded plugins:

- **The plugin isn't loaded:** It may be disabled, failed to load, missing a dependency, or reloading. Core doesn't call its `forget`. If its data directory has content, Core records the cleanup so it can finish when the plugin loads. If the directory is missing or empty, there's nothing to delete.
- **The plugin is loaded but cleanup fails:** Errors, timeouts, and shutdowns all count as failures. Core records the unfinished cleanup and retries every 5 minutes until it succeeds. It also retries immediately when the Bot starts or the timezone changes.
- **The plugin directory was deleted:** Any cleanup already recorded stays there. It finishes when the plugin is installed again and loaded.

### Seeing what she keeps: /companion status and Pendo Web

A person or group can see what XiaoQing has saved about them. Each time, the information comes directly from the plugin that stores it. It isn't copied:

```mermaid
flowchart LR
    ST["/companion status"] --> M1["memory.page"]
    ST --> AX["arxiv.feedback"]
    ST --> RH["chat.rhythm"]
    ST -->|"private chat"| AO1["agent.overview"]
    ST -->|"private chat"| PD["pendo.day_summary"]
    BR["Browser"] --> PW["Pendo Web\n(pendo)"]
    PW -->|"web_person.run"| WP["Personal page\nactions"]
    WP --> AO2["agent.overview\ndecide_approval\ncancel_schedule"]
    WP --> CL["companion.ledger\ncompanion.switch"]
    WP --> M2["memory.page"]
```

- The plugin that stores the data checks Core's principal to decide what the caller can see. They can't ask for another scope. A person sees their own information in a private chat, and a group sees only its own information.
- Pendo Web gets the signed-in user only from Pendo's browser session. A one-time login code is sent to them in private chat. Every request that changes data also needs a CSRF token, which prevents another website from using their signed-in session to make changes.
- For every web request, Core creates the person's private-chat principal as if they were present. They have exactly the same permissions as if they messaged XiaoQing privately right now, so the website lets them do only what they can do in that chat. They can approve or reject pending actions there. Approving one runs the saved call exactly once, but they can't choose to skip approval next time.

## Startup and shutdown order

### Startup

After you run `main.py`, XiaoQing prepares the service in this order:

1. Start console logging, then read and check the configuration snapshot. If `config.json` is missing or invalid, the process exits with code 1.
2. Set up the configured log outputs, then prepare HTTP, metrics, and session services.
3. Load plugins, create their contexts, and make their services and commands available.
4. Start the scheduler and register plugin tasks.
5. Prepare HTTP delivery first, then start the active WebSocket and inbound listener.
6. Start the configuration watcher. If the plugin watcher is turned on, it starts now too.

If startup fails, Core cleans up everything it already created. It also logs an error if that cleanup doesn't finish.

### Shutdown

During shutdown, Core first stops anything that could start more work. It then closes the resources that work used:

1. Stop configuration updates, plugin reloads, file watchers, and session cleanup that are still running.
2. Close inbound and active WebSocket connections so they stop accepting events. Finish or cancel events already received, within the time limit.
3. Stop scheduled tasks so they don't run while plugins unload.
4. Unload plugins in name order: stop their calls first, then run `shutdown()` so each plugin can save its state and close its resources. Finally, close the thread pool they share for synchronous tasks. This whole step has a 5-second limit by default, controlled by the global `drain_timeout_seconds` setting.
5. Close the shared HTTP connection.

If one step doesn't finish, Core keeps any resources that later steps still need. This prevents unfinished cleanup tasks from failing because something they needed closed too soon. Core logs `shutdown.incomplete`. After a normal shutdown, the last line is `shutdown.done`.

`XiaoQingApp.shutdown_errors` is a read-only snapshot of errors from the most recent shutdown. The process entry point waits for `XiaoQingApp.stop()` to finish, then checks this snapshot. If it still contains errors, the process exits with a failure status. Acceptance tests also check the exit status, the final shutdown log, and whether the ports were released.

## Data ownership

Before backing up, syncing, or restoring files, use this table to check which part manages each kind of data and where it's stored:

| Data | Managed by | Default location |
|---|---|---|
| Public runtime configuration | ConfigManager | `config/config.json` |
| Secret configuration | ConfigManager | `config/secrets.json` |
| Plugin source | PluginManager | `plugins/<name>/` |
| Plugin runtime data | The plugin itself | `data/<name>/` |
| Multi-step conversations | SessionManager | Process memory |
| Runtime logs | Logging system | `logs/` |
| UAT reports | UAT Runner | `test_reports/` |

Keeping these separate lets you sync code without replacing production data, and back up or restore each type independently. Multi-step conversations exist only in memory, so they aren't kept after a restart. `data_root` changes where plugin data is stored. A relative path starts from the runtime directory. Before you use `--root` or a wheel, read the warning in [Start after installing a wheel](01-getting-started.md#start-after-installing-a-wheel).

## Next steps

- What each module does: [Core modules](04-core-modules.md)
- How an event is handled: [message flow](08-message-flow.md)
- How to build plugins: [plugin development](03-plugin-development.md)
