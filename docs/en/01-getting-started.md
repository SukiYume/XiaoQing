# 01 - Getting started

[中文](../01-getting-started.md) | English

By the end of this chapter, XiaoQing will answer you on QQ: you send `/echo hello` in a private chat, and she replies `hello`. You don't need a model API key for this. Get it working first, then set up the plugins that need models or external accounts. The shell commands below run in Git Bash, macOS, and Linux.

> [!TIP]
> If you want the big picture and terminology first, read [Project overview](00-overview.md). If XiaoQing is already running and you only need to adjust settings or look up commands, jump to [Configuration](06-configuration.md) or the [Plugin manual](09-plugins.md).

Two programs work together. OneBot (NapCatQQ, for example) signs in to QQ and sends and receives messages. XiaoQing decides what to do with them. You need both of these paths before a reply can reach you:

1. **Reporting**: OneBot passes incoming QQ messages to XiaoQing.
2. **Replying**: XiaoQing asks OneBot to send its replies to QQ.

## Prepare the environment

| Item | Requirement |
|---|---|
| Python | `3.11+`, available through the `python` command |
| OneBot | A OneBot v11 implementation. NapCatQQ is recommended |
| Dependencies | The current environment can install `requirements.txt` with pip. |
| Network | Access to QQ and third-party services used by enabled plugins |

Run `python --version` and check that it shows `3.11` or later. Use the same Python environment to install the dependencies and start XiaoQing, or she won't be able to find the packages you just installed.

## 1. Get the source and install dependencies

```bash
git clone https://github.com/SukiYume/XiaoQing.git
cd XiaoQing
python -m pip install -r requirements.txt
```

The installation worked if the last command finishes without an error. Run the remaining commands from the `XiaoQing` directory.

`requirements.txt` covers Core, the default plugins, Pendo Web, and the Jupyter kernel (`ipykernel`). If you install the package with `pip install` or want only specific feature sets, use the extras defined in `pyproject.toml` (for example, `python -m pip install ".[plugins,astro]"`):

| Extra | Purpose |
|---|---|
| `plugins` | Common plugin dependencies (`requests`, `beautifulsoup4`, `pillow`, `numpy`, `matplotlib`, `python-dateutil`) |
| `web` | Pendo Web dependencies (included in core dependencies by default; kept as a stable extra) |
| `jupyter` | Jupyter execution kernel (`jupyter-client`, `ipykernel`) |
| `astro` | Astronomy tool plugins (`astropy`, `scipy`) |
| `ssh` | SSH remote control plugin (`paramiko`) |
| `xiaoai` | Mi Home and XiaoAi speaker bridge (`miservice`, `qrcode[pil]`) |
| `ml` / `arxiv-ml` | Local model inference and training dependencies for `arxiv_filter` (`torch`, `transformers`, and related packages) |
| `all` | All runtime extras (excludes development and testing tools) |
| `dev` | Development, testing, type-checking, and packaging tools (`pytest`, `ruff`, `mypy`, `build`, and related packages) |

These features need a little more setup, so skip them if you don't need them yet:

- Local arXiv filtering reads model files from `plugins/arxiv_filter/best_model/`. Run `python -m pip install ".[arxiv-ml]"` to install its dependencies.
- Flickr, Wolfram|Alpha, voice, and other plugins that use external APIs need credentials for those services.

## 2. Create configuration files

XiaoQing uses two configuration files. `config.json` holds settings that aren't secret, and `secrets.json` holds tokens, API keys, and administrator QQ IDs. Copy the examples first:

```bash
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

In Windows PowerShell, use these commands instead:

```powershell
Copy-Item config/config.json.example config/config.json
Copy-Item config/secrets.json.example config/secrets.json
```

### Public configuration

Open `config/config.json` and check the fields below. This is only an excerpt, so keep the other fields in the file:

```json
{
  "bot_name": "小青",
  "command_prefixes": ["/"],
  "require_bot_name_in_group": true,
  "enable_ws_client": false,
  "enable_inbound_server": true,
  "onebot_http_base": "http://127.0.0.1:11001",
  "inbound_http_base": "http://127.0.0.1:12000",
  "inbound_trusted_tls_proxy": false,
  "timezone": "Asia/Shanghai",
  "logging": {"level": "INFO", "levels": {}, "console": true, "file": true, "keep_days": 5},
  "plugins": {
    "smalltalk_provider": "xiaoqing_chat"
  }
}
```

The two addresses work in opposite directions, so they're easy to mix up:

| Field | Who listens here | What it's for |
|---|---|---|
| `inbound_http_base` | XiaoQing | Receives messages that OneBot reports |
| `onebot_http_base` | OneBot | Receives replies from XiaoQing |

> [!WARNING]
> `default_group_ids` in the example contains the placeholder `123456789`. Scheduled tasks without their own groups send to these groups. Before you start XiaoQing, replace the placeholder with your group IDs or use an empty list (`[]`).

The example also has two settings that affect the messages XiaoQing sends on her own. Keep both as empty lists (`[]`) for your first setup. They use a *ledger*, a separate list for each person or group of things XiaoQing might bring up:

- `plugins.xiaoqing_companion.default_on` lists people and groups whose ledgers are on by default. XiaoQing can start private chats with people whose ledgers are on.
- `plugins.arxiv_filter.offer_scopes` lists extra ledgers that receive each day's filtered papers.

Write `u<QQ ID>` for a person or `g<group ID>` for a group, such as `["u123456789"]`. You can also leave the list empty and let each person turn on their own ledger by sending `/companion on` in a private chat.

### Secret configuration

In `config/secrets.json`, change at least these two values and keep the other fields:

```json
{
  "inbound_token": "replace-with-a-random-secret",
  "admin_user_ids": [123456789]
}
```

- `inbound_token` is the token OneBot presents when it reports a message. Replace it with a long random value. You'll use the same value in OneBot in the next section.
- `admin_user_ids` lists the QQ IDs of Bot administrators. Replace the placeholder with your own ID so you can use commands such as `/reload`.

> [!WARNING]
> Keep `config/secrets.json` on the host where XiaoQing runs, and set its read permissions for the account that runs the Bot. The project's Git ignore rules cover this file. Don't bypass them and commit it.

After editing the files, check that both contain valid JSON:

```bash
python -c "import json; [json.load(open(f'config/{name}.json', encoding='utf-8')) for name in ('config', 'secrets')]"
```

No output means the JSON is valid. If you see `JSONDecodeError`, go to the line and column it reports. A missing comma or quotation mark is a common cause.

Finish both files before starting XiaoQing for the first time. If you need to change secrets while she is running, follow [configuration live reload](06-configuration.md#configuration-live-reload).

### AI plugin configuration

You can skip this section if you only want to test `/echo`. Features that use models, including `xiaoqing_chat` and Pendo's AI parser, share one set of settings with three parts:

1. `ai.providers` tells XiaoQing where the model services are.
2. `ai.models` gives a name to each model on those services.
3. A plugin's `ai.routes` lists the models to try, in order, for each job.

This example lets `xiaoqing_chat` use DeepSeek. Put it in `config/config.json`:

```json
{
  "ai": {
    "providers": {
      "deepseek": {
        "api_base": "https://api.deepseek.com",
        "endpoint_path": "/chat/completions"
      }
    },
    "models": {
      "deepseek-flash": {
        "provider": "deepseek",
        "model": "deepseek-flash",
        "modalities": ["text"]
      }
    }
  },
  "plugins": {
    "xiaoqing_chat": {
      "ai": {
        "routes": {
          "chat": {
            "models": ["deepseek-flash"]
          }
        }
      }
    }
  }
}
```

Put the API key in `config/secrets.json`, using the same provider name:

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

See [configuration](06-configuration.md) for every field, how XiaoQing switches models after a failure, plugin settings, and security limits.

## 3. Configure OneBot

Choose one of these two connection methods. Use passive inbound for your first setup because the example configuration already uses it.

| Method | Who starts the connection | How messages reach XiaoQing |
|---|---|---|
| Passive inbound | OneBot | OneBot pushes messages to XiaoQing |
| Active WebSocket | XiaoQing | XiaoQing connects to OneBot and receives messages |

Two tokens protect the two directions:

| Token | Direction | What to enter |
|---|---|---|
| `inbound_token` | From OneBot to XiaoQing | Put it in OneBot's `Authorization` header when it reports events |
| `onebot_token` | From XiaoQing to OneBot | Use the same value as OneBot |

XiaoQing makes two kinds of requests to OneBot: HTTP actions, which ask OneBot to do something such as send a message, and the active WebSocket connection. Both use top-level `onebot_token` in `config/secrets.json`, whichever connection method you choose. If OneBot has Bearer authentication turned on, enter its token here. If not, leave this value as an empty string.

When `secrets.json` is valid, an empty string means both sides have agreed to connect without a token. If the file is damaged or can't be read, XiaoQing doesn't switch to an anonymous connection. She stops using both the active WebSocket and HTTP actions.

### Passive inbound

Set up these two things in OneBot. They match the reporting and reply paths described at the start.

**Reporting:** Set the HTTP reporting URL to `http://127.0.0.1:12000/event`. Add these request headers, replacing the token with your `inbound_token`:

```http
Authorization: Bearer replace-with-a-random-secret
Content-Type: application/json
```

**Replying:** Turn on OneBot's HTTP API (the HTTP server in NapCat). Make it listen on the port in `onebot_http_base`, which is `11001` in this example. This API uses `onebot_token`.

These are the matching XiaoQing settings:

```json
{
  "enable_ws_client": false,
  "enable_inbound_server": true,
  "onebot_http_base": "http://127.0.0.1:11001",
  "inbound_http_base": "http://127.0.0.1:12000"
}
```

When a standard event report succeeds, XiaoQing responds with `{}`. She sends the actual QQ reply through OneBot's action API, not in that response. If you set up reporting but not the API for replies, she can receive messages but can't answer them.

> [!WARNING]
> XiaoQing checks a Bearer token on event reports, so OneBot must be able to send a custom `Authorization` header. OneBot's `secret`/`X-Signature` uses an HMAC signature instead. Setting only that field gives you a 401 error. If OneBot can't send the header, use WebSocket instead.

OneBot can also connect to XiaoQing's WebSocket at `/ws`. HTTP `/event` and WebSocket `/ws` share one `inbound_token` and one queue with a limited number of places. Messages in the same conversation are handled in order. New events are refused when the queue is full. If you turn on either entry point, `inbound_token` can't be empty, or XiaoQing won't start.

During development tests, a client can send `X-XiaoQing-Response-Mode: actions`. XiaoQing returns `{"actions": [...]}` and leaves the client to carry out those actions. The local command matrix uses this mode, but you don't need it for a normal OneBot setup.

### Active WebSocket

With this method, XiaoQing connects to OneBot. Turn on OneBot's WebSocket server and set `onebot_ws_uri` to its address:

```json
{
  "enable_ws_client": true,
  "enable_inbound_server": false,
  "onebot_ws_uri": "ws://127.0.0.1:11000/ws",
  "onebot_http_base": "http://127.0.0.1:11001"
}
```

### Network boundary

By default, inbound listens only on the local loopback address (`127.0.0.1`), so other machines can't connect. Keep this setting if OneBot and XiaoQing run on the same host.

> [!WARNING]
> XiaoQing doesn't provide HTTPS/WSS. For public deployment, use Nginx or Caddy to handle HTTPS/WSS, then forward traffic to the loopback address. Only on a controlled network between containers should you set `inbound_trusted_tls_proxy: true` to listen elsewhere. Use firewall rules to restrict who can connect.

## 4. Start the service

Start OneBot, then start XiaoQing from the project root:

```bash
python main.py
```

By default, logs go to the console and to `logs/xiaoqing.log`. With passive inbound, a successful startup includes lines like these. Your times, directory, versions, and number of plugins will be different:

```text
2026-11-30 09:00:00 [INFO] [-] core.config: config.loaded config_status=valid secrets_status=valid
2026-11-30 09:00:00 [INFO] [-] core.log: 日志系统初始化完成 level=INFO dir=<runtime directory>/logs keep_days=5
2026-11-30 09:00:03 [INFO] [-] core.plugin_generation: plugin.loaded plugin=echo version=0.2.0
2026-11-30 09:00:07 [INFO] [-] plugins.pendo.web.server: web.started host="<9ch #919e9389>" port=12001
2026-11-30 09:00:17 [INFO] [-] core.server: inbound.listening port=12000 http=true ws=true
```

Check the logs in this order:

| Log | What it tells you |
|---|---|
| `config.loaded` | Both files have been read. `config_status` and `secrets_status` should both be `valid`. This line appears only in the console because the log file doesn't exist yet |
| `日志系统初始化完成` | Logs are now going to the file. The line shows the current level, directory, and number of log files kept |
| `plugin.loaded` | One plugin loaded successfully. Together, these lines form the list of loaded plugins. A plugin that fails during loading is logged as `plugin.load.failed` |
| `web.started` | Pendo Web or another plugin's website has started |
| `scheduler.jobs.replaced` | The scheduler has registered the plugin tasks. `count` is the number of tasks |
| `inbound.listening` or `ws.connected` | Passive inbound is listening, or the active WebSocket has connected to OneBot |

With passive inbound, you can check XiaoQing before testing from QQ. Open another terminal, replace the token with your `inbound_token`, and run:

```bash
curl -H "Authorization: Bearer replace-with-a-random-secret" http://127.0.0.1:12000/health
```

Look for `"status": "ok"` in the JSON response. If you see `{"status": "unauthorized"}`, the token doesn't match. If the connection is refused, XiaoQing isn't listening on that port yet.

When running in the foreground, press Ctrl+C to stop. Wait for `shutdown.done`, which confirms a clean shutdown.

### Start after installing a wheel

After installing a wheel, run `xiaoqing` from a directory that contains `config/`. You can also choose the directory with `xiaoqing --root <directory>`. First create `config/config.json` and `config/secrets.json` there from the examples for the same release: [public configuration](../../config/config.json.example) · [secrets template](../../config/secrets.json.example). Both source and wheel installations read configuration from this runtime directory and write logs there. With the example configuration, data goes in its `data/` directory.

> [!WARNING]
> A relative `data_root` starts from the runtime directory, so the data directory changes if you change that directory or `--root`. `--root` doesn't affect an absolute path. Before you start a test instance, check that `data_root` points to its own test directory so it can't change live data.

### Start in production on Windows

In production on Windows, three launchers in `scripts/` start the Bot from the project root. When you double-click `run-bot.vbs`, they run in this order:

```mermaid
flowchart LR
    A["run-bot.vbs"] --> B["run-bot-monitor.ps1"]
    B --> C["run_process_with_\nrotating_logs.py"]
    C --> D["python main.py"]
```

The monitor runs in the background and restarts the Bot if it exits. It finds Python through the current `PATH` and reads the NapCat account and optional MKL threading setting from `config/config.json`. By default, it looks for NapCat at `NapCat.Shell\NapCatWinBootMain.exe` next to the XiaoQing directory.

The Bot's standard output goes to `logs/bot-monitor.log`, and its standard error goes to `logs/bot-monitor-error.log`. In production, set `"console": false` under `logging`. Once XiaoQing has read the configuration, she writes logs only to `logs/xiaoqing.log`. The other two files still contain:

- Messages written to the console before the configuration is read. Look in `bot-monitor.log` if `config.json` is invalid or XiaoQing can't create the log directory.
- `log.output_failed`, if XiaoQing can't write to a log output. This appears in `bot-monitor-error.log`.
- Anything printed directly to standard output or standard error.

For details on the sync script, startup options, and deployment directories, read the comments and help text in `scripts/`.

To restart a Windows production installation:

1. Double-click `scripts/stop-bot.vbs`.
2. Wait for `XiaoQing monitor, Bot, and NapCat have stopped.` to confirm that all three have stopped.
3. Double-click `scripts/run-bot.vbs` to start them again.
4. Find the new `日志系统初始化完成` line in `logs/xiaoqing.log`. It confirms that the new process has started.

The stop script affects only this installation. It uses this repository's own mutex and the absolute paths on process command lines to identify what to stop: the PowerShell monitor, the Python process that writes logs, `main.py`, and the selected NapCat process tree. Running the script more than once gives the same completion result.

The stop script may be unable to identify a monitor that was started from an elevated SSH session, scheduled task, or administrator terminal. If it repeatedly can't read the monitor's identity, it shows one UAC prompt. The elevated process checks every identity again before stopping the process tree.

## 5. Initial checks

Send `/echo hello` to XiaoQing in a private QQ chat. If she replies with `hello`, reporting and replying both work. You don't need a model API key for this check. If there's no reply, follow [Service message response](#service-message-response) below.

Next, use a QQ account listed in `admin_user_ids` to send these commands to XiaoQing in a private chat:

```text
/help
/plugins
/metrics
/help bot_core
/help pendo
/help xiaoqing_chat
```

`/help` lists available commands, `/plugins` lists loaded plugins, `/metrics` shows runtime statistics, and `/help <plugin>` shows that plugin's commands. Command help comes from the manifest, each plugin's `plugin.json` file. It shows the entry points, parameters, permissions, allowed chats, and examples for the version that's loaded.

Then try the main plugins:

```text
/xc 你好
/pendo
/pendo todo list
/arxiv
```

Before using `/xc`, set up a model and API key as described in "AI plugin configuration" above. Otherwise, it can't generate replies.

## Checks before deployment

Run these checks after changing the code or before deploying it.

### Automated checks

Run these commands from the project root. Each one should pass:

```bash
python -m compileall -q core plugins tests
python -m pytest -n 2
python -m ruff check .
python scripts/format_code.py --check
python -m mypy core plugins
git diff --check
```

### Full UAT

UAT is the full acceptance test. It starts a real XiaoQing process, sends test messages, and checks the results. The first command only prints the plan. It doesn't start XiaoQing. The second command runs the test:

```bash
python scripts/run_full_uat.py --plan-only
python scripts/run_full_uat.py
```

UAT uses the current Python environment to start a real `python main.py --root <report-dir>/runtime` process. The runtime directory contains a test configuration based on your local one, a copy of the secrets, and plugin data. UAT doesn't change the repository's `config/`. It runs each phase in order, shuts down cleanly, and deletes its copy of the secrets. If interrupted while waiting for XiaoQing to start, it still stops the entire test process tree.

The temporary configuration disables scheduled jobs and clears the production HTTP delivery settings. Explicit external matrix scenarios and chat-quality checks can use the configured remote services.

- Turns off scheduled plugin tasks (`enable_plugin_schedules=false`).
- Turns off proactive HTTP delivery by clearing `onebot_http_base`.
- Removes the default notification groups.

`--include-external` only affects external scenarios in the command matrix.

| Phase | Content |
|---|---|
| `ws-matrix` / `http-matrix` | Valid examples, invalid examples, permissions, and allowed chats for all manifest commands through WebSocket and HTTP inbound |
| `core-pressure` | Core concurrency, overload, and recovery load tests |
| `chat-quality` | Real-model chat-quality checks. Use `--include-chat-quality` to turn them on. They run after `core-pressure`. |
| `compileall` / `ruff` / `format` / `mypy` | Compilation, Ruff, formatting, and type checks |
| `pytest` | Full test suite |
| `diff` | `git diff --check`, `git diff --cached --check` |

Find the report at `test_reports/runs/project/full-uat-*/reports/FULL_UAT_REPORT.md`. These are the most useful options:

| Option | What it does |
|---|---|
| `--plan-only` | Prints the plan without starting XiaoQing |
| `--phases ws-matrix,pytest` | Runs only the listed phases |
| `--matrix-plugins <plugin>` / `--matrix-codes <command-code-prefix>` / `--matrix-kinds <kind>` | Retests selected parts of the command matrix |
| `--include-external --scenario-fixtures <file>` | Adds business scenarios that use external services |
| `--include-chat-quality` | Adds chat-quality checks, which use model quota |
| `--output <directory>` | Chooses the report directory |

> [!WARNING]
> If UAT is forcibly stopped, its copy of the secrets may remain at `runtime/config/secrets.json` in the report directory. Delete it manually.

## Troubleshooting

### Process exits right after start

1. Read the console output. With the Windows production launcher, open `logs/bot-monitor.log` instead. Before XiaoQing reads the configuration, logs go only to the console, so you won't find these lines in `logs/xiaoqing.log`.
2. `config.source.missing source=config` means there is no `config/config.json` in the runtime directory. Copy it from `.example` as described above.
3. `config.source.invalid source=config` means the configuration isn't valid. If the line includes `error.lineno` and `error.colno`, fix the JSON at that line and column. If it includes `field_errors`, check each `config.field.invalid` line that follows. `field` gives the path to the problem, and `error_type` tells you what kind of error it is.
4. With inbound turned on, check for an empty `inbound_token`, a missing or invalid `secrets.json`, or an inbound port that's already in use. Any one of these prevents XiaoQing from starting.
5. The last line, `process.failed`, shows why the process exited. If `error.at` points to `core/log.py`, check that XiaoQing can create and write to `logs/` in the runtime directory.
6. The Windows monitor keeps restarting the Bot, waiting longer each time. After fixing the configuration, wait for the next attempt or restart manually using the steps above.

See [no valid configuration at startup](06-configuration.md#no-valid-configuration-at-startup) for details about these log events.

### Service message response

If `/echo hello` gets no reply, follow the message from OneBot back to QQ:

1. Make sure OneBot and XiaoQing are both running.
2. Check the inbound URL or active WebSocket URI.
3. Make sure the event report's Authorization Bearer header matches `inbound_token`. Then check `onebot_token` for the reply channel.
4. In `logs/xiaoqing.log`, look for the connection status and the request ID, the value in the second set of brackets. If there's no `message.received`, check reporting first. If there's `send.start` but no `send.done`, check the reply channel first.
5. If the reply starts with `操作失败：…`, use its request ID to find the matching `public_error` line and the other logs for that message.
6. If you receive a notice about a secret change, check the listed field paths. If they're correct, send `/reload`.
7. If the logs contain both `config.source.invalid source=secrets status=inconsistent` and `ws.client.stopped`, check whether `secrets.json` is missing, damaged, or changed at the same time as `config.json`. Stop XiaoQing, save both complete configuration files, and start her again. She will read both files and confirm the new credentials.

### Group command response

1. Make sure the message starts with a command prefix or includes the Bot's name.
2. Check that the command can be used in group chats.
3. Check that your QQ account has any administrator permission the command needs.
4. Use `/help <command>` to see where the command can be used and who can use it.

### Few ordinary chat replies

1. Make sure `plugins.smalltalk_provider` names the plugin you want to use.
2. Check whether the group is muted.
3. Check the `xiaoqing_chat` logs for attention (whether to respond to the message), reply-frequency limits, and behavior-planning results.

### Port binding errors

1. Check `onebot_http_base`, `onebot_ws_uri`, `inbound_http_base`, and the Pendo Web port.
2. Make sure only one service uses each listening address.
3. Change the configuration as needed, then restart XiaoQing.

### Pendo Web repeatedly shows the login page

1. Run `/pendo web status`.
2. Run `/pendo web token` to get a login code. You have 7 days to redeem it.
3. Redeem the code on the login page and allow the browser to save cookies.
4. Check the Pendo Web logs to see whether the session is valid.

### AI plugin calls fail

1. Make sure the names in `config.ai.providers`, `config.ai.models`, and the plugin's route match.
2. Check `secrets.ai.providers.<provider>.api_key`.
3. Check your proxy, network, quota, and model provider's status.
4. In the plugin logs, find the route, profile, and `reason_code` in `public_error`. The `reason_code` tells you what kind of model-service error occurred, so you can find the request that failed.

## Next steps

- Production settings and security: [configuration](06-configuration.md)
- What each plugin can do: [plugin manual](09-plugins.md)
- Troubleshooting messages: [message flow](08-message-flow.md)
