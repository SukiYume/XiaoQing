# 04 - Core modules

[中文](../04-core-modules.md) | English

The table lists the runtime modules in `core/`. The package initializer is `__init__.py`.

| Module | Responsibility |
|---|---|
| `app.py` | Wires configuration, routing and plugin services |
| `app_lifecycle.py` | Starts listeners and schedules, then drains ingress before releasing plugins, workers and HTTP sessions |
| `app_plugin_context.py` | Issues capabilities for the manifest and current principal and coordinates scoped erasure and retries |
| `capabilities.py` | Issues and verifies principals and authorizes delegated commands, local tools and OneBot actions |
| `context.py` | Builds PluginContext, scopes settings and credentials, and binds caller identity to services |
| `interfaces.py` | Defines principals, delivery targets and capability interfaces |
| `plugin_manager.py` | Checks paths, dependencies and import origins, loads plugins, registers commands and services, and shuts them down |
| `plugin_execution.py` | Bounds execution and admission and keeps synchronous capacity occupied until the worker exits |
| `plugin_base.py` | Provides plugin helpers for message segments, actions, files, synchronous work and delivery |
| `models.py` | Defines typed configuration, manifest and OneBot data structures |
| `message.py` | Parses segments, senders and text and constructs PluginRequest |
| `router.py` | Builds command catalogs, resolves aliases and subcommands and checks scope and permissions |
| `args.py` | Parses command arguments and options |
| `dispatcher.py` | Routes events through admission, links, bot-name calls, sessions, commands and smalltalk |
| `session.py` | Owns per-user sessions, serialized calls, cancellation and expiry |
| `app_delivery.py` | Coordinates OneBot ingress, outbound actions, deduplication and receipts |
| `server.py` | Serves HTTP and WebSocket ingress, authenticates peers, orders events and reports overload and health |
| `onebot.py` | Implements OneBot HTTP actions, the outbound WebSocket connection and response matching |
| `app_scheduling.py` | Registers startup schedules, issues principals, delivers results and retries pending settlements |
| `scheduler.py` | Runs APScheduler jobs |
| `delivery.py` | Represents delivery outcomes and receipts and persists per-target fan-out progress |
| `user_schedules.py` | Persists, lists and cancels schedules by owner |
| `config.py` | Reads settings and credentials, builds snapshots and persists plugin secret updates |
| `ai.py` | Routes and bounds model calls and adapts their input |
| `bounded_http.py` | Bounds response and decompression sizes and validates public targets, DNS results and redirects |
| `image_validation.py` | Checks image format, pixel count and animation frame count |
| `atomic_store.py` | Provides atomic updates, backups and locks for persisted files |
| `lifecycle.py` | Provides asynchronous resource initialization and cleanup utilities |
| `log.py` | Configures structured logs, request correlation and runtime metrics |
| `constants.py` | Defines runtime defaults, limits and time-zone helpers |
| `public_errors.py` | Translates internal exceptions into public errors and records sanitized diagnostics |
| `exceptions.py` | Defines Core exceptions |
| `process_tree.py` | Manages subprocess trees |
| `windows_job.py` | Uses Windows Job Objects to contain and terminate process trees |

## Troubleshooting

For a rejected command, trace `dispatcher.py` → `router.py` → `app_plugin_context.py`. For a scheduled message with a missing acknowledgment, trace the target and receipt through `app_scheduling.py`, `app_delivery.py` and `delivery.py`. An HTTP 503 from event admission is recorded in `server.py`.

[Architecture](02-architecture.md) · [Plugin development](03-plugin-development.md) · [API reference](05-api-reference.md)
