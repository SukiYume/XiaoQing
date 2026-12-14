<h1 align="center">XiaoQingBot</h1>

<p align="center">
  <img src="docs/assets/xiaoqing-full-body.png" alt="XiaoQing waving with her observation notebook" width="240">
</p>

<p align="center">
  <strong>The multi-channel assistant of the Escape Institute of Science &amp; Technology</strong><br>
  She chats, remembers, looks up papers, and manages your calendar. Plugins can teach her more.
</p>

<p align="center">
  <a href="https://github.com/SukiYume/XiaoQing/actions/workflows/tests.yml"><img alt="Test status" src="https://github.com/SukiYume/XiaoQing/actions/workflows/tests.yml/badge.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white">
  <a href="https://onebot.dev/"><img alt="OneBot v11" src="https://img.shields.io/badge/OneBot-v11-black"></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/License-MIT-green"></a>
</p>

<p align="center">
  <a href="#overview">Overview</a> · <a href="#getting-started">Getting started</a> · <a href="#configuration-and-maintenance">Configuration</a> · <a href="#development-and-documentation">Development</a> · <a href="https://paris.escape.ac.cn/note/XiaoQing/">Online manual</a> · <a href="README.md">中文</a>
</p>

---

## Overview

You can chat with XiaoQing on QQ, Telegram or a custom HTTP/WebSocket client. She understands images, remembers past conversations, and can help you find papers, track tasks, and manage your calendar. Plugins provide all of these features. The repository includes 36 plugins, one of which, `example_source`, is a developer example that is not loaded by default.

Each channel can run on its own. With `/link`, you can join your accounts on several platforms into one person, so they share private memory, calendar, and permissions. She answers wherever you ask, and scheduled reminders go to your primary account. See [Link accounts](docs/en/06-configuration.md#link-accounts) for linking, merging data, and changing the primary account.

Chat and the other AI features use your own model provider. Define each model once in `ai.models`, put fallback orders in `ai.chains`, and let each plugin pick one by name. See [AI configuration](docs/en/06-configuration.md#aivlm-registry). To support another platform, see [Adding a channel](docs/en/02-architecture.md#adding-a-channel).

```mermaid
flowchart LR
    A["QQ / Telegram / HTTP / WS"] --> B["Channel adapter"]
    B --> C["XiaoQing Core\npicks a plugin"]
    C --> D["Plugin\nhandles it"]
    D --> E["Reply via original channel"]
```

| What you want to do | Where to start |
| --- | --- |
| Chat with XiaoQing or adjust her persona and memory | [Chat (Chinese)](plugins/xiaoqing_chat/README.md) · [Memory (Chinese)](plugins/xiaoqing_memory/README.md) |
| Ask XiaoQing to run commands or use tools for you | [Agent (Chinese)](plugins/xiaoqing_agent/README.md). It uses tools with your permissions and is off in the example configuration |
| Manage events, tasks, notes, and expenses | [Pendo (Chinese)](plugins/pendo/README.md) · [iPhone widget](docs/en/pendo-scriptable-widget.md) |
| Look up astronomy data, follow feeds, manage servers, or play games | [Plugin manual](docs/en/09-plugins.md) |
| View XiaoQing's character sheets, Live2D models, and desktop or web pets | [Character design & Live2D (Chinese)](docs/character-design/README.md) · [Reference sheets (Chinese)](docs/character-design/reference/README.md) |

> [!WARNING]
> Plugins run in the same process as XiaoQing and have the same system permissions. Only install plugins you trust and have reviewed. Run XiaoQing on your own computer, a trusted private network, or a private server protected by a reverse proxy.

## Getting started

This walkthrough uses QQ and gets XiaoQing to send her first reply from your own machine. You don't need an AI key for it, so if something goes wrong, you can focus on the connection.

You need Python 3.11 or later and a OneBot v11 implementation, such as [NapCatQQ](https://github.com/NapNeko/NapCatQQ). The steps assume that OneBot and XiaoQing run on the same machine. For Telegram or a custom client, follow [Channel configuration](docs/en/06-configuration.md#qq-telegram-and-custom-channels) instead.

### 1. Install XiaoQing and create the configuration

Run these commands in Git Bash or in a macOS or Linux terminal:

```bash
git clone https://github.com/SukiYume/XiaoQing.git
cd XiaoQing
python -m pip install -r requirements.txt
cp config/config.json.example config/config.json
cp config/secrets.json.example config/secrets.json
```

### 2. Edit the configuration

1. In `config/config.json`, set `channels.qq.default_group_ids` to `[]`. Scheduled tasks without their own target groups send messages to the groups listed here. You can add your group IDs after the test succeeds.
2. In `config/secrets.json`, set `channels.qq.inbound_token` to a random string and add your account to `admin_user_ids`, with the channel name in front, such as `qq:123456789`.

### 3. Connect OneBot

1. **Let XiaoQing send messages:** Enable the OneBot HTTP API on `127.0.0.1:11001`. If you set an access token for the API, use the same value for `channels.qq.onebot_token` in `config/secrets.json`.
2. **Let XiaoQing receive messages:** Set the OneBot HTTP event reporting URL to `http://127.0.0.1:12000/event`, and add the header `Authorization: Bearer <inbound_token>`. Replace `<inbound_token>` with the string from step 2.

### 4. Start and test

Start OneBot, then start XiaoQing from the repository root:

```bash
python main.py
```

Send `/echo hello` to XiaoQing in a private QQ chat. If she replies `hello`, she can receive messages, process commands, and send replies.

Next, send `/plugins` to list the loaded plugins, or `/help pendo` to see how to manage your calendar. To chat with XiaoQing, [set up an AI model and key](docs/en/01-getting-started.md#ai-plugin-configuration). If you don't get a reply, work through the [troubleshooting guide](docs/en/01-getting-started.md#troubleshooting).

## Configuration and maintenance

| Location | What's inside |
| --- | --- |
| `config/config.json` | Connection addresses, command prefixes, default groups, logging, model routes, and plugin settings |
| `config/secrets.json` | Tokens for receiving and sending messages, administrator accounts across channels, and service keys |
| `data/` | Linked accounts, users' scheduled tasks, and the data of every plugin. See [Plugin data and backups](docs/en/09-plugins.md#plugin-data-and-backups) |
| `logs/xiaoqing.log` | The default runtime log. If an error reply includes a request ID, use it to find the matching entry |

When you start XiaoQing from source, she reads the configuration from the repository root. With a wheel installation, `xiaoqing` uses the current directory, and `xiaoqing --root <directory>` uses the one you choose. Restart her after editing settings or secrets. The [configuration guide](docs/en/06-configuration.md) explains every field and how to keep her running on Windows.

## Development and documentation

| What you want to do | Documentation |
| --- | --- |
| Write a plugin | Build your first command with the [plugin development guide](docs/en/03-plugin-development.md), then use the [API reference](docs/en/05-api-reference.md) |
| Learn how XiaoQing works | [Architecture](docs/en/02-architecture.md) · [Message flow](docs/en/08-message-flow.md) |
| Find another topic | [Documentation index](docs/en/README.md) |
| Upgrade to a new version | Upgrade notes of the target version in the [changelog](CHANGELOG.md) (Chinese) |

After changing the code, run the format check, static checks, tests, and command smoke check from the repository root:

```bash
python scripts/format_code.py --check
python -m ruff check .
python -m mypy core plugins
python -m pytest -q -n auto
python scripts/run_command_matrix.py
```

## License

XiaoQingBot is available under the [MIT License](LICENSE).

---

<p align="center"><sub>XiaoQingBot · Chat, keep track of life, and look up at the stars together</sub></p>
