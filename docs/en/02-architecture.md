# 02 - Architecture

`core.shared` provides validation and storage helpers. `core.sdk` uses these helpers and owns the message types, address codec and plugin contracts. `core.channels` uses those contracts to adapt each platform's protocol and to manage admission and queueing. `core.runtime` dispatches messages and runs plugins; account linking and principals live in `core.runtime.identity`. `core.app` assembles these components and coordinates startup and shutdown, and `core.app.config` reads and validates channel settings. Plugins use `core.sdk` and `core.shared`.

A channel owns protocol conversion and authentication. Plugins use `context.principal.scope` for private data and group history. The physical destination is `context.principal.conversation_scope`. Keep `channel_id` with the target and message IDs for replies. Use `format_scope` and `parse_scope` from `core.sdk.address` for scope strings. Each account uses `channel_id:peer_id`. Every channel uses the same scope encoding. `core.sdk.address.scoped_owner(channel_id, user_id)` resolves the primary identity of any participant. It works in commands, scheduled tasks, services and forget callbacks.

[中文](../02-architecture.md) | English

A channel message arrives over the network, finds the right plugin, runs that plugin's code, and sends back a reply. This chapter explains which part handles each step, who manages the data, what happens when something fails, and how the five XiaoQing plugins work together. Use the [Core module index](04-core-modules.md) to find source files, or the [plugin API](05-api-reference.md) to find interfaces plugins can use.

> [!TIP]
> If this is your first time reading the code, follow one complete message through the [message-flow guide](08-message-flow.md) before coming back here.

## Architecture overview

```mermaid
flowchart TD
    OB["OneBot v11\n(HTTP / WS)"]
    TG["Telegram Bot API"]
    BR["Generic Bridge"]
    subgraph Core["XiaoQing Core (XiaoQingApp)"]
        CM["ChannelManager"]
        CFG["Config +\nsecrets snapshot"]
        DR["Dispatcher +\nRouter"]
        PM["PluginManager\n(startup load)"]
        SCH["Scheduler\n(fan-out)"]
    end
    PL["Plugins\ncommands / services\nsessions / web / jobs"]
    OB <--> CM
    TG <--> CM
    BR <--> CM
    CM <--> DR
    Core -->|"capabilities"| PL
```

### Adding a channel

The key under `channels` is a stable instance ID. `work` and `home` can both use `"type": "telegram"` with separate credentials. Keep the same keys in `config.json` and `secrets.json`. Renaming an instance changes its address, history and delivery targets.

All transports use `core/sdk/types.py`. On input the adapter authenticates the sender and maps the payload to `CanonicalEvent`. On output it prepares and sends `CanonicalAction` objects. Both carry `channel_id`. Linking changes the person used for private data. Replies still use the original channel and peer.

The backend reads `segments`. When an event supplies only `raw_text`, Core creates one text segment. When `raw_text` is empty, Core joins the text segments in order. If both fields are present, Core keeps their values.

`XiaoQingApp` supplies event handling, action delivery, queue limits and shutdown settings to `ChannelManager`. Adapters receive `ChannelRuntime`. Account policy lives in `core/runtime/identity.py`. The host and adapters run in one process.

1. Put a built-in protocol under `core/channels/<type>/`. Its `adapter.py` exports `Adapter` and sets `platform`, `config_model` and `capabilities`. Use `generic/adapter.py` as a small example.
2. Implement the `ChannelAdapter` interface from `base.py`. The constructor receives `(channel_id, config, secrets, runtime)`. `ChannelRuntime` supplies the shared HTTP client and callbacks. Submit validated events through `runtime.receive`. It queues and deduplicates them, logs processing failures, and returns a task the adapter can await. `inline=True` hands the reply actions back to the adapter, `require_ack=True` requires a confirmed delivery for every reply, and `waiting_limit` bounds how many events of that conversation may wait.
3. Add the type to `BUILTINS` in `core/channels/__init__.py` and the package to `pyproject.toml`. `ChannelManager` starts instances in configuration order. Shutdown drains admitted events and stops instances in reverse order.
4. External integrations can register `XiaoQingApp(root, channel_types={"custom": ChannelRegistration(ConfigModel, Adapter)})`. Import `ChannelRegistration` from `core.channels.registry`. The factory uses the same signature. Custom types must have distinct names.

Two concepts govern plugin execution.

- A **gate** controls calls to a plugin. It limits how many can run at once, how many can wait, and how long each one can take.
- A **capability** is a limited set of operations Core gives a plugin, such as sending messages, calling an AI model, or looking up queued messages.

Core runs asynchronously in one process. Plugins run in that same process.

> [!WARNING]
> Plugins are trusted Python code with access to the same process and system permissions as Core. Admission limits and scoped capabilities help keep XiaoQing available, manage plugin loading, and organize interfaces. They don't isolate malicious code. Install only plugins you trust.

## Application facade and internal services

`core/app/__init__.py` assembles `XiaoQingApp`. The modules below divide the work by responsibility.

| Module | What it does |
|---|---|
| `app/config.py` | `ConfigManager` reads settings and credentials, validates registered channel schemas, publishes snapshots and persists plugin secret updates |
| `app/lifecycle.py` | Applies credentials and settings by configuration revision, and starts components in order. Shutdown stops ingress first, then the scheduler, plugins and the HTTP session. If one step fails, it records the failure and finishes the rest |
| `app/plugin_context.py` | Builds plugin contexts, grants scoped capabilities, and coordinates cleanup and retries for a person or group |
| `app/delivery.py` | Routes canonical actions by channel, aggregates part receipts and notifies observers |
| `runtime/identity.py` | `IdentityRegistry` stores links. `AppIdentityService` issues principals and checks administrator access against the linked owner. |
| `app/scheduling.py` | Adds and removes scheduled plugin tasks |
| `app/web.py` | Provides the web listener and login. Plugins supply only their pages. See [Plugin web pages](07-advanced.md#plugin-web-pages) |

The plugin that provides a service declares it in its own `plugin.json`, including which plugins can call it and under what identity. Core checks this before every call. You can disable any plugin on its own, and its services become unavailable. Another plugin can take over by declaring a service with the same name. If two plugins declare it, the second one fails to load. Core's own privileged capabilities go only to the plugins named in `core/runtime/models.py`.

All of these modules belong to one `XiaoQingApp`, so they start and stop together. Keeping them separate makes each part easier to test and makes it easier to find what creates or closes a resource.

## Configuration publication

Core reads settings and credentials at startup, validates them and creates a snapshot. Plugins read their scoped settings and credentials through `context.get_settings_snapshot()` and persist their own secrets through `set_secret` or `delete_secret`. Restart after editing deployment files. The administrator command `/reload` displays restart guidance.

## Network input and output

### OneBot Inbound Server

`channels/onebot/server.py` exposes `POST /event`, `WebSocket /ws`, `GET /health` and `GET /metrics`. The two event transports share authentication and per-session ordering. The inbound backlog capability exposes queued messages for the current sender. Restart to apply a new bind address, port or credential.

Standard HTTP event reports use the OneBot action API for delivery. Development clients can request the actions directly with `X-XiaoQing-Response-Mode: actions`. Inbound and outbound credentials have separate settings.

### OneBot WebSocket Client

The WebSocket client in `channels/onebot/transport.py` connects to OneBot. It receives events and sends actions over the same connection.

Reconnection uses exponential backoff starting at five seconds and capped at 60 seconds. A connection that remains stable for at least 30 seconds resets the delay to five seconds.

After connecting, XiaoQing may send an online notification and wait for OneBot to return the same `echo` ID. She receives messages while sending that notification. Otherwise, the notification would never see its result. When the connection closes, Core cancels its notification task and waits for it to finish.

### Outbound delivery

Plugin replies and proactive messages both go through the application's delivery layer:

```mermaid
flowchart LR
    A["Plugin message\nsegments"] --> B["Delivery"]
    B --> C["Adapter for channel_id"]
    C --> D["Send result /\nreceipt"]
```

A plugin shouldn't treat a message as sent just because it finished writing the text. For example, it should mark a reminder as sent only after QQ's side confirms delivery. A delivery receipt tells the plugin what really happened so it can respond correctly:

| Result | What the receipt does |
|---|---|
| Everything was sent | Calls the commit callback, which saves the completed state |
| Any part definitely failed | Calls the rollback callback, which undoes the reserved state |
| The message may have been sent, but there's no confirmed result | Calls the unknown-result callback, so the plugin doesn't risk sending it again |

Long messages are sent as several separate messages. The receipt commits only after every physical message is confirmed. It stores each message's ID in sending order in `message_ids`. A plugin can read these IDs in its commit callback and match its records to the actual messages.

Core checks the structure of message segments and splits long text. The plugin that creates an image or file must check its path, size, type, and how much data is read. It can use shared tools such as `core.shared.image_validation`.

A plugin may create several replies while handling an event. Core first adds them to that event's queue. **Being in the queue doesn't mean a reply has been sent.** Its receipt commits, rolls back, or records an unknown result only after the queued actions are actually sent.

## Message dispatch

Dispatcher decides who should handle each message. It turns a canonical event into a `MessageContext`, then checks stages A–G in order:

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

At startup, `PluginManager.load_all()` reads manifests in directory order, checks dependencies and import origins, imports modules and constructs their commands and services. Successful asynchronous `init(context)` publishes the entries. Load errors are logged. Restart the application after updating code, manifests or resources.

`runtime/plugin_execution.py` bounds parallel calls and admission. The `parallel` policy uses the configured concurrency limit. The `sequential` policy runs one entry at a time. Queueing and execution share a deadline. A full queue rejects new work immediately. `sdk/execution.py` supplies the shared worker pool. A synchronous worker holds its slot until it returns, including after caller cancellation or timeout. Shutdown closes admission, drains or cancels active calls and invokes `shutdown(context)`.

## Plugin context and capabilities

Plugins don't need to find administrators, data directories, or network connections themselves. Core gives each call a context containing only what it needs:

- Public configuration and secret snapshots for that plugin
- A private data directory and runtime state shared by this plugin for the life of the process.
- Metrics and an HTTP session
- Session API
- Proactive delivery and receipts
- AI routes
- Declared service calls
- Scheduling operations and mute-state lookups. What a plugin can do depends on the capabilities given to that plugin and caller.

Logging doesn't use the context. Plugins use a standard-library logger with `core.shared.log.LogEvent`. Core's logging system adds request IDs and handles redaction, formats, and levels.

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

`SchedulerManager` runs tasks at the cron times in manifest `schedule` and links them to the loaded plugin. When a task is due, `app/scheduling.py` checks its targets and then uses its delivery mode:

| Delivery mode | What it does |
|---|---|
| `broadcast` | Sends the same result to every target group |
| `targeted` | Sends a different message to each target. Groups must be in the allowed target list; private-chat targets can also be returned |
| `reply` | Private replies require the original endpoint and `reply_owner`. Group replies return to the original group. The task returns deliveries to Core |
| `silent` | Runs the task without sending its return value. Its context can't send proactive messages either |

See [schedule fields](03-plugin-development.md#schedule-fields) for how to choose target groups.

CHIME and Earthquake use `sdk/delivery.py` to track notification progress for each group. They mark confirmed and unknown deliveries complete and retry definite failures on a later run. After a restart, Core replays pending settlements from disk and the plugin resumes the remaining groups.


## Embedded plugin services

Some plugins also have websites, databases, or background tasks. They can start internal services in `init(context)` and close them in `shutdown(context)`. Pendo uses this approach to run FastAPI, SQLite, its frontend, reminders, and chat commands together.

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
| `xiaoqing_companion` | One ledger for each person and group, with its on/off setting, unsaid items, items being sent, items already said, and outcome statistics | `companion.offer`, `companion.retract` (open), `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes` | Nobody receives private messages that XiaoQing starts herself. She can still start group messages, but without material from a ledger |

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
- `/agent approve`, `/agent reject`, and the buttons on the XiaoQing page never use a model.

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

Core checks memory every 30 minutes and consolidates it at night or when the backlog reaches its threshold. Private replies, new Agent sessions, and the profile use current evidence. Pendo supplies open tasks and upcoming events through `pendo.current_items`. The Web profile displays each entry’s source and confirmation time.

- There are three scopes: `global` for XiaoQing herself, `g-2-qq-gq2tm` for a group, and `u-2-qq-gezdg` for a person. Things said privately don't appear in a group, and one group's information doesn't appear in another. If someone talks about themselves in a group, XiaoQing can use that in a private chat with the same person. The memory plugin decides what can be seen in every case.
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

A source plugin can add material or withdraw it if the original item changes. Chat first checks which ledgers are on, then chooses material for each conversation. In private chat, it also checks the current state before drafting a reply or a message it starts itself. Before passing a message to the delivery layer, it claims the material. After sending, it updates the ledger with the delivery result.

**Where material can be used**

- Ledgers use the same scopes as memory: `u-2-qq-gezdg` for a person and `g-2-qq-gq2tm` for a group. A person's ledger is used only in their private chat, and a group's ledger only in that group. Material never moves between them.
- XiaoQing starts private chats only with people whose ledgers are on. If a group's ledger is off, she can still start messages in that group using the same rules as without this plugin, but not with ledger material.
- The material comes from tools. Chat uses it to draft a message for the same conversation. It's never saved as a memory.

Scheduled contact respects quiet hours, the recent conversation, and the daily quota for that chat. Group messages also observe the group cooldown. Chat drafts at most once per check. Before sending, it checks the target and available quota again. A reset or a new user message can invalidate the draft.

**What happens after something is said**

- Chat records which material it used and reports it after delivery is confirmed.
- If the ledger is temporarily unavailable after confirmed delivery, chat keeps the item IDs and retries the report on the next check of that conversation.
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
> A reset deletes the current scope's memories and related data. In a private chat, each person can reset only their own data. In a group, the owner, a group administrator, or a Bot administrator must send `/xc reset confirm`. Permissions are the same as for `/xc reset`.

Scopes use the same format as memory and ledgers: `u-2-qq-gezdg` for a private chat and `g-2-qq-gq2tm` for a group.

These plugins declare `forget`, and a reset removes the following data:

| Plugin | What it removes |
|---|---|
| `xiaoqing_chat` | Conversation state and rhythm |
| `xiaoqing_memory` | Memories for that scope |
| `xiaoqing_companion` | That ledger |
| `arxiv_filter` | Feedback about papers |
| `chime`, `earthquake` | This chat’s target, active delivery claim, and completion record in pending notifications |
| `ads_paper` | Author identities and research interests |
| `xiaoqing_agent` | Task and run records, task sessions, and working directories for that chat. In private chats, it also removes the person's pending approvals and approval exemptions |
| `codex` | The Codex session used by the agent in that chat |
| `xiaoqing_life` | `/life watch` tasks and progress records started from that chat |
| `example_source` (not loaded by default) | Messages saved for that person |

If a file holds only one scope, it's deleted. If several scopes share a file, the file is rewritten without that scope's data. Core handles its task list and `forget_pending.json` in the same way. See [`forget()`](03-plugin-development.md#forget) for the rules plugin developers need to follow.

Core checks plugin directories, loaded manifests and existing data directories. It records pending work before calling `forget` and clears each entry after successful cleanup. For unreadable manifests, Core logs the plugin name and error and tracks unresolved scopes. Pending erasure blocks linking on either account.

- **Unloaded plugin** cleanup waits for the plugin to load if the directory has data. Empty directories are skipped.
- **The plugin is loaded but cleanup fails:** Errors, timeouts, and shutdowns all count as failures. Core records the unfinished cleanup and retries every 5 minutes until it succeeds. It also retries immediately when the Bot starts or the timezone changes.
- **Removed plugin** entries remain pending until the plugin is restored and loaded.

### Seeing what she keeps: /companion status and the XiaoQing page

A person or group can see what XiaoQing has saved about them. Each time, the information comes directly from the plugin that stores it. It isn't copied:

```mermaid
flowchart LR
    ST["/companion status"] --> M1["memory.page"]
    ST --> AX["arxiv.feedback"]
    ST --> RH["chat.rhythm"]
    ST -->|"private chat"| AO1["agent.overview"]
    ST -->|"private chat"| PD["pendo.day_summary"]
    BR["Browser"] --> HOST["Core web service\nlogin and CSRF"]
    HOST --> PG["XiaoQing page\n(xiaoqing_companion)"]
    PG -->|"visitor.run"| AO2["agent.overview\ndecide_approval\ncancel_schedule"]
    PG -->|"visitor.run"| CL["Own proactive\nmaterial ledger"]
    PG -->|"visitor.run"| M2["memory.page"]
```

- The plugin that stores the data checks Core's principal to decide what the caller can see. They can't ask for another scope. A person sees their own information in a private chat, and a group sees only its own information.
- Web pages get the signed-in user only from Core's login session. A one-time login code is sent to them in private chat. Every request that changes data also needs a CSRF token, which prevents another website from using their signed-in session to make changes.
- For every web request, Core creates the person's private-chat principal as if they were present. They have exactly the same permissions as if they messaged XiaoQing privately right now, so the website lets them do only what they can do in that chat. They can approve or reject pending actions there. Approving one runs the saved call exactly once, but they can't choose to skip approval next time.

## Startup and shutdown order

The app creates its shared HTTP session, loads enabled plugins, opens the web ports, starts the scheduler and registers jobs, then starts session maintenance and the configured channel adapters. Startup failures trigger cleanup of acquired resources.

Shutdown stops session maintenance and the web pages, drains inbound and active WebSocket transports, stops schedules, closes plugins and synchronous workers, and closes the shared HTTP session. Cleanup retains dependencies while upstream work still owns them so shutdown can be retried.

## Data ownership

Before backing up, syncing, or restoring files, use this table to check which part manages each kind of data and where it's stored:

| Data | Managed by | Default location |
|---|---|---|
| Public runtime configuration | ConfigManager | `config/config.json` |
| Secret configuration | ConfigManager | `config/secrets.json` |
| Plugin source | PluginManager | `plugins/<name>/` |
| Plugin runtime data | The plugin itself | `data/<name>/` |
| Account links, web login codes and sessions (digests only) | IdentityRegistry | `data/identity.sqlite3` |
| Multi-step conversations | SessionManager | Process memory |
| Runtime logs | Logging system | `logs/` |
| UAT reports | UAT Runner | `test_reports/` |

Keeping these separate lets you sync code without replacing production data, and back up or restore each type independently. Multi-step conversations exist only in memory, so they aren't kept after a restart. `data_root` changes where plugin data is stored. A relative path starts from the runtime directory. Before you use `--root` or a wheel, read the warning in [Start after installing a wheel](01-getting-started.md#start-after-installing-a-wheel).

## Next steps

- What each module does: [Core modules](04-core-modules.md)
- How an event is handled: [message flow](08-message-flow.md)
- How to build plugins: [plugin development](03-plugin-development.md)

## Channel adapters and the bridge protocol

Each channel owns its transport and credentials. OneBot, Telegram and Generic share admission and dispatch. The channel ID scopes sessions, deduplication, backlog, mute state and persistent delivery targets. Core checks the issued principal and routes replies to the originating channel. Personal schedules send to the primary account. All owner IDs use `channel_id:peer_id`. All conversation scopes use reversible filename-safe encoding. Delivery records confirmed success, explicit failure or unknown outcome. A successful logical reply requires acknowledgement of every physical part.

A Generic bridge authenticates with `Authorization: Bearer <inbound_token>` and submits an event to `POST /event` or the `/ws` WebSocket.

When the queue fills or admission stops, HTTP returns 503. WebSocket sends `{"accepted":false,"message_id":"m1","retryable":true}` with the original event ID. Retry later using that same ID. A `retryable:false` response calls for reconciliation. The socket continues accepting outbound `echo` acknowledgements.

```json
{
  "channel_id": "bridge",
  "platform": "generic",
  "chat_type": "private",
  "user_id": "123@chatroom",
  "message_id": "m1",
  "segments": [
    {
      "type": "text",
      "data": {
        "text": "/help"
      }
    }
  ]
}
```

Core sends an action on the connected socket with a unique correlation ID.

```json
{
  "channel_id": "bridge",
  "kind": "send_message",
  "target": {
    "channel_id": "bridge",
    "kind": "private",
    "target_id": "123@chatroom"
  },
  "segments": [
    {
      "type": "text",
      "data": {
        "text": "Hello"
      }
    }
  ],
  "echo": "opaque-id"
}
```

After delivery the bridge returns the same correlation ID, a boolean outcome and an optional native message ID. Timeout or disconnect after submission leaves delivery unknown.

```json
{
  "echo": "opaque-id",
  "delivered": true,
  "message_id": "out-1"
}
```

An HTTP-only bridge sets `action_url` and the secret `outbound_token`. Core posts the same action using Bearer authentication and reads the same receipt from the response. The inbound HTTP response acknowledges event acceptance. Public listeners require a trusted TLS reverse proxy. Standard media segments use `image`, `audio`, `file` and `sticker`. Mentions carry `data.user_id` and replies carry `data.message_id`.
