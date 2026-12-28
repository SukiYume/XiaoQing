# 00 - Overview

[中文](../00-overview.md) | English

This page shows you the parts of XiaoQing, what she can do, and the main concepts used in the other chapters.

> [!TIP]
> Want to get XiaoQing running first? Go straight to [Getting started](01-getting-started.md), and come back here when you need to look up a concept.

---

## Project purpose

XiaoQingBot is a Python assistant for QQ, Telegram and custom clients. It sends and receives messages through channel adapters, gets its features from plugins, and uses Python's `asyncio` for asynchronous work. The project has two parts:

- `core/` is the framework, called Core in this manual. It manages the configured adapters, sends each message to the right plugin, and manages plugin loading, sessions, scheduled tasks, configuration, execution limits, and runtime metrics.
- `plugins/` contains the features: chat, personal management, research tools, remote operations, link parsing, external services, and entertainment.

The adapter converts each message to a standard event. Core passes the event to a plugin and sends the reply back through the same channel.

```mermaid
flowchart LR
    A["QQ / Telegram / HTTP / WS"] <--> B["Channel adapters"]
    B <--> C["XiaoQing Core"]
    C <--> D["Plugins"]
```

You can run XiaoQing on your own computer, a home server, a NAS, a trusted private network, or a private server protected by a reverse proxy. You need Python 3.11 or later. If you plan to change the code, read the [code and verification conventions](03-plugin-development.md#code-and-verification-conventions) for the formatting and testing rules.

---

## Capabilities

| Area | Plugins | Capabilities |
|---|---|---|
| Core management | `bot_core` | Hierarchical help, installed plugins, linking accounts across platforms, group muting, secrets and metrics |
| Intelligent chat | `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, `xiaoqing_companion`, `smalltalk`, `chat`, `voice` | Multimodal chat, group participation, task agent, the persona's own online life, long-term memory shared by chat and tasks, proactive material ledger, basic answers, TTS |
| Personal management | `pendo`, `wechat_secretary` | Events, tasks, notes, journals, accounts, reminders, Web, widgets, sorting your own WeChat messages |
| Astronomy research | `apod`, `arxiv_filter`, `ads_paper`, `astro_tools`, `dict`, `chime` | Astronomy images, paper selection, literature search, calculations, dictionary, FRB data |
| Execution and operations | `codex`, `shell`, `qingssh`, `jupyter`, `minecraft` | Background agent, controlled terminal, SSH, Python REPL, RCON |
| Content and services | `url_parser`, `github`, `earthquake`, `flickr`, `twitter`, `signin`, `adnmb` | Link parsing, trends, alerts, public photography, media extraction, sign-in, community browsing |
| Smart home | `xiaoai` | Xiaomi Home device queries and control, XiaoAi speaker bridge, weather |
| Tools and entertainment | `choice`, `color`, `wolframalpha`, `guess_number`, `qingpet`, `echo` | Random selection, colors, calculations, games, pets, echo |
| Integration example | `example_source` | Example of the integration conventions for a new source plugin (asking XiaoQing to pass on a note); not loaded by default |

The table covers all 37 plugins. See the [plugin manual](09-plugins.md) to learn how to use and configure each one and where it stores data. The manual also has indexes of commands and scheduled tasks.

---

## Core concepts

### Channels and accounts

A **channel** is XiaoQing's connection to one platform, such as `qq` or `telegram`. You can set up one or more under `channels`, each with its own credentials and default groups. Accounts are written as `channel_id:peer_id`, for example `qq:123456789`, so people who happen to have the same ID on two platforms are never mixed up.

One person can use `/link` to join accounts from several platforms, with one of them as the primary account. Memory, calendar, and permissions follow the primary account. See [Link accounts](06-configuration.md#link-accounts).

### OneBot

[OneBot v11](https://onebot.dev/) is the protocol XiaoQing uses to communicate with QQ. It defines the format of QQ events and message segments, and how a program sends messages. A request such as sending a message is called an action.

XiaoQing can receive messages in two ways:

- **Passive inbound:** OneBot sends events to XiaoQing's HTTP `/event` or WebSocket `/ws` endpoint.
- **Active WebSocket:** XiaoQing connects to the OneBot WebSocket server.

XiaoQing sends replies through HTTP actions or WebSocket actions. The Telegram channel uses Bot API polling or webhooks, and custom clients use the HTTP or WebSocket interface of the Generic channel. See [Channel configuration](06-configuration.md#qq-telegram-and-custom-channels).

### Core

When a message arrives, Core first decides whether to process it. It then checks the following, in order:

1. Is the message just a link?
2. Did the user only say XiaoQing's name?
3. Does the user have an active session?
4. Is the message a command?
5. Should the smalltalk plugin handle it?

Once a step handles the message, Core may skip the remaining steps. See [message flow](08-message-flow.md) for the exact conditions. Core also loads plugins, reads configuration, runs scheduled tasks, sends proactive messages, and cleans up resources on exit.

### Plugins

Each plugin declares its entry point, commands, permissions, schedules and dependencies in `plugin.json`. Core validates manifests and import paths at startup and loads enabled plugins.

Core gives each plugin a `context`. Through it, the plugin can use its own configuration, secrets, and data directory, as well as HTTP, AI, sessions, metrics, and message sending.

> [!WARNING]
> `context` organizes the features a plugin can call, but it can't isolate malicious code. Plugins run in the same Python process as XiaoQing and have the same system permissions, so only install plugins you trust.

### Command catalog

You define a plugin's commands once, in its manifest. Core uses that definition for:

- The text shown by `/help`
- The JSON command catalog
- Command matching
- Permission and chat-type checks
- Tests of valid and invalid examples

The manifest also says who can use each command and whether it works in private chats or groups. Core checks these rules in one place, `command_access`. See [message dispatch in the architecture chapter](02-architecture.md#message-dispatch) for details.

In a chat, you can browse commands one level at a time. The last command below shows how to add a task:

```text
/help
/help pendo
/help pendo todo
/help pendo todo add
```

### Message segments

A message can contain text, images and a quoted message. Each channel adapter preserves their order in **message segments**. Plugins receive standard types such as `text`, `image`, `audio`, `video`, `sticker`, `emoji`, `mention` and `reply`. When you write a plugin, use the functions in `core.sdk.plugin_base` to create text, image, audio, or combined replies.

### Sessions and background tasks

Use a session when you need more input from the user, as in forms, number guessing, SSH, and Jupyter. Messages in the same session are processed in order. The plugin edits a copy of the session data, and the changes are saved only when it commits them.

Use a plugin's background queue for work that takes longer, such as Codex and XiaoQing Agent tasks. The task runs in the background, and the plugin sends the result when it's done. If some data should change only after a message is delivered, the plugin waits for a successful send receipt before saving it.

### Configuration and data

- `config/config.json` stores general settings.
- `config/secrets.json` stores administrator accounts, tokens, and keys for third-party services.
- `data/<plugin_name>/` stores plugin data. Core keeps its own data in `data/` too, such as linked accounts and the tasks users have scheduled.
- `logs/` stores runtime logs.

Configuration, code, and data are kept separate, so you can handle each one on its own when you deploy, back up, or restore XiaoQing.

---

## Runtime path

A message passes through these main components:

```mermaid
flowchart TD
    E["Platform message"] --> I["Channel adapter"]
    I --> A["ChannelManager\ndeduplicates and queues"]
    A --> D["Dispatcher"]
    D --> R["Router"]
    D --> S["Session"]
    D --> ST["Smalltalk Provider"]
    R --> P["Plugin entry point"]
    S --> P
    ST --> P
    P --> M["Standard segments"]
    M --> O["Sent by the same channel's adapter"]
```

See [message flow](08-message-flow.md) to find out where processing can stop. See [architecture](02-architecture.md) to learn what each component does.

---

## Project directories

```text
XiaoQing/
├── main.py  Entry point
├── pyproject.toml  Metadata and tools
├── requirements.txt  Dependencies
├── config/  Examples and local config
├── core/  Core runtime
│   ├── shared/  Storage, networking, logging and other utilities
│   ├── sdk/  Message types, addresses and plugin interfaces
│   ├── channels/  Platform adapters and inbound queueing
│   ├── runtime/  Plugin loading, dispatch, account linking and scheduling
│   └── app/  Application setup, configuration and lifecycle
├── plugins/  Plugin source
├── data/  Plugin data
├── logs/  Runtime logs
├── docs/  Manual
├── scripts/  Start, sync, acceptance and upkeep
└── tests/  Tests
```

Core uses five packages.

| Package | Responsibilities |
|---|---|
| `app/` | Builds `XiaoQingApp`, reads and validates the configuration, and handles startup, shutdown, plugin contexts, deliveries, scheduled tasks and web pages |
| `channels/` | Starts each channel, then deduplicates and queues incoming events. Each protocol has its own `<type>/adapter.py` |
| `runtime/` | Loads and runs plugins, dispatches messages, and manages account linking, web logins, the scheduler and concurrency limits |
| `sdk/` | Defines standard events, actions and account addresses, and provides plugins with commands, sessions, model calls and delivery interfaces |
| `shared/` | Provides utilities for storage, networking, logging, text, images and processes |

See [Core modules](04-core-modules.md) to find out what each module does.

---

## Design boundaries

### Trusted plugins

Plugins share the XiaoQing process and its operating-system permissions. Core scopes configuration, data directories and service permissions to each plugin. Review the source of each plugin before deployment. [Plugin trust model](03-plugin-development.md#plugin-trust-model)

### Bounded resources

The HTTP entry point returns 503 when the inbound queue is full. Plugin calls have limits on concurrency, queueing and run time. Synchronous work holds its slot until the underlying thread exits.

On exit, Core cleans up resources according to their dependencies. A resource still in use isn't closed until the components that depend on it have stopped.

### Authoritative definitions

When you change or check something, use these as the source of truth:

- **Commands, plugin details, permissions, and allowed chat types:** The plugin's manifest. This is the only place that declares who can use a command and where.
- **The structure of the public configuration:** `config/config.json.example`.
- **Interfaces available through `context`:** `PluginContextProtocol`.
- **Data saved by a plugin:** That plugin's data directory.
- **How key interfaces behave:** The automated tests for them.

### Platform-independent startup

Start XiaoQing with `python main.py` on any operating system. Set up Python and install the dependencies first. Project scripts use the tools they find on your `PATH`.

---

## Next step

Next, follow [Getting started](01-getting-started.md) to install XiaoQing and get her first reply.
