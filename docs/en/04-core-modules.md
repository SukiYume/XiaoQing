# 04 - Core modules

[中文](../04-core-modules.md) | English

Paths are relative to `core/`. For a Python import, replace slashes with dots and drop `.py`. For example, a plugin can use `from core.sdk.plugin_base import segments`.

| Module | Responsibility |
|---|---|
| `app/__init__.py` | Wires configuration, routing and plugin services |
| `app/lifecycle.py` | Starts listeners and schedules, then drains ingress before releasing plugins, workers and HTTP sessions |
| `app/plugin_context.py` | Issues capabilities for the manifest and current principal and coordinates scoped erasure and retries |
| `app/delivery.py` | Routes actions by channel, deduplicates events and settles part receipts |
| `app/scheduling.py` | Registers startup schedules, issues principals, delivers results and retries pending settlements |
| `app/web.py` | Listens for web requests, mounts plugin sites, and handles login sessions, CSRF and security headers |
| `channels/registry.py` | Starts and stops adapters and accepts canonical events: bounds total capacity, keeps conversation order, deduplicates, and replies through the originating channel |
| `runtime/identity.py` | Links accounts, migrates owner data and checks principals with `IdentityRegistry` and `AppIdentityService` |
| `runtime/web_login.py` | Issues and redeems one-time login codes; stores, checks and revokes browser sessions |
| `channels/__init__.py`, `channels/base.py` | Load registered adapter types on demand and define `ChannelAdapter`, `ChannelRuntime` and capabilities |
| `channels/onebot/adapter.py`, `channels/onebot/codec.py` | Map between OneBot v11 and the common event and action types |
| `channels/telegram/adapter.py` | Handle polling, webhooks, media and Bot API delivery |
| `channels/generic/adapter.py` | Handle authenticated JSON events and correlate HTTP/WS receipts |
| `channels/onebot/server.py` | Serves HTTP and WebSocket ingress, authenticates peers, reports overload and health, and broadcasts actions |
| `channels/onebot/transport.py` | Implements OneBot HTTP actions, the outbound WebSocket connection and response matching |
| `runtime/context.py` | Builds PluginContext, scopes settings and credentials, and binds caller identity to services |
| `runtime/plugin_manager.py` | Checks paths, dependencies and import origins, loads plugins, registers commands and services, and shuts them down |
| `runtime/plugin_execution.py` | Applies plugin concurrency, queue, deadline and shutdown policies |
| `runtime/models.py` | Defines typed manifests, commands, capabilities and schedule declarations |
| `runtime/dispatcher.py` | Routes events through admission, links, bot-name calls, sessions, commands and smalltalk |
| `runtime/scheduler.py` | Registers, runs and stops APScheduler jobs |
| `runtime/user_schedules.py` | Persists, lists and cancels schedules by owner |
| `app/config.py` | `ConfigManager` reads settings and credentials, validates registered channel schemas, publishes snapshots and persists plugin secret updates |
| `runtime/config.py` | Immutable snapshots, configuration tree validation and plugin execution policy |
| `sdk/address.py` | Encodes and decodes channel, account and conversation identifiers |
| `sdk/types.py` | Defines `CanonicalEvent`, `CanonicalAction`, `Sender` and `CanonicalSegment` |
| `sdk/execution.py` | Owns the worker pool, execution scopes and `offload_plugin_sync` |
| `sdk/capabilities.py` | Provides authorized service calls, channel actions, AI requests and secret management |
| `sdk/interfaces.py` | Defines principals, delivery targets and capability interfaces |
| `sdk/plugin_base.py` | Provides plugin helpers for message segments, actions, files, synchronous work and delivery |
| `sdk/message.py` | Parses segments, senders and text and constructs PluginRequest |
| `sdk/router.py` | Builds command catalogs, resolves aliases and subcommands and checks scope and permissions |
| `sdk/args.py` | Parses command arguments and options |
| `sdk/session.py` | Owns per-user sessions, serialized calls, cancellation and expiry |
| `sdk/delivery.py` | Resolves schedule targets, records receipts and persists per-target delivery progress |
| `sdk/ai.py` | Routes and bounds model calls and adapts their input |
| `sdk/web.py` | Gives plugin pages the logged-in person and serves the shared font and styles |
| `sdk/public_errors.py` | Translates internal exceptions into public errors and records sanitized diagnostics |
| `shared/config.py` | Validates listener URLs and bearer credentials, reads snapshots and splits secret paths |
| `shared/bounded_http.py` | Bounds response and decompression sizes and validates public targets, DNS results and redirects |
| `shared/image_validation.py` | Checks image format, pixel count and animation frame count |
| `shared/atomic_store.py` | Writes files atomically, locks by path, reads and writes JSON, and keeps bounded file caches |
| `shared/lifecycle.py` | Cleanup that must finish even when cancelled, background task tracking and keyed locks |
| `shared/log.py` | Configures structured logs, request correlation and runtime metrics |
| `shared/constants.py` | Defines runtime defaults, limits and time-zone helpers |
| `shared/exceptions.py` | Defines Core exceptions |
| `shared/process_tree.py` | Manages subprocess trees |
| `shared/windows_job.py` | Uses Windows Job Objects to contain and terminate process trees |
| `shared/text.py` | Checks control characters, bounds external text and verifies quoted passages |

## Troubleshooting

For a rejected command, trace `runtime/dispatcher.py` → `sdk/router.py` → `app/plugin_context.py`. For a scheduled message with a missing acknowledgment, trace the target and receipt through `app/scheduling.py`, `app/delivery.py` and `sdk/delivery.py`. An HTTP 503 from event admission is recorded in `channels/onebot/server.py`.

[Architecture](02-architecture.md) · [Plugin development](03-plugin-development.md) · [API reference](05-api-reference.md)
