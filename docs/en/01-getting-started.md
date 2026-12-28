# 01 - Getting started

[中文](../01-getting-started.md) | English

By the end of this chapter, XiaoQing will answer you on QQ: you send `/echo hello` in a private chat, and she replies `hello`. You don't need a model API key for this. Get it working first, then set up the plugins that need models or external accounts. The shell commands below run in Git Bash, macOS, and Linux.

The examples use a OneBot channel with the ID `qq`. You can also run XiaoQing with only Telegram or your own client. In that case, replace step 3 with the matching part of [Channel configuration](06-configuration.md#qq-telegram-and-custom-channels) and follow the other steps as written.

> [!TIP]
> If you want the big picture and terminology first, read [Project overview](00-overview.md). If XiaoQing is already running and you only need to adjust settings or look up commands, jump to [Configuration](06-configuration.md) or the [Plugin manual](09-plugins.md).

Two programs work together. OneBot (NapCatQQ, for example) signs in to QQ and sends and receives messages. XiaoQing decides what to do with them. You need both of these paths before a reply can reach you:

1. **Reporting**: OneBot passes incoming QQ messages to XiaoQing.
2. **Replying**: XiaoQing asks OneBot to send its replies to QQ.

---

## Prepare the environment

| Item | Requirement |
|---|---|
| Python | `3.11+`, available through the `python` command |
| OneBot | A OneBot v11 implementation. NapCatQQ is recommended |
| Dependencies | The current environment can install `requirements.txt` with pip. |
| Network | Access to QQ and third-party services used by enabled plugins |

Run `python --version` and check that it shows `3.11` or later. Use the same Python environment to install the dependencies and start XiaoQing, or she won't be able to find the packages you just installed.

---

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
| `plugins` | Common plugin dependencies (`requests`, `beautifulsoup4`, `numpy`, `matplotlib`) |
| `web` | Installs nothing extra. The web dependencies are part of the core dependencies |
| `jupyter` | Jupyter execution kernel (`jupyter-client`, `ipykernel`) |
| `astro` | Astronomy tool plugins (`astropy`, `scipy`, and `requests` for SIMBAD lookups) |
| `ssh` | SSH remote control plugin (`paramiko`) |
| `xiaoai` | Mi Home and XiaoAi speaker bridge (`miservice`, `qrcode[pil]`) |
| `wechat` | The WeChat secretary's local node on Windows (`cryptography`, `zstandard`) |
| `ml` | Basic machine-learning packages (`torch`, `transformers`, `pandas`, `feedparser`); on their own they are not enough for `arxiv_filter` inference |
| `arxiv-ml` | Every dependency for local model inference and training in `arxiv_filter` |
| `all` | All runtime extras (excludes development and testing tools) |
| `dev` | Development, testing, type-checking, and packaging tools (`pytest`, `ruff`, `mypy`, `build`, and related packages) |

These features need a little more setup, so skip them if you don't need them yet:

- Local arXiv filtering reads model files from `plugins/arxiv_filter/best_model/`. Run `python -m pip install ".[arxiv-ml]"` to install its dependencies.
- Flickr, Wolfram|Alpha, voice, and other plugins that use external APIs need credentials for those services.

---

## 2. Create configuration files

XiaoQing uses two configuration files. `config.json` holds settings that aren't secret, and `secrets.json` holds tokens, API keys, and administrator accounts. Copy the examples first:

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
  "channels": {
    "qq": {
      "type": "onebot",
      "enable_ws_client": false,
      "enable_inbound_server": true,
      "onebot_http_base": "http://127.0.0.1:11001",
      "inbound_http_base": "http://127.0.0.1:12000",
      "inbound_trusted_tls_proxy": false
    }
  },
  "bot_name": "小青",
  "command_prefixes": [
    "/"
  ],
  "require_bot_name_in_group": true,
  "timezone": "Asia/Shanghai",
  "logging": {
    "level": "INFO",
    "levels": {},
    "console": true,
    "file": true,
    "keep_days": 5
  },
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
> `channels.qq.default_group_ids` in the example contains the placeholder `123456789`. Scheduled tasks without their own groups send to these groups. Before you start XiaoQing, replace the placeholder with your group IDs or use an empty list (`[]`).

The example also has a few settings that affect the messages XiaoQing sends on her own. Keep them all as empty lists (`[]`) for your first setup. They use a *ledger*, a separate list for each person or group of things XiaoQing might bring up:

- `plugins.xiaoqing_companion.default_on` lists people and groups whose ledgers are on by default. XiaoQing can start private chats with people whose ledgers are on.
- `plugins.arxiv_filter.offer_scopes`, `plugins.apod.offer_scopes`, `plugins.github.offer_scopes` and `plugins.twitter.offer_scopes` list extra ledgers that receive the papers, astronomy pictures, projects and images these plugins find.

These lists take scope keys. See [Address format](06-configuration.md#address-format) to generate one. You can also leave them empty for good and let each person turn on their own ledger by sending `/companion on` in a private chat.

### Secret configuration

In `config/secrets.json`, change at least these two values and keep the other fields:

```json
{
  "channels": {
    "qq": {
      "inbound_token": "replace-with-a-random-secret"
    }
  },
  "admin_user_ids": [
    "qq:123456789"
  ]
}
```

- `inbound_token` is the token OneBot presents when it reports a message. Replace it with a long random value. You'll use the same value in OneBot in the next section.
- `admin_user_ids` lists the accounts of Bot administrators. Keep the channel prefix and replace the number with your own. Administrators can use commands such as `/metrics` and `/set_secret`.

> [!WARNING]
> Keep `config/secrets.json` on the host where XiaoQing runs, and set its read permissions for the account that runs the Bot. The project's Git ignore rules cover this file. Don't bypass them and commit it.

After editing the files, check that both contain valid JSON:

```bash
python -c "import json; [json.load(open(f'config/{name}.json', encoding='utf-8')) for name in ('config', 'secrets')]"
```

No output means the JSON is valid. If you see `JSONDecodeError`, go to the line and column it reports. A missing comma or quotation mark is a common cause.

Whenever you edit these two files later, restart XiaoQing to apply the changes. See [Applying configuration changes](06-configuration.md#applying-configuration-changes).

### AI plugin configuration

`/echo` works without AI credentials, but chatting needs a model. All AI settings go in the top-level `ai` section of `config/config.json`: put the service address in `ai.providers` and the model for each task in `ai.routes`, written as `<provider>/<upstream model name>`. In this excerpt, chat and Pendo use the same text model. `chat` is a global route, used by every plugin task named `chat`. `pendo.parse` applies only to Pendo's `parse` task:

```json
{
  "ai": {
    "providers": {"deepseek": {"api_base": "https://api.deepseek.com"}},
    "routes": {
      "chat": "deepseek/deepseek-flash",
      "pendo.parse": "deepseek/deepseek-flash"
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

---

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

XiaoQing makes two kinds of requests to OneBot: HTTP actions, which ask OneBot to do something such as send a message, and the active WebSocket connection. Both use `channels.qq.onebot_token` in `config/secrets.json`, whichever connection method you choose. If OneBot has Bearer authentication turned on, enter its token here. If not, leave this value as an empty string.

When `secrets.json` is valid, an empty string means both sides have agreed to connect without a token. If the file is missing, damaged, or can't be read, XiaoQing doesn't switch to an anonymous connection. She stops using both the active WebSocket and HTTP actions.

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
  "channels": {
    "qq": {
      "type": "onebot",
      "enable_ws_client": false,
      "enable_inbound_server": true,
      "onebot_http_base": "http://127.0.0.1:11001",
      "inbound_http_base": "http://127.0.0.1:12000"
    }
  }
}
```

When a standard event report succeeds, XiaoQing responds with `{}`. She sends the actual QQ reply through OneBot's action API, not in that response. If you set up reporting but not the API for replies, she can receive messages but can't answer them.

> [!WARNING]
> XiaoQing checks a Bearer token on event reports, so OneBot must be able to send a custom `Authorization` header. OneBot's `secret`/`X-Signature` uses an HMAC signature instead. Setting only that field gives you a 401 error. If OneBot can't send the header, use WebSocket instead.

OneBot can also connect to XiaoQing's WebSocket at `/ws`. HTTP `/event` and WebSocket `/ws` share one `inbound_token` and one queue with a limited number of places. Messages in the same conversation are handled in order. New events are refused when the queue is full. If you turn on either entry point, `inbound_token` can't be empty, or XiaoQing won't start.

During development tests, a client can send `X-XiaoQing-Response-Mode: actions`. XiaoQing returns `{"actions": [...]}` and leaves the client to carry out those actions. The chat evaluation tool, `scripts/chat_eval`, uses this mode, but you don't need it for a normal OneBot setup.

### Active WebSocket

With this method, XiaoQing connects to OneBot. Turn on OneBot's WebSocket server and set `onebot_ws_uri` to its address:

```json
{
  "channels": {
    "qq": {
      "type": "onebot",
      "enable_ws_client": true,
      "enable_inbound_server": false,
      "onebot_ws_uri": "ws://127.0.0.1:11000/ws",
      "onebot_http_base": "http://127.0.0.1:11001"
    }
  }
}
```

### Network boundary

By default, inbound listens only on the local loopback address (`127.0.0.1`), so other machines can't connect. Keep this setting if OneBot and XiaoQing run on the same host.

> [!WARNING]
> XiaoQing doesn't provide HTTPS/WSS. For public deployment, use Nginx or Caddy to handle HTTPS/WSS, then forward traffic to the loopback address. Only on a controlled network between containers should you set `inbound_trusted_tls_proxy: true` to listen elsewhere. Use firewall rules to restrict who can connect.

---

## 4. Start the service

Start OneBot, then start XiaoQing from the project root:

```bash
python main.py
```

By default, logs go to the console and to `logs/xiaoqing.log`. With passive inbound, a successful startup includes lines like these. Your times, directory, versions, and number of plugins will be different:

```text
2026-11-30 09:00:00 [INFO] [-] core.app.config: config.loaded config_status=valid secrets_status=valid
2026-11-30 09:00:00 [INFO] [-] core.shared.log: 日志系统初始化完成 level=INFO dir=<runtime directory>/logs keep_days=5
2026-11-30 09:00:03 [INFO] [-] plugins.pendo.main: plugin.initialized
2026-11-30 09:00:07 [INFO] [-] core.app.web: web.started component=login port=12001
2026-11-30 09:00:17 [INFO] [-] core.channels.onebot.server: inbound.listening port=12000
```

Check the logs in this order:

| Log | What it tells you |
|---|---|
| `config.loaded` | Both files have been read. `config_status` and `secrets_status` should both be `valid`. This line appears only in the console because the log file doesn't exist yet |
| `日志系统初始化完成` | Logs are now going to the file. The line shows the current level, directory, and number of log files kept |
| `plugin.initialized` | This plugin is ready. Plugins without setup work do not log it, and a plugin that fails to load is logged as `plugin.load.failed`. Use `/plugins` for the full list |
| `web.started` | Web pages are ready. `component=login` is the pages that need a login, and `component=xiaoqing_life` is the observatory |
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
    B --> C["run_process_with_rotating_logs.py"]
    C --> D["python main.py"]
```

The monitor runs in the background and restarts the Bot if it exits. It finds Python through the current `PATH` and reads the NapCat account and optional MKL threading setting from `config/config.json`. By default, it looks for NapCat at `NapCat.Shell\NapCatWinBootMain.exe` next to the XiaoQing directory.

The Bot's standard output goes to `logs/bot-monitor.log`, and its standard error goes to `logs/bot-monitor-error.log`. In production, set `"console": false` under `logging`, so that once XiaoQing has read the configuration, she writes logs only to `logs/xiaoqing.log`. The other two files still contain:

- Messages written to the console before the configuration is read. Look in `bot-monitor.log` if `config.json` is invalid or XiaoQing can't create the log directory.
- Anything printed directly to standard output or standard error.

For details on the sync script, startup options, and deployment directories, read the comments and help text in `scripts/`.

To restart a Windows production installation:

1. Double-click `scripts/stop-bot.vbs`.
2. Wait for `XiaoQing monitor, Bot, and NapCat have stopped.` to confirm that all three have stopped.
3. Double-click `scripts/run-bot.vbs` to start them again.
4. Find the new `日志系统初始化完成` line in `logs/xiaoqing.log`. It confirms that the new process has started.

The stop script affects only this installation. It finds processes by the absolute paths on their command lines and stops this repository's PowerShell monitor, the Python process that writes logs, `main.py`, and the selected NapCat process tree. Running it again gives the same completion message.

If the monitor was started from an elevated SSH session, scheduled task, or administrator terminal, a normal process can't read its command line. The stop script then shows one UAC prompt, looks for the processes again with administrator rights, and stops them.

---

## 5. Initial checks

Send `/echo hello` to XiaoQing in a private QQ chat. If she replies with `hello`, reporting and replying both work. You don't need a model API key for this check. If there's no reply, follow [Service message response](#service-message-response) below.

Next, use an account listed in `admin_user_ids` to send these commands to XiaoQing in a private chat:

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
```

Before using `/xc`, set up a model and API key as described in "AI plugin configuration" above. Otherwise, it can't generate replies.

---

## Checks before deployment

Run these checks after changing the code or before deploying it.

### Automated checks

Run these commands from the project root. Each one should pass:

```bash
python scripts/format_code.py --check
python -m ruff check .
python -m mypy core plugins
python -m pytest -n 2
python .githooks/check_private.py --all
```

### Command smoke check

Start the app with temporary settings and check actual replies to private and group commands.

```bash
python scripts/run_command_matrix.py
```

---

## Troubleshooting

### Process exits right after start

1. Read the console output. With the Windows production launcher, open `logs/bot-monitor.log` instead. Before XiaoQing reads the configuration, logs go only to the console, so you won't find these lines in `logs/xiaoqing.log`.
2. `config.source.missing source=config` means there is no `config/config.json` in the runtime directory. Copy it from `.example` as described above.
3. `config.source.invalid source=config` means the configuration isn't valid. If the line includes `line` and `column`, fix the JSON at that line and column. If it includes `field_errors`, check each `config.field.invalid` line that follows. `field` gives the path to the problem, and `error_type` tells you what kind of error it is.
4. With inbound turned on, check for an empty `inbound_token`, a missing or invalid `secrets.json`, or an inbound port that's already in use. Any one of these prevents XiaoQing from starting.
5. The last line, `process.failed`, shows why the process exited. If `error.at` points to `core/shared/log.py`, check that XiaoQing can create and write to `logs/` in the runtime directory.
6. The Windows monitor keeps restarting the Bot, waiting longer each time. After fixing the configuration, wait for the next attempt or restart manually using the steps above.

See [no valid configuration at startup](06-configuration.md#no-valid-configuration-at-startup) for details about these log events.

### Service message response

If `/echo hello` gets no reply, follow the message from OneBot back to QQ:

1. Make sure OneBot and XiaoQing are both running.
2. Check the inbound URL or active WebSocket URI.
3. Make sure the event report's Authorization Bearer header matches `inbound_token`. Then check `onebot_token` for the reply channel.
4. In `logs/xiaoqing.log`, look for the connection status and the request ID, the value in the second set of brackets. If there's no `message.received`, check reporting first. If there's `send.start` but no `send.done`, check the reply channel first.
5. If the reply starts with `操作失败：…`, use its request ID to find the matching `public_error` line and the other logs for that message.
6. If you changed settings or credentials, make sure you saved the files and restarted XiaoQing, then check the OneBot tokens again.

### Group command response

1. Make sure the message starts with a command prefix or includes the Bot's name.
2. Check that the command can be used in group chats.
3. Check that your account has the permission the command needs.
4. Use `/help <command>` to see where the command can be used and who can use it.

### Few ordinary chat replies

1. Make sure `plugins.smalltalk_provider` names the plugin you want to use.
2. Check whether the group is muted.
3. Check the `xiaoqing_chat` logs for attention (whether to respond to the message), reply-frequency limits, and the outcome of reply generation.

### Port binding errors

1. Check the OneBot addresses `onebot_http_base` and `onebot_ws_uri`, and the addresses XiaoQing listens on: `inbound_http_base`, `inbound_ws_uri`, `web.port`, `plugins.<plugin>.web_port` of a public site such as the observatory, `listen` of a Generic channel, and `webhook_listen` of Telegram. A web port that is already in use leaves the bot running and logs `web.start_failed`; a public site without a port logs `web.port_missing`.
2. Make sure only one service uses each listening address.
3. Change the configuration as needed, then restart XiaoQing.

### Pendo Web repeatedly shows the login page

1. Run `/pendo web status`.
2. Run `/pendo web token` to get a login code. You have 7 days to redeem it.
3. Redeem the code on the login page and allow the browser to save cookies.
4. If you use plain HTTP, make sure `web.secure_cookie` is `false`. Otherwise the browser does not save the login cookie.

### AI plugin calls fail

1. Check the route names and models in `config.ai.routes`, and make sure the `config.ai.models` aliases and `config.ai.providers` names they refer to match.
2. Check `secrets.ai.providers.<provider>.api_key`.
3. Check your proxy, network, quota, and model provider's status.
4. In the plugin logs, find the route, profile, and `reason_code` in `public_error`. The `reason_code` tells you what kind of model-service error occurred, so you can find the request that failed.

---

## Next steps

- Production settings and security: [configuration](06-configuration.md)
- What each plugin can do: [plugin manual](09-plugins.md)
- Troubleshooting messages: [message flow](08-message-flow.md)
