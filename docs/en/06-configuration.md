# 06 - Configuration

[中文](../06-configuration.md) | English

This page covers the two files Core reads. The public file, `config/config.json`, holds service addresses, channels, command prefixes, and model choices. The secrets file, `config/secrets.json`, holds channel tokens, API keys, administrator accounts, and plugin credentials. Every Core field, channel setting, account link, and deployment setting is described here. The fields that belong to one plugin are described in that plugin's README, which the [plugin settings index](#plugin-settings-index) links to.

> [!TIP]
> If this is your first deployment, follow [getting started](01-getting-started.md) first. If XiaoQing is already running, read [how changes take effect](#how-changes-take-effect) before you touch either file.

---

## Configuration files

| File | What goes in it | How to manage it |
|---|---|---|
| `config/config.json` | Public runtime settings, channels, AI models and routes, and plugin configuration | Copy it from `.example`, then edit it for your deployment |
| `config/secrets.json` | Tokens, administrator identities, AI keys, and plugin credentials | Keep it only on the deployment host and restrict who can read it |
| `config/config.json.example` | The current structure of the public configuration | Maintained with each source version |
| `config/secrets.json.example` | The current structure of the secrets file | Maintained with each source version |

Copy each example file, then fill in your own settings:

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

On Linux and macOS, also run `chmod 600 config/secrets.json` so that only the file's owner can read and write it. If the group or other users can read the file, Core logs a `config.secrets_permissions.too_open` warning. Windows uses ACLs (access control lists), which Core does not check, so check who can read the file yourself.

Core combines both files into one read-only set of settings, called a configuration snapshot. Each snapshot has a version number, its `revision`, which goes up each time a secret is written, for example by `/set_secret`. Plugins read their own part of the settings through their context, the runtime interface that Core gives them.

Both files are organized the same way. In `config.json`, top-level `ai` holds the model services, model aliases, and the model routes for each task, `plugins` holds each plugin's public settings, and `channels` holds each channel's connection settings. In `secrets.json`, `channels`, `ai` and `plugins` hold the matching credentials.

Keys that start with `_example_` in the example files (`_example_channels` and `_example_identity_links`) are templates you can copy. Core does not read them.

### How changes take effect

Core reads both configuration files and plugin manifests at startup. Restart the process after editing files. Administrators can change an existing secret in a private chat with `/set_secret`. Subsequent settings reads see the new value. Connections use the transport tokens and listener addresses loaded at startup. For the full comparison, see the [activation matrix](#activation-matrix).

Unless a section says otherwise, the fields in the tables below are read at startup, so restart the process after you change them.

### No valid configuration at startup

If XiaoQing exits right after it starts, look here first. The process reads `config/config.json` for the first time at startup. In any of these cases, it does not start. It logs the cause and exits with code 1:

- The file is missing, unreadable, or not valid JSON.
- The content fails validation.
- File logging is on, but `logs/` cannot be created under the runtime directory.

At this point, Core has not yet switched to the log outputs you configured. The diagnostics go only to the console (standard output), not to `logs/xiaoqing.log`:

| Event | Meaning |
|---|---|
| `config.source.missing source=config` | The file does not exist, logged at WARNING |
| `config.source.invalid source=config status=… error=…` | When `status` is `invalid`, the content is invalid: it is not valid JSON or fails validation. When `status` is `unavailable`, the file cannot be read. A JSON syntax error includes its `line` and `column`, an unreadable file includes `errno`, and a validation failure includes the number of invalid fields in `field_errors` |
| `config.field.invalid source=config field=<field path> error_type=<error type>` | One line for each field that fails validation, up to 20. `error_type` is the error type from pydantic, the validation library, such as `string_type` or `greater_than_equal` |
| `config.loaded config_status=… secrets_status=…` | Logged once both files have been read. Each status is `valid`, `missing`, `invalid`, or `unavailable` |
| `process.failed error=… error.at=…` | The last line, logged by the process entry at CRITICAL with the exception type and location. The next line is the exception type name |

For example, if you set `bot_name` to a number and `channels.qq.ws_queue_size` to `0`, you see these lines:

```text
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.source.invalid source=config status=invalid error=ConfigLoadError error.at=core/app/config.py:214 field_errors=2
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.field.invalid source=config field=bot_name error_type=string_type
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.field.invalid source=config field=channels.qq.ws_queue_size error_type=greater_than_equal
2026-11-17 09:30:12 [INFO] [-] core.app.config: config.loaded config_status=invalid secrets_status=valid
2026-11-17 09:30:12 [CRITICAL] [-] __main__: process.failed error=ConfigLoadError error.at=core/app/__init__.py:72
ConfigLoadError
```

The logs never show configuration values, addresses, or exception messages.

Problems with `secrets.json` use the same events, with `source=secrets`. Core does not use credentials from an invalid file. See [what happens when a read fails](#read-failures). Whether the process can start depends on Inbound:

- If Inbound is enabled with at least one listener address, as in the example configuration, but the secrets file is missing or invalid, or has no nonempty `inbound_token`, the listener cannot start. The process logs `process.failed` and exits with code 1.
- If there is no Inbound listener to start, the process can start, but it has no administrators and no usable credentials.

With the Windows production startup chain, diagnostics from before the configuration is read are in `logs/bot-monitor.log`. After the Bot exits, the monitor waits before starting it again, so the same lines appear again and again until you fix the configuration. For the wait times, see [Windows production startup](#windows-production-startup). The monitor also reads `config.json` when it starts. If the file is missing or is not valid JSON, the monitor exits with an error and does not start the Bot.

---

## Core settings

The fields in this section go at the top level of `config.json`, and channel fields go under `channels.<channel_id>`. `web`, `logging`, `user_schedules`, `plugin_execution`, and every channel entry reject unknown fields. An extra field, a wrong type, or a value out of range fails validation, startup fails, and the error line includes the field path. Other top-level keys, including `ai`, `plugins`, `require_bot_name_in_group`, and `mkl_threading_layer`, are not checked at startup. They are read where they are used.

### Bot and commands

These settings control the bot name, persona card, command prefixes, group triggers, and time zone.

| Field | Type | Default | Description |
|---|---|---|---|
| `bot_name` | string | `"小青"` | The Bot's only name at runtime. Leading and trailing spaces are removed, and an empty value uses the default. Core uses it when someone calls her, to decide whether a group message is for her, and in the chat persona, history role labels, and the default OneBot online notification |
| `persona_file` | string | `""` | Persona card shared by Chat, Agent and Life. An empty value selects `core/persona.md`. Relative paths start in the deployment configuration directory. Absolute paths are also supported. Chat can select its own card with `personality.persona_file` |
| `command_prefixes` | non-empty string[] | `["/"]` | The list of command prefixes. An empty list, or a list with an empty or whitespace-only item, fails validation |
| `require_bot_name_in_group` | boolean | `true` | Whether ordinary text in a group must mention the Bot's name. When this is `true`, private chats, messages with a command prefix, messages that mention her name or @mention her, and active sessions still work. Other ordinary messages only go to the smalltalk plugin for observation. When this is `false`, every group message is treated as addressed to her |
| `timezone` | IANA timezone | `"Asia/Shanghai"` | The timezone used by Scheduler, which runs scheduled tasks, by `context.now()`, and for dates in plugin features. A name that is not a valid timezone fails validation |

You can set more than one prefix in `command_prefixes`. In a manifest (the plugin's `plugin.json`), `triggers` contains only command words, without prefixes. Core removes the prefix when it parses a message, then Router matches the command word.

### QQ, Telegram and custom channels

`channels` is an object whose keys identify channel instances. Use 1–32 lowercase ASCII letters, digits, underscores or hyphens, starting with a letter or digit. The `type` of each entry selects the protocol: `onebot` (QQ), `telegram`, or `generic`. Two Telegram bots use different IDs and credentials. `channels` needs at least one channel. All cross-channel settings use the `<channel_id>:<peer_id>` address format described in [address format](#address-format).

Each channel has an entry with the same key under `channels.<channel_id>` in `secrets.json`, which holds its credentials. The sample enables `qq`. To add another channel, copy its entry from `_example_channels` into `channels` and remove channels you do not use. Give each listener its own port. This example uses QQ and Telegram:

```json
{
  "channels": {
    "qq": {
      "type": "onebot",
      "enable_ws_client": false,
      "enable_inbound_server": true,
      "onebot_http_base": "http://127.0.0.1:11001",
      "inbound_http_base": "http://127.0.0.1:12000",
      "default_group_ids": ["123456789"]
    },
    "telegram": {
      "type": "telegram",
      "mode": "polling",
      "poll_timeout_seconds": 30,
      "default_group_ids": ["-1001234567890"]
    }
  }
}
```

Set the credentials in `secrets.json`:

```json
{
  "channels": {
    "qq": {
      "onebot_token": "",
      "inbound_token": "replace-with-private-qq-token"
    },
    "telegram": {
      "bot_token": "replace-with-botfather-token"
    }
  }
}
```

All three channel types share these fields. Put them in the channel entry:

| Field | Type | Default | Description |
|---|---|---|---|
| `type` | `"onebot"`, `"telegram"` or `"generic"` | Required | The channel protocol |
| `default_group_ids` | (integer or string)[] | Empty | Target groups for `broadcast` / `targeted` schedules that do not set `group_ids`. Each item is a native group ID. OneBot requires positive integers. Other channels accept any nonempty string or integer of at most 105 UTF-8 bytes with no control characters |

All channels share Core's admission queue, which two top-level fields control:

| Field | Type | Default and range | Description |
|---|---|---|---|
| `inbound_workers` | integer | `8`, `1..128` | How many inbound events are processed at once |
| `inbound_queue_size` | integer | `200`, `1..10000` | How many more events can wait when all workers are busy |

All channels together accept at most `inbound_workers + inbound_queue_size` events, including events being processed and those waiting. That is 208 with the default values. Within one channel, events from the same private user run one by one in the order they were accepted. So do events from the same user in the same group. Other sessions share workers and run in parallel. Once the limit is reached, new events are not processed. Each channel's section describes what the sender sees.

Use native group IDs in `default_group_ids`. A schedule's `group_ids` can mix addresses such as `qq:123456789` and `telegram:-1001234567890`.

### OneBot communication

The fields below belong to one OneBot entry such as `channels.qq`. Set its tokens under the same ID in `secrets.json`.

Core reads transport settings, addresses and authentication tokens at startup. Update XiaoQing and OneBot together during a maintenance window when rotating a token.

XiaoQing can receive messages in two ways. For the smallest working configuration for each one, see [configure OneBot](01-getting-started.md#3-configure-onebot):

- **Active WebSocket:** XiaoQing connects to OneBot. Use `enable_ws_client` and `onebot_ws_uri`.
- **Inbound:** OneBot sends messages to XiaoQing over HTTP or WebSocket. Use `enable_inbound_server` and the two listener addresses.

| Field | Type | Default and range | Description |
|---|---|---|---|
| `enable_ws_client` | boolean | Treated as `true` if omitted | Whether to turn on the active OneBot WebSocket Client. It also needs `onebot_ws_uri` before it can connect. Setting `true` without `onebot_ws_uri` fails validation |
| `onebot_ws_uri` | absolute URL | None | The active WebSocket address, with `ws` or `wss`, for example `ws://127.0.0.1:11000/ws` |
| `onebot_http_base` | absolute URL | None | The address for sending OneBot HTTP actions, with `http` or `https`, for example `http://127.0.0.1:11001` |
| `ws_queue_size` | integer | `200`, `1..10000` | The most events one conversation can have waiting on the active WebSocket |
| `enable_inbound_server` | boolean | Treated as `true` if omitted | Whether to turn on the HTTP/WS Inbound Server. It listens only if you set at least one of `inbound_http_base` and `inbound_ws_uri` |
| `inbound_http_base` | plaintext listener URL | None | The base address for the HTTP listener, for example `http://127.0.0.1:12000`. It must be `http://`, include a port, and use the root path. It serves `POST /event`, `GET /health`, and `GET /metrics` |
| `inbound_ws_uri` | plaintext listener URL | None | The WebSocket listener address, for example `ws://127.0.0.1:12000/ws`. It must be `ws://` and include a port. If you give no path, it uses `/ws` |
| `inbound_ws_max_workers` | integer | `8`, `1..128` | How many writes to Inbound WebSocket connections can run at once |
| `inbound_ws_broadcast_timeout_seconds` | number | `5.0`, `0 < value <= 300` | The most time one write of a message to one Inbound WebSocket connection can take, in seconds |
| `inbound_trusted_tls_proxy` | boolean | `false` | Confirms that a plaintext listener on a non-loopback address is inside a controlled proxy network. See the next section before turning it on |
| `connect_notification` | string | `"🟢 <bot_name>已上线~"` | The online notification sent to `default_group_ids` each time the active WebSocket connects. An empty string turns it off |
| `connect_notification_min_interval_seconds` | number | `300`, `>= 0` | The shortest time between two online notifications, which limits the rate when the connection drops and reconnects repeatedly |
| `napcat_account` | string | `""` | The account the Windows production startup chain passes to NapCat. See [Windows production startup](#windows-production-startup) |

Listener URLs do not accept `https://` or `wss://`, and may not contain a user name, query string, or fragment. If `inbound_http_base` and `inbound_ws_uri` have the same host and port, they share one listener. Otherwise each gets its own.

Use these rules to set up authentication and replies:

- If HTTP or WebSocket Inbound is on, `channels.qq.inbound_token` in `secrets.json` must be a nonempty string. HTTP and WebSocket share this token, the admission queue, and session ordering.
- An HTTP reporter authenticates with the request header `Authorization: Bearer <inbound_token>`, and so do `/health` and `/metrics`. A failed check returns 401. The body must be JSON or the request returns 415, and a malformed event returns 400.
- For a standard HTTP report, XiaoQing sends replies through the action API at `onebot_http_base`. The report returns `{}` only after every reply is confirmed as delivered. If even one reply is not confirmed, the report returns HTTP 500. This means that HTTP reporting also needs a working reply channel and its `onebot_token`.
- A development acceptance client can add `X-XiaoQing-Response-Mode: actions` to get the action list directly. The client is then responsible for running those actions.
- Replies to events received on an Inbound WebSocket go back on the same connection. Messages that plugins send on their own try the active WebSocket first, then all Inbound WebSocket connections, then HTTP actions. Core moves to the next one only when the previous one clearly did not deliver.
- OneBot's `secret` / `X-Signature` uses an HMAC signature. The inbound interface checks only the Bearer token. If you set up only HMAC, the request returns 401.
- Active WebSocket and HTTP actions use `channels.qq.onebot_token` in `secrets.json` for Bearer authentication. If both sides have agreed to use an anonymous connection, set it to an empty string in valid secrets. Leaving this field out also uses an anonymous connection. A value that is not a string stops the channel from starting. If the secrets file is missing or cannot be read, Core does not fall back to an anonymous connection and starts no connections.

When the admission limit is reached, the two OneBot connection types behave differently:

- **Inbound** cannot accept new events. HTTP returns 503, and WebSocket sends a message. Both contain `{"error": "Inbound event queue overloaded"}`.
- **Active WebSocket** limits waiting events per channel, group and sender. When one conversation reaches `ws_queue_size`, it drops the oldest waiting event for that conversation and logs `inbound.queue.full`. When the capacity shared by all channels (`inbound_workers` plus `inbound_queue_size`) is full, it drops the newly arrived event and logs `ws.event.dropped`. Running work continues.

### Inbound network boundary

The default listener addresses use loopback, so only programs on the same machine can connect. If OneBot and XiaoQing are on the same host, keep the defaults. If you need access from the public internet, use this path:

```mermaid
flowchart LR
    A["Public HTTPS/WSS"] --> B["Nginx / Caddy\nTLS & access control"]
    B --> C["loopback HTTP/WS"]
    C --> D["XiaoQing Inbound"]
```

Set it up in this order:

1. Set `inbound_http_base` to an `http://` address and `inbound_ws_uri` to a `ws://` address. Keep both on loopback. XiaoQing accepts only plaintext HTTP/WS.
2. Use Nginx, Caddy, or another network layer to handle TLS, then forward HTTPS/WSS traffic to the addresses from step 1. External clients connect only to the proxy's HTTPS/WSS address.
3. Restrict which sources can connect, both in the proxy and in the host firewall. If the proxy is on the same host, you are done.
4. If the proxy must connect from another container or host, for example across a controlled container network, bind the listener to an address on that controlled network. Set `inbound_trusted_tls_proxy: true`, then configure the host firewall to allow only the proxy. A Telegram webhook and a Generic listener use `trusted_tls_proxy` with the same rules. Writing `trusted_tls_proxy` in a OneBot channel fails config validation.

If a listener address is not loopback and the matching option is off, validation fails.

> [!WARNING]
> `inbound_trusted_tls_proxy` and `trusted_tls_proxy` only let XiaoQing use a plaintext listener on an address that is not loopback. They do not encrypt traffic or check the proxy. Before you turn either on, make sure that the proxy provides TLS and that the firewall allows only the proxy. Otherwise, messages and tokens travel in plaintext.

### Telegram

The Telegram channel uses the Bot API. Its fields go in a channel entry whose `type` is `telegram`, such as `channels.telegram`:

| Field | Type | Default and range | Description |
|---|---|---|---|
| `mode` | `"polling"` or `"webhook"` | `"polling"` | How messages arrive. Polling uses outbound HTTPS. In webhook mode, Telegram pushes messages to your listener |
| `poll_timeout_seconds` | integer | `30`, `1..300` | How long each long poll can wait, in seconds |
| `api_base` | absolute URL | `https://api.telegram.org` | The Bot API server. It cannot contain a query string. `http://` is allowed only for a loopback address |
| `proxy` | absolute URL | None | An HTTP or HTTPS proxy for Bot API requests |
| `webhook_listen` | plaintext listener URL | None | Required in webhook mode, for example `http://127.0.0.1:12004`. The rules are the same as for `inbound_http_base`. It serves `POST /event` |
| `trusted_tls_proxy` | boolean | `false` | Confirms that a `webhook_listen` on a non-loopback address is inside a controlled proxy network. See [Inbound network boundary](#inbound-network-boundary) before turning it on |

In `secrets.json`, `channels.telegram` needs `bot_token`, which may contain only letters, digits, underscores, colons, and hyphens. Webhook mode also needs a nonempty `webhook_secret_token`. If a required secret is missing or malformed, the application does not start.

Create a bot with BotFather and get its token. After startup, send `/help` to the bot in a private chat. The bot handles only messages from people in private chats, groups, and supergroups. In groups, use `/help@your_bot_username`, and commands that name another bot are ignored. A user who has chatted with the bot privately can receive private messages from it.

If Telegram is unreachable at startup, the other channels still run, and XiaoQing retries in the background once a second. If the token is rejected at startup (the Bot API returns 401 or 404), the application does not start. If it is rejected during background retries, only this channel is disabled and an error is logged. When the queue is full, polling waits a second and resumes from the same update, and a webhook returns HTTP 503.

When you switch back to polling, call Telegram's `deleteWebhook` first. For webhook delivery, publish the listener's `/event` endpoint through an HTTPS reverse proxy, then register that URL with `setWebhook` and set its `secret_token` to the value of `webhook_secret_token`. A request whose `X-Telegram-Bot-Api-Secret-Token` header does not match returns 401. See the [Telegram Bot API](https://core.telegram.org/bots/api).

### Generic HTTP and WebSocket

The Generic channel connects your own bridge program. Its fields go in a channel entry whose `type` is `generic`, such as `channels.bridge`:

| Field | Type | Default and range | Description |
|---|---|---|---|
| `listen` | plaintext listener URL | Required | The listener address, such as `http://127.0.0.1:12003` in the sample. The rules are the same as for `inbound_http_base` |
| `trusted_tls_proxy` | boolean | `false` | Confirms that a `listen` address that is not loopback is inside a controlled proxy network. See [Inbound network boundary](#inbound-network-boundary) before turning it on |
| `action_url` | absolute URL | None | For HTTP-only delivery, XiaoQing `POST`s outgoing actions here. `http://` is allowed only for a loopback address |
| `ack_timeout_seconds` | number | `10`, `0 < value <= 300` | How long to wait for the bridge's receipt. A late receipt leaves the result unknown |

In `secrets.json`, `channels.bridge` needs `inbound_token`. If you set `action_url`, it also needs a separate `outbound_token`. If either is missing, the application does not start. To begin, copy `_example_channels.bridge` to `channels.bridge` in both files and replace `inbound_token` with a private token.

A WebSocket bridge connects to `/ws`, and an HTTP client submits events to `POST /event`. Both authenticate with `Bearer <inbound_token>`. When no WebSocket is connected, a channel with `action_url` uses it for outgoing actions. For the event and receipt formats, the responses to a failed check or a full queue, and when a result counts as unknown, see [The Generic bridge protocol](02-architecture.md#the-generic-bridge-protocol).

### Address format

Accounts use `channel_id:peer_id`. For example, `qq:123` and `telegram:123` are separate accounts. A `peer_id` cannot be empty, is at most 105 UTF-8 bytes, and has no control characters. `/link` assigns accounts a shared primary identity. Private memory, tasks and privileges follow that identity. Replies follow the originating channel. Native IDs preserve their text. Message IDs and external service accounts keep their own meanings.

Accounts in configuration all use this format. The top-level `admin_user_ids` in `secrets.json` takes full accounts, such as `["qq:123456789", "telegram:987654321"]`. Inside `channels.<channel_id>.admin_user_ids` in the channel's secrets, specify native user IDs.

`core.sdk.address.format_scope` builds the conversation scope key. A private scope starts with `u` and a group scope starts with `g`. The remaining fields contain the length of the channel name, the name itself and the native ID encoded as lowercase Base32 from UTF-8 bytes without padding. For example, `u-2-qq-gezdg` is the private chat with ID `123` on the `qq` channel. Run the following command in the repository to get a scope key. On supported channels, `/channel groups` lists group scope keys.

```bash
python -c "from core.sdk.address import format_scope; print(format_scope('qq', 'private', '123'))"
```

### Link accounts

1. Send `/link` privately from the primary account. The account that issues the code is the primary account. The code works once within ten minutes.
2. Send `/link <code>` privately from the secondary account. If it already has data, Core lists the number of records per plugin. Review them, then confirm with `/link <code> --merge`.
3. `/link status` shows the current, primary and linked accounts.
4. To send scheduled tasks, reminders and proactive messages to another account, send `/link primary` privately from that secondary account. It becomes the primary account. You can also name it from the primary account, for example `/link primary telegram:987654321`.
5. `/unlink` on the secondary account restores its own identity. The primary account detaches one secondary account with `/unlink <account>`, for example `/unlink telegram:987654321`. Merged data and schedules stay with the primary account.

> [!WARNING]
> Linking shares **all primary privileges** at once, including administrator commands, SSH, Shell and Agent approvals. If a secondary account is lost or no longer trusted, run `/unlink <account>` on the primary account right away.

If any linked account is listed in `admin_user_ids`, every linked account has administrator rights, whichever one is primary. After unlinking, only the listed account keeps them. Linking is refused when an administrator redeems a code issued by an ordinary account, so that the rights are not handed to someone else. Add that account to `admin_user_ids` first, or issue the code from the administrator account.

**Merge rules**

- When both accounts have the same setting, the primary one stays. Smalltalk answers are deduplicated within capacity, and linking fails if the merged answers exceed the limit. Video history keeps the latest job per chat and initiator, and Chat usage for the day is added up.
- The Codex session used by the Agent moves to the primary account. If the primary account already has one, the secondary history goes into the primary account's archive.
- Two pets in the same group, a color name with two different values, or Agent workspace files with the same name roll back the whole link. Both sides keep their data and the code stays valid.
- Pending erasure, unsettled deliveries, running Agent, Codex or video work, or a plugin whose data cannot be checked block linking. Resolve them, then use the same code.
- Web login codes and sessions issued to the secondary account before linking are revoked. After linking, get a new login code with `/pendo web token` from either account.

**Switching the primary account**

- All data and scheduled tasks of the old primary account move to the new one, and the other secondary accounts are linked to it. The move follows the merge rules and is rolled back as a whole if it fails.
- Existing web logins, Pendo widget tokens and calendar subscriptions keep working and show the same data. Unused link codes from the old primary account are revoked.
- Wait until running deliveries and Agent, Codex or video tasks finish before you switch.

**After linking**

- Both accounts share private memory, activity, ledger, Agent and Pendo data. `/xc reset` in either private chat clears the shared private scope.
- Immediate replies and requested video follow-ups return to the requesting account. Follow-ups recheck the link before and after drafting and at confirmation, and stop once the link is gone.
- All personal scheduled messages go to the primary account, including Agent results, Pendo reminders, digests and proactive private messages. A reminder created on Telegram arrives on QQ when QQ is primary. If the primary channel is offline, each job follows its own delivery failure policy.
- Group jobs keep their configured channel and group.
- `/pendo web token` sends the login code to the requesting private chat.

Deployers can also set the top-level `identity_links`, which defaults to an empty object. Each key is a secondary account and each value is its primary account, both written as `channel_id:peer_id`, for example `{"telegram:987654321": "qq:123456"}`. A duplicate, a self-link, or a chain (a primary account that is itself someone's secondary account) fails validation. If a mapping conflicts with an existing `/link` binding, startup fails. Such a link can only be removed, or its primary account changed, by editing the configuration and restarting. A static link blocks startup when the secondary account already has personal data or schedules. Remove the mapping and merge with a link code instead. A plugin that has stored data but is not loaded cannot be checked, so startup only logs a warning for it.

Linking coordinates the identity, Pendo and QingPet databases through SQLite rollback journals. After an interruption, startup uses `data/identity.recovery` to restore the files or keep the committed change. Restrict access to the data directory.

### Runtime and data

| Field | Type | Default and range | Description |
|---|---|---|---|
| `max_concurrency` | integer | `5`, `1..1024` | The most messages Dispatcher can process at once across XiaoQing |
| `data_root` | path string | `"data"` | The root directory for plugin runtime data. An empty string or one containing a NUL character fails validation |
| `enable_plugin_schedules` | boolean | `true` | Enable scheduled jobs declared by plugins |
| `session_timeout` | number | `300`, `0.001..604800` | How many idle seconds before a session, a conversation that spans several messages, times out by default. |

`data_root` can be relative or absolute. A relative path starts from the runtime directory, which you can set with `--root`. Otherwise, it is the source directory when you run from source, or the current directory with a wheel. If you leave this field out, data goes in `data/` under the runtime directory. Keep the data directory outside the `plugins/` source directory, or startup fails. Each plugin uses `data_root/<plugin_name>/`.

> [!WARNING]
> Before you use `--root` for an isolated test, check `data_root` in the test configuration. An absolute path does not follow `--root`. If it points to live data, the test will change that data. We recommend setting it to the absolute path of an isolated directory and checking it before you start.

The process loads plugin code and manifests at startup.

### User scheduled tasks

When someone asks XiaoQing in a private chat or a group to do something later, the task is saved in `data_root/user_schedules.json`. See [User scheduled tasks](03-plugin-development.md#user-scheduled-tasks). Change `user_schedules` to adjust how many tasks each person can have or how often tasks can run. Anything you leave out uses its default. If you add other fields, use the wrong type, or go out of range, validation fails.

| Field | Type | Default and range | Description |
|---|---|---|---|
| `user_schedules.max_per_user` | integer | `10`, `1..100` | The most tasks one person can have at once. Tasks from their private chat and from every group count together, and so do runs that a task schedules for itself |
| `user_schedules.min_interval_minutes` | number | `10`, `1..10080` | How many minutes ahead a one-time task must be. Repeating tasks also need at least this long between two runs |
| `user_schedules.max_runs_per_day` | integer | `100`, `1..10000` | The most runs per day for everyone combined, based on the configured timezone. Once the limit is reached, a repeating task skips that run. A one-time task waits for the next time tasks are put back on the schedule |
| `user_schedules.catch_up_hours` | number | `12`, `0..168` | If XiaoQing was down when a run was due, it catches up the run when it recovers within this many hours. Older runs are not caught up. Tasks are put back on the schedule at startup |

If `enable_plugin_schedules` is `false` at startup, user tasks are not put into the scheduler either. The saved tasks do not change.

### Web service

Core serves the web pages of Pendo, the "小青" (XiaoQing) page, and the XiaoQing observatory. A plugin declares its site in the `web` section of `plugin.json`. A site with a `path` needs a login, and all such sites share one port and one login. A site with `public` is public and uses the port set in `plugins.<plugin_name>.web_port`. The example config numbers these ports after `web.port`, so a reverse proxy or tunnel can forward them one by one.

```json
{
  "web": {"enabled": true, "host": "127.0.0.1", "port": 12001, "secure_cookie": false}
}
```

| Path | Default and range | Description |
|---|---|---|
| `web.enabled` | `true` | Whether to serve web pages, including the observatory |
| `web.host` | `"127.0.0.1"` | Listener host for every page. It cannot be empty |
| `web.port` | `12001`, `1..65535` | Port for pages that need a login. Pendo is at `/` and the XiaoQing page is at `/xiaoqing/` |
| `web.secure_cookie` | `false` | Whether to add Secure to the login cookie. This tells browsers to send it only over a secure connection. Set it to `true` when you deploy with HTTPS |

If a port is in use, only the pages on it are unavailable and chat keeps working. The reason is logged as `web.start_failed`. A site that cannot be built logs `web.site_failed`, and two sites that declare the same path log `web.path_taken`. XiaoQing keeps running in each case. A public site without `web_port`, or with `0`, does not start, and the log records `web.port_missing`; any other value outside `1..65535` or not an integer logs `web.start_failed`. For the observatory's port, see [XiaoQing Life settings (Chinese)](../../plugins/xiaoqing_life/README.md#配置字段).

> [!WARNING]
> If `web.host` is not a loopback address, `web.secure_cookie` must be `true`. Otherwise the configuration is rejected and XiaoQing does not start. For access over a local network or the public internet, use a TLS reverse proxy. `secure_cookie` does not encrypt the connection.

A reverse proxy can serve the sites under subpaths, such as `/pendo/` for `12001` and `/life/` for `12002`. Remove the prefix and forward everything under it. Browsers treat all pages on one domain as the same site, so a script loaded by the observatory can also read data from a logged-in Pendo. Set `plugins.xiaoqing_life.live2d_widget_url` only to a script you trust. To separate them completely, give the observatory its own subdomain.

A login code is valid for 7 days and can be used only once. The browser session also lasts 7 days and works on every page. Only digests of codes and sessions are stored, in `data_root/identity.sqlite3`.

### Windows production startup

On Windows, `scripts/run-bot.vbs` starts the monitor, `scripts/run-bot-monitor.ps1`. The monitor checks the Bot and NapCat every 10 seconds and starts whichever is not running. After the Bot exits, the monitor waits before starting it again. It waits 10 seconds the first time, then doubles the wait each time the Bot keeps exiting, up to 300 seconds. After the Bot runs steadily for 300 seconds, the wait starts again from 10 seconds. A mutex, a lock shared by processes from the same repository and named after the repository path, makes sure only one monitor runs per deployment. The Bot's standard output and standard error go to `logs/bot-monitor.log` and `logs/bot-monitor-error.log`, and NapCat's go to `logs/napcat-monitor.log` and `logs/napcat-monitor-error.log`. Each file is limited to 10 MB, and 5 older files are kept.

Change these settings to use another NapCat account or choose the threading layer for MKL, a math library, in the Bot subprocess. The new values take effect the next time you start the monitor chain.

| Field | Type | Default | What it does |
|---|---|---|---|
| `channels.<channel_id>.napcat_account` | string | `""` | When it is not empty, it is passed to NapCat as a positional argument. Only one OneBot channel can set it. If more than one does, the monitor exits with an error |
| `mkl_threading_layer` | string | `""` | When it is not empty, sets the `MKL_THREADING_LAYER` environment variable, which the Bot subprocess inherits |

If a OneBot channel exists, the monitor also watches NapCat. Its default path is `NapCat.Shell\NapCatWinBootMain.exe` next to the repository, and `-NapCatPath` selects another one. If something else starts NapCat, add `-DisableNapCat` to the monitor script. The monitor script runs Python from the current `PATH`. You manage the interpreter and its dependencies in your deployment environment.

To change these values:

1. Double-click `scripts/stop-bot.vbs`. It runs the monitor in `-Stop` mode and stops the monitor, Bot, and NapCat.
2. Wait for the completion message, then save your changes to `config/config.json`.
3. Double-click `scripts/run-bot.vbs` to start again.

During shutdown, the script stops the monitor first, then takes the mutex so that no new monitor can start. It then stops the Bot and NapCat and their child processes. It identifies processes by name and by the absolute paths in their command lines, so it handles only this repository's processes.

If elevated SSH, a scheduled task, or an administrator terminal started the process, the normal desktop script may not be able to read its command line. Windows then shows one UAC prompt. After permission is granted, the stop script identifies and stops this deployment's processes again.

---

## Plugin execution settings

Core reads `plugin_execution` at startup. Set individual plugin policies under `overrides.<plugin_name>`. A `<plugin_name>` is the plugin name, which is a lowercase ASCII Python identifier like `name` in `plugin.json`.

| Field | Type | Default and range | Behavior |
|---|---|---|---|
| `timeout_seconds` | number | `60`, `0` or `0.1..86400` | Time limit in seconds for waiting and execution. Set to `0` to disable the limit |
| `parallel_limit` | integer | `4`, `1..1024` | Maximum simultaneous calls for a parallel plugin. Serial plugins run one call at a time |
| `admission_queue_limit` | integer | `64`, `0..10000` | Maximum waiting calls. A value of `0` accepts only calls that can start immediately |
| `drain_timeout_seconds` | number | `5`, `0.1..3600` | How long shutdown waits in total, in seconds, for all plugins and the synchronous worker pool to finish. Set it only at the top level of `plugin_execution`; inside `overrides` it fails validation |
| `global_sync_queue_limit` | integer | `256`, `1..100000` | Shared synchronous-work budget. Set it only at the top level of `plugin_execution`, never inside `overrides` |

You can put the first three fields at the top level of `plugin_execution` as defaults for every plugin, or under `overrides.<plugin_name>`. A field cannot be `null`. Leave it out if you do not want to change it. A full queue returns a busy response. A timeout cancels the asynchronous call. A synchronous worker releases its slot when its thread exits. The plugins `codex`, `jupyter`, `qingssh`, and `shell` declare `execution_timeout_exempt`, so they have no time limit by default, as if `timeout_seconds` were `0`. You can change that in `overrides`. During shutdown Core stops accepting new calls, drains admitted work and invokes the plugin's `shutdown(context)`.

---

## Logging settings

Change the top-level `logging` object when you need more detail, want less output from a library, or want to keep logs for a different length of time. The process creates its log outputs when it starts, so restart the main process after any change in this section:

```json
{
  "logging": {"level": "INFO", "levels": {}, "console": true, "file": true, "keep_days": 5}
}
```

| Field | Type | Default and range | Description |
|---|---|---|---|
| `level` | string | `"INFO"`; `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` | Log level for Core, plugins, scripts, and the process entry. See [levels](#levels) below for third-party libraries |
| `levels` | object | `{}` | Sets levels separately by logger name, the name of the code that writes a log. The values are the same as for `level` |
| `console` | boolean | `true` | Whether to write to standard output |
| `file` | boolean | `true` | Whether to write to `logs/xiaoqing.log`. If both this and `console` are off, nothing is logged |
| `keep_days` | integer | `5`, `1..365` | How many past files to keep after log rotation |

Validation fails if `logging` contains any other fields, a level name is not uppercase, or `keep_days` is out of range. After startup, find the line `日志系统初始化完成 level=… dir=… keep_days=…` to check which settings are in use. `dir` is `-` when file logging is off. Until the configuration has been read, the process entry writes only to the console, at `INFO` and above. These lines use the normal console format. Once the configuration has been read, Core switches to the outputs you set here.

The only log file is `logs/xiaoqing.log`, in the runtime directory. It rotates at midnight and keeps `keep_days` past files. If standard output is a terminal, console lines are colored by level. If it is redirected to a file or pipe, they are not colored.

The Windows production startup chain also saves the Bot's standard output to `logs/bot-monitor.log`. Set `"console": false` in production so each log written after the configuration is read appears only once. Lines written before that, such as the diagnostics for [no valid configuration at startup](#no-valid-configuration-at-startup), are only in `bot-monitor.log`.

### Levels

Usually, you only need `level`. It controls the project's own loggers: `core`, `plugins`, `scripts`, and `main` and `__main__` for the process entry. All other loggers belong to third-party libraries and use `WARNING` by default. If `level` is stricter than `WARNING`, they use `level` too.

To change just one part, add its logger name to `levels`. You can raise or lower the level for both project code and third-party libraries. If you use only the start of a logger name, the setting applies to every module below it:

- For Core modules, use `core.<module>`.
- For plugin modules, use `plugins.<plugin>.<module>`.
- For a third-party library, use the library's own logger name.

For example, `{"plugins.xiaoqing_chat": "WARNING", "core.sdk.ai": "DEBUG"}` shows only warnings and more serious logs from the chat plugin, and turns on DEBUG logs for AI call settings. `{"websockets": "DEBUG"}` turns on DEBUG logs from the websockets library.

### Log lines

A log line in the file looks like this:

```text
2026-11-16 09:30:12 [INFO] [3f9a1c2e] plugins.hello.main (main.py:42): fetch.done status=ok items=3
```

Console lines do not include `(file:line)`. The second set of square brackets contains the request ID, which connects all the logs for one request. Every inbound message and every scheduled task run has its own ID. Lines that do not belong to a request show `-`.

The rest of the line is an event name followed by fields. [Logs and metrics in the plugin guide](03-plugin-development.md#logs-and-metrics) lists which fields show their original values. Message text, accounts, paths and credentials appear as `<redacted>`. For exceptions, the log shows only the type and location, without the message or a traceback, and the type name appears on a line of its own. Newlines and control characters appear as `\n`, `\r`, and `\xNN`. Messages longer than 4000 characters are cut off, with a note that says how many more characters there were.

Logs from third-party libraries do not use `LogEvent`. If the library passes arguments to its message template, the whole message appears as `<redacted>`. Without arguments, it appears as written.

### Uncaught exceptions

If no code handles an exception, Core also records it as a normal log event with `error=…` and `error.at=…`:

| Event | Logger and level | When it appears |
|---|---|---|
| `process.uncaught` | `core.shared.log`, CRITICAL | An exception in the main thread was not handled |
| `thread.uncaught` | `core.shared.log`, ERROR | An exception in another thread was not handled |
| `process.unraisable` | `core.shared.log`, ERROR | An exception, such as one in a destructor or during garbage collection, could not be passed to the caller |
| `asyncio.unhandled` | `asyncio`, ERROR | No code handled an exception in the event loop, or a task or connection was not closed properly. If there is no exception, `error` is left out |

If startup or the running process ends with an exception, the process entry logs one CRITICAL `process.failed` event and exits with code 1.

If the disk is full or another process is using the log file, lines that cannot be written are dropped. XiaoQing keeps running.

---

## AI/VLM registry

All AI settings go in the top-level `ai` section of `config/config.json`, which has three parts:

- `ai.providers` holds the API address and proxy for each model service.
- `ai.models` gives short aliases to the models you use often, and says whether each one accepts images and which thinking level it uses by default. This part is optional.
- `ai.routes` says which models each task tries, and in what order.

Put a key for each provider in `config/secrets.json` under `ai.providers.<name>.api_key`. Restart the application to load file edits. The `ai` block is not checked at startup. Core checks it when a route is used, and a bad setting makes that call fail with a configuration error.

Provider names, model aliases, and route names use letters, digits, underscores, periods, and hyphens, start with a letter or digit, and are at most 128 characters long. In this example, `chat`, `reasoning`, `vision`, `agent`, `triage`, and `embedding` are global routes, used by every plugin task with the same name. `pendo.parse` applies only to Pendo's `parse` task. The alias `gpt-terra` sets `"thinking": "none"`, so routes such as `chat` and `triage` use it with thinking off. `agent` writes `gpt-terra@medium`, which overrides the alias and thinks at the `medium` level. `embedding` names its model directly.

```json
{
  "ai": {
    "providers": {
      "openai": {"api_base": "https://api.openai.com/v1"},
      "deepseek": {"api_base": "https://api.deepseek.com"},
      "zhipu": {"api_base": "https://open.bigmodel.cn/api/paas/v4"}
    },
    "models": {
      "gpt-terra": {"model": "openai/gpt-6.1-terra", "vision": true, "thinking": "none"},
      "deepseek-flash": "deepseek/deepseek-flash",
      "glm-5.2": "zhipu/glm-5.2@on"
    },
    "routes": {
      "chat": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "reasoning": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "vision": "gpt-terra",
      "agent": ["gpt-terra@medium", "deepseek-flash"],
      "triage": ["gpt-terra", "deepseek-flash"],
      "embedding": "openai/text-embedding-3-small",
      "pendo.parse": ["deepseek-flash", "glm-5.2"]
    }
  }
}
```

### Provider

A provider is a service that hosts a model API. `ai.providers.<name>` accepts the three fields below. Any other field makes calls that use this provider fail with a configuration error:

| Field | Type | Default | Rule |
|---|---|---|---|
| `api_base` | absolute HTTP(S) URL | required | Include the full scheme and host. Do not include credentials, a query, or a fragment |
| `proxy` | absolute HTTP(S) URL or empty string | `""` | An optional proxy used only for this provider |
| `api` | `openai`, `deepseek`, `zhipu`, or `openai_chat` | detected | The protocol family of this API. Core uses it to choose the request path, the field name for the output limit, and the fields that express thinking. See [Thinking level](#thinking-level) |

When `api` is omitted, Core looks at the provider name first: a provider named `openai`, `deepseek`, or `zhipu` belongs to the family of the same name. If the name doesn't match, Core looks at the host in `api_base`: `openai.com`, `deepseek.com`, `bigmodel.cn`, and their subdomains map to `openai`, `deepseek`, and `zhipu`. Every other API is `openai_chat`, the generic OpenAI-compatible API. If you reach one of these services through your own gateway, set `api` to its family.

Conversation requests of the `openai` family go to `<api_base>/responses`, and those of the other families go to `<api_base>/chat/completions`. Speech transcription goes to `<api_base>/audio/transcriptions`, and embedding requests go to `<api_base>/embeddings`.

### Model

A model reference takes one of two forms, and either can end in `@<thinking level>`:

- `<provider>/<upstream model name>`, such as `deepseek/deepseek-flash` or `openai/gpt-6.1-terra@medium`. The part before the first slash is a name from `ai.providers`. The rest is sent upstream unchanged and may contain colons and slashes.
- An alias from `ai.models`, such as `gpt-terra` or `gpt-terra@medium`.

The value of `ai.models.<alias>` is a `<provider>/<upstream model name>` string, which may end in `@<thinking level>`, or an object. The object accepts the fields below. Any other field makes calls that use this alias fail with a configuration error:

| Field | Type | Rule |
|---|---|---|
| `model` | string | Required. `<provider>/<upstream model name>`, optionally ending in `@<thinking level>` |
| `vision` | boolean | Defaults to `false`. Set it to `true` if the model accepts images |
| `thinking` | boolean or thinking level | Optional. `true` means `on` and `false` means `none` |
| `request_defaults` | object | Extra fields sent with every request to this model, for parameters specific to the upstream API. Do not put `model`, `messages`, `stream`, `temperature`, `top_p`, `max_tokens`, `tools`, or `tool_choice` here |

A `<provider>/<upstream model name>` written directly in a route accepts text only. To let a model read images, give it an alias with `"vision": true`. Speech transcription and embeddings have their own endpoints, so those routes can name the model directly, such as `"transcription": "openai/gpt-transcribe"`.

Define each upstream model only once. Each route picks its own level with `@<thinking level>`. A model with an alias can also be chosen on its own without being in the route: a plugin passes [`pinned_model`](05-api-reference.md#ai-capability), and a Bot administrator uses [`/agent model` (Chinese)](../../plugins/xiaoqing_agent/README.md#办事会话) in chat to pin a model for their own task session.

### Thinking level

A thinking level is written in one of seven ways: `none` and `off` turn thinking off, `on` turns it on without choosing a strength, and `low`, `medium`, `high`, and `xhigh` turn it on at that strength. A model's level can be set in three places, and Core uses the first one that is set: the `@<level>` at the end of the model reference in the route, the alias entry's `thinking`, and the `@<level>` at the end of the alias entry's `model`. If none of them is set, the model has no level, and the table below shows what each API does then.

Each API expresses thinking with different fields, and Core fills them in according to the provider's protocol family. Always write the output limit as `max_tokens` in routes. Core changes it to the family's field when it sends a request:

| Protocol family | Request path | No level | `none`, `off` | `on` or a strength | Output limit field |
|---|---|---|---|---|---|
| `openai` | `/responses` | No `reasoning` field. The upstream service uses the model's default | `"reasoning": {"effort": "none"}` | `"reasoning": {"effort": "<strength>"}`. `on` means `medium` | `max_output_tokens` |
| `deepseek` | `/chat/completions` | `"thinking": {"type": "disabled"}` | Same as no level | `"thinking": {"type": "enabled"}`, plus `"reasoning_effort": "<strength>"` for `low`, `medium`, and `high` | `max_tokens` |
| `zhipu` | `/chat/completions` | `"thinking": {"type": "disabled"}` | Same as no level | `"thinking": {"type": "enabled"}` | `max_tokens` |
| `openai_chat` | `/chat/completions` | No thinking field | Same as no level | `"reasoning_effort": "<strength>"`. `on` means `medium` | `max_tokens` |

For a request through the Responses API, Core converts the messages and tool definitions to the Responses format and converts the response back to the Chat Completions shape, so plugins read the text, tool calls, and usage from one structure. A `response_format` in the request becomes `text.format` of the Responses API.

An OpenAI model with thinking on does not accept `temperature` or `top_p`, so Core sends these two settings to an `openai`-family model only when its level is `none` or `off`. To make a route's sampling settings apply to an OpenAI model, give the model the level `none`, as `gpt-terra` has in the example. Some OpenAI models cannot turn thinking off, and the upstream service answers 400 when the level is `none`. Leave the level out for such a model, or use one from `low` to `xhigh`.

The `deepseek` and `zhipu` families have no `xhigh` level. Using it there makes the call fail with a configuration error.

When Core builds a request, it starts with the thinking fields from the table, then adds the model's `request_defaults`, then the route's `request_defaults`. A later field replaces an earlier one with the same name. Core then uses the route's sampling settings and output limit. If a call provides its own values, Core uses those instead.

### Plugin route

Each key in `ai.routes` is one route, written in one of two forms:

- `<route>`, a name without a period, such as `chat` or `vision`: a global route, used by every plugin task with that name.
- `<plugin name>.<route>`, such as `pendo.parse`: used only by that task of that plugin.

When a plugin calls a route, Core looks for `ai.routes["<plugin name>.<route>"]` first, then for the global `ai.routes["<route>"]`. If neither exists, the call fails with a configuration error. The table of defaults below lists the route names the bundled plugins use.

The value of a route is one model reference, or a nonempty list in the order Core should try them, such as `["deepseek-flash", "glm-5.2"]`. The first entry is the primary model and the rest are backups. The entries must be distinct. Core checks that the models in the route support the input types the task needs.

To override a task setting, write the route as an object and put the same selection under `models`. In this example only the memory plugin's `reasoning` changes the per-request timeout. Other plugins' `reasoning` uses the global route:

```json
{
  "ai": {
    "routes": {
      "chat": ["gpt-terra", "deepseek-flash"],
      "reasoning": ["gpt-terra", "deepseek-flash"],
      "xiaoqing_memory.reasoning": {"models": ["gpt-terra", "deepseek-flash"], "timeout_seconds": 90},
      "vision": "gpt-terra"
    }
  }
}
```

If a route is an object, you can use the fields below. For each value, Core first uses what the route says in the main configuration, then the plugin's default, then the Core default in this table. A value written in a global route applies to every plugin that uses it.

| Field | Core default and range | Description |
|---|---|---|
| `models` | Required | One model reference, or a nonempty list of model references |
| `temperature` | optional, `0..2` | Sampling temperature for this route. An `openai`-family model receives it and `top_p` only when its thinking level is `none`. See [Thinking level](#thinking-level) |
| `top_p` | optional, `0..1` | The cumulative probability limit for nucleus sampling |
| `max_tokens` | optional, `1..1000000` | The output token limit |
| `timeout_seconds` | `30`, `0.1..600` | How long one upstream request can take |
| `total_timeout_seconds` | `max(timeout, 60)`, `0.1..1800` | The total time allowed, including retries and backup models |
| `max_retry` | `1`, `0..10` | The most retries for each model |
| `retry_interval_seconds` | `0.5`, `0..60` | How long to wait before the first retry. Later waits increase exponentially |
| `fallback_on` | See the table below | Which error types cause Core to try the next model. Use only the types in that table |
| `request_defaults` | `{}` | Extra fields to add to each request on this route. The rules are the same as for a model's `request_defaults` |

Plugins set their defaults in code with `declare_route_defaults`. The bundled plugins use these values. The first column is also the route's plugin-specific key in `ai.routes`:

| Plugin route | Purpose | temperature / top_p | max_tokens | Request / total timeout (s) | Retries |
|---|---|---|---|---|---|
| `xiaoqing_chat.chat` | Replies | 0.8 / 0.6 | 768 | 15 / 60 | 1 |
| `xiaoqing_chat.reasoning` | Replies with numbers or formulas, life-record extraction, learning expressions and slang, small daily events | 0.6 / 0.9 | 2048 | 15 / 45 | 1 |
| `xiaoqing_chat.vision` | Image reading | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_chat.embedding` | Embeddings for the expressions learned from group members. Optional: without it, chat picks expressions by word overlap | — / — | — | 10 / 20 | 1 |
| `xiaoqing_agent.agent` | Task execution | 0.2 / — | — | 180 / 900 | 3, starting at 2 s apart |
| `xiaoqing_agent.triage` | Triage | 0.1 / — | — | 15 / 20 | 1 |
| `xiaoqing_agent.vision` | `read_image` on local images | 0.2 / — | 800 | 20 / 60 | 1 |
| `xiaoqing_life.reasoning` | Digest, research, wind-down, video segment summaries, and the write-up after watching | 0.6 / 0.9 | 2048 | 30 / 120 | 1, after 1 s |
| `xiaoqing_life.vision` | Meme image check, video screenshot descriptions | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_life.transcription` | Video speech transcription | — / — | — | 45 / 100 | 1, after 1 s |
| `xiaoqing_memory.reasoning` | Nightly consolidation: notes, pages, verification | 0.3 / 0.9 | 3000 | 60 / 180 | 1, after 2 s |
| `pendo.parse` | Natural-language parsing | 0.3 / — | 1000 | 30 / 60 | 1, after 1 s |
| `xiaoai.plan` | Mi Home action planning | 0 / — | 1600 | 25 / 28 | 0 |
| `ads_paper.summary` | Paper summaries | 0.7 / — | 1200 | 60 / 90 | 0 |

To see the exact call settings, set `{"core.sdk.ai": "DEBUG"}` in `logging.levels`, restart, and look for `ai.request.settings` in the logs. It shows the plugin, the route, the model reference as written in the route (`profile`), sampling values, output token limit, timeout for one request, and number of retries and retry interval. It includes only these call settings, never API keys or message text.

### Provider secret

Get an API key for each provider and add it to `config/secrets.json`:

```json
{
  "ai": {
    "providers": {
      "deepseek": {
        "api_key": "replace-with-provider-key"
      }
    }
  }
}
```

Each API key goes in `secrets.ai.providers.<provider_name>.api_key`.

AI Service first calls the first model in the route that has an API key. The error type decides whether it retries the same model or tries another one:

| Error type | Does it retry the same model? | Does it try the next model by default? |
|---|---|---|
| `transport`, `timeout`, `rate_limit`, `server_error`, `invalid_response`, `empty_response` | Yes, up to `max_retry` times | Yes, after the retries run out |
| `model_unavailable` | No | Yes |
| `request_timeout`, `conflict` | Yes, up to `max_retry` times | No. Add the type to `fallback_on` if you want this |
| Authentication, permission, request-parameter, and configuration errors | No | No. The error goes straight to the plugin that made the call |

An upstream 404 (no such model) or 402 (the account is out of credit) counts as `model_unavailable`: the model can't be used right now and retrying won't help, so the service moves straight to the next model.

An upstream 413, or a 400 whose body says the context is too long, counts as `request_too_large`. It is a request-parameter error: the service neither retries nor tries another model, and the calling plugin shortens the content before it tries again. Every other 400 counts as `invalid_request`. A 400 whose body can't be read (an unsupported compression format, or a body that is too large) counts as `invalid_response`, like any other response that can't be read.

A response body can be at most 2 MiB in transit and 4 MiB after decompression. A larger one counts as `invalid_response`.

`total_timeout_seconds` covers one whole route call, including waits between retries and calls to backup models. When it runs out, the call fails with `route_timeout`.

A model is temporarily unavailable if its provider has no credentials, `api_key` is missing, or the key is empty or contains only spaces. Before it sends a request, Core skips these models in order. Model lists also show only available models. If you pin a model without a key, or if no model in the route has a usable key, the call returns a configuration error.

A bad address, an alias that `ai.models` does not define, a provider in a model reference that `ai.providers` does not define, a misspelled thinking level, or an API key of the wrong type causes a configuration error for that call. If any model in the route does not support the input type needed, the call also fails. Core does not skip that model.

---

## Plugin configuration namespaces

Each plugin has its own place for settings, so fields with the same name do not affect other plugins. Public settings go in:

```text
config.plugins.<plugin_name>
```

Tokens, passwords, and other sensitive settings go in:

```text
secrets.plugins.<plugin_name>
```

For example, to set `plugins.chat.daily_user_limit` in `config.json`, put a `chat` object inside `plugins`, then put `daily_user_limit` inside `chat`. Every "path" below follows the JSON structure in this way. Unless otherwise noted, it goes in `config.json`. Plugins read the new public settings after a restart.

Plugins use these interfaces to read their settings:

```python
# Read one field by dotted path, or take a full snapshot so all fields share one revision
context.get_config("path.to.value")
context.get_secret("path.to.value")
context.get_settings_snapshot()
```

### Deployment-specific settings

Group IDs, user IDs, server addresses, and local paths depend on your deployment, so put them in `config/config.json`. Put credentials in `config/secrets.json`. `plugin.json`, plugin directories, and XiaoQing's behavior file are part of the repository, so never put real deployment details in them. On the deployment host, keep those files the same as in the repository version.

| Path | When to set it |
|---|---|
| `plugins.<plugin>.schedules.<schedule ID>.group_ids` | To choose target groups for one schedule. It takes priority over `plugin.json` and `default_group_ids`. See [schedule fields](03-plugin-development.md#schedule-fields) |
| `plugins.minecraft.servers.<profile>` | To connect to a Minecraft server. For the fields, see [Minecraft (Chinese)](../../plugins/minecraft/README.md#配置) |
| `plugins.xiaoqing_chat.<field>` | To change a field from `xiaoqing_config.json` for this deployment only. The settings are merged at each level |

Each schedule finds its target groups by its own ID, independently of the others. If several schedules of one plugin must work in the same groups, give each of them the same `group_ids`. For example, `xiaoqing_chat.proactive` and `xiaoqing_chat.urgent_proactive`, which runs every minute:

```json
{
  "plugins": {
    "xiaoqing_chat": {
      "schedules": {
        "xiaoqing_chat.proactive": {"group_ids": ["qq:987654321"]},
        "xiaoqing_chat.urgent_proactive": {"group_ids": ["qq:987654321"]}
      }
    }
  }
}
```

When you sync with `scripts/sync_to_remote.sh`, your local `config/config.json` replaces the one on the deployment host. If a schedule's `group_ids` is missing from your copy, the schedule does not stop. It sends to the groups in `plugin.json`. If no groups are set there either, it sends to `default_group_ids`.

To help prevent this, the sync script first uses read-only SSH access to get `config/config.json` and each plugin's `plugin.json` from the deployment host. It then runs `scripts/check_schedule_targets.py` to work out which groups each delivering schedule would reach on both sides. It reads only the manifest settings that decide the targets: the plugin name, whether the plugin is enabled, and its schedules. Other fields are not validated.

> [!WARNING]
> `--apply` overwrites public settings on the deployment host and removes obsolete source files. Stop XiaoQing during maintenance, sync the complete files and restart the process.

Before the first use, create `scripts/sync_to_remote.local.sh` and set `REMOTE_HOST` and `REMOTE_DIR` in it. The file stays on your machine and is not committed to Git.

1. Preview the changes. The script also runs a preview if you do not add any options. Neither one applies the sync:

   ```bash
   ./scripts/sync_to_remote.sh --dry-run
   ```

2. Check the target group changes in the preview. If something is wrong, correct your local `config/config.json` and preview it again.

3. Stop XiaoQing on the deployment host. If no target groups changed, run:

   ```bash
   ./scripts/sync_to_remote.sh --apply --confirm-delete
   ```

   If any target groups changed, this command refuses to sync. Once you have checked that every change is correct, add `--accept-target-changes`:

   ```bash
   ./scripts/sync_to_remote.sh --apply --confirm-delete --accept-target-changes
   ```

4. Once the sync finishes, start XiaoQing on the deployment host. Check the logs and target groups.

The comparison runs locally and uses `python` by default. To use a different interpreter, set `PYTHON_BIN`.

You can also check for private information before each commit. `.githooks/pre-commit` runs `.githooks/check_private.py`. It refuses the commit if the staged files contain either of these:

- Group IDs, accounts, credentials, or user directories from your local config or secrets.
- A word from `config/private_terms.txt`, such as a group member's nickname. Put one word on each line.

If it finds something, it shows only the file and field path, never the value. It searches all text in text files. For images, PSDs, and other binary files, it searches the bytes for common UTF-8 and UTF-16 forms in metadata. It ignores a match with a letter or digit right before or after it, which is often a coincidence in compressed pixel data.

After you clone the repository, run this command once to turn on the check:

```bash
git config core.hooksPath .githooks
```

To check every file, run:

```bash
python .githooks/check_private.py --all
```

### Core plugin selection

Change this setting to use a different smalltalk plugin:

| Path | Example | Description |
|---|---|---|
| `plugins.smalltalk_provider` | `"xiaoqing_chat"` | ID of the loaded chat provider. Omission selects the `default_chat` role. Ordinary chat stays silent if the selected provider is unavailable |

### Plugin settings index

This table lists the plugins that need configuration, and where their fields, defaults, and ranges are described. Routes go in the top-level `ai.routes`. For how to write one and the default call settings, see [plugin route](#plugin-route) above. Every other path is a field under `plugins.<plugin>` in `config.json`. For secret paths, see [Secrets](#secrets). The linked READMEs are in Chinese.

| Plugin | What to configure | Where it is described |
|---|---|---|
| `xiaoqing_chat` | The routes `chat`, `reasoning`, and `vision`, and optionally the route `embedding` and the field `ai.model_aliases` | [Model routes (Chinese)](../../plugins/xiaoqing_chat/README.md#2-配置模型路由), [behavior settings (Chinese)](../../plugins/xiaoqing_chat/README.md#行为配置) |
| `xiaoqing_agent` | Set `enabled` to `true` and set the route `agent` (the model must support tool calls). The routes `vision` and `triage` are optional, and so are `system_skills` and `skill_dirs`, which choose the skill directories that Bot administrators' tasks can use | [XiaoQing Agent (Chinese)](../../plugins/xiaoqing_agent/README.md#开启), [skills and project conventions (Chinese)](../../plugins/xiaoqing_agent/README.md#技能和项目约定) |
| `xiaoqing_life` | Set `enabled` to `true` and set the route `reasoning`. The routes `vision` and `transcription` are optional. The observatory port is `web_port` | [XiaoQing Life (Chinese)](../../plugins/xiaoqing_life/README.md#配置字段), [observatory (Chinese)](../../plugins/xiaoqing_life/README.md#小青观测站) |
| `xiaoqing_memory` | On by default. Set the route `reasoning` to consolidate memory at night | [XiaoQing Memory (Chinese)](../../plugins/xiaoqing_memory/README.md#配置字段) |
| `xiaoqing_companion` | `default_on` chooses which ledgers are on by default | [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md#配置) |
| `chat` | The daily limits `daily_user_limit` and `daily_global_limit` | [Chat (Chinese)](../../plugins/chat/README.md#配置与凭据) |
| `pendo` | Optionally the route `parse` and the field `web_demo_enabled` | [Plugin settings (Chinese)](../../plugins/pendo/README.md#插件设置) |
| `wechat_secretary` | Set `enabled` to `true`, set the route `triage`, and set `owner_qq` and `token` in the secrets. The Windows computer has its own configuration | [Remote side (Chinese)](../../plugins/wechat_secretary/README.md#远端小青), [Windows side (Chinese)](../../plugins/wechat_secretary/README.md#windows-本机) |
| `ads_paper` | Optionally the route `summary` | [ADS Paper (Chinese)](../../plugins/ads_paper/README.md#配置与凭据) |
| `xiaoai` | Set the route `plan` to control devices in natural language | [Mi Home bridge (Chinese)](../../plugins/xiaoai/README.md#使用条件) |
| `arxiv_filter` | Optionally `offer_scopes` and `offer_keywords` | [Paper feedback and proactive material (Chinese)](../../plugins/arxiv_filter/README.md#论文反馈与主动素材), [plugin settings (Chinese)](../../plugins/arxiv_filter/README.md#插件配置) |
| `github` | `offer_scopes` and `offer_keywords` | [Proactive material (Chinese)](../../plugins/github/README.md#主动素材) |
| `apod` | `offer_scopes` | [Offering to ledgers (Chinese)](../../plugins/apod/README.md#递给主动素材账本) |
| `twitter` | `offer_scopes` | [Proactive material (Chinese)](../../plugins/twitter/README.md#主动素材) |
| `qingssh` | Output and archive limits. The server index is in `data/qingssh/servers.json` | [Output budget (Chinese)](../../plugins/qingssh/README.md#输出预算), [server configuration (Chinese)](../../plugins/qingssh/README.md#服务器配置) |
| `codex` | Queue, timeout, output, image, sandbox, and approval settings | [Basic configuration (Chinese)](../../plugins/codex/README.md#基础配置), [resource budget (Chinese)](../../plugins/codex/README.md#资源预算) |
| `shell` | The terminal backend, `terminal.backend` and `terminal.executable` | [Terminal configuration (Chinese)](../../plugins/shell/README.md#终端配置) |
| `smalltalk` | `voice_probability` | [Voice probability (Chinese)](../../plugins/smalltalk/README.md#语音概率) |
| `minecraft` | `host`, `port`, and `log_file` under `servers.<profile>` | [Configuration (Chinese)](../../plugins/minecraft/README.md#配置) |

In the `offer_scopes` of `arxiv_filter`, `github`, `apod`, and `twitter`, write the conversation scope keys of the proactive material ledgers, such as `u-2-qq-gezdg` or `g-2-qq-gq2tm`, and keep them only in your local configuration. For the other plugins' settings and data locations, follow the README link at the end of each plugin's section in the [plugin manual](09-plugins.md).

---

## Secrets

Change `config/secrets.json` when you connect a new service, replace a key, or change administrators. Find the field in these tables, then follow the steps in [applying configuration changes](#applying-configuration-changes).

Core uses these top-level fields:

| Field | What it is for |
|---|---|
| `channels.<channel_id>.onebot_token` | Bearer token for OneBot active WebSocket and HTTP actions |
| `channels.<channel_id>.inbound_token` | Bearer token for OneBot and Generic inbound requests |
| `channels.<channel_id>.outbound_token` | Bearer token for outgoing actions posted to a Generic channel's `action_url` |
| `channels.<channel_id>.bot_token` | Telegram bot token |
| `channels.<channel_id>.webhook_secret_token` | Verification token for the Telegram webhook |
| `channels.<channel_id>.admin_user_ids` | Native user IDs of administrators on that channel |
| `admin_user_ids` | Bot administrator account IDs |
| `ai.providers.<name>.api_key` | API key for an AI provider |
| `plugins.<name>` | Private credentials for a plugin |

Follow these rules:

- If Inbound listeners are on, use a nonempty high-entropy `inbound_token`, which means a random value that is long enough to be hard to guess.
- Keep `onebot_token` the same as the token in OneBot. If both sides have agreed to connect anonymously, leave it empty in both places.
- `admin_user_ids` accepts full account IDs such as `["qq:123456789", "telegram:987654321"]`. If any linked account is in the list, the whole linked group has administrator rights. See [link accounts](#link-accounts). When you edit it by hand, keep the channel names and account format correct. `/set_secret` rejects a channel name that is not in `channels`.

The example secrets file includes these plugin fields. For what each field means and its format, see the plugin's README (in Chinese):

| Path | Where it is described |
|---|---|
| `plugins.flickr` | [Flickr (Chinese)](../../plugins/flickr/README.md#使用条件) |
| `plugins.wolframalpha` | [Wolfram\|Alpha (Chinese)](../../plugins/wolframalpha/README.md#app-id) |
| `plugins.voice` | [Azure Voice (Chinese)](../../plugins/voice/README.md#凭据与音色) |
| `plugins.chat` | [Chat (Chinese)](../../plugins/chat/README.md#配置与凭据) |
| `plugins.twitter` | [Twitter images (Chinese)](../../plugins/twitter/README.md#凭据配置) |
| `plugins.signin.yingshijufeng` | [Yingshijufeng remote sign-in (Chinese)](../../plugins/signin/README.md#凭据配置) |
| `plugins.ads_paper` | [ADS Paper (Chinese)](../../plugins/ads_paper/README.md#配置与凭据) |
| `plugins.adnmb.uuid` | [A-Island subscription seed (Chinese)](../../plugins/adnmb/README.md#配置与数据) |

`plugins.minecraft.<profile>` holds the RCON passwords. See [Minecraft (Chinese)](../../plugins/minecraft/README.md#配置). `plugins.shell` holds the command allowlist. See [Shell (Chinese)](../../plugins/shell/README.md#命令启用与超时). If `plugins.codex` and the public settings have a field with the same name, Codex uses the value from secrets. See [Codex (Chinese)](../../plugins/codex/README.md#基础配置). The administrator command `/ssh add` saves QingSSH passwords in the plugin's own secret namespace. See [QingSSH (Chinese)](../../plugins/qingssh/README.md#服务器配置).

In production, use random high-entropy tokens. Protect the secrets file with file permissions, a backup policy, and limits on who can access the host. You can also use a reverse proxy to restrict sources, limit the request rate, and add another layer of authentication.

---

## Applying configuration changes

Administrators can update an existing secret in a private chat. Restart the service after editing configuration or plugin files. `/reload` only shows a restart reminder.

### Change an existing secret

You can change one existing secret in a private chat without editing the file. This example changes the Flickr API key:

1. Use an administrator account to send XiaoQing a private message. Check which fields exist. For groups of settings, only field names are shown. Individual values are hidden:

   ```text
   /get_secret plugins.flickr
   ```

2. Enter the new value:

   ```text
   /set_secret plugins.flickr.api_key replace-with-new-key
   ```

3. If you receive `✅ 已更新 plugins.flickr.api_key` and a hidden version of the new value, the update succeeded. Core locks the settings, writes the file, and publishes a new revision right away. You do not need to send `/reload`.

4. Use the feature that needs this key to check that the new value works.

You can use `/set_secret` only for a path that already exists. If it does not exist, XiaoQing replies `❌ 配置路径不存在`. To add a field, edit `secrets.json` by hand and restart XiaoQing. If another program has changed the secrets file, XiaoQing refuses to write the new value. Restart XiaoQing to load that outside change first, then use the command.

> [!WARNING]
> `/set_secret` first treats the value as JSON. It saves `123456` as a number. To save it as text, use `"123456"`. A token stops working if you save it as a number. When you change administrators, always include the complete list, for example `/set_secret admin_user_ids ["qq:123456789"]`. The command checks the account keys and channels before writing. Invalid updates leave the current settings intact.

> [!WARNING]
> Update `inbound_token` or `onebot_token` on XiaoQing and OneBot during the same maintenance window. Restart and verify the connection. See the [activation matrix](#activation-matrix).

### Activation matrix

| Change | Takes effect |
|---|---|
| Manual edits to `config.json`, `secrets.json`, plugin manifests, source or schedule targets | On process restart |
| Updating an existing plugin credential, AI key or administrator list with private `/set_secret` | Subsequent reads use the snapshot published after the write succeeds |
| OneBot or Inbound token, connection address or port | Stop the service, update XiaoQing and OneBot, then start the service |

### Read failures

Core validates both files at startup. Invalid public settings prevent startup. Missing or invalid secrets leave administrator access and credentials unavailable. An enabled Inbound listener requires a valid nonempty token. Correct the files and restart.

---

## Production configuration checklist

Before you go live, check that:

- `bot_name`, command prefixes, and each channel's `default_group_ids` are right for the channels you enable.
- `inbound_token` is a high-entropy random value.
- Inbound listeners use only loopback or a controlled proxy network.
- The reverse proxy uses TLS, allows only the right sources, and limits the request rate.
- Only current administrators are in `admin_user_ids`.
- All AI keys and plugin credentials are in secrets.
- Schedule target groups, server addresses, and other deployment settings are in config. Repository files match the version you are deploying.
- After changing files, restart the service and verify administrators, transport tokens and target groups.
- You know who is responsible for `data_root`, the log directory, and the backup directory.
- `logging.console` is `false` if you use the Windows production startup chain.
- In `plugin_execution`, plugins that run for a long time have suitable time limits, concurrency, and queue limits.
- `web.secure_cookie` matches your HTTPS setup.
- Run `python scripts/run_command_matrix.py` to check private and group commands in an isolated runtime.

---

## Next steps

- First deployment: [getting started](01-getting-started.md)
- What each plugin does, with links to its README: [plugin manual](09-plugins.md)
- How messages move through the network: [message flow](08-message-flow.md)
