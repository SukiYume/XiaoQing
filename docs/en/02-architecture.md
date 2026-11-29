# 🏗️ 02 - Architecture

[中文](../02-architecture.md) | English

This chapter describes XiaoQing Core runtime components, ownership, lifecycle, and main data flows, and the division of work among the five XiaoQing base plugins.
See the [API reference](05-api-reference.md) for public plugin interfaces and [Core modules](04-core-modules.md) for the module index.

## 🏗️ Architecture overview

```text
                           ┌────────────────────┐
                           │ config + secrets   │
                           │ revision snapshot  │
                           └─────────┬──────────┘
                                     │ publish
┌──────────────┐  events   ┌─────────▼──────────┐  actions   ┌──────────────┐
│ OneBot v11   ├──────────►│    XiaoQingApp     ├───────────►│ OneBot v11   │
│ HTTP / WS    │           │   stable facade    │            │ HTTP / WS    │
└──────────────┘           └─────────┬──────────┘            └──────────────┘
                                     │
                    ┌────────────────┼────────────────┐
                    │                │                │
             ┌──────▼──────┐  ┌──────▼──────┐  ┌─────▼───────┐
             │ Dispatcher  │  │PluginManager│  │  Scheduler  │
             │ + Router    │  │ generations │  │ + fanout    │
             └──────┬──────┘  └──────┬──────┘  └─────┬───────┘
                    │                │                │
                    └────────────────┼────────────────┘
                                     │ scoped capabilities
                           ┌─────────▼──────────┐
                           │      Plugins       │
                           │ commands/services  │
                           │ sessions/web/jobs  │
                           └────────────────────┘
```

Core uses one asynchronous process. Plugins are trusted Python extensions. They share process and system permissions.
Plugin execution gates, generation publication, and scoped capabilities manage availability, lifecycle, and interfaces.

## 🧩 Application facade and internal services

`XiaoQingApp` is the stable process-level facade. `core/app.py` assembles components and exposes a small set of public entry points.
The `app_*` modules divide internal service responsibilities:

| Module | Responsibility |
|---|---|
| `app_config_apply.py` | Serial publication of configuration and secret snapshots |
| `app_plugin_context.py` | Issuance of plugin contexts, capabilities, and service views |
| `app_lifecycle.py` | Startup transactions, failure rollback, reverse-order resource cleanup |
| `app_ingress.py` | Candidate inbound listener binding and generation changes |
| `app_delivery.py` | OneBot action delivery, receipts, event collection |
| `app_identity.py` | Administrator state and principal authority |
| `app_scheduling.py` | Publication and removal of plugin schedules |
| `app_plugin_watch.py` | Plugin file-watcher supervision and restart |

These modules share one `XiaoQingApp` instance and process lifecycle.
This division supports unit tests, ownership tracking, and local maintenance.

## ⚙️ Configuration publication

`ConfigManager` reads `config.json` and `secrets.json`. It creates read-only snapshots with revisions.
The application publishes state in one commit sequence:

1. Validate public configuration and secret-source state.
2. Resolve administrators, the inbound token, and the OneBot token.
3. Update plugin configuration views and AI routes.
4. Renegotiate inbound and active WebSocket connections.
5. Publish schedule and plugin runtime parameters.

Public configuration uses the last known good snapshot. The configuration watcher publishes valid public configuration sources.
Secret configuration uses fail-closed snapshots.
Deleted, damaged, or unreadable secrets immediately revoke network credentials and administrator views.
Secrets with an unconfirmed pairing to new public configuration cause the same revocation.
Secret transactions managed by `ConfigManager` write under a lock, then publish the confirmed revision directly.

A complete, valid external change to only `secrets.json` can become a pending candidate.
Public configuration must match the confirmed signature. The runtime generation must remain trusted.
The confirmed snapshot continues to serve requests.

Plugins, administrator views, and network authentication remain isolated from the candidate.
Core privately sends only field-path differences to current administrators.
The `/reload` command reads the files again and publishes the candidate atomically.
Confirm public configuration changes and two-source deployments through a stop/start procedure or independently trusted inbound access.

## 🌐 Network input and output

### Inbound Server

`server.py` supplies these endpoints:

- `POST /event`
- `WebSocket /ws`
- `GET /health`
- `GET /metrics`

HTTP and WebSocket inbound share authentication policy, session keys, admission queues, and ordering rules.
They also share one registry of queued messages (`inbound_backlog.py`): messages that have arrived but are not being handled yet are recorded per sender and exposed to plugins through the `inbound_backlog` capability.
A configuration change first creates a candidate listener. After validation, Core commits the new generation and drains the old generation. If the candidate cannot start, the old generation keeps serving at its old address and accepts only the currently published token.

Standard HTTP reports send replies through the OneBot action API. They return `{}` after actual acknowledgement.
Development clients can explicitly select `X-XiaoQing-Response-Mode: actions` to receive a list of actions to execute.
Inbound Bearer tokens and outbound OneBot tokens have separate management.

### Active WebSocket Client

The WebSocket client in `onebot.py` connects to OneBot, receives events, and sends actions.
Connection management uses bounded exponential backoff, jitter, a stability window, and wake-up on configuration changes.
After a connection opens, its connect-notification callback can await action echoes, so the callback and the receive loop run concurrently and the receive loop processes the echoes.
When the connection closes, Core cancels and awaits its callback tasks together.

### Outbound delivery

Plugin replies and proactive messages use the application delivery layer:

```text
Plugin message segments
  → Delivery
  → WebSocket Action or HTTP Action
  → send result / receipt
```

Send receipts let plugins commit business state after successful delivery.
When a long reply becomes several physical messages, the receipt commits after all messages receive acknowledgement.
It collects each message ID in order in `message_ids`.
In the commit callback, the plugin associates business records with the actual messages.
Before delivery, Core checks image and file paths, sizes, types, and read budgets.

Replies produced by an event are first collected in the event collection queue. The queue owns their subsequent settlement: successful collection leaves receipts pending, and a receipt commits or rolls back only after the action is actually delivered.

## 💬 Message dispatch

`Dispatcher` converts OneBot events to `MessageContext`. It runs the fixed A–G sequence:

- A. Processing gates
- B. URL parsing
- C. Bot-name response
- D. Active session
- E. Command
- F. Command fallback message
- G. Smalltalk Provider

`Router` uses the read-only manifest command catalog to match triggers and parse subcommands.
Startup detects trigger conflicts at the same priority and reports errors.

Before a plugin call, Dispatcher checks permissions and scenes with `command_access`.
`command_access` is the project-wide permission decision function: command execution, session continuation checks, Core-issued capabilities, and the agent's model-visible command list all call it.
Plugin code delegates administrator checks to Core.

[Message flow](08-message-flow.md) describes the input, early-return conditions, and observation points for each stage.

## 🧩 Plugin runtime

### Discovery and loading

`PluginManager` discovers plugins in directory-name order. It performs these steps:

1. Read and validate `plugin.json`.
2. Validate the plugin name, entry path, dependencies, and command conflicts.
3. Build source and resource snapshots.
4. Import an independent generation namespace.
5. Create a plugin-scoped context.
6. Execute `init()`.
7. Publish command, service, and schedule entry points atomically.

### Generation publication

Each load or live reload creates a plugin generation.
After validation and initialization, the candidate becomes the active generation. The retired generation drains its requests.
Resource cleanup follows the reverse creation order.

### File watching

The plugin watcher builds stable snapshots of Python source, plugin-root JSON, and manifest `watch_files`.
The current interpreter must pass the module-lock capability probe before live reload.
In restart-only mode, a process restart applies source changes.

### Execution limits

Each plugin has separate budgets for entry concurrency, queues, timeouts, circuit breaking, and synchronous tasks.
Blocking libraries use `run_sync()` to enter shared workers and a per-plugin bulkhead.
The global scheduler selects tasks fairly between plugins.

Manifest `concurrency` selects the command-entry mode:

- `parallel`: plugin entries run concurrently within configuration limits.
- `sequential`: plugin entries run serially for that plugin.

## 🧩 Plugin context and capabilities

Core issues a narrow context to each plugin. Main capabilities include:

- Public configuration and secret snapshots for the current plugin
- A private data directory and generation-local runtime state
- Metrics and an HTTP session
- Session API
- Proactive delivery and receipts
- AI routes
- Declared service calls
- Scheduling and mute-state queries

Logging does not go through the context: plugins log with a standard-library logger and `core.log.LogEvent`, and Core's logging system handles request IDs, redaction, format, and levels.
The context expresses permissions through capability objects. Core keeps ownership of sensitive state.
Plugins receive scoped views for their own tasks.
Core issues derived capabilities from the corresponding command's manifest declaration.

Each call checks the current configuration again.
Secret management follows `/set_secret`. arXiv Codex summaries follow `/codex`.
Agent local tools, SSH, and Codex follow `/shell`, `/ssh`, and `/codex`.

## 💬 Session management

`SessionManager` distinguishes interactions with session keys:

- Private chat: user ID
- Group chat: group ID and user ID

Requests for the same key execute serially in admission order.
Handlers read a session snapshot and commit state through an atomic callback.
Exceptions and cancellation keep committed-state consistency.
Before each continuation, Dispatcher calls `command_access` again.
The user must currently have access to at least one top-level command from that plugin in the current scene.
Permission revocation or a prohibited scene closes the session.

Sessions support short, user-driven interactions. Long Codex and XiaoQing Agent tasks use plugin queues and proactive delivery.

## 💾 Scheduling and durable delivery

`SchedulerManager` reads cron expressions, delivery modes, and group targets from manifest `schedule`. It registers handlers by plugin generation.
`app_scheduling.py` implements `broadcast`, `targeted`, `reply`, and `silent` contracts.
It validates targets centrally and passes messages to the OneBot delivery boundary.
`durable_fanout.py` stores progress for multi-target notifications. After a process restart, delivery resumes from the checkpoint.

Plugin schedule publication belongs to its generation.
During unload or reload, old-generation schedules stop triggering before resource draining starts.

## 🧩 Embedded plugin services

Composite plugins can create internal services in `init()` and close resources in `shutdown()`.
Pendo uses this model for FastAPI, SQLite, frontend resources, reminder scheduling, and chat commands.

Embedded services follow these ownership rules:

- The plugin lifecycle owns service startup and shutdown.
- The plugin data directory owns databases and persistent files.
- Core context supplies configuration, secrets, and delivery capabilities.
- Internal service modules separate the database, authentication, API, tasks, and frontend resources.

## 🧠 The XiaoQing runtime

`xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, and `xiaoqing_companion` are ordinary plugins, loaded under the same manifest, context, and generation rules.
Together they form the runtime of the XiaoQing persona: she uses the other plugins through the command catalog, other plugins can offer things worth saying to `xiaoqing_companion`, and Core supplies dedicated service bridges and capabilities for collaboration among these five.

This section covers only the division of work, the services, and data ownership among the five.
See [intelligent chat and voice in the plugin manual](09-plugins.md#-intelligent-chat-and-voice) and each plugin's own README and ARCHITECTURE for how to enable each plugin, its commands and settings, and its behavior.

| Plugin | Owns | Services supplied | When disabled or absent |
|---|---|---|---|
| `xiaoqing_chat` | Chat history, reply timing, persona, and the rhythm of proactive messages | `core.observe_outgoing_action`, `chat.history`, `chat.rhythm`, `chat.ledger_switched`, `chat.urgent_offer`; receives messages as the `smalltalk_provider` | The persona takes no part in chat |
| `xiaoqing_agent` | Tasks, working directories, task records, pending approvals, and exemption lists | `agent.handle_turn`, `agent.report_delivery`, `agent.schedules`; `agent.run_schedule` for Core; `agent.overview`, `agent.decide_approval`, `agent.cancel_schedule` for the person himself; `agent.summary` for the ledger's state snapshot | Chat keeps its usual behavior and performs no tasks; due scheduled tasks do not run |
| `xiaoqing_life` | Experiences, terms, expressions, threads, works, dossiers, and memes | `life.turn_context`, `life.export_memes` | Chat prompts match the prompts without the plugin |
| `xiaoqing_memory` | Raw records, notes, and pages | `memory.record`, `memory.recall`, `memory.search`, `memory.page` | The three plugins keep working without long-term memory |
| `xiaoqing_companion` | One ledger per person and per group: switch, unspoken items, in-flight claims, spoken items, and outcome counts | `companion.offer`, `companion.retract` (open), `companion.material`, `companion.context`, `companion.claim`, `companion.report_outcome`, `companion.enabled_scopes`, `companion.ledger`, `companion.switch` | Nobody receives private proactive messages; group proactive messages work normally without offered material |

### Chat and the agent

`xiaoqing_agent` uses the Core service catalog and capabilities for all collaboration with other plugins.

```text
xiaoqing_chat ──agent.handle_turn (decide / act)──► xiaoqing_agent
      ▲                                                  │
      └──────────────── agent.report_delivery ◄─────────┤
                                                         ├─ command_runner ───────► Dispatcher.run_command_text
                                                         ├─ local_tools (follows /shell)
                                                         ├─ qingssh.agent_command ─► qingssh (follows /ssh)
                                                         └─ codex.agent_task ─────► codex (follows /codex)
```

- An explicit invocation passes the turn, persona, and speaking style from chat to the agent.
  Agent decisions and chat generation run concurrently. The agent writes with that persona.
  After takeover, the chat side still sends and records the current reply with its receipt.
- The agent's permissions equal the initiating user's permissions.
  `command_runner` executes only the command stage as that user, in a one-time session namespace.
  It returns command receipts unchanged to the agent. The agent settles them with actual attachment delivery.
  Each call has an independent operation identifier.
- Long Codex and QingSSH execution waits outside each plugin's execution lane. Serial plugins remain available during long commands.

### Scheduled tasks and approvals

A person in private chat can ask XiaoQing to do something later ("look this up tomorrow morning", "check every Monday morning"), and a task can wake itself later to carry on:

```text
xiaoqing_agent ── user_schedules.create (in private chat) ──► Core table data_root/user_schedules.json
Core scheduler ── when due: issue the person's unattended principal ──► agent.run_schedule ──► xiaoqing_agent starts a task
xiaoqing_agent ── result: sent back to their private chat, or companion.offer into their ledger
xiaoqing_chat  ── agent.schedules (before a private reply) ──► xiaoqing_agent (a promise to do it later counts only if backed)
```

- The table belongs to Core: issued only in private chat with the owner bound by Core, limited in tasks per person, shortest interval, and total runs per day, kept across restarts, and a run missed while down is caught up once within a window; a run due while the agent is away is kept and replanned when it comes back.
- When a task is due, Core issues the person's private-chat user principal with `unattended` set. What it may do follows the person's identity at that moment, as if they sent a message now; whether they were a Bot administrator when scheduling does not count.
- With nobody present only reads run. Writes, deletions, sending as XiaoQing, commands that run code from their arguments (`execute`), commands with no declared effect, local code, local file writes, server commands, and Codex do not run. Each is recorded as a pending approval, exactly as called, and sent to the private chat in its own message after the result; the person sees the whole call, and one that does not fit in a message is neither recorded nor run; when the person answers in person, that stored call is what runs. A reply in private chat is read by a separate call that sees only the person's own words and the pending approvals, and the words it quotes must appear verbatim in the person's message; the execution model cannot decide an approval. `/agent approve`, `/agent reject`, and the Pendo Web buttons involve no model. An unattended run cannot approve what it recorded. When the person approves and says not to ask again, a write command is exempted by its command code for that chain of scheduled tasks, an `execute` command only for the exact same command text, and the local and server tools and Codex only for the exact call with identical arguments; deletions, sends, and undeclared commands cannot be exempted. Pending approvals and exemption lists are the agent's own data.

### Chat and online life

`xiaoqing_life` browses on XiaoQing's behalf. `xiaoqing_chat` only consumes the results.

```text
Core scheduler ── xiaoqing_life.tick (every 15 min) ──► xiaoqing_life ── background browsing ──► read-only GET to fixed domains
xiaoqing_chat ── life.turn_context (before each reply) ──► xiaoqing_life (in-memory read; no disk, network, or model)
xiaoqing_chat ── life.export_memes (minutes 07 and 37) ──► xiaoqing_life
Core scheduler ── xiaoqing_life.travel (hourly, Beijing time) ──► xiaoqing_life ── codex.travel_postcards ──► codex
Browser ── 127.0.0.1:12002 (XiaoQing observatory) ──► xiaoqing_life (reads saved records and the persona routine)
```

- Before each reply chat takes one or two topic-relevant points into the prompt.
  A timeout, error, disabled switch, or absent plugin counts as empty.
- Requests carry no user ID or group ID. The data concerns only XiaoQing herself, so calls are not gated by user identity, and system principals may use them.
- The XiaoQing observatory is a read-only website that `xiaoqing_life` serves on the loopback address.
  It starts when the plugin loads, releases its port on unload, and keeps showing saved records while the life simulation is disabled.
- Travel postcards are drawn by Codex through `codex.travel_postcards` from a scheduled task.
  The schedule entry only registers a background task, so the wait for Codex stays outside both plugins' execution lanes.
  Core issues `capabilities.life_context` only when the caller declares `uses_services`.

### Unified memory

Chat, the agent, and online life read and write `xiaoqing_memory` through one set of services:

```text
xiaoqing_chat  ── memory.record (after persisting messages and after delivery) ──┐
xiaoqing_agent ── memory.record (when a task ends) ───────────────────────────────┼──► xiaoqing_memory ── events → notes → pages
xiaoqing_life  ── memory.record (after each scheduled check) ─────────────────────┘          ▲
xiaoqing_chat  ── memory.recall / search ─────────────────────────────────────────────────┤ (in-memory reads, no model)
xiaoqing_agent ── memory.recall (when a new task session starts) ───────────────────────────┤
companion, pendo ── memory.page (/companion status, Pendo Web) ─────────────────────────────┘
Core scheduler ── xiaoqing_memory.tick (every 30 min) ──► consolidation at night or on backlog
```

- Records live in three scopes: `global` (about herself), `g<group>`, and `u<user>`.
  Private-chat content never reaches a group, and one group's content never reaches another.
  What a person said about himself in a group can follow him into his own private chat.
  Visibility is decided in one place inside the memory plugin.
- When Core issues `capabilities.memory`, it writes the caller name, the principal kind, and the user principal's chat into the payload.
  Fields of the same name supplied by the caller are ignored. A call from a user principal can only act on that principal's chat.
  The memory plugin fixes which record types each caller may write.
- Content whose source chain includes web text never reaches `xiaoqing_agent`.
- `life.turn_context` picks each turn's online life without going through memory. Her self page, written by memory consolidation, also covers what she saw online; when both mention the same experience, learning or diary entry, chat keeps only life's details, matched by life's item keys.
  The group's topic words from the last few days are recorded during memory consolidation, and chat passes them to life as browsing directions.

### Proactive messages and the ledger

Plugins offer things worth telling a person or a group to `xiaoqing_companion`; `xiaoqing_chat`'s proactive messages decide when and how to say them:

```text
any plugin ── companion.offer (when it finds something worth saying) ──► xiaoqing_companion ── one ledger per scope
any plugin ── companion.retract (when the thing was deleted or changed at the source) ──► xiaoqing_companion
xiaoqing_companion ── chat.urgent_offer (after accepting high-importance or soon-due material) ──► xiaoqing_chat
Core scheduler ── xiaoqing_chat.proactive (every 20 min) ──► xiaoqing_chat
Core scheduler ── xiaoqing_chat.urgent_proactive (every minute, only woken chats) ──► xiaoqing_chat
xiaoqing_chat ── companion.enabled_scopes (at the start of each check) ──► xiaoqing_companion
xiaoqing_chat ── companion.material (when considering a chat) ──────────► xiaoqing_companion
xiaoqing_chat ── companion.context (before a private draft or private reply) ► xiaoqing_companion ── pendo.day_summary, arxiv.feedback, agent.summary
xiaoqing_chat ── companion.claim (right before the message goes to the transport) ► xiaoqing_companion
xiaoqing_chat ── companion.report_outcome (once delivery settles, once three hours after saying it have passed) ► xiaoqing_companion
```

- Ledger scopes match memory scopes, `u<QQ ID>` and `g<group ID>`: a person's ledger serves only the private chat with that person, and a group's ledger serves only that group. Chat fetches the one ledger of the chat it is considering, so items never cross ledgers.
- Private proactive contact goes only to people whose ledger is on; a group whose ledger is off gets the same group proactive messages as without the plugin.
- Offered items are tool-sourced text, used only as material for that one draft and its pre-send review, never written to memory. The items used are reported after delivery. Once three hours have passed since she said them, chat gives what others said in that window to `checker`, which judges each item engaged, pushed back, or unrelated; chat reports the engaged and pushed-back ones, and the ledger adjusts its ranking per (source plugin, kind) and per tag. When the person stated a clear preference, that preference is also written to the unified memory as `person.pref`.
- A claimed item is in flight: it is not offered to chat again and never displaced by a limit. Chat reports it spoken once delivery is confirmed and releases it when the send is refused or its result is unknown; with no outcome at all it returns to the inbox after two minutes. A source that offers the same thing again after it expired learns from the answer (spoken, in flight, expired) whether she said it.
- `companion.context` is a scope's state snapshot right now. In private chat the ledger fetches, concurrently, today's schedule and whether the person is busy now (`pendo.day_summary`), paper feedback (`arxiv.feedback`), and the counts of scheduled tasks and pending approvals (`agent.summary`), waiting at most 2 seconds for each; a part it cannot get is empty. The engagement of the last 30 days is added; a group's snapshot has only that. Chat's scheduled task holds no principal for the person, so Core calls the last two under his current unattended private principal. Private proactive contact says only material due within the interval while the person is busy, and private replies add the first 3 lines of the snapshot's summary to the person facts.
- When the ledger accepts material with importance at least 0.9 or due within 30 minutes, it wakes that chat through `chat.urgent_offer`: chat notes it in memory, at most once per chat in 5 minutes, and `xiaoqing_chat.urgent_proactive`, every minute, runs the same flow as the scheduled check for the woken chats only. A lost wake-up is covered by the 20-minute scheduled check.
- `companion.offer` and `companion.retract` are open services, and Core writes the caller plugin name into their payloads; `material`, `context`, `claim`, `report_outcome`, and `enabled_scopes` serve only `xiaoqing_chat`, and `ledger` and `switch` serve only `pendo`; in the other direction `chat.ledger_switched`, `chat.urgent_offer`, and `agent.summary` serve only `xiaoqing_companion`.

### Forgetting a scope

A person's or a group's data lives in several plugins; a reset triggers in one place and clears every place:

```text
xiaoqing_chat ── /xc reset ── capabilities.scope_forget ──► Core (the scope is the caller's chat)
Core ── for a private scope: removes that person's user schedules
Core ── forget(scope) ──► every plugin on disk whose plugin.json declares forget and that is loaded now (concurrently, 10 s each)
Core ── unloaded plugins and failures go to data_root/forget_pending.json ── loaded ones retried after 5 min, an owing plugin retried as soon as it (re)loads
```

- Scopes are written as in memory and the ledger: `u<QQ ID>` for a private chat, `g<group ID>` for a group. The permission is that of `/xc reset`: in private chat everyone resets their own; in a group the owner, a group admin, or a Bot admin must confirm (`/xc reset confirm`).
- Plugins that declare `forget`: `xiaoqing_chat` (chat state and rhythm), `xiaoqing_memory` (that scope's memory), `xiaoqing_companion` (that ledger), `arxiv_filter` (paper feedback), `ads_paper` (author identity and research topics), `xiaoqing_agent` (that chat's task records, transcripts, task sessions, and working directory, plus, for a private chat, that person's pending approvals and exemptions), `codex` (the Codex session the agent uses for that chat), and `example_source` (notes left for that person), which is not loaded by default. Backups are cleared too: a per-scope file is deleted together with its `.bak`, and a file shared by several scopes is rewritten whole with `write_with_backup()`; Core writes its schedule book and `forget_pending.json` the same way (rules in [`forget()`](03-plugin-development.md#forget)).
- Every plugin in the plugin directory whose `plugin.json` declares `forget` counts, loaded or not. One that is not loaded at that moment (disabled, failed to load, missing a dependency, or reloading) is not called: if its data directory has content it is recorded and cleared when it loads; if that directory is missing or empty it has nothing to forget and is skipped. A loaded plugin that fails (error, timeout, shutting down) is recorded and retried every 5 minutes, and at once on Bot startup and on a time-zone change, until it clears. When a plugin's directory is removed from disk, what it owes stays recorded and clears when it is installed and loads again.

### Seeing what she keeps: /companion status and Pendo Web

A person or a group can see what XiaoQing keeps for them. Every piece is fetched from its owning plugin at call time and never copied:

```text
/companion status ── memory.page, arxiv.feedback, chat.rhythm, plus agent.overview and pendo.day_summary in private chat ──► each plugin, under the caller's principal
browser ── Pendo Web "XiaoQing" page ── pendo ── capabilities.web_person.run(QQ ID, …)
Core ── issues this person's in-person private principal now and derives pendo's capabilities from it ──► agent.* / companion.ledger, switch / memory.page
```

- The owning plugin decides the scope from the Core-issued principal, so a caller cannot ask for another scope: in private chat it is the person himself, in a group it is that group.
- On Pendo Web the person comes only from Pendo's browser session (the one-time login code is sent to him in private chat), and write requests need the CSRF token. For every request Core issues his in-person private principal, the same one it issues when he messages her in private chat, so the page can do exactly what he can do there. The page can approve or reject a pending approval (running the stored call once, as stored) but cannot exempt anything.

## 🚀 Startup and shutdown order

### Startup

1. The process entry starts console-only logging, then reads and validates configuration snapshots; a missing or invalid `config.json` ends the process with exit code 1.
2. Switch to the configured log outputs and initialize HTTP, metrics, and session services.
3. Load plugins and publish contexts, services, and the command catalog.
4. Publish plugin schedules.
5. Start inbound and active WebSocket connections.
6. Start configuration and plugin watchers.

### Shutdown

1. Stop new event admission.
2. Stop watchers and schedule triggers.
3. Drain plugin entries and background resources.
4. Close plugins, network connections, and shared services in reverse order.
5. Flush persistent state and logs.

`XiaoQingApp.shutdown_errors` exposes the resource errors left unresolved by the latest shutdown as a read-only snapshot.
The process entry point awaits `XiaoQingApp.stop()`, then checks the snapshot and exits with a failure status if it contains errors.
Runtime acceptance checks the exit status, shutdown-complete log, and port release.

## 🏗️ Data ownership

| Data | Owner | Default location |
|---|---|---|
| Public runtime configuration | ConfigManager | `config/config.json` |
| Secret configuration | ConfigManager | `config/secrets.json` |
| Plugin source | PluginManager | `plugins/<name>/` |
| Plugin runtime data | Corresponding plugin | `data/<name>/` |
| Multi-turn sessions | SessionManager | In-process state |
| Runtime logs | Logging system | `logs/` |
| UAT reports | UAT Runner | `test_reports/` |

Explicit data ownership permits independent code synchronization, production-data retention, backup, and recovery.

## 🧭 Next steps

- Module responsibilities: [Core modules](04-core-modules.md)
- Event stages: [message flow](08-message-flow.md)
- Plugin contracts: [plugin development](03-plugin-development.md)
