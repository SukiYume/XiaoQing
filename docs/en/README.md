# XiaoQingBot documentation

[中文](../README.md) | English

If you're installing XiaoQing for the first time, start with [Getting started](01-getting-started.md). If she's already running and you want to know how to use a feature, check the [plugin manual](09-plugins.md). For plugin development or troubleshooting, use the tables below to find the right chapter.

---

## Topic index

| Document | What you'll find | Who it's for |
|---|---|---|
| [00 - Overview](00-overview.md) | What XiaoQing can do, her limits, and the main concepts and directories | All readers |
| [01 - Getting started](01-getting-started.md) | How to install, configure, connect OneBot, start XiaoQing, and get your first reply | New users and deployers |
| [02 - Architecture](02-architecture.md) | How the components work together, start, and stop, and how data moves between them | Framework maintainers |
| [03 - Plugin development](03-plugin-development.md) | Write your first command, then add sessions, scheduled tasks, and tests | Plugin developers |
| [04 - Core modules](04-core-modules.md) | What each module in `core/` does and how they work together | Framework maintainers |
| [05 - API reference](05-api-reference.md) | How to use `PluginContext`, message segments, sessions, and plugin entry points | Plugin developers |
| [06 - Configuration](06-configuration.md) | How to change settings and secrets, choose AI models, secure the network, and apply changes | Deployers and administrators |
| [07 - Advanced topics](07-advanced.md) | A closer look at permissions, background and scheduled tasks, calls between plugins, plugin web pages, performance, and deployment | Advanced developers |
| [08 - Message flow](08-message-flow.md) | Follow a message from the moment it arrives until the reply is sent | Troubleshooters and framework maintainers |
| [09 - Plugin manual](09-plugins.md) | What each of the 36 built-in plugins does, its common commands, and what to watch out for, plus the command index, the scheduled-task index, and backups | Users and administrators |
| [Pendo Scriptable widget](pendo-scriptable-widget.md) | How to sign in, install the script, and set up the widget on an iPhone | Pendo users |
| [Character design & Live2D (Chinese)](../character-design/README.md) | Standard and chibi [reference sheets](../character-design/reference/README.md), four Cubism 5.0 runtime packages, VTube Studio, OBS, web widget, and desktop pet | Art, streaming, and pet users |
| [Changelog (Chinese)](../../CHANGELOG.md) | Changes in each release and how to upgrade | Users and maintainers |

---

## Reading sequences

| Task | Reading order |
| --- | --- |
| Deploy a private instance | [Connect OneBot and check a reply](01-getting-started.md) → [Configure credentials and plugins](06-configuration.md) |
| Develop a channel | [Adapter contract](02-architecture.md#adding-a-channel) → [Channel configuration](06-configuration.md#qq-telegram-and-custom-channels) → [Message flow](08-message-flow.md) |
| Build a plugin | [Register a command](03-plugin-development.md) → [Use the plugin API](05-api-reference.md) → [Add background or scheduled work](07-advanced.md) |
| Diagnose a missing reply | [Trace the event](08-message-flow.md) → [Locate the responsible module](04-core-modules.md) → [Check the plugin conditions](09-plugins.md) |

---

## Core plugin documents

| Plugin | User instructions | Architecture |
|---|---|---|
| `xiaoqing_chat` | [README (Chinese)](../../plugins/xiaoqing_chat/README.md) | [ARCHITECTURE (Chinese)](../../plugins/xiaoqing_chat/ARCHITECTURE.md) |
| `xiaoqing_agent` | [README (Chinese)](../../plugins/xiaoqing_agent/README.md) | [ARCHITECTURE (Chinese)](../../plugins/xiaoqing_agent/ARCHITECTURE.md) |
| `xiaoqing_life` | [README (Chinese)](../../plugins/xiaoqing_life/README.md) | [ARCHITECTURE (Chinese)](../../plugins/xiaoqing_life/ARCHITECTURE.md) |
| `xiaoqing_memory` | [README (Chinese)](../../plugins/xiaoqing_memory/README.md) | [ARCHITECTURE (Chinese)](../../plugins/xiaoqing_memory/ARCHITECTURE.md), including [note types (Chinese)](../../plugins/xiaoqing_memory/ARCHITECTURE.md#笔记类型). |
| `xiaoqing_companion` | [README (Chinese)](../../plugins/xiaoqing_companion/README.md) | [Ledger design (Chinese)](../../plugins/xiaoqing_companion/README.md#账本) |
| `pendo` | [README (Chinese)](../../plugins/pendo/README.md) | [ARCHITECTURE (Chinese)](../../plugins/pendo/ARCHITECTURE.md) |

Each of the other plugins has its own `README.md` in its directory. You can also find them all through the [plugin manual](09-plugins.md).

---

## Document responsibilities

The root README covers installation. Each plugin's README lists all of its commands, settings, and data, and its architecture guide, if it has one, explains how the code works. The [plugin manual](09-plugins.md) covers only what each plugin does and its common commands. The Chinese and English editions of this manual have the same content. Plugin guides and the changelog are in Chinese.

---

## External references

- [OneBot protocol](https://onebot.dev/)
- [NapCatQQ](https://github.com/NapNeko/NapCatQQ)
- [APScheduler](https://apscheduler.readthedocs.io/)
- [FastAPI](https://fastapi.tiangolo.com/)
- [aiohttp](https://docs.aiohttp.org/)
- [Python asyncio](https://docs.python.org/3/library/asyncio.html)
