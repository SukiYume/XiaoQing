# 06 - Configuration

[中文](../06-configuration.md) | English

XiaoQing keeps its settings in two files. Service addresses, command prefixes, and model choices go in the public file, `config/config.json`. Tokens, API keys, and administrator accounts across channels go in the secrets file, `config/secrets.json`. For settings that belong to one plugin, see the [plugin manual](09-plugins.md).

> [!TIP]
> If this is your first deployment, follow [getting started](01-getting-started.md) first. If XiaoQing is already running, read [how changes take effect](#how-changes-take-effect) before you touch either file.

## Configuration files

| File | What goes in it | How to manage it |
|---|---|---|
| `config/config.json` | Public runtime settings, model profiles, and plugin configuration | Copy it from `.example`, then edit it for your deployment |
| `config/secrets.json` | Tokens, administrator identities, AI keys, and plugin credentials | Keep it only on the deployment host and restrict who can read it |
| `config/config.json.example` | The current structure of the public configuration | Maintained with each source version |
| `config/secrets.json.example` | The current structure of the secrets file | Maintained with each source version |

Copy each example file, then fill in your own settings:

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

On Linux and macOS, also run `chmod 600 config/secrets.json` so that only the file's owner can read and write it. If the group or other users can read the file, Core logs a `config.secrets_permissions.too_open` warning. Windows uses ACLs (access control lists), which Core does not check, so check who can read the file yourself.

Core combines both files into one read-only set of settings, called a configuration snapshot. Each snapshot has a version number, its `revision`, which goes up each time new settings are published while XiaoQing is running. Plugins read their own part of the settings through their context, the runtime interface that Core gives them.

Both files are organized the same way. In `config.json`, top-level `ai` holds the model registry that all plugins share, and top-level `plugins` holds each plugin's public settings. In `secrets.json`, `ai` and `plugins` hold the matching credentials.

### How changes take effect

Core reads both configuration files and plugin manifests at startup. Restart the process after editing files. Administrators can change an existing secret in a private chat with `/set_secret`. Subsequent settings reads see the new value. Connections use the transport tokens and listener addresses loaded at startup.

### No valid configuration at startup

If XiaoQing exits right after it starts, look here first. The process reads `config/config.json` for the first time at startup. In any of these cases, it does not start. It logs the cause and exits with code 1:

- The file is missing, unreadable, or not valid JSON.
- The content fails validation.
- File logging is on, but `logs/` cannot be created under the runtime directory.

At this point, Core has not yet switched to the log outputs you configured. The diagnostics go only to the console (standard output), not to `logs/xiaoqing.log`:

| Event | Meaning |
|---|---|
| `config.source.missing source=config` | The file does not exist |
| `config.source.invalid source=config status=… error=…` | When `status` is `invalid`, the content is invalid: it is not valid JSON, is larger than 8 MiB, or fails validation. When `status` is `unavailable`, the file cannot be read or keeps changing while it is being read. A JSON syntax error includes its line, `error.lineno`, and column, `error.colno`. A validation failure includes the number of invalid fields, `field_errors` |
| `config.field.invalid source=config field=<field path> error_type=<error type>` | One line for each field that fails validation, up to 20. `error_type` is the error type from pydantic, the validation library, such as `string_type` or `greater_than_equal` |
| `process.failed error=… error.at=…` | The last event logged by the process entry point, at CRITICAL, with a traceback that shows the calls that led to the error |

For example, if you set `bot_name` to a number and `ws_queue_size` to `0`, you see these lines (excerpt):

```text
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.source.invalid source=config status=invalid error=ConfigLoadError error.at=core/runtime/config.py:244 error.cause=ValidationError field_errors=2
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.field.invalid source=config field=bot_name error_type=string_type
2026-11-17 09:30:12 [ERROR] [-] core.app.config: config.field.invalid source=config field=channels.qq.ws_queue_size error_type=greater_than_equal
2026-11-17 09:30:12 [CRITICAL] [-] __main__: process.failed error=ConfigLoadError error.at=core/app/__init__.py:102
```

The logs never show configuration values, addresses, or exception messages.

Problems with `secrets.json` use the same events, with `source=secrets`. Core does not use credentials from an invalid file. See [what happens when a read fails](#what-happens-when-a-read-fails). Whether the process can start depends on Inbound:

- If Inbound is enabled with at least one listener address, as in the example configuration, but the secrets file is missing or invalid, or has no nonempty `inbound_token`, the listener cannot start. The process logs `process.failed` and exits with code 1.
- If there is no Inbound listener to start, the process can start, but it has no administrators and no usable credentials.

With the Windows production startup chain, diagnostics from before the configuration is read are in `logs/bot-monitor.log`. After the Bot exits, the monitor waits before starting it again. It waits 10 seconds the first time, then doubles the wait each time, up to 300 seconds. The same lines appear again and again until you fix the configuration. The monitor also reads `config.json` when it starts. If the file is missing or is not a JSON object, the monitor exits with an error and does not start the Bot.

## Core settings

### Bot and commands

These settings control the bot name, persona card, command prefixes, group triggers, default groups and time zone. Core reads them at startup.

| Field | Type | Example | Description |
|---|---|---|---|
| `bot_name` | string | `"小青"` | The Bot's only name at runtime. It is used to call her, to decide whether a group message is for her, and in the chat persona, history role labels, and default online notification |
| `persona_file` | string | `""` | Persona card shared by Chat, Agent and Life. An empty value selects `core/persona.md`. Relative paths start in the deployment configuration directory. Absolute paths are also supported. Chat can select its own card with `personality.persona_file`. |
| `command_prefixes` | non-empty string[], each item non-empty | `["/"]` | The list of command prefixes. The default is `["/"]` |
| `require_bot_name_in_group` | boolean | `true` | Whether ordinary text in a group must mention the Bot's name. When this is `true`, messages with a command prefix, messages that @mention her, and active sessions still work. Other ordinary messages can still go to the smalltalk plugin for observation |
| `channels.<channel_id>.default_group_ids` | (integer or string)[] | `[123456789]` | Target groups for `broadcast` / `targeted` schedules that do not set `group_ids`. The online notification also goes here after the active WebSocket connects |
| `timezone` | IANA timezone | `"Asia/Shanghai"` | The timezone used by Scheduler, which runs scheduled tasks, by `context.now()`, and for dates in plugin features |

You can set more than one prefix in `command_prefixes`. An empty list, or a list that contains an empty string, fails validation. In a manifest (the plugin's `plugin.json`), `triggers` contains only command words, without prefixes. Core removes the prefix when it parses a message, then Router matches the command word.

### OneBot communication

All channel adapters share the Core admission queue. The top-level settings `inbound_workers` (default 8) and `inbound_queue_size` (default 200) set the worker and waiting limits. The settings below belong to one OneBot entry such as `channels.qq`. Set its tokens under the same ID in `secrets.json`.

Core reads transport settings, addresses and authentication tokens at startup. Update XiaoQing and OneBot together during a maintenance window when rotating a token.

XiaoQing can receive messages in two ways. For the smallest working configuration for each one, see [configure OneBot](01-getting-started.md#3-configure-onebot):

- **Active WebSocket:** XiaoQing connects to OneBot. Use `enable_ws_client` and `onebot_ws_uri`.
- **Inbound:** OneBot sends messages to XiaoQing over HTTP or WebSocket. Use `enable_inbound_server` and the two listener addresses.

| Field | Type | Example and range | Description |
|---|---|---|---|
| `enable_ws_client` | boolean | `false` | Whether to turn on the active OneBot WebSocket Client |
| `onebot_ws_uri` | absolute URL | `ws://127.0.0.1:11000/ws` | The active WebSocket address, with `ws` or `wss` |
| `onebot_http_base` | absolute URL | `http://127.0.0.1:11001` | The address for sending OneBot HTTP actions, with `http` or `https` |
| `ws_queue_size` | integer | `200`, `1..10000` | The active WebSocket event queue length, and the most events Inbound can keep waiting |
| `enable_inbound_server` | boolean | `true` | Whether to turn on the HTTP/WS Inbound Server |
| `inbound_http_base` | plaintext listener URL | `http://127.0.0.1:12000` | The base address for HTTP `/event`. It must include a port and use the root path |
| `inbound_ws_uri` | plaintext listener URL | `ws://127.0.0.1:12000/ws` | The WebSocket listener address. It must include a port |
| `inbound_ws_max_workers` | integer | `8`, `1..128` | How many workers can process Inbound events at once, and how many WebSocket connections can receive a broadcast at once |
| `inbound_ws_broadcast_timeout_seconds` | number | `5.0`, `0 < value <= 300` | The most time one WebSocket broadcast can take, in seconds |
| `inbound_trusted_tls_proxy` | boolean | `false` | Confirms that a plaintext listener on another network interface is inside a controlled proxy network. See the next section before turning it on |

If you leave them out, both `enable_ws_client` and `enable_inbound_server` are treated as `true`. Active WebSocket also needs an address before it can connect. If you set `"enable_ws_client": true` without `onebot_ws_uri`, validation fails. Inbound needs at least one listener address before it can start. If you leave out both addresses, it does not listen.

Use these rules to set up authentication and replies:

- If HTTP or WebSocket Inbound is on, `channels.qq.inbound_token` in `secrets.json` must be a nonempty string. HTTP and WebSocket share this token, the admission queue, and session ordering.
- An HTTP reporter authenticates with the request header `Authorization: Bearer <inbound_token>`.
- For a standard HTTP report, XiaoQing sends replies through the action API at `onebot_http_base`. The report returns `{}` only after every reply is confirmed as delivered. If even one reply is not confirmed, the report returns HTTP 500. This means that HTTP reporting also needs a working reply channel and its `onebot_token`.
- A development acceptance client can add `X-XiaoQing-Response-Mode: actions` to get the action list directly. The client is then responsible for running those actions.
- OneBot's `secret` / `X-Signature` uses an HMAC signature. The current inbound interface checks only the Bearer token. If you set up only HMAC, the request returns 401.
- Active WebSocket and HTTP actions use `channels.qq.onebot_token` in `secrets.json` for Bearer authentication. If both sides have agreed to use an anonymous connection, set it to an empty string in valid secrets. Leaving this field out also uses an anonymous connection. If the secrets file cannot be read, Core does not fall back to an anonymous connection.

All inbound channels share `inbound_workers` and `inbound_queue_size`. OneBot also applies the following limits.

- **Inbound** accepts at most `inbound_workers + inbound_queue_size` events, including events being processed and those waiting. That is 208 with the example values. Events from the same private user run one by one in the order they were accepted. So do events from the same user in the same group. Other sessions share workers and run in parallel. Once Inbound is full, it does not process new events. HTTP returns 503, and WebSocket sends a message. Both contain `{"error": "Inbound event queue overloaded"}`.
- **Active WebSocket** limits waiting events per channel, group and sender within the shared capacity. At `ws_queue_size` it drops the oldest waiting event for that conversation and logs `ws.queue.full`. Running work continues. `inbound_ws_max_workers` controls concurrent broadcasts to inbound sockets.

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
4. If the proxy must connect from another container or host, for example across a controlled container network, bind the listener to an address on that controlled network. Set `inbound_trusted_tls_proxy: true`, then configure the host firewall to allow only the proxy.

> [!WARNING]
> `inbound_trusted_tls_proxy` only lets XiaoQing use a plaintext listener on an address that is not loopback. It does not encrypt traffic or check the proxy. Before you turn it on, make sure that the proxy provides TLS and that the firewall allows only the proxy. Otherwise, messages and `inbound_token` travel in plaintext.

### Runtime and data

The following settings take effect at startup.

| Field | Type | Default and range | When it takes effect | Description |
|---|---|---|---|---|
| `max_concurrency` | integer | `5`, `1..1024` | Restart | The most messages Dispatcher can process at once across XiaoQing |
| `data_root` | path string | Example: `"data"`. If omitted, `data/` in the runtime directory | Restart | The root directory for plugin runtime data |
| `enable_plugin_schedules` | boolean | `true` | Restart | Enable scheduled jobs declared by plugins |
| `session_timeout` | number | `300`, `0.001..604800` | Restart | How many idle seconds before a session, a conversation that spans several messages, times out by default |

`data_root` can be relative or absolute. A relative path starts from the runtime directory, which you can set with `--root`. Otherwise, it is the source directory when you run from source, or the current directory with a wheel. If you leave this field out, data goes in `data/` under the runtime directory. Keep the data directory outside the `plugins/` source directory. Each plugin uses `data_root/<plugin_name>/`. Restart the main process after you change it.

> [!WARNING]
> Before you use `--root` for an isolated test, check `data_root` in the test configuration. An absolute path does not follow `--root`. If it points to live data, the test will change that data. We recommend setting it to the absolute path of an isolated directory and checking it before you start.

The process loads plugin code and manifests at startup.

### User scheduled tasks

When someone asks XiaoQing in a private chat to do something later, the task is saved in `data_root/user_schedules.json`. See [User scheduled tasks](03-plugin-development.md#user-scheduled-tasks). Change `user_schedules` to adjust how many tasks each person can have or how often tasks can run. Anything you leave out uses its default. If you add other fields, use the wrong type, or go out of range, validation fails.

| Field | Type | Default and range | When it takes effect | Description |
|---|---|---|---|---|
| `user_schedules.max_per_user` | integer | `10`, `1..100` | Restart | The most tasks one person can have at once, including runs that a task schedules for itself |
| `user_schedules.min_interval_minutes` | number | `10`, `1..10080` | Restart | How many minutes ahead a one-time task must be. Repeating tasks also need at least this long between two runs |
| `user_schedules.max_runs_per_day` | integer | `100`, `1..10000` | Restart | The most runs per day for everyone combined, based on the configured timezone. Once the limit is reached, a repeating task skips that run. A one-time task waits for the next time tasks are put back on the schedule |
| `user_schedules.catch_up_hours` | number | `12`, `0..168` | The next time tasks are put back on the schedule | If XiaoQing was down when a run was due, it catches up the run when it recovers within this many hours. Older runs are not caught up. Tasks are put back on the schedule at startup |

If `enable_plugin_schedules` is `false` at startup, user tasks are not put into the scheduler either. The saved tasks do not change.

### Windows production startup

Change these settings to use another NapCat account or choose the threading layer for MKL, a math library, in the Bot subprocess. The new values take effect the next time you start the monitor chain.

| Field | Example | Accepted values | What it does |
|---|---|---|---|
| `channels.qq.napcat_account` | `"1234567890"` | Empty string or 5–20 decimal digits | The account passed as a positional argument when NapCat starts |
| `mkl_threading_layer` | `"TBB"` | Empty string or up to 64 letters, digits, periods, underscores, and hyphens | Sets `MKL_THREADING_LAYER` for the Bot subprocess |

`scripts/run-bot-monitor.ps1` reads both values before it creates subprocesses. It then runs Python from the current `PATH`. You manage the interpreter and its dependencies in your deployment environment.

To change these values:

1. Double-click `scripts/stop-bot.vbs`. It runs the monitor in `-Stop` mode and stops the monitor, Bot, and NapCat.
2. Wait for the completion message, then save your changes to `config/config.json`.
3. Double-click `scripts/run-bot.vbs` to start again.

During shutdown, a repository-level mutex, a lock shared by processes from the same repository, prevents another instance from starting. The script uses the current repository's script paths and the NapCat executable path to find the right processes. It then stops them and their child processes. It tries up to three times to read a command line through CIM, the Windows process query interface.

If elevated SSH, a scheduled task, or an administrator terminal started the process, the normal desktop script may not be able to read its command line. Windows then shows one UAC prompt. After permission is granted, the stop script checks the PID, process name, and absolute command path again. It stops the process only if they all match.

## Plugin execution settings

Core reads `plugin_execution` at startup. Set individual plugin policies under `overrides.<plugin_name>`.

| Field | Default | Behavior |
|---|---:|---|
| `timeout_seconds` | 60 | Time limit in seconds for waiting and execution. Set to 0 to disable the limit |
| `parallel_limit` | 4 | Maximum simultaneous calls for a parallel plugin. Serial plugins run one call at a time |
| `admission_queue_limit` | 64 | Maximum waiting calls. A value of 0 accepts only calls that can start immediately |
| `drain_timeout_seconds` | 5 | Seconds allowed for plugin work to finish during shutdown |
| `global_sync_queue_limit` | 256 | Shared synchronous-work budget, set at the top level of this section |

A full queue returns a busy response. A timeout cancels the asynchronous call. A synchronous worker releases its slot when its thread exits. Plugins declaring `execution_timeout_exempt` have a default timeout of 0. During shutdown Core stops accepting new calls, drains admitted work and invokes the plugin’s `shutdown(context)`.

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

Validation fails if `logging` contains any other fields, a level name is not uppercase, or `keep_days` is out of range. After startup, find the line `日志系统初始化完成 level=… dir=… keep_days=…` to check which settings are in use. Until the configuration has been read, the process entry writes only to the console, at `INFO` and above. These lines use the normal console format. Once the configuration has been read, Core switches to the outputs you set here.

The only log file is `logs/xiaoqing.log`, in the runtime directory. It rotates at midnight and keeps `keep_days` past files. Logs at `ERROR` and above are also in this file. If standard output is a terminal, console lines are colored by level. If it is redirected to a file or pipe, they are not colored.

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

Console lines do not include `(file:line)`. The second set of square brackets contains the request ID, which connects all the logs for one request. Every message, command run for someone else, and scheduled task run has its own ID. Lines that do not belong to a request show `-`.

The rest of the line is an event name followed by fields. They follow the rules in [logs and metrics in the plugin guide](03-plugin-development.md#logs-and-metrics). Identifiers and labels appear as they are, body text shows only its length and a fingerprint, and credentials are hidden. For exceptions, the log shows the type, location, and attributes such as status codes, but not the message. Newlines and control characters in messages appear as `\n`, `\r`, and `\xNN`. Messages longer than 4000 characters are cut off, with a note that says how many more characters there were.

Logs from third-party libraries do not use `LogEvent`. Core keeps the message template written by the library, then applies the same field rules to the arguments that fill it:

| Argument | What the log shows |
|---|---|
| Numbers and dates | The original value |
| Exceptions | The type name |
| Lists, dictionaries, and other containers | `[N items]` |
| Text and other objects | Its length and a fingerprint |

Arguments passed by position have no key. Even if the text looks like an identifier, the log shows only its length and a fingerprint. Arguments with a key, such as `%(name)s`, follow the rules for that key. For example, when APScheduler skips a run, it writes:

```text
2026-11-17 09:30:12 [WARNING] [-] apscheduler.scheduler: Execution of job "<45ch #25c1a32c>" skipped: maximum number of running instances reached (1)
```

The processed arguments may no longer fit the template. For example, `%d` expects a number but may receive text with a fingerprint. The log then shows the original template followed by ` <arguments do not match the format>`. If the library did not pass any arguments, the message appears as it was written.

If a log includes an exception, a traceback follows. This shows the calls that led to the error. Each exception in the chain has its own block, with up to 48 of the innermost calls shown as `file:line in function`. If outer calls are left out, a line with `…(+N earlier frames)` appears first. Each block ends with the exception type and attributes such as its status code, for example `core.sdk.ai.AIRequestError (status=504)`.

File locations use relative paths within the project, third-party package, or standard library, so they do not show directories on your machine. Exception messages may contain message text or credentials, so they are never logged. Each traceback keeps up to 8000 characters. If it is longer, it is cut off with a note that says how many more characters there were.

### Uncaught exceptions and output failures

If no code handles an exception, Core also records it as a normal log event. When there is an exception, the event includes `error=…` fields and the traceback described above:

| Event | Logger and level | When it appears |
|---|---|---|
| `process.uncaught` | `core.shared.log`, CRITICAL | An exception in the main thread was not handled |
| `thread.uncaught thread=<thread name>` | `core.shared.log`, ERROR | An exception in another thread was not handled |
| `process.unraisable` | `core.shared.log`, ERROR | An exception, such as one in a destructor or during garbage collection, could not be passed to the caller |
| `asyncio.unhandled kind=<kind> task=<task name>` | `asyncio`, ERROR | No code handled an exception in the event loop. `kind` is `task_exception`, `future_exception`, `callback_exception`, `pending_task_destroyed`, `unclosed_resource`, or `other`. If there is no exception, `error` is left out |

Thread and task names appear only if they are simple identifiers. If startup or the running process ends with an exception, the process entry logs one CRITICAL `process.failed` event and exits with code 1.

If the disk is full or another process is using the log file, Core may not be able to write logs. In this case, it writes one line of diagnostics to standard error, without the contents of the original log. For example, if log rotation is blocked at midnight on Windows, you see:

```text
2026-11-17 00:00:03 [ERROR] [-] core.shared.log: log.output_failed handler=file stage=rollover error=PermissionError error.at=core/shared/log.py:700 error.errno=13 error.winerror=32
```

`handler` is `console` or `file`. `stage` is `write` or `rollover` (log rotation). The first failure for each output and stage appears immediately. After that, there is at most one line per minute. `suppressed` shows how many failures were left out in between.

If rotation fails, Core still tries to write the log to the current file. It tries rotation again with the next log. The Windows production startup chain also saves standard error to `logs/bot-monitor-error.log`, where you can check these diagnostics.

## AI/VLM registry

Keep one set of model definitions in `config/config.json` and a key per provider in `config/secrets.json` under `ai.providers.<name>.api_key`. Restart the application to load file edits.

- `ai.providers` stores connection settings. `ai.models` gives each model a profile name.
- `ai.chains` names a list of profiles in the order Core should try them. Changing a chain updates every route that references it.
- `plugins.<name>.ai.routes` chooses a profile or chain for each task. Plugins keep their own sampling, timeout and retry defaults.

This example shares `general` between chat and memory. The agent uses `interactive` for both task execution and triage.

```json
{
  "ai": {
    "providers": {
      "openai": {"api_base": "https://api.openai.com/v1", "max_tokens_field": "max_completion_tokens"},
      "deepseek": {"api_base": "https://api.deepseek.com"},
      "zhipu": {"api_base": "https://open.bigmodel.cn/api/paas/v4"}
    },
    "models": {
      "gpt-terra": {"provider": "openai", "model": "gpt-6.1-terra", "modalities": ["text", "image"], "request_defaults": {"reasoning_effort": "none"}},
      "deepseek-flash": {"provider": "deepseek", "request_defaults": {"thinking": {"type": "disabled"}}},
      "glm-5.2": {"provider": "zhipu"}
    },
    "chains": {
      "general": ["gpt-terra", "deepseek-flash", "glm-5.2"],
      "interactive": ["gpt-terra", "deepseek-flash"]
    }
  },
  "plugins": {
    "xiaoqing_chat": {"ai": {"routes": {"chat": "general", "reasoning": "general"}}},
    "xiaoqing_memory": {"ai": {"routes": {"reasoning": "general"}}},
    "xiaoqing_agent": {"ai": {"routes": {"agent": "interactive", "triage": "interactive"}}}
  }
}
```

### Provider

A provider is a service that hosts a model API. Change these fields to use another address, proxy, or API field:

| Field | Type | Default | Rule |
|---|---|---|---|
| `api_base` | absolute HTTP(S) URL | required | Include the full scheme and host. Do not include credentials, a query, or a fragment |
| `endpoint_path` | absolute URL path | `/chat/completions` | Must start with `/` and have no query or fragment |
| `proxy` | absolute HTTP(S) URL or empty string | `""` | An optional proxy used only for this provider |
| `max_tokens_field` | `max_tokens` or `max_completion_tokens` | `max_tokens` | The field this API uses for the output token limit. Current OpenAI models accept only `max_completion_tokens`. Always use `max_tokens` in routes. Core changes it to this field when it sends a request |

### Model

Under `models`, name each model you want to use. Follow the upstream API's documentation to fill in these fields:

| Field | Type | Rule |
|---|---|---|
| `provider` | string | A name from `config.ai.providers` |
| `model` | string | Upstream model name. Defaults to the profile name |
| `modalities` | string[] | Defaults to `["text"]`. Declare a nonempty list of `text`, `image` or `audio` for other inputs |
| `request_defaults` | object | Extra fields sent with every request to this model, such as one that turns off thinking. Do not put `model`, `messages`, `stream`, sampling settings, or tool fields here |
| `fixed_sampling` | bool, default `false` | Set this to `true` if the model uses fixed sampling and does not accept `temperature` / `top_p`. Core will not send either field |

You usually need to define each upstream model only once. If you need two fixed ways to use it, give it two names. For example, one can turn thinking on and the other can turn it off.

### Plugin route

A route accepts a profile name, a chain name, or an inline list such as `["deepseek-flash", "glm-5.2"]`. Chains contain distinct model profiles. Keep chain names separate from profile names and list profiles directly, with the primary model first. Core validates each selected profile against the task input types.

To override a task setting, place the same selection under `models` in an object. In this example only `reasoning` changes the per-request timeout.

```json
{
  "routes": {
    "chat": "general",
    "reasoning": {"models": "interactive", "timeout_seconds": 20},
    "vision": "gpt-terra"
  }
}
```

If a route is an object, you can use the fields below. For each value, Core first uses what the route says in the main configuration, then the plugin's default, then the Core default in this table:

| Field | Core default and range | Description |
|---|---|---|
| `models` | Required | A profile name, shared chain name, or nonempty ordered list of profiles |
| `temperature` | optional, `0..2` | Sampling temperature for this route |
| `top_p` | optional, `0..1` | The cumulative probability limit for nucleus sampling |
| `max_tokens` | optional, `1..1000000` | The output token limit |
| `timeout_seconds` | `30`, `0.1..600` | How long one upstream request can take |
| `total_timeout_seconds` | `max(timeout, 60)`, `0.1..1800` | The total time allowed, including retries and backup models |
| `max_retry` | `1`, `0..10` | The most retries for each model |
| `retry_interval_seconds` | `0.5`, `0..60` | How long to wait before the first retry. Later waits increase exponentially |
| `fallback_on` | Core default error set | Which error types cause Core to try the next model |
| `request_defaults` | `{}` | Extra fields to add to each request on this route |

Plugins set their defaults in code with `declare_route_defaults`. The bundled plugins use these values:

| Plugin route | Purpose | temperature / top_p | max_tokens | Request / total timeout (s) | Retries |
|---|---|---|---|---|---|
| `xiaoqing_chat.chat` | Replies | 0.8 / 0.6 | 768 | 15 / 60 | 1 |
| `xiaoqing_chat.reasoning` | Memory retrieval, summaries, expression learning, life-record extraction | 0.6 / 0.9 | 2048 | 15 / 45 | 1 |
| `xiaoqing_chat.vision` | Image reading | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_agent.agent` | Task execution | 0.2 / — | — | 180 / 600 | 1 |
| `xiaoqing_agent.triage` | Triage | 0.1 / — | — | 15 / 20 | 1 |
| `xiaoqing_agent.vision` | `read_image` on local images | 0.2 / — | 800 | 20 / 60 | 1 |
| `xiaoqing_life.reasoning` | Digest, research, wind-down, video segment summaries, and the write-up after watching | 0.6 / 0.9 | 2048 | 30 / 120 | 1 |
| `xiaoqing_life.vision` | Meme image check, video screenshot descriptions | 0.2 / 0.9 | 800 | 20 / 60 | 1 |
| `xiaoqing_life.transcription` | Video speech transcription | — / — | — | 45 / 100 | 1 |
| `xiaoqing_memory.reasoning` | Nightly consolidation: notes, pages, verification | 0.3 / 0.9 | 3000 | 60 / 180 | 1 |
| `pendo.parse` | Natural-language parsing | 0.3 / — | 1000 | 30 / 60 | 1 |
| `xiaoai.plan` | Mi Home action planning | 0 / — | 1600 | 25 / 28 | 0 |
| `ads_paper.summary` | Paper summaries | 0.7 / — | 1200 | 60 / 90 | 0 |

### How chat and the agent use routes

Each time XiaoQing Chat loads its settings, it checks these route settings and creates a typed runtime snapshot. This table shows which route chat and the agent use:

| What needs to be done | Route |
|---|---|
| Everyday replies | Chat's `chat` |
| Memory retrieval, summaries, and expression learning | Chat's `reasoning` |
| Understanding images | Chat's `vision` |
| Running an Agent task | The Agent's `agent` |
| Deciding whether the user wants to chat or get something done | The Agent's `triage`, or `agent` if it is not set |
| The Agent's `read_image` | The Agent's `vision` |

Normal calls use the route settings. If you send `/xc model default`, Chat automatically uses the first available model in `routes.chat`. If a user asks for a long response, Chat raises the output token limit and timeout. If image analysis is cut off because the output is too long, Chat raises its token limit. Optional work and the Agent task as a whole still have their own time limits.

Persona, memory, and chat participation settings are in `plugins/xiaoqing_chat/config/xiaoqing_config.json`. Put `temperature`, `top_p`, `max_tokens`, foreground and background timeouts and retries, and image request settings in the matching route. Deep chat also uses the chat route's sampling settings. The order of models in the route decides the default model. If these AI fields or an `ai` registry appear in the behavior file, loading fails with an error that tells you where to put them in the main configuration.

To see the exact call settings, set `{"core.sdk.ai": "DEBUG"}` in `logging.levels`, restart, and look for `ai.request.settings` in the logs. It shows the route and model profile used, sampling values, output token limit, timeout for one request, and number of retries and retry interval. It includes only these call settings, never API keys or message text.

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

Each API key goes in `secrets.ai.providers.<provider_name>.api_key`. When Core builds a request, it starts with the model's `request_defaults`. Fields with the same name in the route's `request_defaults` replace them. Core then uses the route's sampling settings and output limit. If a call provides its own values, Core uses those instead.

AI Service first calls the first model in the route that has an API key. The error type decides whether it retries the same model or tries another one:

| Error type | Does it retry the same model? | Does it try the next model by default? |
|---|---|---|
| `transport`, `timeout`, `rate_limit`, `server_error`, `invalid_response`, `empty_response` | Yes, up to `max_retry` times | Yes, after the retries run out |
| `model_unavailable` | No | Yes |
| `request_timeout`, `conflict` | Yes, up to `max_retry` times | No. Add the type to `fallback_on` if you want this |
| Authentication, permission, request-parameter, and configuration errors | No | No. The error goes straight to the plugin that made the call |

`total_timeout_seconds` covers the whole model chain, including waits between retries and calls to backup models.

A model is temporarily unavailable if its provider has no credentials, `api_key` is missing, or the key is empty or contains only spaces. Before it sends a request, Core skips these models in order. Model lists also show only available models. If you pin a model without a key, or if no model in the route has a usable key, the call returns a configuration error.

Core checks model settings when it uses a route. A bad address, undefined model name, or API key of the wrong type causes a configuration error for that call. If any model in the route does not support the input type needed, the call also fails. Core does not skip that model.

## Plugin configuration namespaces

Each plugin has its own place for settings, so fields with the same name do not affect other plugins. Public settings go in:

```text
config.plugins.<plugin_name>
```

Tokens, passwords, and other sensitive settings go in:

```text
secrets.plugins.<plugin_name>
```

For example, to set `plugins.chat.daily_user_limit` in `config.json`, put a `chat` object inside `plugins`, then put `daily_user_limit` inside `chat`. Every "path" below follows the JSON structure in this way. Unless otherwise noted, it goes in `config.json`. Plugins read the new public settings after a restart. If a table gives another time for a setting to take effect, use the time in the table.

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
| `plugins.minecraft.servers.<profile>` | To connect to a Minecraft server, set `host`, `port`, and `log_file`. Put the RCON password in `secrets.plugins.minecraft.<profile>` |
| `plugins.xiaoqing_chat.<field>` | To change a field from `xiaoqing_config.json` for this deployment only. The settings are merged at each level |

When you sync with `scripts/sync_to_remote.sh`, your local `config/config.json` replaces the one on the deployment host. If a schedule's `group_ids` is missing from your copy, the schedule does not stop. It sends to the groups in `plugin.json`. If no groups are set there either, it sends to `default_group_ids`.

To help prevent this, the sync script first uses read-only SSH access to get `config/config.json` and each plugin's `plugin.json` from the deployment host. It then runs `scripts/check_schedule_targets.py` to work out which groups each delivering schedule would reach on both sides. It checks only the manifest settings that decide the targets: the plugin name, whether the plugin is enabled, and its schedules. Even if other fields in an older version no longer meet the new version's rules, the script can still compare the targets.

> [!WARNING]
> `--apply` overwrites public settings on the deployment host and removes obsolete source files. Stop XiaoQing during maintenance, sync the complete files and restart the process.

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
| `plugins.smalltalk_provider` | `"xiaoqing_chat"` | ID of the loaded chat provider. Omission selects the `default_chat` role. Ordinary chat stays silent if the selected provider is unavailable. |

### Chat and Pendo

Use Chat's limits to control how many successful calls users can make each day. Change Pendo's settings to start its Web console, use a different listener address, or choose the models that understand natural language.

| Path | Example | Description |
|---|---|---|
| `plugins.chat.daily_user_limit` | `20` | The most successful calls each user can make per day, `1..1000000` |
| `plugins.chat.daily_global_limit` | `100` | The most successful calls all users can make per day in total, `1..1000000` |
| `plugins.pendo.web_enabled` | `true` | Whether the Web service starts with Pendo |
| `plugins.pendo.web_host` | `"127.0.0.1"` | Web listener host |
| `plugins.pendo.web_port` | `12001` | Web listener port, `1..65535` |
| `plugins.pendo.web_session_cookie_secure` | `false` | Whether to add Secure to browser session cookies. This tells browsers to send the cookie only over a secure connection. Set it to `true` when you deploy with HTTPS |
| `plugins.pendo.web_demo_enabled` | `false` | Whether to turn on the Web demo space |
| `plugins.pendo.ai.routes.parse` | profile, chain or list | The models used to turn natural language into structured content, such as events and to-dos |

Pendo checks its five Web settings together. Once they pass, it applies them in a new revision so that old and new values never mix. If `web_host` or `web_port` changes, Pendo stops the Web server it started, then starts it at the new address.

> [!WARNING]
> Pendo Web refuses to start if `web_host` is not a loopback address and `web_session_cookie_secure` is `false`. For access over a local network or the public internet, use a TLS reverse proxy and set `web_session_cookie_secure` to `true`. This setting does not encrypt the connection.

A login code is valid for 7 days and can be used only once. The browser session also lasts 7 days after login. A Widget token is valid for 365 days. For authentication, demo mode, and data directories, see [Pendo Web (Chinese)](../../plugins/pendo/README.md#web-控制台).

### ADS Paper and XiaoQing Chat AI

To choose different models for paper summaries, chat replies, or other tasks, change the matching route:

| Path | Description |
|---|---|
| `plugins.ads_paper.ai.routes.summary` | The route used for AI paper summaries from `/paper summarize` |
| `plugins.xiaoqing_chat.ai.routes.chat` | The route used for main replies |
| `plugins.xiaoqing_chat.ai.routes.reasoning` | The route used for background analysis |
| `plugins.xiaoqing_chat.ai.routes.vision` | The route used to understand images. Its models must support the `image` modality |
| `plugins.xiaoqing_chat.ai.model_aliases` | Optional short names for `/xc model`, each mapped to a model name. Without them, model names are used directly |

Each of XiaoQing Chat's four routes has its own model order. Their default call settings are in [plugin route](#plugin-route).

Behavior, chat participation, memory, and expression settings are in `plugins/xiaoqing_chat/config/xiaoqing_config.json`. You can also put them in `config.plugins.xiaoqing_chat`. The settings are merged at each level, and values from config take priority. For what each group does, see [XiaoQing Chat configuration (Chinese)](../../plugins/xiaoqing_chat/README.md#行为配置).

### XiaoQing Agent

If you want XiaoQing to carry out tasks for people, turn on Agent and give it a model that supports tool calls. Agent is off by default. Everyone can use it, but their own permissions decide what it can do for them. If tasks take too long or too many run at once, adjust the time and concurrency settings:

| Path | Default | Description |
|---|---|---|
| `plugins.xiaoqing_agent.enabled` | `false` | Turns Agent on or off. When it is off, `xiaoqing_chat` replies normally, as if Agent were not installed. The change takes effect after a restart |
| `plugins.xiaoqing_agent.ai.routes.agent` | Required | The route that carries out tasks. Its models must support `tools` calls |
| `plugins.xiaoqing_agent.ai.routes.vision` | Optional | Used by `read_image` to view images. It also turns images into text for task models that support only text. Its models must declare support for `image` |
| `plugins.xiaoqing_agent.ai.routes.triage` | Reuse `agent` | The route that decides whether someone wants to chat or get something done. Use a fast model with thinking turned off |
| `plugins.xiaoqing_agent.inline_wait_seconds` | `12` | How long the current turn waits. At the deadline the turn ends quietly. When the task finishes, XiaoQing sends the result to the original chat |
| `plugins.xiaoqing_agent.task_timeout_seconds` | `1800` | How many seconds one task can run |
| `plugins.xiaoqing_agent.max_steps` | `40` | How many times one task can call a model |
| `plugins.xiaoqing_agent.max_admin_tasks` | `3` | How many tasks can run at once for all Bot administrators in total |
| `plugins.xiaoqing_agent.max_member_tasks` | `4` | How many tasks can run at once for everyone else in total. If set to `0`, only Bot administrators can use Agent |
| `plugins.xiaoqing_agent.max_tasks_per_member` | `1` | How many tasks each person can run at once, not counting administrators |
| `plugins.xiaoqing_agent.approval_hours` | `24` | If nobody is present when a scheduled task runs, it saves any action that needs the owner's approval. This is how many hours they have to approve it before it expires (1–168) |

Agent uses the command permissions of the person who started the task, and checks each command separately:

- Python, Shell, and file operations follow the permissions for `/shell`.
- SSH follows the permissions for `/ssh`.
- Codex follows the permissions for `/codex`.

In `plugin.json`, these three commands are limited to Bot administrators. When a task scheduled in private chat is due, XiaoQing checks what the owner can do at that moment. It does not use the permissions they had when they created the task. Set limits on the number and interval of tasks in Core's [`user_schedules`](#user-scheduled-tasks). For every setting, tool, and data directory, see [XiaoQing Agent (Chinese)](../../plugins/xiaoqing_agent/README.md#开启).

### XiaoQing Life

This plugin gives XiaoQing her own online life. To let her browse, watch videos, and draw travel postcards, turn on `enabled` and set up the `reasoning` route. Her simulated life is off by default, but the observatory website still starts with the plugin. If she costs too much to run or is too active, change her daily limits:

| Path | Default | Description |
|---|---|---|
| `plugins.xiaoqing_life.enabled` | `false` | Turns her online life on or off. When it is off, scheduled tasks do nothing, `life.turn_context` returns `None`, and chat behaves as if the plugin were not installed |
| `plugins.xiaoqing_life.ai.routes.reasoning` | Required | The route used to digest, research, and organize content, and to write a bedtime journal. Without it, a browsing attempt only records "model not configured" and waits before trying again |
| `plugins.xiaoqing_life.ai.routes.vision` | None | Checks whether memes are safe and describes video screenshots. Without it, she does not collect memes and uses only subtitles and text from videos |
| `plugins.xiaoqing_life.ai.routes.transcription` | None | Turns speech in parts of videos without subtitles into text. It uses an OpenAI-compatible `/audio/transcriptions` endpoint, and the model must declare support for the `audio` modality. Without it, speech is not transcribed |
| `plugins.xiaoqing_life.seed_interests` | 21 starting interests | Her main interests. Half of her interest-based searches use them. The code does not read her persona card, so keep this list in line with the hobbies under "喜好与口味" (likes and tastes) in the `xiaoqing_chat` persona card. When you change those hobbies, change this list too |
| `plugins.xiaoqing_life.max_watch_requests_per_day` | `5` | How many videos requested by friends she can start watching each day |
| `plugins.xiaoqing_life.max_watch_llm_calls_per_day` | `65` | The daily limit on model calls for videos requested by friends, including the summary after watching. It is separate from `max_llm_calls_per_day`. Each call is counted before it starts and still counts if it fails. The default allows for 5 videos at about 13 calls each |
| `plugins.xiaoqing_life.max_sessions_per_day` | `5` | How many times she can browse in one of her days. Her day starts at 05:00 in the configured timezone. Videos requested by friends do not count |
| `plugins.xiaoqing_life.max_llm_calls_per_day` | `60` | The daily limit on model calls for her own activities, including browsing, winding down before bed, and segments selected in seconds with `/life watch`. Each call is counted before it starts and still counts if it fails. Videos requested by friends have a separate limit. An administrator's `/life watch <link> all` does not count toward either limit. With the defaults, the two limits add up to at most 125 calls a day |
| `plugins.xiaoqing_life.browse_when_busy` | `false` | Whether she can take a quick look online when her routine says she is busy |
| `plugins.xiaoqing_life.blocked_keywords` | `[]` | Extra words that cause content to be discarded, in addition to the built-in list |
| `plugins.xiaoqing_life.web_port` | `12002` | The observatory's listener port, `1..65535`. It listens only on `127.0.0.1`. A change takes effect at the next process start |
| `plugins.xiaoqing_life.travel_enabled` | `true` | Whether to ask Codex to draw a travel postcard each day. Nothing is drawn if `enabled` is off |

To choose how chat uses these experiences, change `life.enable_online_life`, `life.online_life_timeout_seconds`, `life.enable_life_memes`, `life.enable_life_share`, and `life.enable_watch_requests` in the `xiaoqing_chat` behavior settings. For every setting, command, and data directory, see [XiaoQing Life (Chinese)](../../plugins/xiaoqing_life/README.md#开启). For the website's pages and travel postcards, see [XiaoQing's observatory (Chinese)](../../plugins/xiaoqing_life/README.md#小青观测站).

### XiaoQing Memory

XiaoQing Memory gives chat, Agent, and her online life the same long-term memory. It is on by default. Change these settings to turn memory off, choose another model to organize it, or adjust when that work runs and how much it costs:

| Path | Default | Description |
|---|---|---|
| `plugins.xiaoqing_memory.enabled` | `true` | Turns memory on or off. When it is off, `memory.*` services return `None`. Chat, Agent, and her online life still work, but have no long-term memory |
| `plugins.xiaoqing_memory.ai.routes.reasoning` | none | The route used to organize memories at night. Without it, the plugin only records and recalls them |
| `plugins.xiaoqing_memory.event_keep_days` | `365` | How many days to keep raw records. Expired records are deleted a full month at a time |
| `plugins.xiaoqing_memory.night_start` / `night_end` | `"02:00"` / `"05:00"` | When to start and stop organizing memories at night, in the configured timezone |
| `plugins.xiaoqing_memory.backlog_trigger_events` | `150` | How many new records must be waiting before memories are also organized outside the hours above |
| `plugins.xiaoqing_memory.max_llm_calls_per_day` | `16` | How many model calls can be used to organize memories each day. Each call is counted before it starts and still counts if it fails |

For other limits and how long data is kept, see [XiaoQing Memory (Chinese)](../../plugins/xiaoqing_memory/README.md#配置字段).

### XiaoQing Companion

If you want XiaoQing to start relevant conversations with a person or in a group, turn on their companion ledger. Each person and group has one, and all are off by default. If too many items build up, change the two limits:

| Path | Default | Description |
|---|---|---|
| `plugins.xiaoqing_companion.default_on` | `[]` | Ledgers that are on by default, written as `u-2-qq-gezdg` / `g-2-qq-gq2tm`. Put them only in your local configuration. If someone has set the switch for their ledger, their choice is used. An invalid scope logs a `config.default_on_invalid` warning |
| `plugins.xiaoqing_companion.max_inbox_offers` | `30` | How many unspoken items one ledger can keep. When it is full, the lowest-ranked item is removed |
| `plugins.xiaoqing_companion.max_offers_per_source_per_day` | `10` | How many items one plugin can have added to the same ledger in the last 24 hours. This includes items XiaoQing has already mentioned and items she has not mentioned yet |

For how to turn ledgers on or off, use commands, and add items from plugins, see [XiaoQing Companion (Chinese)](../../plugins/xiaoqing_companion/README.md). XiaoQing starts private chats only with people whose ledgers are on. In the chat behavior settings, `proactive.private_daily_budget` sets how many times she can do this each day. `proactive.private_min_interval_minutes` sets the shortest gap between attempts. See [XiaoQing Chat's proactive settings (Chinese)](../../plugins/xiaoqing_chat/README.md#主动开口).

When a ledger gets a high-priority item or one due soon, chat checks within a minute whether it can start talking in that conversation. This is done by `xiaoqing_chat.urgent_proactive`, a `targeted` schedule that runs every minute.

Like other schedules, it uses its own ID to find the target groups. It first reads `plugins.xiaoqing_chat.schedules."xiaoqing_chat.urgent_proactive".group_ids`. If that is not set, it uses `default_group_ids`. If you set `group_ids` for the regular `xiaoqing_chat.proactive` schedule, use the same list here so both schedules work in the same groups:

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

These plugins can add items to a ledger:

| Plugin | What it adds |
|---|---|
| `arxiv_filter` | Papers selected each day |
| `ads_paper` | New citations, new papers on topics the user follows, and upcoming deadlines |
| `codex` | The daily arXiv summary |
| `pendo` | Due events and to-dos, and the daily briefing |
| `github` | Popular projects from the daily Trending page that match your keywords |
| `apod` | The daily astronomy picture |
| `twitter` | New fun images |

These plugins only add items to ledgers. If a ledger is off or `xiaoqing_companion` is not installed, their own notifications and commands still work. Use these settings to choose which ledgers get each item and which tags the items have:

| Path | Default | Description |
|---|---|---|
| `plugins.arxiv_filter.offer_scopes` | `[]` | Which other ledgers get the daily papers. Target groups for the scheduled push, and people or groups that have given feedback on papers, are included automatically |
| `plugins.arxiv_filter.offer_keywords` | 20 built-in keywords | If one of these words is in a paper's title, it is added to the item's `tags`. Only whole words match. Capital letters do not matter, and an optional s at the end also counts. If you set this list, it replaces all the defaults. Keywords longer than 24 characters are ignored. See [arXiv Filter (Chinese)](../../plugins/arxiv_filter/README.md#论文反馈与主动素材) for the default list |
| `plugins.github.offer_scopes` | `[]` | Which ledgers get the first two popular projects that match your keywords. The `github_offers` schedule runs daily at 09:30. If this list is empty, it does not get the Trending page |
| `plugins.github.offer_keywords` | `["ai", "llm", "agent", "python"]` | Words to look for in a project's name, description, or language. The matching rules are the same as for paper keywords above. Matching words are added to `tags`. Keywords longer than 24 characters are ignored |
| `plugins.apod.offer_scopes` | `[]` | Which ledgers get the picture and its local cached copy when the daily 13:30 schedule gets an image. Using `/apod` yourself does not add an item |
| `plugins.twitter.offer_scopes` | `[]` | After each check for new images, which ledgers get the latest one and its local cached copy. Each ledger gets at most one a day |

Use private or group ledger scopes such as `u-2-qq-gezdg` and `g-2-qq-gq2tm`, and put them only in your local configuration. If a scope is invalid, the ledger does not accept the item and a `companion.offer_rejected` warning is logged.

### QingSSH

If remote commands often time out, or QQ messages are too long or sent too quickly, change the public settings under `plugins.qingssh`. To keep more of the full output, change the archive limits.

QQ batches output by time or message length and reserves one message for the final status. When the head preview or message count reaches its limit, the final message reports truncation and the archive result.

| What to change | Fields and example values | What they do |
|---|---|---|
| Commands | `command_timeout_seconds=30` | How many seconds one remote command can run. `0` means there is no limit, and an administrator must stop it |
| Actions | `delivery_max_actions=6` | How many messages (actions) one result can use |
| Text | `delivery_max_text_chars=10000`, `delivery_max_message_chars=1800` | Text limits for one complete result and for one message |
| Head/tail preview | `delivery_head_chars=6000`, `delivery_tail_chars=2000` | How much of the beginning and end to show when output is too long |
| Delivery | `delivery_send_interval_seconds=0.35`, `delivery_send_timeout_seconds=5` | How long to wait between messages, and for each message to be sent |
| Archives | `archive_max_bytes=67108864`, `archive_tail_bytes=1048576`, `archive_retention_files=20` | The maximum size of each archive, how many bytes to keep from the end if it is larger, and how many archives to keep |

Other data is stored in different places. Make sure your backup includes all of it:

| Data | Where it is stored | How to change it |
|---|---|---|
| Server index: host, port, username, authentication method, and private key path | `data/qingssh/servers.json` | Use administrator commands such as `/ssh add` and `/ssh remove` |
| Password | In the plugin's secret store. The server index contains only its `password_ref` | An administrator adds it with `/ssh add` in private chat. It is removed when the server is removed |
| Private key | A local file at the `key_path` in the server index | You manage this file yourself |
| Host key, used to confirm the server's identity | `~/.ssh/known_hosts` for the current system user | An administrator checks the fingerprint through a trusted source, then adds or updates it by hand |
| Host and jump server settings from `~/.ssh/config` | `~/.ssh/config` for the current system user | Edit the file yourself, then read it with `/ssh import` or `/sshconfig` |

> [!WARNING]
> If a server has no host key record, or its key does not match the record, QingSSH refuses the connection. It never adds a fingerprint automatically. Do not trust a fingerprint just because it is the first one you received.

If QingSSH cannot read `servers.json`, it stops further writes so that empty data cannot replace the original file. Fix the file, then restart XiaoQing. For the connection settings, see [QingSSH configuration (Chinese)](../../plugins/qingssh/README.md#服务器配置).

### Codex

Change `plugins.codex` to run more jobs at once, let them run longer, or change output, image, and permission settings.

> [!WARNING]
> `sandbox="danger-full-access"` lets Codex CLI use all file system permissions available to the Bot account. `approval_policy="never"` means it does not ask for approval before taking an action. Before you use both, make sure jobs can have all of the Bot account's permissions, and restrict who has administrator access.

| What to change | Fields and example values | What they do |
|---|---|---|
| Queue | `max_parallel_jobs=2`, `per_session_queue_limit=10` | How many jobs can run at once overall, and how many can wait in each session |
| Process | `spawn_timeout_seconds=30`, `job_timeout_seconds=3600` | How long to wait for the CLI to start, and how long one job can run |
| Output | `max_stdout_bytes`, `max_stderr_bytes`, `max_json_line_bytes`, `max_final_output_bytes` | Size limits for stdout, stderr, each JSONL line, and the final result |
| Delivery | `max_delivery_text_chars=60000`, `max_delivery_images=10` | How many characters of text and how many images can be sent to Delivery |
| Checking files made by a job | `artifact_scan_max_entries=5000`, `artifact_scan_max_depth=8` | How many files and folders to check, and how many folder levels to enter |
| Images | `max_image_artifacts`, `max_image_bytes`, `max_image_total_bytes`, `max_image_pixels`, `max_image_frames` | How many images there can be, their individual and total size limits, and their pixel and frame limits after decoding |
| Sandbox, which restricts where a job can run and what it can access | `sandbox="workspace-write"` | Use `read-only`, `workspace-write`, or `danger-full-access` |
| Approval | `approval_policy="never"` | Use `untrusted`, `on-failure`, `on-request`, or `never` |
| Repository | `skip_git_repo_check=true` | Whether to skip Codex CLI's check for a Git repository |
| Travel postcards | `travel_model=""` | The model used to draw travel postcards for `xiaoqing_life`. Leave it empty to use the CLI's default model |

For working directories, allowed folders, how long data is kept, the emergency disk limit, and arXiv summary sessions, see [Codex configuration (Chinese)](../../plugins/codex/README.md#基础配置).

### Shell and Smalltalk

To use commands such as `ls` and `grep` on Windows, change Shell from `direct` to `git-bash` and set the path to the program. Change `voice_probability` if you want to turn some smalltalk text into speech.

| Path | Example | Description |
|---|---|---|
| `plugins.shell.terminal.backend` | `"direct"` | `direct` uses `create_subprocess_exec` to start an external program directly. `git-bash` gives the full command to Git Bash |
| `plugins.shell.terminal.executable` | Absolute Git Bash path | The program used by `git-bash` |
| `plugins.smalltalk.voice_probability` | `0` | The chance that plain-text smalltalk is turned into speech, `0..1` |

Set the list of allowed Shell commands, how to combine it with the default list, and the timeout in `secrets.plugins.shell`. Both methods check the allowed-command list and high-risk patterns before they start a command. For all limits and fields, see [Shell configuration (Chinese)](../../plugins/shell/README.md#终端配置). For settings and data locations for all 36 plugins, see the [plugin manual](09-plugins.md).

## Secrets

Change `config/secrets.json` when you connect a new service, replace a key, or change administrators. Find the field in these tables, then follow the steps in [applying configuration changes](#applying-configuration-changes).

Core uses these top-level fields:

| Field | What it is for |
|---|---|
| `channels.qq.inbound_token` | Bearer token for HTTP/WS Inbound |
| `channels.qq.onebot_token` | Bearer token for active WebSocket and HTTP actions |
| `admin_user_ids` | Bot administrator account IDs |
| `ai.providers.<name>.api_key` | API key for an AI provider |
| `plugins.<name>` | Private credentials for a plugin |

Follow these rules:

- If Inbound listeners are on, use a nonempty high-entropy `inbound_token`, which means a random value that is long enough to be hard to guess.
- Keep `onebot_token` the same as the token in OneBot. If both sides have agreed to connect anonymously, leave it empty in both places.
- Core checks the linked owner for administrator access. `admin_user_ids` accepts account IDs such as `["qq:123456789", "telegram:987654321"]`. The command validates the full account list before saving it.

The example secrets file includes these plugin fields:

| Namespace | Fields | What they are for |
|---|---|---|
| `plugins.flickr` | `api_key` | Flickr App Garden public read-only API key |
| `plugins.wolframalpha` | `appid` | Wolfram\|Alpha App ID |
| `plugins.voice` | `subscription_key`, `region`, `voice_name`, `style`, `role`, `proxy` | Azure Speech credentials, voice settings, and proxy |
| `plugins.chat` | `token`, `bot_id`, `proxy` | Coze API credentials and proxy |
| `plugins.twitter` | `user_id`, `headers.authorization`, `cookies`, `proxy`, `max_pages` | Identity, session, and page limit used to fetch X/Twitter |
| `plugins.signin.yingshijufeng` | `app_id`, `kdt_id`, `access_token`, `sid` | Yingshijufeng's Youzan sign-in credentials |
| `plugins.ads_paper` | `ads_token` | SciX API token. SciX is the successor to NASA ADS, and existing ADS tokens still work |

QingSSH's `/ssh add` saves passwords in its own secret namespace and removes them when you remove the server. Shell and Codex can read settings from their secret namespaces, but have no commands that manage those settings. If `secrets.plugins.codex` and the public settings have a field with the same name, Codex uses the value from secrets. For all fields, see each plugin's README.

In production, use random high-entropy tokens. Protect the secrets file with file permissions, a backup policy, and limits on who can access the host. You can also use a reverse proxy to restrict sources, limit the request rate, and add another layer of authentication.

## Applying configuration changes

Administrators can update an existing secret in a private chat. Restart the service after editing configuration or plugin files. `/reload` displays a restart reminder.
### Change an existing secret

You can change one existing secret in a QQ private chat without editing the file. This example changes the Flickr API key:

1. Use an administrator account account to send XiaoQing a private message. Check which fields exist. For groups of settings, only field names are shown. Individual values are hidden:

   ```text
   /get_secret plugins.flickr
   ```

2. Enter the new value:

   ```text
   /set_secret plugins.flickr.api_key replace-with-new-key
   ```

3. If you receive `✅ 已更新 plugins.flickr.api_key` and a hidden version of the new value, the update succeeded. Core locks the settings, writes the file, and publishes a new revision right away. You do not need to send `/reload`.

4. Use the feature that needs this key to check that the new value works.

You can use `/set_secret` only for a path that already exists. If it does not exist, XiaoQing replies `❌ 配置路径不存在`. To add a field, use the steps below to replace `secrets.json`. If another program has changed the secrets file, XiaoQing refuses to write the new value. Check and confirm that outside change first, then try the command again.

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

### What happens when a read fails

Core validates both files at startup. Invalid public settings prevent startup. Missing or invalid secrets leave administrator access and credentials unavailable. An enabled Inbound listener requires a valid nonempty token. Correct the files and restart.
## Production configuration checklist

Before you go live, check that:

- `bot_name`, command prefixes, and default groups are right for how you use QQ.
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
- Pendo Web's cookie Secure setting matches your HTTPS setup.
- Run `python scripts/run_command_matrix.py` to check private and group commands in an isolated runtime.

## Next steps

- First deployment: [getting started](01-getting-started.md)
- Plugin settings: [plugin manual](09-plugins.md)
- How messages move through the network: [message flow](08-message-flow.md)

## QQ, Telegram and custom channels

`channels` keys identify instances. Use 1–32 lowercase ASCII letters, digits, underscores or hyphens, starting with a letter or digit. `type` selects the protocol. Two Telegram bots use different IDs and credentials. All cross-channel settings use `<channel_id>:<peer_id>`.

Each active channel needs a matching entry under `channels.<channel_id>` in the config and secrets files. The sample enables `qq`. Copy the entries you need from `_example_channels` into `channels` and remove unused channels. Give each listener its own port. This example uses QQ and Telegram.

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

Set the credentials in `secrets.json`.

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

Create a bot with BotFather, start XiaoQing and send `/help` in a private chat. In groups use `/help@your_bot`. Polling uses outbound HTTPS. Call Telegram’s `deleteWebhook` when switching back to polling. For webhook delivery set `mode` to `webhook`, set `webhook_listen` to `http://127.0.0.1:12004` and set `webhook_secret_token` in the channel secrets. Publish the listener’s `/event` endpoint through an HTTPS reverse proxy and register the URL and matching `secret_token` with `setWebhook`. The optional `api_base` and `proxy` settings select the API server and outbound proxy. [Telegram Bot API](https://core.telegram.org/bots/api)

Use native group IDs for `default_group_ids` within a channel. Schedule overrides accept group IDs such as `qq:123456789` or `telegram:-1001234567890` for a named instance. Global `admin_user_ids` use the same address format for user IDs. Inside a channel’s secrets, specify native user IDs.

### Generic HTTP and WebSocket

Copy `_example_channels.bridge` to `channels.bridge` in both files and replace `inbound_token` with a private token. The sample `listen` address is `http://127.0.0.1:12003`. A WebSocket bridge connects to `/ws` and acknowledges outgoing actions by `echo`. An HTTP client can submit events to `POST /event`. For HTTP-only delivery, configure `action_url` and a separate `outbound_token`. The default receipt timeout is 10 seconds. See the [event and receipt examples](02-architecture.md).

When the queue fills or admission stops, HTTP returns 503. WebSocket sends `{"accepted":false,"message_id":"m1","retryable":true}` with the original event ID. Retry later using that same ID. A `retryable:false` response calls for reconciliation. The socket continues accepting outbound `echo` acknowledgements.

### Link accounts

Send `/link` privately from the primary account. Send `/link <code>` privately from the secondary account within ten minutes. Core checks chat history, pending memory writes, paper feedback, long-term memory, companion ledgers, Agent data, schedules, Pendo, ADS Paper and QingPet. Review the counts and use `/link <code> --merge` to move them. Existing primary settings take precedence. Two pets in the same group cause the entire merge to roll back. Both pets and the link code remain available. Merged data and schedules stay with the primary account after unlinking. Both accounts share **all primary privileges**, including bot administration, SSH, Shell and Agent approvals. `/link status` lists the linked accounts. `/pendo web token` sends the login code to the requesting platform. `/unlink` on the secondary account restores independent access. Merged data stays with the primary account. Administrators can also configure static links, for example `"identity_links": {"telegram:987654321": "qq:123456"}`. Counts also cover Life video jobs, Smalltalk answers, personal colors and Chat usage for the day.

A static link blocks startup when the secondary account already has personal data or schedules. Remove that mapping and use a link code to review counts and confirm the merge. Pending erasure on either account, unsettled source receipts, active video work or inaccessible owner storage block linking. Smalltalk merges deduplicated answers within capacity. A name collision between different colors aborts the merge. Video history keeps the latest job per chat and initiator. Chat commands and service calls share the primary daily allowance. Merged data stays with the primary account after unlinking.

Linking uses SQLite rollback journals across the identity, Pendo and QingPet databases. `data/identity.recovery` holds recovery data for files and backups. After an interruption, startup checks the commit, restores or retains the changes and removes the recovery file on success. Restrict access to the data directory.

The primary account that issued the link code receives all personal scheduled messages, including Agent results, Pendo reminders, periodic digests and proactive private messages. A reminder created on Telegram goes to QQ when QQ is primary. Each job follows its delivery failure policy if the primary channel is offline. Pendo keeps a confirmed delivery when both accounts have records for the same period. Otherwise the primary record wins. Retry linking after any active reminder or conflicting period lease settles.

Linked accounts share private history, memory and activity. Immediate replies and requested video follow-ups return to the request account. Follow-ups recheck the link before delivery. `/xc reset` clears the shared private scope from either account. Group jobs keep their configured channel and group. Video replies check endpoint ownership before and after drafting and at confirmation. Expired bindings invalidate those requests.

### Address format and offline upgrade

Accounts use `channel_id:peer_id`. For example, `qq:123` and `telegram:123` are separate accounts. `/link` assigns them a shared primary identity. Private memory, tasks and privileges follow that identity. Replies follow the originating channel. Native IDs preserve their text. Message IDs and external service accounts keep their own meanings.

`core.sdk.address.format_scope` builds the scope. A private scope starts with `u` and a group scope starts with `g`. The remaining fields contain the length of the channel name, the name itself and the native ID encoded as lowercase Base32 from UTF-8 bytes without padding. Run the following command in the repository. On supported channels, `/channel groups` lists group scopes.

```bash
python -c "from core.sdk.address import format_scope; print(format_scope('qq', 'private', '123'))"
```

A new instance writes `.address-format` in its empty data directory at startup. For an existing instance, stop the bot, monitor and other writers. Use the Python environment for the new code. Set `--root` to the directory containing `config` and `logs`. The script reads `data_root` from the configuration. Set `--legacy-channel` to the instance that owned the original numeric IDs. Choose two new output directories on the same volume.

```bash
python scripts/migrate_addresses.py --root . --legacy-channel qq --dry-run --output work/check-addresses
python scripts/migrate_addresses.py --root . --legacy-channel qq --apply --output work/backups/addresses
python scripts/migrate_addresses.py --root . --verify
```

The dry run converts configuration, data and application logs under `candidate`. The script moves flat OneBot settings and credentials into the selected channel. Conflicts and missing required credentials stop the upgrade. Checks cover collisions, database integrity, pending deliveries and source fingerprints. Applying the migration keeps the original directories under `original`, SQLite snapshots including committed WAL transactions under `sqlite` and the fingerprints in `state.json`. Restrict these directories to trusted operators. They contain credentials and private records. Message bodies, external logs and historical backups retain their original meaning. Reissue Pendo Widget tokens after the switch because their signatures bind the old identity. QingPet schemas 7 and 8 upgrade offline to version 9. Unresolved settlement records halt the switch.

Older installations marked by `data/.address-format` can use offline `--repair` for video jobs in `state.json`, `watch_requests.json` and their backups, chat receipt ownership and destinations, and duplicate Chat quota entries. Verification checks receipt structure and QingPet ledger references. Stop writers first. Use separate fresh directories on the same volume. Use `work/backups/repair-apply` for rollback. If recovery fails, the `.address-migration.lock` file remains. Keep writers stopped and reconcile the fingerprints in `state.json` with `original`, `candidate` and the live directories.

```bash
python scripts/migrate_addresses.py --root . --legacy-channel qq --repair --dry-run --output work/backups/repair-review
python scripts/migrate_addresses.py --root . --legacy-channel qq --repair --apply --output work/backups/repair-apply
python scripts/migrate_addresses.py --root . --verify
```

When the Codex default workspace is missing and matches its only allowed root, add `--relocate-missing-codex-workspace` to both conversion commands to create a new empty `<data_root>/codex/workspaces`. This updates both configuration paths and the matching session records. Files from a missing directory require a separate backup.

Verify the result before starting the service. Running `--apply` again verifies an upgraded instance. To roll back before any new writes, run the following command and restore the original code version. Changed fingerprints block rollback. If `.address-migration.lock` remains after an interruption, inspect the recorded backup path and restore matching versions of the three directories before clearing the lock.

```bash
python scripts/migrate_addresses.py --root . --rollback --output work/backups/addresses
```
