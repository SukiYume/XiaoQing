# 02 - Architecture

[中文](../02-architecture.md) | English

This chapter explains what Core is made of, what each part manages, how the parts work together, and how the five XiaoQing plugins divide the work. A channel message arrives over the network, finds the right plugin, runs that plugin's code, and sends back a reply. By the end you will know which part handles each step, who manages the data, and what happens when something fails. Use the [Core module index](04-core-modules.md) to find source files, or the [plugin API](05-api-reference.md) to find interfaces plugins can use.

> [!TIP]
> If this is your first time reading the code, follow one complete message through the [message-flow guide](08-message-flow.md) before coming back here.

---

## Architecture overview

```mermaid
flowchart TD
    OB["OneBot v11\n(HTTP / WS)"]
    TG["Telegram Bot API"]
    BR["Generic Bridge\n(HTTP / WS)"]
    BW["Browser"]
    subgraph Core["XiaoQing Core (XiaoQingApp)"]
        CM["ChannelManager"]
        DR["Dispatcher +\nRouter"]
        PM["PluginManager\n(startup load)"]
        SCH["SchedulerManager"]
        WH["WebHost"]
        CFG["ConfigManager +\naccount identity"]
        PC["PluginContextFactory"]
    end
    PL["Plugins\ncommands / services\nsessions / web / jobs"]
    OB <--> CM
    TG <--> CM
    BR <--> CM
    CM <--> DR
    DR -->|"execution gate"| PL
    SCH -->|"execution gate"| PL
    BW <--> WH
    WH --> PL
    PM -->|"loads"| PL
    CFG --> PC
    PC -->|"capabilities"| PL
```

`core.shared` provides config validation, snapshot reading and storage helpers. `core.sdk` uses these helpers and owns the message types, address codec and plugin contracts. `core.channels` uses those contracts to adapt each platform's protocol and to manage admission and queueing. `core.runtime` dispatches messages and runs plugins; account linking and principals live in `core.runtime.identity`. `core.app` assembles these components and coordinates startup and shutdown, and `core.app.config` reads and validates channel settings. Plugins depend only on `core.sdk` and `core.shared`.

### Accounts, scopes and reply targets

A channel owns protocol conversion and authentication. Accounts, scopes and reply targets are written the same way on every channel.

- **Accounts** are written `channel_id:peer_id`, for example `qq:123456789`. The `channel_id` is the instance name under `channels`.
- **Primary and secondary accounts** are managed with `/link`, `/link primary` and `/unlink`. If any account in a linked group is listed in `admin_user_ids`, the whole group is a Bot administrator.
- **Conversation scopes** are encoded and decoded by `format_scope` and `parse_scope` in `core.sdk.address`. Every channel uses the same reversible, filename-safe encoding. A private scope looks like `u-2-qq-gezdg` and a group scope like `g-2-qq-gq2tm`.
- **`PluginPrincipal`** says who is calling and from where. `person_id` is the primary account address. `scope` is the primary account's scope in a private chat and the group's scope in a group, and plugins use it for private data and group history. `conversation_scope` is the conversation the message actually came from.
- **Replies** keep `channel_id`, the target ID and the message ID together. An immediate reply goes back to the original channel and recipient. For scheduled pushes, a `targeted` private message goes to the primary account, and `reply` carries a `reply_owner` and goes back to the channel that made the request.
- `core.sdk.address.scoped_owner(channel_id, user_id)` resolves the current primary account of any participant. It works in commands, scheduled tasks, services and forget callbacks.
- Sessions, mute state, queued messages, deduplication and persistent delivery targets are all kept per channel.

### Execution gates and capabilities

Two concepts govern plugin execution.

- A **gate** controls calls to a plugin. It limits how many can run at once, how many can wait, and how long each one can take.
- A **capability** is a limited set of operations Core gives a plugin, such as sending messages, calling an AI model, or looking up queued messages.

Core runs asynchronously in one process. Plugins run in that same process.

> [!WARNING]
> Plugins are trusted Python code with access to the same process and system permissions as Core. Gates and scoped capabilities help keep XiaoQing available and limit which interfaces each plugin can call. They don't isolate malicious code. Install only plugins you trust.

### Adding a channel

The key under `channels` is a stable instance ID, `channel_id`. It starts with a lowercase letter or digit, uses only lowercase letters, digits, underscores and hyphens, and is at most 32 characters. `work` and `home` can both use `"type": "telegram"` with separate credentials. Keep the same keys in `config.json` and `secrets.json`. Renaming an instance changes its address, history and delivery targets.

All transports use `core/sdk/types.py`. On input the adapter authenticates the sender and maps the payload to `CanonicalEvent`. On output it prepares and sends `CanonicalAction` objects. Both carry `channel_id`. Linking changes the person used for private data. Replies still use the original channel and peer.

The backend reads `segments`. When an event supplies only `raw_text`, Core creates one text segment. When `raw_text` is empty, Core joins the text segments in order. If both fields are present, Core keeps their values.

`XiaoQingApp` supplies event handling, action delivery, queue limits and shutdown settings to `ChannelManager`. Adapters receive `ChannelRuntime`. Account policy lives in `core/runtime/identity.py`. The host and adapters run in one process.

1. Put a built-in protocol under `core/channels/<type>/`. Its `adapter.py` exports `Adapter` and sets `platform`, `config_model` and `capabilities`. Use `generic/adapter.py` as a small example.
2. Implement the `ChannelAdapter` interface from `base.py`. The constructor receives `(channel_id, config, secrets, runtime)`. `ChannelRuntime` supplies the shared HTTP client and callbacks. Submit validated events through `runtime.receive`. It queues and deduplicates them, logs processing failures, and returns a task the adapter can await. `inline=True` hands the reply actions back to the adapter, `require_ack=True` requires a confirmed delivery for every reply, and `waiting_limit` bounds how many events of that conversation may wait.
3. Add the type to `BUILTINS` in `core/channels/__init__.py` and the package to `pyproject.toml`. `ChannelManager` starts instances in configuration order. Shutdown drains admitted events and stops instances in reverse order.
4. External integrations can register `XiaoQingApp(root, channel_types={"custom": ChannelRegistration(ConfigModel, Adapter)})`. Import `ChannelRegistration` from `core.channels.registry`. The factory uses the same signature. Custom types must have distinct names.

---

## Application facade and internal services

`XiaoQingApp` in `core/app/__init__.py` connects the following components. [Core modules](04-core-modules.md) describes each file:

- `ConfigManager` publishes snapshots of settings and credentials.
- `IdentityRegistry` and `AppIdentityService` store account links and issue and check principals.
- `PluginManager` loads plugins, and `PluginContextFactory` builds the context and capabilities for each callback from the manifest and principal.
- `ChannelManager` accepts inbound events, `Dispatcher` routes messages, and the application's delivery layer sends actions by channel and settles receipts.
- `SchedulerManager` and `app/scheduling.py` run scheduled jobs.
- `WebHost` serves the web pages: logged-in sites share `web.port` and one login, public sites each use their own port, and plugins supply only their pages. See [Plugin web pages](07-advanced.md#plugin-web-pages).

All of these belong to one `XiaoQingApp`, so they start and stop together.

The plugin that provides a service declares it in its own `plugin.json`, including which plugins can call it and under what identity. Core checks this before every call. You can disable any plugin on its own, and its services become unavailable. Another plugin can take over by declaring a service with the same name. If two plugins declare it, the second one fails to load. Core's own privileged capabilities go only to the plugins named in `core/runtime/models.py`.

---

## Configuration publication

Core reads settings and credentials at startup, validates them and creates a snapshot. Plugins read their scoped settings and credentials through `context.get_settings_snapshot()` and persist their own secrets through `set_secret` or `delete_secret`, which publishes a new snapshot. If `secrets.json` was edited outside the application after startup, writes are refused until you restart. Restart after editing deployment files. The administrator command `/reload` displays restart guidance.

---

## Network input and output

Each channel's adapter handles its own entry points, queueing and sending. This section covers what the entry points are and how they share a queue. For the path of one message through them, including HTTP status codes and receipts, see [Message flow](08-message-flow.md).

### OneBot Inbound Server

`channels/onebot/server.py` exposes four endpoints, each requiring `Authorization: Bearer <inbound_token>`. The first two receive messages and the last two report status:

- `POST /event`
- `WebSocket /ws`, with the path taken from `inbound_ws_uri` and `/ws` when it has none
- `GET /health`
- `GET /metrics`

The two event transports share one token check, session key, waiting queue and ordering rule. Whichever one a person's messages arrive through, messages in the same conversation are handled in the order they entered the queue.

When an event from any channel enters the queue, it is recorded by sender in the queued-message record `InboundBacklog` (`sdk/message.py`) and removed when processing starts. A plugin can use the `inbound_backlog` capability to see which messages from the current sender are still queued. For example, the chat plugin can tell whether someone is still in the middle of speaking.

Restart to apply a new bind address, port or credential. A standard HTTP event report returns `{}` only after its replies are confirmed as delivered, and a development client can ask for the action list instead. See [Outbound delivery](08-message-flow.md#10-outbound-delivery).

### OneBot WebSocket Client

The WebSocket client in `channels/onebot/transport.py` connects to OneBot. It receives events and sends actions over the same connection.

Reconnection uses exponential backoff starting at five seconds and capped at 60 seconds. A connection that remains stable for at least 30 seconds resets the delay to five seconds.

After connecting, XiaoQing sends an online notification to the groups in the channel's `default_group_ids` and waits for OneBot to return the same `echo` ID. `connect_notification` and `connect_notification_min_interval_seconds` set its text and the shortest interval between notifications. She receives messages while sending that notification. Otherwise, the notification would never see its result. When the connection closes, Core cancels its notification task and waits for it to finish.

### The Generic bridge protocol

The Generic channel lets an external program (a bridge) connect to Core. The bridge sends events to `POST /event` or `/ws` on the channel's `listen` address. Core sends actions back over the same WebSocket, or POSTs them to the channel's `action_url`.

The bridge sends `Authorization: Bearer <inbound_token>`, and a wrong token gets 401. An event's `channel_id` must equal this channel's instance name and its `platform` must be `generic`. Otherwise HTTP returns 400 and the WebSocket closes with 1008. HTTP returns `{"accepted": true}` after the event has been processed. It returns 503 when the queue is full or admission has stopped, and the bridge can send the event again later. It returns 500 when processing fails; check the result before sending the event again. The WebSocket accepts one connection at a time, and a second one gets 409.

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

When an event on the WebSocket can't be processed, Core replies `{"accepted": false, "message_id": "m1", "retryable": true}`, where `message_id` is the original event ID. A `retryable` of `true` means the queue was full or admission had stopped, so the client can retry later with the same ID. A `retryable` of `false` means processing failed and the outcome needs reconciling. The connection keeps accepting `echo` acknowledgements for outbound actions.

Core sends each action over the same WebSocket with a unique `echo`. The action's `kind` is `send_message`, `upload_file` or `recall_message`.

```json
{
  "channel_id": "bridge",
  "kind": "send_message",
  "target": {
    "kind": "private",
    "target_id": "123@chatroom",
    "channel_id": "bridge"
  },
  "segments": [
    {
      "type": "text",
      "data": {
        "text": "Hello"
      }
    }
  ],
  "file_path": "",
  "file_name": "",
  "message_id": null,
  "sensitive": false,
  "source_plugin": "",
  "echo": "opaque-id"
}
```

After delivery the bridge returns the same `echo` and a boolean `delivered`, plus the platform message ID when delivery succeeded. A mismatched `echo`, a `delivered` that isn't a boolean, a dropped connection, or no acknowledgement within `ack_timeout_seconds` leaves the outcome unknown. With no WebSocket connection and no `action_url`, the action counts as not delivered.

```json
{
  "echo": "opaque-id",
  "delivered": true,
  "message_id": "out-1"
}
```

An HTTP-only bridge sets an HTTPS (or local HTTP) `action_url` in the channel configuration and the secret `outbound_token` in the channel's credentials. With no WebSocket connection, Core POSTs the same action to `action_url` using Bearer authentication and reads the response body as the receipt. Public listeners require a trusted TLS reverse proxy. Standard media segments use `image`, `audio`, `file` and `sticker`. Mentions carry `mention.data.user_id` and replies carry `reply.data.message_id`.

### Outbound delivery

Plugin replies and proactive messages both go through the application's delivery layer:

```mermaid
flowchart LR
    A["Plugin message\nsegments"] --> B["Application delivery layer\n(app/delivery.py)"]
    B --> C["Split, then choose the\nadapter for channel_id"]
    C --> D["Send result /\nreceipt"]
```

A plugin shouldn't treat a message as sent just because it finished writing the text. For example, it should mark a reminder as sent only after the channel confirms delivery. A receipt gives the plugin the real result: the commit callback runs when everything was sent, the rollback callback when nothing was definitely sent, and the unknown-result callback when a message may have been sent but no result came back, or when a later part of a split message failed. See [Receipts](08-message-flow.md#receipts) for how split messages settle and how to use `message_ids`.

---

## Message dispatch

Dispatcher decides who should handle each message. It turns a canonical event into a `MessageContext`, then checks the processing gates, URL parsing, the bot-name response, the active session, commands, the unknown-command hint and smalltalk (stages A–G) in order. Once a stage handles the message, the later stages usually don't run. [Dispatcher A–G stages](08-message-flow.md#5-dispatcher-ag-stages) covers each stage's conditions, inputs and stopping points.

Router builds a read-only command catalog from each plugin's `plugin.json` (the manifest) and uses it to match triggers and subcommands. See [Router](08-message-flow.md#6-router).

Before calling a command, Dispatcher uses `command_access` to check whether this person can use it in this chat right now. This function makes every command permission decision in the project, whether someone runs a command, continues a session, uses a capability that depends on a command, or asks which commands the agent can use. Plugins don't need their own administrator checks.

---

## Plugin runtime

At startup, `PluginManager.load_all()` reads each plugin's `plugin.json` in directory-name order, checks that the manifest name matches the directory, checks dependencies and service declarations, imports the entry module and builds its commands and services. Commands and services are published only after the asynchronous `init(context)` succeeds within 30 seconds. A plugin that fails to load is logged and doesn't affect the others. Restart the application after updating code, manifests or resources.

`PluginExecutionGate` in `runtime/plugin_execution.py` bounds each plugin's concurrency and admission. A `parallel` plugin runs up to `parallel_limit` calls at once, and a `sequential` plugin runs one entry at a time. Queueing and execution share a deadline, and a full queue rejects new work immediately. `sdk/execution.py` supplies the shared worker pool, and synchronous functions run on it through `run_sync()`. A synchronous worker holds its slot until its thread returns, including after caller cancellation or timeout. At shutdown, Core stops admitting calls and withdraws commands and services, cancels active calls and waits up to `drain_timeout_seconds` in total across all plugins, then invokes `shutdown(context)`. See [Plugin execution settings](06-configuration.md#plugin-execution-settings) for the fields and defaults, and [Plugin execution](08-message-flow.md#8-plugin-execution) for what users see when a call is rejected or times out.

---

## Plugin context and capabilities

Plugins don't need to find administrators, data directories, or network connections themselves. Core gives each call a context containing only what it needs:

- Public configuration and secret snapshots for that plugin, plus a few public global settings such as `bot_name`, `command_prefixes` and `timezone`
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
| Raw channel actions | `/channel` |
| Forgetting the current scope | `/xc reset` in a private chat, `/xc reset confirm` in a group |
| arXiv summaries through Codex requested by a user | `/codex` |
| The agent's local tools | `/shell` |
| The agent's SSH access | `/ssh` |
| The agent's Codex access | `/codex` |

When the system sends arXiv recommendations, Core doesn't check for a user's `/codex` permission. It still checks the system identity and whether the calling plugin is allowed to use the service.

---

## Session management

Some tasks need several messages, such as entering an account name and then confirming it. `SessionManager` remembers where each conversation is up to. A session is keyed by channel, user ID and group ID (a private chat has no group ID), so the same person's sessions on different channels, in private chat and in different groups never interfere.

Messages in the same session are processed in the order they entered the queue. A plugin works on a copy of the session, and its changes are saved together when the callback finishes normally. If it fails or is cancelled, nothing is saved. A session expires after `session_timeout` of inactivity (see [Runtime and data](06-configuration.md#runtime-and-data)), and Core cleans up expired sessions every 60 seconds. [Active session](08-message-flow.md#d-active-session) and [Session path](08-message-flow.md#7-session-path) cover how Dispatcher hands messages to a session and checks permissions again before each one.

Sessions are best for short conversations that move forward with each user's message. Longer Codex or XiaoQing Agent tasks use the plugin's own queue, then send the result when they finish.

---

## Scheduling and durable delivery

`SchedulerManager` runs tasks at the cron times in manifest `schedule` and links them to the loaded plugin. When a task is due, `app/scheduling.py` checks its targets and then uses its delivery mode:

| Delivery mode | What it does |
|---|---|
| `broadcast` | Sends the same result to every target group |
| `targeted` | Sends a different message to each target. Groups must be in the allowed target list, and private-chat targets go to the recipient's primary account |
| `reply` | Goes back to the channel that made the request. A private reply carries a `reply_owner`, and Core checks again before sending that this person's primary account is still it. Group replies return to the original group. The task returns deliveries to Core |
| `silent` | Runs the task without sending its return value. Its context can't send proactive messages either |

See [schedule fields](03-plugin-development.md#schedule-fields) for how to choose target groups.

CHIME and Earthquake use `sdk/delivery.py` to track notification progress for each group. They mark confirmed and unknown deliveries complete and retry definite failures on a later run. After a restart, Core replays pending settlements from disk and the plugin resumes the remaining groups.

---

## Embedded plugin services

Some plugins also have websites, databases, or background tasks. They can start a database and background tasks in `init(context)` and close them in `shutdown(context)`. A website is declared under `web` in `plugin.json`, and Core's web host listens for it and stops it. Pendo uses this approach to run FastAPI, SQLite, its frontend, reminders, and chat commands together.

The parts are managed as follows:

- The plugin lifecycle starts and stops the database and background tasks.
- Core's web host handles ports, login and security headers.
- Databases and saved files stay in the plugin's data directory.
- Core's context provides configuration, secrets, and message delivery.
- The service keeps its database, authentication, API, tasks, and frontend in separate modules.

---

## The XiaoQing runtime

`xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, and `xiaoqing_companion` are ordinary plugins. They load and run using the rules above. Together, they give XiaoQing her personality: one handles conversation, one does tasks, one records her online life, and the others keep her memory and ideas for messages she can start herself.

XiaoQing can use other plugins through the command catalog. Other plugins can add something worth saying to a ledger in `xiaoqing_companion`. When these five plugins need to work together, they use services and capabilities supplied by Core.

This section covers their roles, where they keep data, and the services they provide to each other. For setup, commands, settings, and behavior, see [intelligent chat and voice in the plugin manual](09-plugins.md#intelligent-chat-and-voice) and each plugin's README and ARCHITECTURE file.

| Plugin | What it keeps | Services it provides | If it's disabled or missing |
|---|---|---|---|
| `xiaoqing_chat` | Chat history, when to reply, personality, and the rhythm of messages she starts herself | `core.observe_outgoing_action`, `chat.history`, `chat.finish_text`, `chat.redact`, `chat.rhythm`, `chat.ledger_switched`, `chat.urgent_offer`, `chat.day`; receives messages as the `smalltalk_provider` | XiaoQing doesn't take part in chat |
| `xiaoqing_agent` | Tasks, working directories, task records, pending approvals, the list of approval exemptions, and XiaoQing's own skills | `agent.handle_turn`, `agent.report_delivery`, `agent.schedules`; `agent.run_schedule` for Core; `agent.overview`, `agent.decide_approval`, `agent.cancel_schedule` for the person themselves; `agent.summary` for the ledger's current-state snapshot | Chat works as usual but can't do tasks. Scheduled tasks don't run when due |
| `xiaoqing_life` | Experiences, vocabulary, expressions, small research projects, creative works, records, and memes | `life.turn_context`, `life.export_memes` | Chat uses the same prompt as it would without this plugin |
| `xiaoqing_memory` | Original records, notes, and pages | `memory.record`, `memory.recall`, `memory.search`, `memory.page` | The other four plugins keep working, but without long-term memory |
| `xiaoqing_companion` | One ledger for each person and group, with its on/off setting, unsaid items, items being sent, items already said, and outcome statistics | `companion.offer`, `companion.retract` (open), `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes` | Nobody receives private messages that XiaoQing starts herself. She can still start group messages, but without material from a ledger |

### Chat and the agent

The chat plugin hands the agent each turn where someone directly calls XiaoQing, and the agent decides while chat generates a reply. See [Smalltalk Provider](08-message-flow.md#g-smalltalk-provider).

The diagram shows how they call each other. The agent uses tools through Core's capabilities. A command in parentheses shows which command's permissions the tool follows:

```mermaid
flowchart LR
    CHAT["xiaoqing_chat"] -->|"agent.handle_turn\n(decide / act)"| AGENT["xiaoqing_agent"]
    CHAT -->|"agent.report_delivery"| AGENT
    AGENT -->|"chat.history\nchat.finish_text\nchat.redact"| CHAT
    AGENT --> CR["command_runner\nrun_command_text"]
    AGENT --> LT["local_tools\n(/shell)"]
    AGENT --> SSH["qingssh\nagent_command (/ssh)"]
    AGENT --> CDX["codex\nagent_task (/codex)"]
```

- The agent can do exactly what the person who called it can do. `command_runner` runs commands as that person, as described in [Command](08-message-flow.md#e-command).
- What XiaoQing says while doing a task goes through the same finishing function as a chat reply: it removes stray words carried at the end of a sentence, tidies decorations such as emoji and tildes, and clears a leading “你：” or character name added by mistake, surrounding quotes, and an unpaired `【` or `】`. The chat plugin tidies a same-turn reply when it sends it. What the agent sends on its own, meaning background results, scheduled reports, and progress, goes through `chat.finish_text` first and comes back as text only.
- When the agent takes a turn, the chat plugin records the person's message in chat history before the agent starts working. After the agent runs a command whose arguments carry credentials, it asks chat through `chat.redact` to hide the credentials in that chat's history and in what is waiting to be pushed to unified memory. See [Arguments that carry credentials](03-plugin-development.md#arguments-that-carry-credentials).
- Long-running Codex and QingSSH work doesn't keep either plugin's execution slot occupied. Even a sequential plugin can handle other calls while a long command runs.

### Scheduled tasks and approvals

In a private chat or a group, you can ask XiaoQing to do something later, such as “look this up tomorrow morning” or “check every Monday morning.” A task can also wake itself up later and keep working:

```mermaid
flowchart LR
    subgraph Create["Create task in private chat or group"]
        A1["xiaoqing_agent"] -->|"user_schedules\n.create"| J["data_root/\nuser_schedules.json"]
    end
    subgraph Due["When task is due"]
        S["Core scheduler"] -->|"agent.run_schedule"| A2["xiaoqing_agent"]
        A2 --> R1["Reply in the chat\nwhere it was created"]
        A2 -->|"companion.offer"| R2["Created in private chat:\ntheir ledger"]
    end
    subgraph Query["Chat lookup"]
        C["xiaoqing_chat"] -->|"agent.schedules"| A3["xiaoqing_agent"]
    end
```

The chat plugin uses `agent.schedules` to see the tasks the speaker has scheduled in this chat. It checks once before a private-chat reply and puts them in the prompt, which helps her decide whether she can promise to do something later. It checks again after a task reply is sent, in private chats and groups alike, to see whether what she promised to do later is really scheduled. Casual replies in a group don't check.

Core schedules and starts these tasks:

- Core links each task to the person who requested it and records the chat where it was created. In a private chat, they can list and cancel all of their tasks. In a group, they can list and cancel only the ones they created in that group. There are limits on each person's number of tasks, the shortest interval, the total runs across all users each day and the catch-up window. See [User scheduled tasks](06-configuration.md#user-scheduled-tasks).
- After a restart, Core schedules the tasks again. A run missed while XiaoQing was stopped runs about a minute after startup if it is still inside the catch-up window, and older ones are skipped. If the agent isn't loaded when a task is due, that run doesn't happen. The task stays in the schedule book and is handled by the same rules at the next startup.
- When a task is due, Core creates that person's user principal for the chat where the task was created, with `unattended` set to true, meaning they aren't present. A task created in a private chat uses the private-chat identity of their primary account. A task created in a group uses their identity in that group, with an unknown group role. The task can do whatever that person could do **right now** if they sent the message themselves. Whether they were a Bot administrator when they created the task doesn't matter.

The agent works with this principal. For a task created in a group, it sends the result straight back to that group and mentions the person. For a task created in a private chat, it sends the result to their private chat, or first offers it to their ledger so that chat brings it up at a good moment. See [Scheduled tasks in xiaoqing_agent (Chinese)](../../plugins/xiaoqing_agent/README.md#定时任务) for how it chooses. When nobody is present, only read operations can run. The following don't run on the spot:

- Writing, deleting, sending something as XiaoQing outside the current chat, and commands that don't declare their effect.
- `execute` commands that run code from their arguments, local code or file writes, server commands, and Codex.

When a task created in a private chat reaches one of these actions, the agent saves the complete call exactly as it is and adds it to the pending approvals. After sending the task result, it sends the complete call in a separate private message. If the call doesn't fit in one message, the agent neither saves nor runs it. When the person replies while present, the agent runs the exact call it saved earlier.

When a task created in a group reaches one of these actions, the agent neither runs it nor saves an approval. Its reply asks the person to say it themselves in the group. Only the person, present in a private chat, can decide a pending approval, and the approved call runs with their private-chat identity.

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

`xiaoqing_life` browses the web and saves XiaoQing's experiences, and `xiaoqing_chat` reads the results it can use in a conversation. In the other direction, `xiaoqing_life` asks chat for her offline life:

```mermaid
flowchart LR
    SCH["Core scheduler"] -->|"xiaoqing_life.tick"| LIFE["xiaoqing_life"]
    SCH -->|"xiaoqing_life.travel"| LIFE
    LIFE -->|"background GET"| HOSTS["Fixed hosts"]
    LIFE -->|"codex.travel_\npostcards"| CDX["codex"]
    CHAT["xiaoqing_chat"] -->|"life.turn_context\nlife.export_memes"| LIFE
    LIFE -->|"chat.day"| CHAT
    BR["Browser"] -->|"web_port\n(12002 in the example)"| OBS["XiaoQing\nObservatory"]
```

Every 15 minutes, Core checks whether XiaoQing should go online. It checks for travel postcards at the start of every hour in Beijing time. Before each reply, chat uses `life.turn_context` to read information in memory. At 07 and 37 minutes past each hour, it calls `life.export_memes` to read memes. The observatory shows saved records and the daily routine in XiaoQing's personality.

- Before each reply, chat picks one or two related experiences to include in the prompt. If the request times out, fails, or the feature is off, chat continues as if there were no results. The same happens if the plugin isn't available.
- Requests don't include a user ID or group ID. The data is only about XiaoQing, so access doesn't depend on the user and the system can use it too. Core provides `capabilities.life_context` only when the caller declares this service in `uses_services`.
- Before each browsing session and before writing the journal, `xiaoqing_life` uses `chat.day` to ask the chat plugin for the small events of one of her days that have already happened, and for where the things she has on hand stand right now. The things on hand follow the persona in the prompts for browsing, research, works, and the journal, and the events are material for the journal entry. If the chat plugin isn't available, times out, or fails, both count as empty.
- The XiaoQing observatory is a public website that `xiaoqing_life` declares in `plugin.json`, and it needs no login. Core's web host serves it on `plugins.xiaoqing_life.web_port` (12002 in the example config) at the address in `web.host`, starting and stopping with the application. Existing records remain visible even when life simulation is off.
- A scheduled task asks Codex to draw travel postcards through `codex.travel_postcards`. It only starts a background task, so waiting for Codex doesn't keep either plugin's execution slot occupied.

### Unified memory

Chat, tasks, and XiaoQing's online life use the same services to read and write memories in `xiaoqing_memory`:

```mermaid
flowchart LR
    subgraph Write["Write (memory.record)"]
        W1["xiaoqing_chat\nafter store / reply"]
        W2["xiaoqing_agent\nend of a turn that did an errand"]
        W3["xiaoqing_life\nafter each tick"]
    end
    subgraph Consolidate["Consolidate (xiaoqing_memory.tick)"]
        EV["Events"] --> NT["Notes"] --> PG["Pages"]
    end
    subgraph Read["Read"]
        R1["xiaoqing_chat\nrecall / search"]
        R2["xiaoqing_agent\nmemory.recall"]
        R3["xiaoqing_companion\nmemory.page"]
    end
    W1 --> EV
    W1 --> NT
    W2 --> EV
    W3 --> NT
    PG --> R1
    PG --> R2
    PG --> R3
```

Core checks memory every 30 minutes and consolidates it at night or when the backlog reaches its threshold. `memory.page` attaches a source and a confirmation time to each line of a page, and a person's private-chat page also includes their upcoming events and open tasks from Pendo through `pendo.current_items`.

- There are three scopes: `global` for XiaoQing herself, `g-2-qq-gq2tm` for a group, and `u-2-qq-gezdg` for a person. Things said privately don't appear in a group, and one group's information doesn't appear in another. If someone talks about themselves in a group, XiaoQing can use that in a private chat with the same person. The memory plugin decides what can be seen in every case.
- A service provider learns the calling plugin from `context.caller` and the calling identity from `context.principal`. Core sets both, so nothing in the request can change them. A call made as a user can only work with memories in that person's own principal scope, and a request naming another scope is rejected. The memory plugin also sets which record types each caller can write.
- `memory.recall` only reads and changes no record. Its result lists the notes it actually used. Once a message carrying that content is confirmed as sent, the caller marks those notes as used through `memory.record`: chat does it after a reply or a proactive message is delivered, and the agent does it when it starts a new task session. A draft that is never sent marks nothing.
- If any original source contains text from a webpage, that memory is never given to `xiaoqing_agent`.
- `life.turn_context` selects the online experiences for each chat turn without reading memory. XiaoQing's own page is organized from memory and may also mention what she saw online. If both mention the same experience, something she learned, or a diary entry, chat matches them by life's item key and keeps only life's details. Memory also saves topic words from what the group has been talking about recently. Chat sends these to life to suggest what XiaoQing might look up next.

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

**After something is said**

- Chat records which material it used and reports it after delivery is confirmed.
- If the ledger is temporarily unavailable after confirmed delivery, chat keeps the item IDs and retries the report on the next check of that conversation.
- After chat claims an item, the item is **in flight**. Chat won't receive it again, and limits won't remove it. After delivery is confirmed, chat reports that it was said. If sending is refused or the result is unknown, chat puts it back. If no result ever comes back, the ledger puts it back in the inbox after two minutes.
- A source plugin can offer an item again after it expires. The response says whether XiaoQing has already said it, it's still being handled, or it has expired. The plugin can use this to tell whether she mentioned it.

**Choosing a good time**

`companion.context` gives a snapshot of the current conversation. In a private chat, it checks these three sources at the same time. Each one can take up to 2 seconds, and anything unavailable is left empty:

- `pendo.day_summary` for today's schedule and whether the person is busy now
- `arxiv.feedback` for feedback about papers
- `agent.summary` for the number of scheduled tasks and pending approvals

The snapshot also shows how the person tended to respond over the last 30 days. Group snapshots contain only that information. Chat's scheduled task doesn't have the person's principal, so Core uses their **current** unattended principal in private chat for the last two checks.

If the person is busy, XiaoQing starts a private message only for material due within the interval set by `private_min_interval_minutes`. In a private-chat reply, chat adds the first 3 lines of the snapshot summary to what it knows about the person.

**Handling urgent items sooner**

When the ledger receives an item with an importance of at least 0.9, or one due within 30 minutes, it calls `chat.urgent_offer` to wake the related chat. Chat keeps the notice in memory and adds at most one every 5 minutes for the same chat. `xiaoqing_chat.urgent_proactive` runs every minute and checks only chats with notices, using the same process as the regular check. If a notice is missed, the check every 5 minutes still handles the item.

**Callers of these services**

| Service | Who can call it |
|---|---|
| `companion.offer`, `companion.retract` | Plugins that declare the service in `uses_services`. Core puts the calling plugin's name in the context (`context.caller`), and the ledger uses it to record the source |
| `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes` | `xiaoqing_chat` |
| `chat.ledger_switched`, `chat.urgent_offer`, `agent.summary` | `xiaoqing_companion` |

### Forgetting a scope

Information about one person or group can be stored in several plugins. When someone resets that scope, every plugin with its data needs to clean it up:

```mermaid
flowchart LR
    CMD["/xc reset"] --> CHAT["xiaoqing_chat"]
    CHAT -->|"capabilities\n.scope_forget"| CORE["Core cleans up\ncurrent scope"]
    CORE --> ST["Delete this scope's\npending scheduled receipts"]
    CORE --> US["Remove this scope's\nuser schedules"]
    CORE -->|"record first,\nclear on success"| PEND["Persisted record\nforget_pending.json"]
    CORE -->|"loaded plugins"| FG["forget(scope)"]
```

Core calls the declared `forget` function in all loaded plugins at the same time. Each call can take up to 10 seconds.

> [!WARNING]
> A reset deletes the current scope's memories and related data. In a private chat, each person can reset only their own data. In a group, the owner, a group administrator, or a Bot administrator must send `/xc reset confirm`. Core checks that command's permission again on every call.

Scopes use the same format as memory and ledgers: `u-2-qq-gezdg` for a private chat and `g-2-qq-gq2tm` for a group.

These plugins declare `forget`, and a reset removes the following data:

| Plugin | What it removes |
|---|---|
| `xiaoqing_chat` | Conversation state and rhythm |
| `xiaoqing_memory` | Memories for that scope |
| `xiaoqing_companion` | That ledger |
| `arxiv_filter` | Feedback about papers |
| `chime`, `earthquake` | This chat's target, active delivery claim, and completion record in pending notifications |
| `ads_paper` | Author identities and research interests |
| `xiaoqing_agent` | Task and run records, task sessions, and working directories for that chat. In private chats, it also removes the person's pending approvals and approval exemptions |
| `codex` | The Codex session used by the agent in that chat |
| `xiaoqing_life` | `/life watch` tasks and progress records started from that chat |
| `example_source` (not loaded by default) | Messages saved for that person |

If a file holds only one scope, it's deleted. If several scopes share a file, the file is rewritten without that scope's data. Core handles its task list and `forget_pending.json` in the same way. See [`forget()`](03-plugin-development.md#forgetscope-context) for the rules plugin developers need to follow.

Core checks plugin directories, loaded manifests and existing data directories. It records pending work before calling `forget` and clears each entry after successful cleanup. For unreadable manifests, Core logs the plugin name and error and tracks unresolved scopes. Pending erasure blocks linking on either account.

- **Plugin not loaded:** if the plugin's data directory has content, the pending entry stays in `forget_pending.json` and is handled after the plugin loads with the application. Empty directories are skipped.
- **Plugin loaded but cleanup fails:** errors, timeouts and shutdowns all count as failures. Core records the unfinished cleanup and retries every 5 minutes until it succeeds. It also retries immediately when the Bot starts.
- **Plugin removed:** Core keeps the pending entry until the plugin is restored and loaded.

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

---

## Startup and shutdown order

The app creates its shared HTTP session, loads enabled plugins, checks the secondary accounts in `identity_links` (it refuses to start if one already has data), opens the web ports, starts the scheduler and registers jobs, then starts session maintenance and the configured channel adapters. If startup fails partway, the process entry point calls `stop()` to release what was already created.

Shutdown stops session maintenance and the web pages, then the channels (draining admitted events first, then closing each adapter), the scheduler, and the plugins and synchronous workers, and finally closes the shared HTTP session. If a step fails, Core records it and continues closing the rest, and the process entry point then exits with a failure.

---

## Data ownership

Before backing up, syncing, or restoring files, use this table to check which part manages each kind of data and where it's stored:

| Data | Managed by | Default location |
|---|---|---|
| Public runtime configuration | ConfigManager | `config/config.json` |
| Secret configuration | ConfigManager | `config/secrets.json` |
| Plugin source | PluginManager | `plugins/<name>/` |
| Plugin runtime data | The plugin itself | `data/<name>/` |
| Account links, link codes, web login codes and sessions (codes and sessions are stored as digests) | IdentityRegistry | `data/identity.sqlite3` |
| User scheduled tasks | UserScheduleBook | `data/user_schedules.json` |
| Scopes waiting to be cleaned up | PluginContextFactory | `data/forget_pending.json` |
| Scheduled receipts waiting to settle | ScheduledSettlements | `data/scheduled_receipts/` |
| Multi-step conversations | SessionManager | Process memory |
| Runtime logs | Logging system | `logs/` |

Keeping these separate lets you sync code without replacing production data, and back up or restore each type independently. Multi-step conversations exist only in memory, so they aren't kept after a restart. `data_root` changes where everything under `data/` in the table above is stored. A relative path starts from the runtime directory. Before you use `--root` or a wheel, read the warning in [Start after installing a wheel](01-getting-started.md#start-after-installing-a-wheel).

---

## Next steps

- What each module does: [Core modules](04-core-modules.md)
- How an event is handled: [message flow](08-message-flow.md)
- How to build plugins: [plugin development](03-plugin-development.md)
