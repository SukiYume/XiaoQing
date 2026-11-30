# 🧭 00 - Overview

[中文](../00-overview.md) | English

This page shows you the parts of XiaoQing, what she can do, and the main concepts used in the other chapters.

> [!TIP]
> Want to get XiaoQing running first? Go straight to [Getting started](01-getting-started.md), and come back here when you need to look up a concept.

## ✨ Project purpose

XiaoQingBot is a QQ assistant written in Python. It sends and receives messages through OneBot v11, gets its features from plugins, and uses Python's `asyncio` for asynchronous work. The project has two parts:

- `core/` is the framework, called Core in this manual. It connects to OneBot, sends each message to the right plugin, and manages plugin loading, sessions, scheduled tasks, configuration, execution limits, and runtime metrics.
- `plugins/` contains the features: chat, personal management, research tools, remote operations, link parsing, external services, and entertainment.

Your QQ message goes to OneBot first, then Core passes it to a plugin. The reply travels back the other way:

```text
QQ ↔ OneBot ↔ XiaoQing Core ↔ plugins
```

You can run XiaoQing on your own computer, a home server, a NAS, a trusted private network, or a private server protected by a reverse proxy. You need Python 3.11 or later. If you plan to change the code, read the [code and verification conventions](03-plugin-development.md#-code-and-verification-conventions) for the formatting and testing rules.

## ✨ Capabilities

| Area | Plugins | Capabilities |
|---|---|---|
| Core management | `bot_core` | Hierarchical help, plugin list, reload, group mute, secret management, runtime metrics |
| Intelligent chat | `xiaoqing_chat`, `xiaoqing_agent`, `xiaoqing_life`, `xiaoqing_memory`, `xiaoqing_companion`, `smalltalk`, `chat`, `voice` | Multimodal chat, group participation, task agent, the persona's own online life, long-term memory shared by chat and tasks, proactive material ledger, basic answers, TTS |
| Personal management | `pendo` | Events, tasks, notes, journals, accounts, reminders, Web, widgets |
| Astronomy research | `apod`, `arxiv_filter`, `ads_paper`, `astro_tools`, `dict`, `chime` | Astronomy images, paper selection, literature search, calculations, dictionary, FRB data |
| Execution and operations | `codex`, `shell`, `qingssh`, `jupyter`, `minecraft` | Background agent, controlled terminal, SSH, Python REPL, RCON |
| Content and services | `url_parser`, `github`, `earthquake`, `flickr`, `twitter`, `signin`, `adnmb` | Link parsing, trends, alerts, public photography, media extraction, sign-in, community browsing |
| Smart home | `xiaoai` | Xiaomi Home device queries and control, XiaoAi speaker bridge, weather |
| Tools and entertainment | `choice`, `color`, `wolframalpha`, `guess_number`, `qingpet`, `echo` | Random selection, colors, calculations, games, pets, echo |
| Integration example | `example_source` | Example of the integration conventions for a new source plugin (asking XiaoQing to pass on a note); not loaded by default |

The table covers all 36 plugins. See the [plugin manual](09-plugins.md) to learn how to use and configure each one and where it stores data. The manual also has indexes of commands and scheduled tasks.

## ✨ Core concepts

### OneBot

[OneBot v11](https://onebot.dev/) is the protocol XiaoQing uses to communicate with QQ. It defines the format of QQ events and message segments, and how a program sends messages. A request such as sending a message is called an action.

XiaoQing can receive messages in two ways:

- **Passive inbound:** OneBot sends events to XiaoQing's HTTP `/event` or WebSocket `/ws` endpoint.
- **Active WebSocket:** XiaoQing connects to the OneBot WebSocket server.

XiaoQing sends replies through HTTP actions or WebSocket actions.

### Core

When a message arrives, Core first decides whether to process it. It then checks the following, in order:

1. Is the message just a link?
2. Did the user only say XiaoQing's name?
3. Does the user have an active session?
4. Is the message a command?
5. Should the smalltalk plugin handle it?

Once a step handles the message, Core may skip the remaining steps. See [message flow](08-message-flow.md) for the exact conditions. Core also loads plugins, reads configuration, runs scheduled tasks, sends proactive messages, and cleans up resources on exit.

### Plugins

Each plugin directory contains a `plugin.json` file and a Python entry point. `plugin.json`, also called the manifest, lists the plugin's name, commands, permissions, allowed chat types, scheduled tasks, dependencies, and watched files. Core loads plugins in a fixed order. At startup, it checks for command conflicts and missing dependencies.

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

The manifest also says who can use each command and whether it works in private chats or groups. Core checks these rules in one place, `command_access`. See [message dispatch in the architecture chapter](02-architecture.md#-message-dispatch) for details.

In QQ, you can browse commands one level at a time. The last command below shows how to add a task:

```text
/help
/help pendo
/help pendo todo
/help pendo todo add
```

### Message segments

A QQ message can contain text, images, and a quoted message. OneBot splits it into **message segments** and keeps them in order. Common types are `text`, `image`, `record`, `face`, `mface`, and `reply`. When you write a plugin, use the functions in `core.plugin_base` to create text, image, audio, or combined replies.

### Sessions and background tasks

Use a session when you need more input from the user, as in forms, number guessing, SSH, and Jupyter. Messages in the same session are processed in order. The plugin edits a copy of the session data, and the changes are saved only when it commits them.

Use a plugin's background queue for work that takes longer, such as Codex and XiaoQing Agent tasks. The task runs in the background, and the plugin sends the result when it's done. If some data should change only after a message is delivered, the plugin waits for a successful send receipt before saving it.

### Configuration and data

- `config/config.json` stores general settings.
- `config/secrets.json` stores administrator QQ IDs, tokens, and keys for third-party services.
- `data/<plugin_name>/` stores plugin data.
- `logs/` stores runtime logs.

Configuration, code, and data are kept separate, so you can handle each one on its own when you deploy, back up, or restore XiaoQing.

## 🔄 Runtime path

A message passes through these main components:

```text
OneBot event
  → Inbound Server or active WS client
  → XiaoQingApp
  → Dispatcher
  → Routing
    ├─ Router
    ├─ Session
    └─ Smalltalk Provider
  → plugin entry point
  → OneBot message segments
  → HTTP or WebSocket Action
```

See [message flow](08-message-flow.md) to find out where processing can stop. See [architecture](02-architecture.md) to learn what each component does.

## 💾 Project directories

```text
XiaoQing/
├── main.py  Entry point
├── pyproject.toml  Metadata and tools
├── requirements.txt  Dependencies
├── config/  Examples and local config
├── core/  Core runtime
├── plugins/  Plugin source
├── data/  Plugin data
├── logs/  Runtime logs
├── docs/  Manual
├── scripts/  Start, sync, UAT, upkeep
├── tests/  Tests
└── test_reports/  Local UAT reports
```

The Core code is organized into these groups:

| Module group | Responsibilities |
|---|---|
| `app.py`, `app_*` | Put the components together; handle startup and shutdown, configuration updates, network connections, and scheduled tasks; and decide which Core features each plugin can use |
| `dispatcher.py`, `router.py` | Decide what handles a message and find the matching command |
| `plugin_manager.py`, `plugin_*` | Find, load, and reload plugins; limit their concurrency and execution time; and watch for file changes |
| `session.py`, `scheduler.py` | Multi-turn sessions and scheduled tasks |
| `onebot.py`, `server.py` | `onebot.py` sends messages and manages the active WebSocket connection; `server.py` receives events pushed by OneBot |
| `context.py`, `interfaces.py`, `plugin_base.py` | Provide the interfaces and utility functions plugins can use |
| `config.py`, `ai.py`, `metrics.py` | Configuration, model routing, runtime metrics |

See [Core modules](04-core-modules.md) to find out what each module does.

## 🔐 Design boundaries

### Trusted plugins

Plugins share XiaoQing's process and system permissions, so check the code and its source before you install one. Core manages each plugin's code and interfaces separately, limits plugin execution, and handles reloads. This helps keep plugins from interfering with each other, but it can't stop a malicious plugin from reading data on your system.

### Bounded resources

Core limits network requests, plugin execution, synchronous tasks, queues, caches, and how long it waits during shutdown, so none of them can use resources without limit. Here's what happens in these cases:

| Situation | What you'll see |
| --- | --- |
| The plugin's waiting queue is full | A reply in Chinese that it's busy (“繁忙”), with a `request_id` you can use to find the request in the log |
| The plugin times out | A reply in Chinese that execution timed out (“执行超时”), with a `request_id` |
| The plugin is reloading or unloaded | A reply in Chinese with that status (“正在重载或已卸载”) and a `request_id` |
| The incoming event queue is full | Standard HTTP event reporting returns 503 with the error `Inbound event queue overloaded` |
| An active WebSocket message queue is full | The oldest message in that queue is dropped, and `ws.queue.full` is written to the log |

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

## 🧭 Next step

Next, follow [Getting started](01-getting-started.md) to install XiaoQing and get her first reply.
