# 04 - Core modules

[中文](../04-core-modules.md) | English

This chapter lists what every source file under `core/` does, so you can go from a symptom to the right file. To see how the parts work together, read [Architecture](02-architecture.md). To follow one message from start to finish, read [Message flow](08-message-flow.md).

Paths are relative to `core/`. To get the import path under `core`, replace slashes with dots and drop `.py`. For example, a plugin can use `from core.sdk.plugin_base import segments`. Apart from the files listed in the table, each package's `__init__.py` is only a package marker.

| Module | Responsibility |
|---|---|
| `__init__.py` | Provides `VERSION`: read from `pyproject.toml` in a source checkout, or from the distribution metadata once installed |
| `persona.md` | The persona card that ships with the package |
| `app/__init__.py` | `XiaoQingApp`: creates configuration, identity, plugin management, scheduling, sessions, the dispatcher, the channel manager and the web host, and connects them |
| `app/config.py` | `ConfigManager` reads and validates `config.json` and `secrets.json` (each channel is validated against its own registered model), publishes read-only snapshots and persists plugin secret updates |
| `app/lifecycle.py` | Starts the shared HTTP session, plugins, web host, scheduler and channels in order. Shutdown stops session cleanup and the web host first, then channels, the scheduler, plugins and the HTTP session. If a step fails, it records the failure and continues with the rest |
| `app/plugin_context.py` | Builds the plugin context for every callback, issues capabilities and service entries for the manifest and current principal, handles account linking and user schedules, and coordinates scope erasure and its retries |
| `app/delivery.py` | Turns dispatch results into canonical actions, sends them by channel, settles receipts part by part after splitting and notifies outgoing observers after a successful send |
| `app/scheduling.py` | Registers plugin and user schedules, issues the principal when a job is due, sends results by delivery mode, and persists and replays pending receipt settlements |
| `app/web.py` | Listens on the web ports, mounts each plugin's site and handles login sessions, CSRF and security headers |
| `channels/__init__.py`, `channels/base.py` | Load the built-in channel types (`onebot`, `telegram`, `generic`) by name and define `ChannelAdapter`, `ChannelRuntime`, `ChannelConfig`, `ChannelCapabilities` and the admission errors |
| `channels/registry.py` | `ChannelManager` starts adapters in configuration order and stops them in reverse, and accepts canonical events: it bounds total capacity, keeps one person's messages in each conversation in order, deduplicates, and replies through the originating channel |
| `channels/onebot/adapter.py` | One OneBot channel: assembles the inbound server, the active WebSocket and the HTTP sender, and sends through the active connection, then inbound connections, then HTTP |
| `channels/onebot/codec.py` | Maps between OneBot v11 payloads and canonical events and actions |
| `channels/onebot/server.py` | HTTP and WebSocket inbound endpoints: authentication, overload responses, broadcasting actions to connected clients, `/health` and `/metrics` |
| `channels/onebot/transport.py` | OneBot's HTTP sender and active WebSocket client: reconnects after a drop and matches action receipts by `echo` |
| `channels/onebot/stickers.json` | Name table for OneBot's built-in stickers |
| `channels/telegram/adapter.py` | Polling, webhook, message conversion, media and Bot API delivery |
| `channels/generic/adapter.py` | For external bridges: accepts authenticated JSON events, sends actions over WebSocket or `action_url` and correlates receipts by `echo` |
| `runtime/config.py` | `ConfigSnapshot`, `freeze_config_mapping` for frozen configuration, and the settings model for `plugin_execution` |
| `runtime/context.py` | `PluginContext`: a view with only this plugin's configuration and secrets, plus session, mute and secret read/write interfaces |
| `runtime/dispatcher.py` | `Dispatcher` routes events through admission, URLs, bot-name calls, active sessions, commands, the unknown-command hint and smalltalk, manages group mutes and provides `run_command_text` |
| `runtime/identity.py` | `IdentityRegistry` stores account links and migrates data in one transaction; `AppIdentityService` resolves primary accounts, holds the administrator list, and issues and checks principals |
| `runtime/models.py` | Validates `plugin.json`: command, schedule, service, web and capability declarations |
| `runtime/plugin_execution.py` | `PluginExecutionGate` bounds each plugin's concurrency, queue and total time limit, and handles shutdown |
| `runtime/plugin_manager.py` | `PluginManager` reads manifests, checks dependencies, imports entry modules and publishes commands and services; on shutdown it unloads plugins and closes the synchronous worker pool |
| `runtime/scheduler.py` | `SchedulerManager` registers cron and one-time jobs and waits for running jobs to finish at shutdown |
| `runtime/user_schedules.py` | The user schedule book: storage, limit checks, next run times, and catch-up runs for runs missed while stopped |
| `runtime/web_login.py` | Issues and redeems one-time login codes; stores, checks and revokes browser sessions |
| `sdk/address.py` | Encodes and decodes channel names, `channel_id:peer_id` accounts, primary-account resolution and conversation scopes |
| `sdk/ai.py` | Resolves model route configuration, runs bounded completion, audio transcription and embedding requests, and reads image evidence |
| `sdk/args.py` | Tokenizes command arguments and parses options and integers |
| `sdk/capabilities.py` | Capability objects and their permission checks: secret management (`SecretAdminService`), raw channel actions, service-call settlement, per-person summaries and `AIService` |
| `sdk/delivery.py` | `DeliveryReceipt`, `DeliverySegments` and `ScheduledDelivery`; schedule target resolution; persistence of per-target delivery progress |
| `sdk/execution.py` | The shared synchronous worker pool, callback scopes, execution exceptions and `offload_plugin_sync` |
| `sdk/interfaces.py` | `PluginPrincipal`, `DeliveryTarget`, `PluginCapabilities`, `PluginContextProtocol` and the account migration hook `OwnerMigration` |
| `sdk/message.py` | `PluginRequest`, message segment scanning, command prefix and bot-name parsing, and the queued-message record `InboundBacklog` |
| `sdk/persona.py` | Reads the persona card and extracts persona text, the daily routine plan with its drift, and the things she has on hand, by the sections tagged `〔聊天〕` (chat), `〔办事〕` (tasks), `〔心境〕` (moods), `〔作息〕` (routine) and `〔手头〕` (things on hand) |
| `sdk/plugin_base.py` | Helpers shared by plugins: building message segments and actions, `run_sync`, bounded concurrency, offering proactive material, reading config values, atomic file I/O and splitting long messages |
| `sdk/public_errors.py` | Translates internal exceptions into public error replies and records sanitized diagnostics |
| `sdk/router.py` | `CommandRouter` matches triggers and subcommand shortcuts; builds the read-only command catalog, resolves aliases and subcommands; `command_access` checks scope and permission |
| `sdk/session.py` | `SessionManager` stores sessions by channel, user and group, runs transactions on copies, serializes calls and handles cancellation and expiry |
| `sdk/types.py` | `CanonicalEvent`, `CanonicalAction`, `Sender` and `CanonicalSegment` |
| `sdk/web.py` | What plugin pages use: the logged-in person (`WebVisitor`), the CSRF check and shared response headers |
| `sdk/web_assets/` | The font `fusion-pixel.woff2`, the stylesheet `theme.css` and the font license shared by all web pages |
| `shared/atomic_store.py` | Atomic file writes, per-path locks, JSON reads and writes, and bounded file caches |
| `shared/bounded_http.py` | Bounds response and decompression sizes and validates public addresses, DNS results and redirects |
| `shared/config.py` | Validates listener URLs and bearer credentials, reads snapshots and splits secret paths |
| `shared/constants.py` | Runtime defaults, limits and time-zone helpers |
| `shared/exceptions.py` | `PluginLoadError` and `ConfigLoadError` |
| `shared/image_validation.py` | Checks image format, pixel count and animation frame count |
| `shared/lifecycle.py` | Cleanup that must finish even when cancelled, background task tracking and keyed locks |
| `shared/log.py` | Structured logs, request ID correlation, redaction and runtime metrics |
| `shared/process_tree.py` | Runs external commands, bounds their output and reclaims the whole process tree on timeout or cancellation; can also start a long-running command and hand its whole process tree to the caller |
| `shared/text.py` | Checks control characters, bounds external text, verifies quoted passages and hides credentials in records |
| `shared/windows_job.py` | Uses Windows Job Objects to contain and terminate process trees |

---

## Troubleshooting

For a rejected command, trace `runtime/dispatcher.py`, `sdk/router.py` and `app/plugin_context.py` to check routing and principal permissions. For a scheduled message with a missing acknowledgment, trace the target and receipt through `app/scheduling.py`, `app/delivery.py` and `sdk/delivery.py`. Inbound overload returns HTTP 503. For OneBot that happens in `channels/onebot/server.py`. Generic and the Telegram webhook do it in their own `adapter.py`.

[Architecture](02-architecture.md) · [Plugin development](03-plugin-development.md) · [API reference](05-api-reference.md)
